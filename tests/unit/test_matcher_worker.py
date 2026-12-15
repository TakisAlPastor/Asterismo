"""Unit tests for MatcherWorker bridging asynchronous multi-engine matching to PySide6."""
from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
import pytest
from PySide6.QtWidgets import QApplication

from src.core.config.constants import ENGINE_NAME_AUDFPRINT, ENGINE_NAME_SHAZAM
from src.core.config.models import (
    MatchOptions,
    ScanCandidateRecord,
    ScanMatchRecord,
)
from src.core.matcher.adapters.base import (
    RecognitionEngineCancelledError,
    RecognitionEngineError,
)
from src.core.matcher.local_matcher import LocalMatcherService
from src.core.matcher.multi_matcher import (
    MultiEngineCandidateResult,
    MultiEngineMatcherService,
)
from src.ui.workers.matcher_worker import MatcherWorker


@pytest.fixture
def sample_candidate(tmp_path: Path) -> ScanCandidateRecord:
    audio_file = tmp_path / "song.mp3"
    audio_file.write_bytes(b"\xFF\xFB\x90\x00" * 20)
    return ScanCandidateRecord(
        file_path=audio_file,
        file_name="song.mp3",
        relative_path="song.mp3",
        file_size_bytes=len(audio_file.read_bytes()),
        duration_seconds=30.0,
        id=1,
    )


def test_matcher_worker_multi_engine_success(qapp: QApplication, sample_candidate: ScanCandidateRecord) -> None:
    """MatcherWorker executes multi-engine scan, emits signals, and logs formatted match."""
    mock_service = MagicMock(spec=MultiEngineMatcherService)

    match_record = ScanMatchRecord(
        candidate_id=1,
        engine=ENGINE_NAME_SHAZAM,
        matched_database="Shazam Catalog",
        matched_track="Darude - Sandstorm",
        confidence=0.98,
        offset_seconds=5.2,
        aligned_hashes=0,
    )

    candidate_res = MultiEngineCandidateResult(
        candidate_path=sample_candidate.file_path,
        candidate_id=1,
        matches=(match_record,),
        engines_queried=(ENGINE_NAME_AUDFPRINT, ENGINE_NAME_SHAZAM),
        elapsed_seconds=1.2,
    )

    async def _mock_match_candidate(*args, on_engine_finished=None, **kwargs):
        if on_engine_finished:
            on_engine_finished(ENGINE_NAME_SHAZAM, [match_record])
        return candidate_res

    mock_service.match_candidate = AsyncMock(side_effect=_mock_match_candidate)

    worker = MatcherWorker(
        matcher_service=mock_service,
        candidates=[sample_candidate],
        options=MatchOptions(enabled_engines=(
            ENGINE_NAME_AUDFPRINT, ENGINE_NAME_SHAZAM)),
    )

    progress_events = []
    match_events = []
    completed_events = []
    scan_completed_events = []
    log_events = []
    finished_called = []

    worker.progress_updated.connect(
        lambda cur, tot, name: progress_events.append((cur, tot, name)))
    worker.match_detected.connect(match_events.append)
    worker.candidate_completed.connect(completed_events.append)
    worker.scan_completed.connect(scan_completed_events.append)
    worker.log_emitted.connect(log_events.append)
    worker.finished.connect(lambda: finished_called.append(True))

    worker.run()

    assert len(finished_called) == 1
    assert len(match_events) == 1
    assert match_events[0].matched_track == "Darude - Sandstorm"
    assert len(completed_events) == 1
    assert completed_events[0] == candidate_res
    assert len(scan_completed_events) == 1
    assert any("[MATCH - SHAZAM]" in log for log in log_events)
    assert any("Sandstorm" in log for log in log_events)


