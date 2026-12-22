"""Unit tests for MultiEngineMatcherService two-phase batch orchestration."""
from __future__ import annotations

import asyncio
import gc
from pathlib import Path
import threading
from unittest.mock import AsyncMock, MagicMock
import weakref

import numpy as np
import pytest

from src.core.config.constants import (
    ENGINE_NAME_AUDFPRINT,
    ENGINE_NAME_SHAZAM,
)
from src.core.config.models import (
    MatchOptions,
    ScanCandidateRecord,
    ScanMatchRecord,
    ScanMode,
    ScanPhase,
    ScanProgressUpdate,
)
from src.core.database.candidate_repository import CandidateRepository
from src.core.database.connection import DatabaseManager
from src.core.matcher.adapters.base import (
    RecognitionEngineCancelledError,
    RecognitionQuotaExhaustedError,
)
from src.core.matcher.adapters.shazam_adapter import ShazamAdapter
from src.core.matcher.local_matcher import LocalMatcherError, LocalMatcherService
from src.core.matcher.multi_matcher import MultiEngineMatcherService
from src.core.synthesizer import VariationSynthesizerService


@pytest.fixture
def candidate_repo(memory_db: DatabaseManager) -> CandidateRepository:
    return CandidateRepository(memory_db)


@pytest.fixture
def candidate_record(
    candidate_repo: CandidateRepository, tmp_path: Path
) -> ScanCandidateRecord:
    audio_file = tmp_path / "song.mp3"
    audio_file.write_bytes(b"\xFF\xFB\x90\x00" * 50)
    return candidate_repo.upsert_candidate(
        file_path=audio_file,
        file_name="song.mp3",
        relative_path="song.mp3",
        file_size_bytes=audio_file.stat().st_size,
        duration_seconds=30.0,
    )


def _mock_adapter(adapter_cls: type, engine_name: str, *, available: bool = True) -> MagicMock:
    mock = MagicMock(spec=adapter_cls)
    mock.engine_name = engine_name
    mock.is_available = available
    mock.identify = AsyncMock(return_value=())
    mock.aclose = AsyncMock()
    return mock


def test_batch_match_callback_and_cancellation(
    candidate_repo: CandidateRepository,
    candidate_record: ScanCandidateRecord,
) -> None:
    """Batch orchestration invokes progress callback and respects cooperative cancellation."""
    async def _run() -> None:
        mock_shazam = _mock_adapter(ShazamAdapter, ENGINE_NAME_SHAZAM)

        service = MultiEngineMatcherService(
            candidate_repo=candidate_repo,
            local_matcher=None,
            cloud_adapters=(mock_shazam,),
        )

        options = MatchOptions(enabled_engines=(ENGINE_NAME_SHAZAM,))
        callback_calls: list[tuple[int, int, int | None]] = []

        results = await service.batch_match(
            candidates=[candidate_record],
            options=options,
            progress_callback=lambda curr, tot, cand, _res: callback_calls.append(
                (curr, tot, cand.id)
            ),
        )

        assert len(results) == 1
        assert callback_calls == [(1, 1, candidate_record.id)]

        cancel_token = threading.Event()
        cancel_token.set()
        with pytest.raises(RecognitionEngineCancelledError):
            await service.batch_match(
                candidates=[candidate_record],
                options=options,
                cancel_token=cancel_token,
            )

    asyncio.run(_run())


