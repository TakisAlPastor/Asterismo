"""Unit tests for MultiEngineMatcherService two-phase batch orchestration."""
from __future__ import annotations

import asyncio
from pathlib import Path
import threading
from unittest.mock import AsyncMock, MagicMock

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
)
from src.core.database.candidate_repository import CandidateRepository
from src.core.database.connection import DatabaseManager
from src.core.matcher.adapters.base import RecognitionEngineCancelledError
from src.core.matcher.adapters.shazam_adapter import ShazamAdapter
from src.core.matcher.local_matcher import LocalMatcherService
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
    mock_synth.synthesize_variations_pcm_parallel.return_value = [
        (b"\x01\x00" * 256, "Speed Drift (+4.17%)")
    ]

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
        mock_synth.synthesize_variations_pcm_parallel.assert_called_once()
        synth_call_kwargs = mock_synth.synthesize_variations_pcm_parallel.call_args.kwargs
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
