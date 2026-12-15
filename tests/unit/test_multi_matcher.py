"""Unit tests for MultiEngineMatcherService and cascade orchestrator."""
from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.core.config.constants import (
    ENGINE_NAME_ACOUSTID,
    ENGINE_NAME_AUDFPRINT,
    ENGINE_NAME_AUDIOTAG,
    ENGINE_NAME_SHAZAM,
    MATCH_METADATA_VARIATION_KEY,
)
from src.core.config.models import (
    ConfigurationError,
    LocalMatchResult,
    MatchOptions,
    ScanCandidateRecord,
    ScanMatchRecord,
    ScanMode,
)
from src.core.database.candidate_repository import CandidateRepository
from src.core.database.connection import DatabaseManager
from src.core.matcher.adapters.acoustid_adapter import AcoustIDAdapter
from src.core.matcher.adapters.audiotag_adapter import AudioTagAdapter
from src.core.matcher.adapters.base import (
    CloudMatchResult,
    RecognitionEngineCancelledError,
    RecognitionEngineError,
    RecognitionQuotaExhaustedError,
)
from src.core.matcher.adapters.shazam_adapter import ShazamAdapter
from src.core.matcher.local_matcher import LocalMatcherService
from src.core.matcher.multi_matcher import (
    MultiEngineCandidateResult,
    MultiEngineMatcherService,
)
from src.core.synthesizer import AudioVariation, VariationSynthesizerService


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


def test_multi_engine_candidate_result_validation(tmp_path: Path) -> None:
    """Verify bounds and validation in MultiEngineCandidateResult."""
    with pytest.raises(ConfigurationError, match="candidate_path cannot be empty"):
        MultiEngineCandidateResult(
            candidate_path=Path(""),
            candidate_id=1,
            matches=(),
            engines_queried=(),
            elapsed_seconds=1.0,
        )

    with pytest.raises(ConfigurationError, match="elapsed_seconds must be >= 0"):
        MultiEngineCandidateResult(
            candidate_path=tmp_path / "song.mp3",
            candidate_id=1,
            matches=(),
            engines_queried=(),
            elapsed_seconds=-0.5,
        )


def test_cascade_early_stop_on_local_audfprint_match(
    candidate_repo: CandidateRepository,
    candidate_record: ScanCandidateRecord,
    tmp_path: Path,
) -> None:
    """Confident local match bypasses cloud queries and updates quick_scanned_at."""
    assert candidate_record.id is not None

    async def _run() -> None:
        mock_local = MagicMock(spec=LocalMatcherService)
        local_hit = ScanMatchRecord(
            candidate_id=candidate_record.id,
            matched_track="Reference Song A",
            matched_database="database.pklz",
            engine=ENGINE_NAME_AUDFPRINT,
            aligned_hashes=22,
            raw_hashes=50,
            confidence=0.90,
        )
        mock_local.match_single_candidate.return_value = LocalMatchResult(
            candidate_path=candidate_record.file_path,
            candidate_id=candidate_record.id,
            matches=(local_hit,),
            databases_searched=1,
            elapsed_seconds=0.1,
            early_stopped=True,
        )

        mock_shazam = _mock_adapter(ShazamAdapter, ENGINE_NAME_SHAZAM)
        mock_audiotag = _mock_adapter(AudioTagAdapter, ENGINE_NAME_AUDIOTAG)

        service = MultiEngineMatcherService(
            candidate_repo=candidate_repo,
            local_matcher=mock_local,
            cloud_adapters=(mock_shazam, mock_audiotag),
        )

        options = MatchOptions(
            target_databases=(tmp_path / "ref.pklz",),
            stop_on_first_match=True,
            early_stop_threshold=15,
            enabled_engines=(ENGINE_NAME_AUDFPRINT, ENGINE_NAME_SHAZAM, ENGINE_NAME_AUDIOTAG),
        )

        result = await service.match_candidate(candidate_record, options)

        mock_local.match_single_candidate.assert_called_once()
        mock_shazam.identify.assert_not_called()
        mock_audiotag.identify.assert_not_called()

        assert result.early_stopped is True
        assert result.engines_queried == (ENGINE_NAME_AUDFPRINT,)
        assert len(result.matches) == 1
        assert result.matches[0].matched_track == "Reference Song A"

        persisted = candidate_repo.get_candidate_by_id(candidate_record.id)
        assert persisted is not None
        assert persisted.quick_scanned_at is not None

    asyncio.run(_run())