def test_batch_match_two_phase_both_mode_skips_quick_matched_and_emits_deterministic_callbacks(
    candidate_repo: CandidateRepository,
    tmp_path: Path,
) -> None:
    """Two-phase ScanMode.BOTH skips Long Scan for Quick-matched candidates and emits explicit callbacks."""
    f1 = tmp_path / "cand_a.mp3"
    f2 = tmp_path / "cand_b.mp3"
    f1.write_bytes(b"A")
    f2.write_bytes(b"B")
    cand_a = candidate_repo.upsert_candidate(f1, "cand_a.mp3", "cand_a.mp3", 1)
    cand_b = candidate_repo.upsert_candidate(f2, "cand_b.mp3", "cand_b.mp3", 1)
    assert cand_a.id is not None and cand_b.id is not None

    candidate_repo.add_match(
        candidate_id=cand_a.id,
        matched_track="Stale A",
        matched_database="old.pklz",
        engine=ENGINE_NAME_AUDFPRINT,
        aligned_hashes=6,
        confidence=0.2,
    )
    candidate_repo.add_match(
        candidate_id=cand_b.id,
        matched_track="Stale B",
        matched_database="old.pklz",
        engine=ENGINE_NAME_AUDFPRINT,
        aligned_hashes=6,
        confidence=0.2,
    )

    db1 = tmp_path / "lib1.pklz"
    db1.write_bytes(b"DB1")

    mock_local = MagicMock(spec=LocalMatcherService)
    mock_local.extract_hashes_parallel.return_value = [
        np.array([[1, 100]], dtype=np.int32),
        np.array([[2, 200]], dtype=np.int32),
    ]
    mock_local.extract_hashes_from_pcm.return_value = np.array([[3, 300]], dtype=np.int32)

    quick_hit_a = ScanMatchRecord(
        candidate_id=cand_a.id,
        matched_track="Quick Match A",
        matched_database="lib1.pklz",
        engine=ENGINE_NAME_AUDFPRINT,
        aligned_hashes=22,
        confidence=0.9,
    )
    long_hit_b = ScanMatchRecord(
        candidate_id=cand_b.id,
        matched_track="Long Match B",
        matched_database="lib1.pklz",
        engine=ENGINE_NAME_AUDFPRINT,
        aligned_hashes=18,
        confidence=0.85,
    )

    def _match_batch(query_items, target_databases, options=None, cancel_event=None, **kwargs):
        keys = [item.item_key for item in query_items]
        if keys == ["0", "1"]:
            return {"0": [quick_hit_a], "1": []}
        return {keys[0]: [long_hit_b]}

    mock_local.match_batch_against_databases.side_effect = _match_batch

    mock_synth = MagicMock(spec=VariationSynthesizerService)
    mock_synth.iter_variations_pcm_parallel.return_value = iter([
        (bytearray(b"\x01\x00" * 256), "Speed Drift (+4.17%)")
    ])

    service = MultiEngineMatcherService(
        candidate_repo=candidate_repo,
        local_matcher=mock_local,
        cloud_adapters=(),
        synthesizer=mock_synth,
    )

    engine_finished_events: list[tuple[str, str, str, int]] = []
    variation_events: list[tuple[str, str]] = []
    completed_order: list[str] = []

    async def _run() -> None:
        results = await service.batch_match(
            candidates=[cand_a, cand_b],
            options=MatchOptions(
                target_databases=(db1,),
                scan_mode=ScanMode.BOTH,
                allow_cloud_long_scan=False,
                stop_on_first_match=True,
                early_stop_threshold=15,
                enabled_engines=(ENGINE_NAME_AUDFPRINT,),
            ),
            on_engine_finished=lambda cand, eng, hits, var_label: engine_finished_events.append(
                (cand.file_name, eng, var_label, len(hits))
            ),
            on_variation_started=lambda cand, var_label: variation_events.append(
                (cand.file_name, var_label)
            ),
            on_candidate_completed=lambda res: completed_order.append(res.candidate_path.name),
        )

        assert [r.candidate_path.name for r in results] == ["cand_a.mp3", "cand_b.mp3"]
        assert completed_order == ["cand_a.mp3", "cand_b.mp3"]
        mock_synth.iter_variations_pcm_parallel.assert_called_once()
        synth_call_kwargs = mock_synth.iter_variations_pcm_parallel.call_args.kwargs
        assert synth_call_kwargs["input_path"] == cand_b.file_path
        assert variation_events == [("cand_b.mp3", "Speed Drift (+4.17%)")]
        assert engine_finished_events == [
            ("cand_a.mp3", ENGINE_NAME_AUDFPRINT, "Raw Audio", 1),
            ("cand_b.mp3", ENGINE_NAME_AUDFPRINT, "Speed Drift (+4.17%)", 1),
        ]

        assert [m.matched_track for m in candidate_repo.get_matches_for_candidate(cand_a.id)] == [
            "Quick Match A"
        ]
        assert [m.matched_track for m in candidate_repo.get_matches_for_candidate(cand_b.id)] == [
            "Long Match B"
        ]

        persisted_a = candidate_repo.get_candidate_by_id(cand_a.id)
        persisted_b = candidate_repo.get_candidate_by_id(cand_b.id)
        assert persisted_a is not None and persisted_a.quick_scanned_at is not None
        assert persisted_a.long_scanned_at is None
        assert persisted_b is not None and persisted_b.quick_scanned_at is not None
        assert persisted_b.long_scanned_at is not None

    asyncio.run(_run())