def test_matcher_worker_cancellation(qapp: QApplication, sample_candidate: ScanCandidateRecord) -> None:
    """MatcherWorker handles cancellation gracefully via cancel_event."""
    mock_service = MagicMock(spec=MultiEngineMatcherService)

    worker = MatcherWorker(
        matcher_service=mock_service,
        candidates=[sample_candidate],
    )

    status_events = []
    log_events = []
    finished_called = []

    worker.status_changed.connect(status_events.append)
    worker.log_emitted.connect(log_events.append)
    worker.finished.connect(lambda: finished_called.append(True))

    # Pre-cancel before run
    worker.cancel()
    worker.run()

    assert len(finished_called) == 1
    assert "Scan cancelled." in status_events
    assert any("cancelled by user" in log for log in log_events)


def test_matcher_worker_error_handling(qapp: QApplication, sample_candidate: ScanCandidateRecord) -> None:
    """MatcherWorker catches exceptions and emits error_occurred."""
    mock_service = MagicMock(spec=MultiEngineMatcherService)
    mock_service.match_candidate = AsyncMock(
        side_effect=RecognitionEngineError("Network connection reset"))

    worker = MatcherWorker(
        matcher_service=mock_service,
        candidates=[sample_candidate],
    )

    error_events = []
    finished_called = []

    worker.error_occurred.connect(error_events.append)
    worker.finished.connect(lambda: finished_called.append(True))

    worker.run()

    assert len(finished_called) == 1
    assert len(error_events) == 1
    assert "Network connection reset" in error_events[0]


def test_matcher_worker_legacy_fallback(qapp: QApplication, sample_candidate: ScanCandidateRecord) -> None:
    """MatcherWorker supports legacy LocalMatcherService fallback."""
    mock_local_service = MagicMock(spec=LocalMatcherService)

    match_record = ScanMatchRecord(
        candidate_id=1,
        engine=ENGINE_NAME_AUDFPRINT,
        matched_database="test.pklz",
        matched_track="Track01",
        confidence=0.85,
        offset_seconds=12.0,
        aligned_hashes=42,
    )
    from src.core.config.models import LocalMatchResult
    local_res = LocalMatchResult(
        candidate_path=sample_candidate.file_path,
        candidate_id=1,
        matches=(match_record,),
        elapsed_seconds=0.5,
    )
    mock_local_service.match_single_candidate.return_value = local_res

    worker = MatcherWorker(
        matcher_service=mock_local_service,
        candidates=[sample_candidate],
    )

    match_events = []
    completed_events = []
    finished_called = []

    worker.match_detected.connect(match_events.append)
    worker.candidate_completed.connect(completed_events.append)
    worker.finished.connect(lambda: finished_called.append(True))

    worker.run()

    assert len(finished_called) == 1
    assert len(match_events) == 1
    assert match_events[0].aligned_hashes == 42
    assert len(completed_events) == 1


def test_matcher_worker_teardown_invoked(qapp: QApplication, sample_candidate: ScanCandidateRecord) -> None:
    """Verify MatcherWorker invokes aclose on service on completion, cancellation, and error."""
    # 1. Success case
    mock_service = MagicMock(spec=MultiEngineMatcherService)
    mock_service.match_candidate = AsyncMock(return_value=MultiEngineCandidateResult(
        candidate_path=sample_candidate.file_path,
        candidate_id=1,
        matches=(),
        engines_queried=(ENGINE_NAME_SHAZAM,),
        elapsed_seconds=0.1,
    ))
    mock_service.aclose = AsyncMock()

    worker = MatcherWorker(matcher_service=mock_service,
                           candidates=[sample_candidate])
    worker.run()
    mock_service.aclose.assert_awaited_once()

    # 2. Cancellation case
    mock_service_cancel = MagicMock(spec=MultiEngineMatcherService)
    mock_service_cancel.aclose = AsyncMock()
    worker_cancel = MatcherWorker(
        matcher_service=mock_service_cancel, candidates=[sample_candidate])
    worker_cancel.cancel()
    worker_cancel.run()
    mock_service_cancel.aclose.assert_awaited_once()

    # 3. Error case
    mock_service_err = MagicMock(spec=MultiEngineMatcherService)
    mock_service_err.match_candidate = AsyncMock(
        side_effect=RuntimeError("Fatal scan failure"))
    mock_service_err.aclose = AsyncMock()
    worker_err = MatcherWorker(
        matcher_service=mock_service_err, candidates=[sample_candidate])
    worker_err.run()
    mock_service_err.aclose.assert_awaited_once()