def test_cascade_early_stop_on_shazam_match(
    candidate_repo: CandidateRepository,
    candidate_record: ScanCandidateRecord,
    tmp_path: Path,
) -> None:
    """Confident Shazam match persists in SQLite and halts paid cloud engines."""
    assert candidate_record.id is not None

    async def _run() -> None:
        mock_local = MagicMock(spec=LocalMatcherService)
        mock_local.match_single_candidate.return_value = LocalMatchResult(
            candidate_path=candidate_record.file_path,
            candidate_id=candidate_record.id,
            matches=(),
            databases_searched=1,
            elapsed_seconds=0.1,
            early_stopped=False,
        )

        mock_shazam = _mock_adapter(ShazamAdapter, ENGINE_NAME_SHAZAM)
        mock_shazam.identify.return_value = (
            CloudMatchResult(
                engine=ENGINE_NAME_SHAZAM,
                matched_track="FEX - Subways Of Your Mind",
                matched_database="Shazam",
                confidence=1.0,
            ),
        )
        mock_audiotag = _mock_adapter(AudioTagAdapter, ENGINE_NAME_AUDIOTAG)

        service = MultiEngineMatcherService(
            candidate_repo=candidate_repo,
            local_matcher=mock_local,
            cloud_adapters=(mock_shazam, mock_audiotag),
        )

        options = MatchOptions(
            target_databases=(tmp_path / "ref.pklz",),
            stop_on_first_match=True,
            enabled_engines=(ENGINE_NAME_AUDFPRINT, ENGINE_NAME_SHAZAM, ENGINE_NAME_AUDIOTAG),
        )

        result = await service.match_candidate(candidate_record, options)

        mock_local.match_single_candidate.assert_called_once()
        mock_shazam.identify.assert_called_once()
        mock_audiotag.identify.assert_not_called()

        assert result.early_stopped is True
        assert result.engines_queried == (ENGINE_NAME_AUDFPRINT, ENGINE_NAME_SHAZAM)
        assert len(result.matches) == 1
        assert result.matches[0].matched_track == "FEX - Subways Of Your Mind"

        saved_matches = candidate_repo.get_matches_for_candidate(candidate_record.id)
        assert len(saved_matches) == 1
        assert saved_matches[0].engine == ENGINE_NAME_SHAZAM
        assert saved_matches[0].matched_track == "FEX - Subways Of Your Mind"

    asyncio.run(_run())


def test_exhaustive_scan_when_early_stop_disabled(
    candidate_repo: CandidateRepository,
    candidate_record: ScanCandidateRecord,
) -> None:
    """All enabled available cloud engines are queried when early stop is disabled."""
    assert candidate_record.id is not None

    async def _run() -> None:
        mock_shazam = _mock_adapter(ShazamAdapter, ENGINE_NAME_SHAZAM)
        mock_shazam.identify.return_value = (
            CloudMatchResult(
                engine=ENGINE_NAME_SHAZAM,
                matched_track="Song 1",
                matched_database="Shazam",
                confidence=1.0,
            ),
        )

        mock_acoustid = _mock_adapter(AcoustIDAdapter, ENGINE_NAME_ACOUSTID)
        mock_acoustid.identify.return_value = (
            CloudMatchResult(
                engine=ENGINE_NAME_ACOUSTID,
                matched_track="Song 2",
                matched_database="MusicBrainz",
                confidence=0.85,
            ),
        )

        service = MultiEngineMatcherService(
            candidate_repo=candidate_repo,
            local_matcher=None,
            cloud_adapters=(mock_shazam, mock_acoustid),
        )

        options = MatchOptions(
            stop_on_first_match=False,
            enabled_engines=(ENGINE_NAME_SHAZAM, ENGINE_NAME_ACOUSTID),
        )

        result = await service.match_candidate(candidate_record, options)

        mock_shazam.identify.assert_called_once()
        mock_acoustid.identify.assert_called_once()

        assert result.early_stopped is False
        assert result.engines_queried == (ENGINE_NAME_SHAZAM, ENGINE_NAME_ACOUSTID)
        assert len(result.matches) == 2

        persisted = candidate_repo.get_matches_for_candidate(candidate_record.id)
        assert {m.matched_track for m in persisted} == {"Song 1", "Song 2"}

    asyncio.run(_run())


def test_skips_unavailable_engines(
    candidate_repo: CandidateRepository,
    candidate_record: ScanCandidateRecord,
) -> None:
    """Unavailable engines are skipped cleanly without raising errors."""
    async def _run() -> None:
        mock_acoustid = _mock_adapter(AcoustIDAdapter, ENGINE_NAME_ACOUSTID, available=False)

        service = MultiEngineMatcherService(
            candidate_repo=candidate_repo,
            local_matcher=None,
            cloud_adapters=(mock_acoustid,),
        )

        options = MatchOptions(enabled_engines=(ENGINE_NAME_ACOUSTID,))
        result = await service.match_candidate(candidate_record, options)

        mock_acoustid.identify.assert_not_called()
        assert result.engines_queried == ()
        assert result.matches == ()

    asyncio.run(_run())