def test_batch_match_lazy_clear_preserves_unreached_candidate_matches_on_cancel(
    candidate_repo: CandidateRepository,
    tmp_path: Path,
) -> None:
    """Cancelling batch_match mid-cloud-cascade never wipes prior SQLite matches of unreached candidates."""
    f1 = tmp_path / "first.mp3"
    f2 = tmp_path / "second.mp3"
    f1.write_bytes(b"1")
    f2.write_bytes(b"2")
    cand1 = candidate_repo.upsert_candidate(f1, "first.mp3", "first.mp3", 1)
    cand2 = candidate_repo.upsert_candidate(f2, "second.mp3", "second.mp3", 1)
    assert cand1.id is not None and cand2.id is not None

    candidate_repo.add_match(
        candidate_id=cand1.id,
        matched_track="Old Hit 1",
        matched_database="old.pklz",
        engine=ENGINE_NAME_SHAZAM,
        confidence=0.9,
    )
    candidate_repo.add_match(
        candidate_id=cand2.id,
        matched_track="Preserved Hit 2",
        matched_database="old.pklz",
        engine=ENGINE_NAME_SHAZAM,
        confidence=0.9,
    )

    cancel_token = threading.Event()
    mock_shazam = _mock_adapter(ShazamAdapter, ENGINE_NAME_SHAZAM)

    async def _identify_then_cancel(_path, cancel_token=None):
        cancel_token.set()
        return ()

    mock_shazam.identify = AsyncMock(side_effect=_identify_then_cancel)

    service = MultiEngineMatcherService(
        candidate_repo=candidate_repo,
        local_matcher=None,
        cloud_adapters=(mock_shazam,),
    )

    async def _run() -> None:
        with pytest.raises(RecognitionEngineCancelledError):
            await service.batch_match(
                candidates=[cand1, cand2],
                options=MatchOptions(enabled_engines=(ENGINE_NAME_SHAZAM,)),
                cancel_token=cancel_token,
            )

        assert candidate_repo.get_matches_for_candidate(cand1.id) == []
        preserved = candidate_repo.get_matches_for_candidate(cand2.id)
        assert [m.matched_track for m in preserved] == ["Preserved Hit 2"]

    asyncio.run(_run())