def test_matcher_worker_variation_progress_and_webhook_dispatch(
    qapp: QApplication, sample_candidate: ScanCandidateRecord
) -> None:
    """Verify MatcherWorker emits variation_progress and routes hits to DiscordWebhookService."""
    mock_service = MagicMock(spec=MultiEngineMatcherService)
    mock_webhook = MagicMock()
    mock_webhook.is_configured = True
    mock_webhook.send_match_alert = AsyncMock()

    match_record = ScanMatchRecord(
        candidate_id=1,
        engine=ENGINE_NAME_SHAZAM,
        matched_database="Shazam",
        matched_track="Found Track",
        confidence=1.0,
    )

    candidate_res = MultiEngineCandidateResult(
        candidate_path=sample_candidate.file_path,
        candidate_id=1,
        matches=(match_record,),
        engines_queried=(ENGINE_NAME_SHAZAM,),
        elapsed_seconds=0.5,
    )

    async def _mock_match_candidate(*args, on_engine_finished=None, on_variation_started=None, **kwargs):
        if on_variation_started:
            on_variation_started("Speed Drift (+4.17%)")
        if on_engine_finished:
            on_engine_finished(ENGINE_NAME_SHAZAM, [match_record])
        return candidate_res

    mock_service.match_candidate = AsyncMock(side_effect=_mock_match_candidate)

    worker = MatcherWorker(
        matcher_service=mock_service,
        candidates=[sample_candidate],
        webhook_service=mock_webhook,
    )

    variation_events: list[tuple[str, str]] = []
    worker.variation_progress.connect(
        lambda name, label: variation_events.append((name, label))
    )

    worker.run()

    # Confirm variation_progress signal emitted
    assert len(variation_events) == 1
    assert variation_events[0] == ("song.mp3", "Speed Drift (+4.17%)")

    # Confirm webhook dispatch called with correct arguments even without mock sleep
    mock_webhook.send_match_alert.assert_called_once_with(
        candidate_name="song.mp3",
        match=match_record,
        variation_label="Speed Drift (+4.17%)",
    )


def test_matcher_worker_awaits_slow_webhook_before_teardown(
    qapp: QApplication, sample_candidate: ScanCandidateRecord
) -> None:
    """Verify MatcherWorker awaits pending webhook HTTP coroutines instead of cancelling them at loop exit."""
    mock_service = MagicMock(spec=MultiEngineMatcherService)
    completed_alerts: list[str] = []

    class _SlowWebhook:
        is_configured = True

        async def send_match_alert(self, candidate_name: str, match: ScanMatchRecord, variation_label: str = "Raw Audio") -> bool:
            # Yield control across multiple event-loop turns to verify pending task draining
            for _ in range(3):
                await asyncio.sleep(0)
            completed_alerts.append(f"{candidate_name}:{match.matched_track}:{variation_label}")
            return True

    match_record = ScanMatchRecord(
        candidate_id=1,
        engine=ENGINE_NAME_AUDFPRINT,
        matched_database="local.pklz",
        matched_track="Found Track.mp3",
        aligned_hashes=20,
        confidence=0.95,
    )

    candidate_res = MultiEngineCandidateResult(
        candidate_path=sample_candidate.file_path,
        candidate_id=1,
        matches=(match_record,),
        engines_queried=(ENGINE_NAME_AUDFPRINT,),
        elapsed_seconds=0.1,
    )

    async def _instant_match(*args, on_engine_finished=None, **kwargs):
        if on_engine_finished:
            on_engine_finished(ENGINE_NAME_AUDFPRINT, [match_record])
        return candidate_res

    mock_service.match_candidate = AsyncMock(side_effect=_instant_match)

    worker = MatcherWorker(
        matcher_service=mock_service,
        candidates=[sample_candidate],
        webhook_service=_SlowWebhook(),  # type: ignore[arg-type]
    )

    log_events: list[str] = []
    worker.log_emitted.connect(log_events.append)

    worker.run()

    assert completed_alerts == ["song.mp3:Found Track.mp3:Raw Audio"]
    assert any("Discord alert dispatched" in msg for msg in log_events)