def test_cloud_error_and_quota_exhaustion_continue_cascade(
    candidate_repo: CandidateRepository,
    candidate_record: ScanCandidateRecord,
) -> None:
    """Quota and transient errors report via on_engine_error and allow remaining engines to run."""
    assert candidate_record.id is not None

    async def _run() -> None:
        mock_shazam = _mock_adapter(ShazamAdapter, ENGINE_NAME_SHAZAM)
        mock_shazam.identify.side_effect = RecognitionEngineError("Transient network drop")

        mock_acoustid = _mock_adapter(AcoustIDAdapter, ENGINE_NAME_ACOUSTID)
        mock_acoustid.identify.side_effect = RecognitionQuotaExhaustedError("Daily cap hit")

        mock_audiotag = _mock_adapter(AudioTagAdapter, ENGINE_NAME_AUDIOTAG)
        mock_audiotag.identify.return_value = (
            CloudMatchResult(
                engine=ENGINE_NAME_AUDIOTAG,
                matched_track="AudioTag Recovery Hit",
                matched_database="AudioTag",
                confidence=0.9,
            ),
        )

        service = MultiEngineMatcherService(
            candidate_repo=candidate_repo,
            local_matcher=None,
            cloud_adapters=(mock_shazam, mock_acoustid, mock_audiotag),
        )

        errors: list[tuple[str, str]] = []
        options = MatchOptions(
            enabled_engines=(ENGINE_NAME_SHAZAM, ENGINE_NAME_ACOUSTID, ENGINE_NAME_AUDIOTAG),
            stop_on_first_match=True,
        )

        result = await service.match_candidate(
            candidate_record,
            options,
            on_engine_error=lambda eng, msg: errors.append((eng, msg)),
        )

        assert errors == [
            (ENGINE_NAME_SHAZAM, "Transient network drop"),
            (ENGINE_NAME_ACOUSTID, "Daily cap hit"),
        ]
        assert result.engines_queried == (
            ENGINE_NAME_SHAZAM, ENGINE_NAME_ACOUSTID, ENGINE_NAME_AUDIOTAG
        )
        assert len(result.matches) == 1
        assert result.matches[0].matched_track == "AudioTag Recovery Hit"

    asyncio.run(_run())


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
            progress_callback=lambda curr, tot, cand, _res: callback_calls.append((curr, tot, cand.id)),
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


def test_multi_matcher_aclose_cascades(candidate_repo: CandidateRepository) -> None:
    """aclose delegates to all cloud adapters and ignores individual teardown errors."""
    async def _run() -> None:
        mock_adapter1 = _mock_adapter(ShazamAdapter, ENGINE_NAME_SHAZAM)
        mock_adapter2 = _mock_adapter(AcoustIDAdapter, ENGINE_NAME_ACOUSTID)
        mock_adapter2.aclose.side_effect = RuntimeError("Adapter 2 fail")

        mock_adapter3 = MagicMock()
        del mock_adapter3.aclose

        service = MultiEngineMatcherService(
            candidate_repo=candidate_repo,
            local_matcher=None,
            cloud_adapters=(mock_adapter1, mock_adapter2, mock_adapter3),
        )

        await service.aclose()
        mock_adapter1.aclose.assert_awaited_once()
        mock_adapter2.aclose.assert_awaited_once()

    asyncio.run(_run())


def test_multi_matcher_long_scan_mode(
    candidate_repo: CandidateRepository,
    candidate_record: ScanCandidateRecord,
    tmp_path: Path,
) -> None:
    """ScanMode.LONG uses PCM synthesis + outer-DB matching when cloud Long Scan is disabled."""
    import numpy as np

    assert candidate_record.id is not None

    async def _run() -> None:
        mock_local = MagicMock(spec=LocalMatcherService)
        mock_synth = MagicMock(spec=VariationSynthesizerService)

        var_label = "Speed Drift (+4.17%)"
        mock_synth.synthesize_variations_pcm_parallel.return_value = [
            (b"\x01\x00" * 512, var_label)
        ]
        mock_local.extract_hashes_from_pcm.return_value = np.array([[10, 123]], dtype=np.int32)

        var_hit = ScanMatchRecord(
            candidate_id=candidate_record.id,
            matched_track="Found via PAL Speedup",
            matched_database="pal.pklz",
            engine=ENGINE_NAME_AUDFPRINT,
            aligned_hashes=19,
            confidence=0.92,
        )
        mock_local.match_batch_against_databases.return_value = {var_label: [var_hit]}

        mock_shazam = _mock_adapter(ShazamAdapter, ENGINE_NAME_SHAZAM)

        service = MultiEngineMatcherService(
            candidate_repo=candidate_repo,
            local_matcher=mock_local,
            cloud_adapters=(mock_shazam,),
            synthesizer=mock_synth,
        )

        options = MatchOptions(
            target_databases=(tmp_path / "pal.pklz",),
            scan_mode=ScanMode.LONG,
            allow_cloud_long_scan=False,
            stop_on_first_match=True,
            early_stop_threshold=15,
            enabled_engines=(ENGINE_NAME_AUDFPRINT, ENGINE_NAME_SHAZAM),
        )

        notices: list[tuple[str, str]] = []
        result = await service.match_candidate(
            candidate_record,
            options,
            on_engine_error=lambda eng, msg: notices.append((eng, msg)),
        )

        mock_synth.synthesize_variations_pcm_parallel.assert_called_once()
        mock_synth.iterate_ephemeral_variations.assert_not_called()
        mock_local.match_batch_against_databases.assert_called_once()
        mock_shazam.identify.assert_not_called()
        assert any(eng == "notice" and "omitted" in msg for eng, msg in notices)

        persisted = candidate_repo.get_candidate_by_id(candidate_record.id)
        assert persisted is not None
        assert persisted.quick_scanned_at is None
        assert persisted.long_scanned_at is not None

        assert len(result.matches) == 1
        assert result.matches[0].matched_track == "Found via PAL Speedup"

    asyncio.run(_run())