def test_batch_match_on_step_progress_both_mode_early_stop_and_cloud_quota(
    candidate_repo: CandidateRepository,
    tmp_path: Path,
) -> None:
    """batch_match emits monotonic ScanProgressUpdate events across Quick, Long, early-stop, and cloud errors."""
    f1 = tmp_path / "batch_a.mp3"
    f2 = tmp_path / "batch_b.mp3"
    f1.write_bytes(b"A")
    f2.write_bytes(b"B")
    cand_a = candidate_repo.upsert_candidate(f1, "batch_a.mp3", "batch_a.mp3", 1)
    cand_b = candidate_repo.upsert_candidate(f2, "batch_b.mp3", "batch_b.mp3", 1)
    assert cand_a.id is not None and cand_b.id is not None

    db1 = tmp_path / "lib1.pklz"
    db2 = tmp_path / "lib2.pklz"
    db1.write_bytes(b"DB1")
    db2.write_bytes(b"DB2")

    var_path = tmp_path / "var_b.wav"
    var_path.write_bytes(b"VAR")

    mock_local = MagicMock(spec=LocalMatcherService)

    def _extract_parallel(paths, cancel_event=None, on_item_extracted=None, **kwargs):
        hashes = []
        for idx, p in enumerate(paths, start=1):
            hashes.append(np.array([[idx, idx * 100]], dtype=np.int32))
            if on_item_extracted is not None:
                on_item_extracted(idx, len(paths), p)
        return hashes

    quick_hit_a = ScanMatchRecord(
        candidate_id=cand_a.id,
        matched_track="Quick Hit A",
        matched_database="lib1.pklz",
        engine=ENGINE_NAME_AUDFPRINT,
        aligned_hashes=22,
        confidence=0.9,
    )

    def _match_batch(
        query_items,
        target_databases,
        options=None,
        cancel_event=None,
        on_database_started=None,
        on_database_completed=None,
        **kwargs,
    ):
        for db_idx, db_p in enumerate(target_databases, start=1):
            if on_database_started is not None:
                on_database_started(db_idx, len(target_databases), db_p)
            if on_database_completed is not None:
                on_database_completed(db_idx, len(target_databases), db_p)
        keys = [item.item_key for item in query_items]
        if keys == ["0", "1"]:
            return {"0": [quick_hit_a], "1": []}
        return {k: [] for k in keys}

    mock_local.extract_hashes_parallel.side_effect = _extract_parallel
    mock_local.match_batch_against_databases.side_effect = _match_batch
    mock_local.extract_hashes_from_pcm.return_value = np.array([[3, 300]], dtype=np.int32)

    mock_shazam = _mock_adapter(ShazamAdapter, ENGINE_NAME_SHAZAM)
    mock_shazam.identify = AsyncMock(side_effect=RecognitionQuotaExhaustedError("quota"))

    mock_synth = MagicMock(spec=VariationSynthesizerService)
    mock_synth.iter_variations_pcm_parallel.return_value = iter([
        (bytearray(b"\x01\x00" * 128), "Speed Drift (+2.00%)")
    ])
    mock_synth.iterate_ephemeral_variations.return_value = iter(
        [MagicMock(variation_path=var_path, label="Speed Drift (+2.00%)")]
    )

    service = MultiEngineMatcherService(
        candidate_repo=candidate_repo,
        local_matcher=mock_local,
        cloud_adapters=(mock_shazam,),
        synthesizer=mock_synth,
    )

    updates: list[ScanProgressUpdate] = []

    async def _run() -> None:
        results = await service.batch_match(
            candidates=[cand_a, cand_b],
            options=MatchOptions(
                target_databases=(db1, db2),
                scan_mode=ScanMode.BOTH,
                semitone_steps=(),
                speed_drift_steps=(0.02,),
                allow_cloud_long_scan=True,
                stop_on_first_match=True,
                early_stop_threshold=15,
                enabled_engines=(ENGINE_NAME_AUDFPRINT, ENGINE_NAME_SHAZAM),
            ),
            on_step_progress=updates.append,
        )
        assert len(results) == 2

    asyncio.run(_run())

    phases = {u.phase for u in updates}
    assert ScanPhase.EXTRACTING in phases
    assert ScanPhase.MATCHING_DB in phases
    assert ScanPhase.CLOUD_QUERY in phases
    assert ScanPhase.SYNTHESIZING in phases
    assert ScanPhase.LONG_MATCHING_DB in phases
    assert ScanPhase.LONG_CLOUD_QUERY in phases
    assert [u.completed_steps for u in updates] == sorted(u.completed_steps for u in updates)
    assert updates[-1].completed_steps == updates[-1].total_steps
    assert updates[-1].percent == 100


def test_batch_match_local_long_scan_releases_pcm_before_db_matching(
    candidate_repo: CandidateRepository,
    tmp_path: Path,
) -> None:
    """batch_match streams PCM variations and drops all PCM buffers before outer-DB matching."""
    class _TrackablePCM(bytearray):
        pass

    f1 = tmp_path / "c1.mp3"
    f2 = tmp_path / "c2.mp3"
    f1.write_bytes(b"1")
    f2.write_bytes(b"2")
    cand1 = candidate_repo.upsert_candidate(f1, "c1.mp3", "c1.mp3", 1)
    cand2 = candidate_repo.upsert_candidate(f2, "c2.mp3", "c2.mp3", 1)

    db_path = tmp_path / "catalog.pklz"
    db_path.write_bytes(b"PKLZ")

    pcm_refs: list[weakref.ref[_TrackablePCM]] = []
    live_during_extract: list[int] = []
    live_during_db_match: list[int] = []

    def _stream_variations(**_kwargs):
        for idx, label in enumerate(("Speed Drift (+2.00%)", "Pitch Shift (+1.0 st)")):
            buf = _TrackablePCM(bytes([idx + 1]) * 1024)
            pcm_refs.append(weakref.ref(buf))
            yield buf, label
            del buf

    mock_synth = MagicMock(spec=VariationSynthesizerService)
    mock_synth.iter_variations_pcm_parallel.side_effect = _stream_variations

    class _StubLocalMatcher:
        def extract_hashes_from_pcm(self, pcm_buf):
            gc.collect()
            live_during_extract.append(sum(1 for ref in pcm_refs if ref() is not None))
            return np.array([[10, len(pcm_buf)]], dtype=np.int32)

        def match_batch_against_databases(self, query_items, **_kwargs):
            gc.collect()
            live_during_db_match.append(sum(1 for ref in pcm_refs if ref() is not None))
            return {item.item_key: [] for item in query_items}

    service = MultiEngineMatcherService(
        candidate_repo=candidate_repo,
        local_matcher=_StubLocalMatcher(),  # type: ignore[arg-type]
        cloud_adapters=(),
        synthesizer=mock_synth,
    )

    async def _run() -> None:
        results = await service.batch_match(
            candidates=[cand1, cand2],
            options=MatchOptions(
                target_databases=(db_path,),
                scan_mode=ScanMode.LONG,
                allow_cloud_long_scan=False,
                enabled_engines=(ENGINE_NAME_AUDFPRINT,),
            ),
        )
        assert len(results) == 2

    asyncio.run(_run())

    assert len(pcm_refs) == 4
    assert live_during_extract == [1, 1, 1, 1]
    assert live_during_db_match == [0]