def test_matcher_worker_engine_error_notice_and_webhook_failure_resilience(
    qapp: QApplication, sample_candidate: ScanCandidateRecord
) -> None:
    """Verify notice/error logging callbacks and graceful handling when webhook delivery raises."""
    mock_service = MagicMock(spec=MultiEngineMatcherService)

    class _FailingWebhook:
        is_configured = True

        async def send_match_alert(self, candidate_name: str, match: ScanMatchRecord, variation_label: str = "Raw Audio") -> bool:
            raise RuntimeError("webhook socket closed")

    match_record = ScanMatchRecord(
        candidate_id=1,
        engine=ENGINE_NAME_SHAZAM,
        matched_database="Shazam",
        matched_track="Found Track",
        confidence=0.9,
    )

    async def _mock_match(candidate, options, on_engine_error=None, on_engine_finished=None, **kwargs):
        if on_engine_error:
            on_engine_error("notice", "Long Scan cloud queries omitted")
            on_engine_error(ENGINE_NAME_SHAZAM, "Temporary 503")
        if on_engine_finished:
            on_engine_finished(ENGINE_NAME_SHAZAM, [match_record])
        return MultiEngineCandidateResult(
            candidate_path=candidate.file_path,
            candidate_id=1,
            matches=(match_record,),
            engines_queried=(ENGINE_NAME_SHAZAM,),
            elapsed_seconds=0.1,
        )

    mock_service.match_candidate = AsyncMock(side_effect=_mock_match)
    mock_service.aclose = AsyncMock()

    worker = MatcherWorker(
        matcher_service=mock_service,
        candidates=[sample_candidate],
        webhook_service=_FailingWebhook(),  # type: ignore[arg-type]
    )

    logs: list[str] = []
    finished: list[bool] = []
    completed: list[list] = []
    worker.log_emitted.connect(logs.append)
    worker.scan_completed.connect(completed.append)
    worker.finished.connect(lambda: finished.append(True))

    worker.run()

    assert finished == [True]
    assert len(completed) == 1
    assert any("[!] Long Scan cloud queries omitted" in m for m in logs)
    assert any("[ERROR - SHAZAM]" in m for m in logs)
    assert any("Discord alert error" in m for m in logs)


def test_matcher_worker_cancels_mid_batch(
    qapp: QApplication, tmp_path: Path, sample_candidate: ScanCandidateRecord
) -> None:
    """Verify worker cancellation mid-batch routes through batch_match and emits cancelled status."""
    second_file = tmp_path / "second.mp3"
    second_file.write_bytes(b"\xFF\xFB\x90\x00" * 10)
    second_cand = ScanCandidateRecord(
        file_path=second_file,
        file_name="second.mp3",
        relative_path="second.mp3",
        file_size_bytes=second_file.stat().st_size,
        duration_seconds=10.0,
        id=2,
    )

    mock_service = MagicMock(spec=MultiEngineMatcherService)

    async def _cancel_mid_batch(
        candidates,
        options,
        cancel_token=None,
        on_candidate_completed=None,
        **kwargs,
    ):
        if on_candidate_completed is not None:
            on_candidate_completed(
                MultiEngineCandidateResult(
                    candidate_path=sample_candidate.file_path,
                    candidate_id=1,
                    matches=(),
                    engines_queried=(ENGINE_NAME_SHAZAM,),
                    elapsed_seconds=0.05,
                )
            )
        worker.cancel()
        raise RecognitionEngineCancelledError("Batch scan cancelled mid-flight.")

    mock_service.batch_match = AsyncMock(side_effect=_cancel_mid_batch)
    mock_service.aclose = AsyncMock()

    worker = MatcherWorker(
        matcher_service=mock_service,
        candidates=[sample_candidate, second_cand],
    )

    statuses: list[str] = []
    finished: list[bool] = []
    completed_cands: list[MultiEngineCandidateResult] = []
    worker.status_changed.connect(statuses.append)
    worker.candidate_completed.connect(completed_cands.append)
    worker.finished.connect(lambda: finished.append(True))

    worker.run()

    mock_service.batch_match.assert_awaited_once()
    mock_service.match_candidate.assert_not_called()
    assert len(completed_cands) == 1
    assert "Scan cancelled." in statuses
    assert finished == [True]