def test_multi_matcher_long_scan_cloud_allowed_tags_variation(
    candidate_repo: CandidateRepository,
    candidate_record: ScanCandidateRecord,
    tmp_path: Path,
) -> None:
    """When allow_cloud_long_scan=True, cloud adapters run on variations and persist variation metadata."""
    assert candidate_record.id is not None

    async def _run() -> None:
        mock_synth = MagicMock(spec=VariationSynthesizerService)
        var_path = tmp_path / "var_pitch.wav"
        var_path.write_bytes(b"WAV")
        mock_synth.iterate_ephemeral_variations.return_value = iter([
            AudioVariation(
                candidate_path=candidate_record.file_path,
                variation_path=var_path,
                variation_type="semitone_pitch",
                parameter_value=1.0,
                label="Pitch (+1.0 st)",
            )
        ])

        mock_shazam = _mock_adapter(ShazamAdapter, ENGINE_NAME_SHAZAM)
        mock_shazam.identify.return_value = (
            CloudMatchResult(
                engine=ENGINE_NAME_SHAZAM,
                matched_track="Nightcore Original",
                matched_database="Shazam",
                confidence=0.99,
                details_json='{"raw_key": 1}',
            ),
        )

        service = MultiEngineMatcherService(
            candidate_repo=candidate_repo,
            local_matcher=None,
            cloud_adapters=(mock_shazam,),
            synthesizer=mock_synth,
        )

        variations_started: list[str] = []
        options = MatchOptions(
            scan_mode=ScanMode.LONG,
            allow_cloud_long_scan=True,
            enabled_engines=(ENGINE_NAME_SHAZAM,),
        )

        result = await service.match_candidate(
            candidate_record,
            options,
            on_variation_started=variations_started.append,
        )

        assert variations_started == ["Pitch (+1.0 st)"]
        mock_shazam.identify.assert_awaited_once()
        assert len(result.matches) == 1

        saved = candidate_repo.get_matches_for_candidate(candidate_record.id)
        assert len(saved) == 1
        details = json.loads(saved[0].details_json)
        assert details["variation"] == "Pitch (+1.0 st)"
        assert details["raw_key"] == 1

    asyncio.run(_run())


def test_multi_matcher_both_mode_early_stop_skips_long(
    candidate_repo: CandidateRepository,
    candidate_record: ScanCandidateRecord,
    tmp_path: Path,
) -> None:
    """ScanMode.BOTH skips Long scan when raw audio yields confident match."""
    assert candidate_record.id is not None

    async def _run() -> None:
        mock_local = MagicMock(spec=LocalMatcherService)
        mock_synth = MagicMock(spec=VariationSynthesizerService)

        raw_hit = ScanMatchRecord(
            candidate_id=candidate_record.id,
            matched_track="Direct Hit",
            matched_database="direct.pklz",
            engine=ENGINE_NAME_AUDFPRINT,
            aligned_hashes=25,
            confidence=0.95,
        )
        mock_local.match_single_candidate.return_value = LocalMatchResult(
            candidate_path=candidate_record.file_path,
            candidate_id=candidate_record.id,
            matches=(raw_hit,),
            databases_searched=1,
            early_stopped=True,
        )

        service = MultiEngineMatcherService(
            candidate_repo=candidate_repo,
            local_matcher=mock_local,
            cloud_adapters=(),
            synthesizer=mock_synth,
        )

        options = MatchOptions(
            target_databases=(tmp_path / "direct.pklz",),
            scan_mode=ScanMode.BOTH,
            stop_on_first_match=True,
            early_stop_threshold=15,
            enabled_engines=(ENGINE_NAME_AUDFPRINT,),
        )

        result = await service.match_candidate(candidate_record, options)

        persisted = candidate_repo.get_candidate_by_id(candidate_record.id)
        assert persisted is not None
        assert persisted.quick_scanned_at is not None
        assert persisted.long_scanned_at is None
        mock_synth.iterate_ephemeral_variations.assert_not_called()
        assert len(result.matches) == 1

    asyncio.run(_run())