def test_batch_match_local_long_scan_closes_stream_on_cancel_and_extraction_error(
    candidate_repo: CandidateRepository,
    tmp_path: Path,
) -> None:
    """batch_match deterministically closes the PCM variation stream on cancel or extraction error."""
    f1 = tmp_path / "c1.mp3"
    f1.write_bytes(b"1")
    cand1 = candidate_repo.upsert_candidate(f1, "c1.mp3", "c1.mp3", 1)

    db_path = tmp_path / "catalog.pklz"
    db_path.write_bytes(b"PKLZ")

    async def _run() -> None:
        # Part A: cancel during extraction closes generator
        closed_on_cancel = False

        def _gen_cancel(**_kwargs):
            nonlocal closed_on_cancel
            try:
                yield bytearray(b"\x01\x00" * 64), "Speed Drift (+2.00%)"
                yield bytearray(b"\x02\x00" * 64), "Speed Drift (+4.17%)"
            finally:
                closed_on_cancel = True

        cancel_token = threading.Event()
        mock_synth = MagicMock(spec=VariationSynthesizerService)
        mock_synth.iter_variations_pcm_parallel.side_effect = _gen_cancel
        mock_local = MagicMock(spec=LocalMatcherService)

        def _extract_then_cancel(_pcm):
            cancel_token.set()
            return np.array([[1, 2]], dtype=np.int32)

        mock_local.extract_hashes_from_pcm.side_effect = _extract_then_cancel
        service = MultiEngineMatcherService(
            candidate_repo=candidate_repo,
            local_matcher=mock_local,
            cloud_adapters=(),
            synthesizer=mock_synth,
        )

        with pytest.raises(RecognitionEngineCancelledError):
            await service.batch_match(
                candidates=[cand1],
                options=MatchOptions(
                    target_databases=(db_path,),
                    scan_mode=ScanMode.LONG,
                    allow_cloud_long_scan=False,
                    enabled_engines=(ENGINE_NAME_AUDFPRINT,),
                ),
                cancel_token=cancel_token,
            )
        assert closed_on_cancel is True

        # Part B: LocalMatcherError during extraction closes generator
        closed_on_error = False

        def _gen_error(**_kwargs):
            nonlocal closed_on_error
            try:
                yield bytearray(b"\x01\x00" * 64), "Speed Drift (+2.00%)"
                yield bytearray(b"\x02\x00" * 64), "Speed Drift (+4.17%)"
            finally:
                closed_on_error = True

        mock_synth.iter_variations_pcm_parallel.side_effect = _gen_error
        mock_local.extract_hashes_from_pcm.side_effect = LocalMatcherError("corrupt batch pcm")

        with pytest.raises(LocalMatcherError, match="corrupt batch pcm"):
            await service.batch_match(
                candidates=[cand1],
                options=MatchOptions(
                    target_databases=(db_path,),
                    scan_mode=ScanMode.LONG,
                    allow_cloud_long_scan=False,
                    enabled_engines=(ENGINE_NAME_AUDFPRINT,),
                ),
            )
        assert closed_on_error is True

    asyncio.run(_run())