def test_matcher_worker_formats_windows_authored_track_name_on_posix(
    qapp: QApplication, sample_candidate: ScanCandidateRecord
) -> None:
    """MatcherWorker logs bare filename for Windows backslash track strings on POSIX."""
    mock_service = MagicMock(spec=MultiEngineMatcherService)
    win_track = r"C:\Users\demo\Music\retro_song.mp3"
    match_record = ScanMatchRecord(
        candidate_id=1,
        engine=ENGINE_NAME_AUDFPRINT,
        matched_database="archive-1.pklz",
        matched_track=win_track,
        aligned_hashes=24,
        confidence=0.8,
    )
    candidate_res = MultiEngineCandidateResult(
        candidate_path=sample_candidate.file_path,
        candidate_id=1,
        matches=(match_record,),
        engines_queried=(ENGINE_NAME_AUDFPRINT,),
        elapsed_seconds=0.1,
    )

    async def _mock_match(*args, on_engine_finished=None, **kwargs):
        if on_engine_finished:
            on_engine_finished(ENGINE_NAME_AUDFPRINT, [match_record])
        return candidate_res

    mock_service.match_candidate = AsyncMock(side_effect=_mock_match)
    mock_service.aclose = AsyncMock()

    worker = MatcherWorker(
        matcher_service=mock_service,
        candidates=[sample_candidate],
    )
    logs: list[str] = []
    worker.log_emitted.connect(logs.append)
    worker.run()

    assert any("-> 'retro_song.mp3'" in line for line in logs)
    assert not any(r"C:\Users" in line for line in logs)


def test_matcher_worker_routes_multi_candidate_multi_engine_through_batch_match(
    qapp: QApplication, tmp_path: Path, sample_candidate: ScanCandidateRecord
) -> None:
    """MatcherWorker routes len > 1 multi-engine scans through batch_match with candidate-aware callbacks."""
    second_file = tmp_path / "second.mp3"
    second_file.write_bytes(b"\xFF\xFB\x90\x00" * 10)
    second_cand = ScanCandidateRecord(
        file_path=second_file,
        file_name="second.mp3",
        relative_path="second.mp3",
        file_size_bytes=second_file.stat().st_size,
        duration_seconds=15.0,
        id=2,
    )

    mock_service = MagicMock(spec=MultiEngineMatcherService)
    mock_webhook = MagicMock()
    mock_webhook.is_configured = True
    mock_webhook.send_match_alert = AsyncMock(return_value=True)

    hit_2 = ScanMatchRecord(
        candidate_id=2,
        engine=ENGINE_NAME_AUDFPRINT,
        matched_database="lib.pklz",
        matched_track="Matched Second Track",
        aligned_hashes=21,
        confidence=0.88,
    )
    res_1 = MultiEngineCandidateResult(
        candidate_path=sample_candidate.file_path,
        candidate_id=1,
        matches=(),
        engines_queried=(ENGINE_NAME_AUDFPRINT,),
        elapsed_seconds=0.1,
    )
    res_2 = MultiEngineCandidateResult(
        candidate_path=second_cand.file_path,
        candidate_id=2,
        matches=(hit_2,),
        engines_queried=(ENGINE_NAME_AUDFPRINT,),
        elapsed_seconds=0.2,
    )

    async def _fake_batch_match(
        candidates,
        options,
        cancel_token=None,
        on_engine_finished=None,
        on_engine_error=None,
        on_variation_started=None,
        on_candidate_completed=None,
        **kwargs,
    ):
        if on_variation_started:
            on_variation_started(second_cand, "Speed Drift (+4.17%)")
        if on_engine_finished:
            on_engine_finished(second_cand, ENGINE_NAME_AUDFPRINT, [hit_2], "Speed Drift (+4.17%)")
        if on_candidate_completed:
            on_candidate_completed(res_1)
            on_candidate_completed(res_2)
        return [res_1, res_2]

    mock_service.batch_match = AsyncMock(side_effect=_fake_batch_match)
    mock_service.aclose = AsyncMock()

    worker = MatcherWorker(
        matcher_service=mock_service,
        candidates=[sample_candidate, second_cand],
        webhook_service=mock_webhook,
    )

    variation_events: list[tuple[str, str]] = []
    match_events: list[ScanMatchRecord] = []
    completed_events: list[MultiEngineCandidateResult] = []
    scan_completed_events: list[list] = []
    worker.variation_progress.connect(lambda name, label: variation_events.append((name, label)))
    worker.match_detected.connect(match_events.append)
    worker.candidate_completed.connect(completed_events.append)
    worker.scan_completed.connect(scan_completed_events.append)

    worker.run()

    mock_service.batch_match.assert_awaited_once()
    mock_service.match_candidate.assert_not_called()
    assert variation_events == [("second.mp3", "Speed Drift (+4.17%)")]
    assert len(match_events) == 1
    assert completed_events == [res_1, res_2]
    assert scan_completed_events == [[res_1, res_2]]
    mock_webhook.send_match_alert.assert_awaited_once_with(
        candidate_name="second.mp3",
        match=hit_2,
        variation_label="Speed Drift (+4.17%)",
    )