def test_multi_matcher_both_mode_cascades_to_long_and_empty_variations(
    candidate_repo: CandidateRepository,
    candidate_record: ScanCandidateRecord,
    tmp_path: Path,
) -> None:
    """ScanMode.BOTH cascades into local PCM Long scan on miss and records timestamps even with zero variations."""
    import numpy as np

    assert candidate_record.id is not None

    async def _run() -> None:
        mock_local = MagicMock(spec=LocalMatcherService)
        mock_synth = MagicMock(spec=VariationSynthesizerService)

        var_label = "Pitch Shift (+1.0 st)"
        mock_synth.synthesize_variations_pcm_parallel.return_value = [
            (b"\x01\x00" * 512, var_label)
        ]
        mock_local.extract_hashes_from_pcm.return_value = np.array([[5, 55]], dtype=np.int32)

        raw_result = LocalMatchResult(
            candidate_path=candidate_record.file_path,
            candidate_id=candidate_record.id,
            matches=(),
            databases_searched=1,
            early_stopped=False,
        )
        var_hit = ScanMatchRecord(
            candidate_id=candidate_record.id,
            matched_track="Found Track via Pitch",
            matched_database="pitch.pklz",
            engine=ENGINE_NAME_AUDFPRINT,
            aligned_hashes=16,
            confidence=0.88,
        )
        mock_local.match_single_candidate.return_value = raw_result
        mock_local.match_batch_against_databases.return_value = {var_label: [var_hit]}

        service = MultiEngineMatcherService(
            candidate_repo=candidate_repo,
            local_matcher=mock_local,
            cloud_adapters=(),
            synthesizer=mock_synth,
        )

        options = MatchOptions(
            target_databases=(tmp_path / "db.pklz",),
            scan_mode=ScanMode.BOTH,
            stop_on_first_match=True,
            early_stop_threshold=15,
            enabled_engines=(ENGINE_NAME_AUDFPRINT,),
        )

        result = await service.match_candidate(candidate_record, options)

        persisted = candidate_repo.get_candidate_by_id(candidate_record.id)
        assert persisted is not None
        assert persisted.quick_scanned_at is not None
        assert persisted.long_scanned_at is not None
        mock_synth.synthesize_variations_pcm_parallel.assert_called_once()
        mock_synth.iterate_ephemeral_variations.assert_not_called()
        assert len(result.matches) == 1

        # Zero variations returned by synthesizer should still complete and mark long_scanned_at
        mock_synth.synthesize_variations_pcm_parallel.return_value = []
        second_file = tmp_path / "empty_var.mp3"
        second_file.write_bytes(b"MP3")
        second_cand = candidate_repo.upsert_candidate(second_file, "empty_var.mp3", "empty_var.mp3", 3)
        assert second_cand.id is not None

        empty_res = await service.match_candidate(
            second_cand,
            MatchOptions(
                target_databases=(tmp_path / "db.pklz",),
                scan_mode=ScanMode.LONG,
                enabled_engines=(ENGINE_NAME_AUDFPRINT,),
            ),
        )
        assert empty_res.matches == ()
        persisted_second = candidate_repo.get_candidate_by_id(second_cand.id)
        assert persisted_second is not None
        assert persisted_second.long_scanned_at is not None

    asyncio.run(_run())


def test_multi_matcher_long_scan_omitted_when_cloud_not_allowed_and_local_disabled(
    candidate_repo: CandidateRepository,
    candidate_record: ScanCandidateRecord,
) -> None:
    """Long Scan skips variation synthesis when only cloud engines are selected without permission."""
    async def _run() -> None:
        mock_shazam = _mock_adapter(ShazamAdapter, ENGINE_NAME_SHAZAM)
        mock_synth = MagicMock(spec=VariationSynthesizerService)

        service = MultiEngineMatcherService(
            candidate_repo=candidate_repo,
            local_matcher=None,
            cloud_adapters=(mock_shazam,),
            synthesizer=mock_synth,
        )

        options = MatchOptions(
            scan_mode=ScanMode.LONG,
            allow_cloud_long_scan=False,
            enabled_engines=(ENGINE_NAME_SHAZAM,),
        )

        notices: list[tuple[str, str]] = []
        result = await service.match_candidate(
            candidate_record,
            options,
            on_engine_error=lambda eng, msg: notices.append((eng, msg)),
        )

        mock_synth.iterate_ephemeral_variations.assert_not_called()
        assert any("Cloud permutations permission is not enabled" in msg for _eng, msg in notices)
        assert result.matches == ()

    asyncio.run(_run())


def test_multi_matcher_cancels_mid_long_scan_variation(
    candidate_repo: CandidateRepository,
    candidate_record: ScanCandidateRecord,
    tmp_path: Path,
) -> None:
    """Cancellation token stops Long Scan before processing next variation."""
    async def _run() -> None:
        mock_synth = MagicMock(spec=VariationSynthesizerService)
        var_path = tmp_path / "var1.wav"
        var_path.write_bytes(b"WAV")
        cancel_token = threading.Event()
        cancel_token.set()

        mock_synth.iterate_ephemeral_variations.return_value = iter([
            AudioVariation(
                candidate_path=candidate_record.file_path,
                variation_path=var_path,
                variation_type="speed_drift",
                parameter_value=4.0,
                label="Speed Drift (+4.00%)",
            )
        ])

        mock_shazam = _mock_adapter(ShazamAdapter, ENGINE_NAME_SHAZAM)
        service = MultiEngineMatcherService(
            candidate_repo=candidate_repo,
            local_matcher=None,
            cloud_adapters=(mock_shazam,),
            synthesizer=mock_synth,
        )

        with pytest.raises(RecognitionEngineCancelledError):
            await service.match_candidate(
                candidate_record,
                MatchOptions(
                    scan_mode=ScanMode.LONG,
                    allow_cloud_long_scan=True,
                    enabled_engines=(ENGINE_NAME_SHAZAM,),
                ),
                cancel_token=cancel_token,
            )

    asyncio.run(_run())


def test_multi_matcher_preserves_local_and_cloud_matches_and_variation_tags_across_variations(
    candidate_repo: CandidateRepository,
    candidate_record: ScanCandidateRecord,
    tmp_path: Path,
) -> None:
    """Quick and Long variations purge stale history once, retain all SQLite hits, and tag local+cloud variations."""
    assert candidate_record.id is not None

    async def _run() -> None:
        # Stale row from a previous scan MUST be purged once at start
        candidate_repo.add_match(
            candidate_id=candidate_record.id,
            matched_track="Stale Previous Scan Hit",
            matched_database="old.pklz",
            engine=ENGINE_NAME_AUDFPRINT,
            aligned_hashes=9,
            confidence=0.3,
        )

        db_path = tmp_path / "catalog.pklz"
        db_path.write_bytes(b"PKLZ")

        var1_path = tmp_path / "var_pitch_1.wav"
        var1_path.write_bytes(b"VAR1")
        var2_path = tmp_path / "var_drift_2.wav"
        var2_path.write_bytes(b"VAR2")

        mock_synth = MagicMock(spec=VariationSynthesizerService)
        mock_synth.synthesize_variations_pcm_parallel.return_value = [
            (b"\x01\x00" * 512, "Pitch (+1.0 st)"),
            (b"\x02\x00" * 512, "Speed Drift (+2.00%)"),
        ]
        mock_synth.iterate_ephemeral_variations.return_value = iter([
            AudioVariation(
                candidate_path=candidate_record.file_path,
                variation_path=var1_path,
                variation_type="semitone_pitch",
                parameter_value=1.0,
                label="Pitch (+1.0 st)",
            ),
            AudioVariation(
                candidate_path=candidate_record.file_path,
                variation_path=var2_path,
                variation_type="speed_drift",
                parameter_value=2.0,
                label="Speed Drift (+2.00%)",
            ),
        ])

        mock_shazam = _mock_adapter(ShazamAdapter, ENGINE_NAME_SHAZAM)
        mock_shazam.identify.side_effect = [
            (
                CloudMatchResult(
                    engine=ENGINE_NAME_SHAZAM,
                    matched_track="Raw Shazam Track",
                    matched_database="Shazam",
                    confidence=0.65,
                ),
            ),
            (),
            (
                CloudMatchResult(
                    engine=ENGINE_NAME_SHAZAM,
                    matched_track="Drift Shazam Track",
                    matched_database="Shazam",
                    confidence=0.72,
                ),
            ),
        ]

        local_matcher = LocalMatcherService(candidate_repo=candidate_repo)
        service = MultiEngineMatcherService(
            candidate_repo=candidate_repo,
            local_matcher=local_matcher,
            cloud_adapters=(mock_shazam,),
            synthesizer=mock_synth,
        )

        options = MatchOptions(
            target_databases=(db_path,),
            scan_mode=ScanMode.BOTH,
            stop_on_first_match=False,
            allow_cloud_long_scan=True,
            enabled_engines=(ENGINE_NAME_AUDFPRINT, ENGINE_NAME_SHAZAM),
        )

        with (
            patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
            patch("hash_table.HashTable") as mock_ht_cls,
            patch("audfprint_match.Matcher") as mock_matcher_cls,
            patch.object(
                local_matcher,
                "extract_hashes_from_pcm",
                return_value=__import__("numpy").array([[10, 1234], [20, 5678]], dtype="int32"),
            ),
        ):
            mock_analyzer = MagicMock()
            mock_analyzer.wavfile2hashes.return_value = [[10, 1234], [20, 5678]]
            mock_analyzer.n_hop = 256
            mock_analyzer.target_sr = 11025
            mock_analyzer_cls.return_value = mock_analyzer

            mock_ht = MagicMock()
            mock_ht.names = ["Raw Local Track", "Drift Local Track"]
            mock_ht_cls.return_value = mock_ht

            mock_matcher = MagicMock()
            # Pass 1 (Raw Audio): hit track 0; Pass 2 (Pitch +1.0st): miss; Pass 3 (Speed Drift +2.00%): hit track 1
            mock_matcher.match_hashes.side_effect = [
                [[0, 8, 10.0, 20]],
                [],
                [[1, 10, 15.0, 25]],
            ]
            mock_matcher_cls.return_value = mock_matcher

            result = await service.match_candidate(candidate_record, options)

        assert len(result.matches) == 4
        stored = candidate_repo.get_matches_for_candidate(candidate_record.id)
        by_track = {m.matched_track: m for m in stored}
        assert set(by_track.keys()) == {
            "Raw Local Track",
            "Raw Shazam Track",
            "Drift Local Track",
            "Drift Shazam Track",
        }
        # Raw pass hits must NOT carry a variation label; Long scan hits (both local and cloud) MUST carry it
        assert MATCH_METADATA_VARIATION_KEY not in json.loads(by_track["Raw Local Track"].details_json)
        assert MATCH_METADATA_VARIATION_KEY not in json.loads(by_track["Raw Shazam Track"].details_json)
        assert (
            json.loads(by_track["Drift Local Track"].details_json)[MATCH_METADATA_VARIATION_KEY]
            == "Speed Drift (+2.00%)"
        )
        assert (
            json.loads(by_track["Drift Shazam Track"].details_json)[MATCH_METADATA_VARIATION_KEY]
            == "Speed Drift (+2.00%)"
        )

    asyncio.run(_run())