def test_matcher_worker_routes_multi_candidate_legacy_local_through_batch_match(
    qapp: QApplication, tmp_path: Path, sample_candidate: ScanCandidateRecord
) -> None:
    """MatcherWorker routes len > 1 legacy LocalMatcherService scans through LocalMatcherService.batch_match."""
    from src.core.config.models import LocalMatchResult

    second_file = tmp_path / "second.mp3"
    second_file.write_bytes(b"\xFF\xFB\x90\x00" * 10)
    second_cand = ScanCandidateRecord(
        file_path=second_file,
        file_name="second.mp3",
        relative_path="second.mp3",
        file_size_bytes=second_file.stat().st_size,
        duration_seconds=12.0,
        id=2,
    )

    mock_local = MagicMock(spec=LocalMatcherService)
    hit_1 = ScanMatchRecord(
        candidate_id=1,
        engine=ENGINE_NAME_AUDFPRINT,
        matched_database="db.pklz",
        matched_track="Track One",
        aligned_hashes=25,
        confidence=0.9,
    )
    res_1 = LocalMatchResult(
        candidate_path=sample_candidate.file_path,
        candidate_id=1,
        matches=(hit_1,),
        databases_searched=1,
        elapsed_seconds=0.1,
    )
    res_2 = LocalMatchResult(
        candidate_path=second_cand.file_path,
        candidate_id=2,
        matches=(),
        databases_searched=1,
        elapsed_seconds=0.1,
    )

    def _fake_local_batch(candidates, target_databases, options=None, cancel_event=None, progress_callback=None):
        if progress_callback:
            progress_callback(1, 2, sample_candidate, res_1)
            progress_callback(2, 2, second_cand, res_2)
        return [res_1, res_2]

    mock_local.batch_match.side_effect = _fake_local_batch

    worker = MatcherWorker(
        matcher_service=mock_local,
        candidates=[sample_candidate, second_cand],
        target_databases=[tmp_path / "db.pklz"],
    )

    completed_events: list[object] = []
    match_events: list[ScanMatchRecord] = []
    scan_completed_events: list[list] = []
    worker.candidate_completed.connect(completed_events.append)
    worker.match_detected.connect(match_events.append)
    worker.scan_completed.connect(scan_completed_events.append)

    worker.run()

    mock_local.batch_match.assert_called_once()
    mock_local.match_single_candidate.assert_not_called()
    assert completed_events == [res_1, res_2]
    assert len(match_events) == 1
    assert scan_completed_events == [[res_1, res_2]]