def test_multi_matcher_propagates_runner_locator_and_guards_autospec(
    candidate_repo: CandidateRepository,
    tmp_path: Path,
) -> None:
    """Verify MultiEngineMatcherService injects runner/locator and ignores autospec child mocks."""
    from unittest.mock import create_autospec
    from src.core.process.binary_locator import BinaryLocator
    from src.core.process.runner import SilentProcessRunner

    shared_runner = SilentProcessRunner()
    shared_locator = BinaryLocator(bin_dir=tmp_path / "custom_bin")

    # 1. Explicit runner/locator propagate into default VariationSynthesizerService
    svc_explicit = MultiEngineMatcherService(
        candidate_repo=candidate_repo,
        runner=shared_runner,
        locator=shared_locator,
    )
    assert svc_explicit.synthesizer.runner is shared_runner
    assert svc_explicit.synthesizer.locator is shared_locator

    # 2. Real LocalMatcherService runner/locator are reused when explicit args are omitted
    real_local = LocalMatcherService(
        candidate_repo=candidate_repo,
        locator=shared_locator,
        runner=shared_runner,
    )
    assert real_local.runner is shared_runner
    assert real_local.locator is shared_locator

    svc_from_local = MultiEngineMatcherService(
        candidate_repo=candidate_repo,
        local_matcher=real_local,
    )
    assert svc_from_local.synthesizer.runner is shared_runner
    assert svc_from_local.synthesizer.locator is shared_locator

    # 3. Autospec LocalMatcherService child mocks must NOT be used as runner/locator fallbacks
    autospec_local = create_autospec(LocalMatcherService, instance=True)
    svc_from_autospec = MultiEngineMatcherService(
        candidate_repo=candidate_repo,
        local_matcher=autospec_local,
    )
    assert isinstance(svc_from_autospec.synthesizer.runner, SilentProcessRunner)
    assert isinstance(svc_from_autospec.synthesizer.locator, BinaryLocator)
    assert svc_from_autospec.synthesizer.runner is not autospec_local.runner
    assert svc_from_autospec.synthesizer.locator is not autospec_local.locator


def test_local_matcher_extract_hashes_refreshes_path_with_pathsep_split(
    candidate_repo: CandidateRepository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify LocalMatcherService.extract_hashes refreshes ffmpeg dir in PATH using split(os.pathsep)."""
    import os
    from src.core.process.binary_locator import BinaryLocator
    from src.core.process.runner import SilentProcessRunner

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # Path that contains str(bin_dir) as a substring but is NOT an exact PATH entry
    unrelated_superdir = str(bin_dir) + "_extra"
    monkeypatch.setenv("PATH", unrelated_superdir)

    locator = BinaryLocator(bin_dir=tmp_path / "empty_initially")
    local = LocalMatcherService(
        candidate_repo=candidate_repo,
        locator=locator,
        runner=SilentProcessRunner(),
    )

    # Now update bin_dir and create executable ffmpeg after __init__
    ffmpeg_bin = bin_dir / "ffmpeg"
    ffmpeg_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    ffmpeg_bin.chmod(0o755)
    locator.bin_dir = bin_dir

    audio = tmp_path / "clip.wav"
    audio.write_bytes(b"RIFF")

    mock_analyzer = MagicMock()
    mock_analyzer.wavfile2hashes.return_value = [(1, 2)]
    with patch("audfprint_analyze.Analyzer", return_value=mock_analyzer):
        hashes = local.extract_hashes(audio)

    assert len(hashes) == 1
    path_entries = os.environ.get("PATH", "").split(os.pathsep)
    assert str(bin_dir.resolve()) in path_entries


def test_single_candidate_long_scan_inverts_db_outer_with_pcm(
    candidate_repo: CandidateRepository,
    candidate_record: ScanCandidateRecord,
    tmp_path: Path,
) -> None:
    """Single-candidate local-only Long Scan loads each .pklz once across all variations (O(D))."""
    import numpy as np

    assert candidate_record.id is not None

    db1 = tmp_path / "db1.pklz"
    db2 = tmp_path / "db2.pklz"
    db1.write_bytes(b"DB1")
    db2.write_bytes(b"DB2")

    mock_synth = MagicMock(spec=VariationSynthesizerService)
    mock_synth.synthesize_variations_pcm_parallel.return_value = [
        (b"\x01\x00" * 512, "Speed Drift (+2.00%)"),
        (b"\x02\x00" * 512, "Speed Drift (+4.17%)"),
        (b"\x03\x00" * 512, "Pitch Shift (+1.0 st)"),
    ]

    local_matcher = LocalMatcherService(candidate_repo=candidate_repo)
    service = MultiEngineMatcherService(
        candidate_repo=candidate_repo,
        local_matcher=local_matcher,
        cloud_adapters=(),
        synthesizer=mock_synth,
    )

    ht1 = MagicMock(names=["Track DB1"])
    ht2 = MagicMock(names=["Track DB2"])

    async def _run() -> None:
        with (
            patch.object(
                local_matcher,
                "extract_hashes_from_pcm",
                return_value=np.array([[10, 1234]], dtype=np.int32),
            ),
            patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
            patch("hash_table.HashTable", side_effect=[ht1, ht2]) as mock_ht_cls,
            patch("audfprint_match.Matcher") as mock_matcher_cls,
        ):
            mock_analyzer = MagicMock()
            mock_analyzer.n_hop = 256
            mock_analyzer.target_sr = 11025
            mock_analyzer_cls.return_value = mock_analyzer

            mock_matcher = MagicMock()
            # 3 variations against db1 (all miss), then 3 variations against db2 (2nd hits)
            mock_matcher.match_hashes.side_effect = [
                [],
                [],
                [],
                [],
                [[0, 18, 12.0, 22]],
            ]
            mock_matcher_cls.return_value = mock_matcher

            variations_seen: list[str] = []
            result = await service.match_candidate(
                candidate_record,
                MatchOptions(
                    target_databases=(db1, db2),
                    scan_mode=ScanMode.LONG,
                    allow_cloud_long_scan=False,
                    stop_on_first_match=True,
                    early_stop_threshold=15,
                    enabled_engines=(ENGINE_NAME_AUDFPRINT,),
                ),
                on_variation_started=variations_seen.append,
            )

        assert mock_ht_cls.call_count == 2  # O(D) = 2, not O(V * D) = 6
        mock_synth.iterate_ephemeral_variations.assert_not_called()
        assert variations_seen == [
            "Speed Drift (+2.00%)",
            "Speed Drift (+4.17%)",
            "Pitch Shift (+1.0 st)",
        ]
        assert result.early_stopped is True
        assert len(result.matches) == 1
        assert result.matches[0].matched_track == "Track DB2"
        details = json.loads(result.matches[0].details_json)
        assert details[MATCH_METADATA_VARIATION_KEY] == "Speed Drift (+4.17%)"

    asyncio.run(_run())


def test_batch_match_two_phase_both_mode_skips_quick_matched_and_emits_deterministic_callbacks(
    candidate_repo: CandidateRepository,
    tmp_path: Path,
) -> None:
    """Two-phase ScanMode.BOTH skips Long Scan for Quick-matched candidates and emits explicit callbacks."""
    import numpy as np

    f1 = tmp_path / "cand_a.mp3"
    f2 = tmp_path / "cand_b.mp3"
    f1.write_bytes(b"A")
    f2.write_bytes(b"B")
    cand_a = candidate_repo.upsert_candidate(f1, "cand_a.mp3", "cand_a.mp3", 1)
    cand_b = candidate_repo.upsert_candidate(f2, "cand_b.mp3", "cand_b.mp3", 1)
    assert cand_a.id is not None and cand_b.id is not None

    # Seed stale matches on both candidates to confirm 0-hit / rescan clears them lazily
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
        # Phase A has 2 items ("0", "1"); Phase B has only cand_b's variation item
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

        # Returned list must preserve input order [cand_a, cand_b]
        assert [r.candidate_path.name for r in results] == ["cand_a.mp3", "cand_b.mp3"]
        # Phase A completed cand_a first, Phase B completed cand_b second
        assert completed_order == ["cand_a.mp3", "cand_b.mp3"]
        # Synthesizer must ONLY have been called for cand_b, never cand_a
        mock_synth.synthesize_variations_pcm_parallel.assert_called_once()
        synth_call_kwargs = mock_synth.synthesize_variations_pcm_parallel.call_args.kwargs
        assert synth_call_kwargs["input_path"] == cand_b.file_path
        assert variation_events == [("cand_b.mp3", "Speed Drift (+4.17%)")]
        assert engine_finished_events == [
            ("cand_a.mp3", ENGINE_NAME_AUDFPRINT, "Raw Audio", 1),
            ("cand_b.mp3", ENGINE_NAME_AUDFPRINT, "Speed Drift (+4.17%)", 1),
        ]

        # Stale matches must be replaced by fresh ones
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

        # cand1 entered execution (0-hit rescan cleared stale hit), cand2 was never reached (preserved!)
        assert candidate_repo.get_matches_for_candidate(cand1.id) == []
        preserved = candidate_repo.get_matches_for_candidate(cand2.id)
        assert [m.matched_track for m in preserved] == ["Preserved Hit 2"]

    asyncio.run(_run())
