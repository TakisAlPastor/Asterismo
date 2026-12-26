"""Unit tests for MatcherWorker bridging asynchronous multi-engine matching to PySide6."""
from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
import pytest
from PySide6.QtWidgets import QApplication

from src.core.config.constants import (
    ENGINE_NAME_AUDFPRINT,
    ENGINE_NAME_SHAZAM,
    REDACTED_SECRET_PLACEHOLDER,
)
from src.core.config.models import (
    LocalMatchResult,
    MatchOptions,
    ScanCandidateRecord,
    ScanMatchRecord,
    ScanPhase,
    ScanProgressUpdate,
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
from src.core.notifications import DiscordWebhookService
from src.ui import strings as ui_strings
from src.ui.workers.matcher_worker import (
    MatcherWorker,
    format_scan_progress_status,
)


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


@pytest.fixture
def second_candidate(tmp_path: Path) -> ScanCandidateRecord:
    audio_file = tmp_path / "second.mp3"
    audio_file.write_bytes(b"\xFF\xFB\x90\x00" * 10)
    return ScanCandidateRecord(
        file_path=audio_file,
        file_name="second.mp3",
        relative_path="second.mp3",
        file_size_bytes=audio_file.stat().st_size,
        duration_seconds=15.0,
        id=2,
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


@pytest.mark.parametrize("outcome", ["success", "cancel", "error"])
def test_matcher_worker_teardown_invoked(
    qapp: QApplication,
    sample_candidate: ScanCandidateRecord,
    outcome: str,
) -> None:
    """Verify MatcherWorker invokes aclose on service and emits finished on completion, cancellation, and error."""
    mock_service = MagicMock(spec=MultiEngineMatcherService)
    mock_service.aclose = AsyncMock()
    if outcome == "success":
        mock_service.match_candidate = AsyncMock(
            return_value=MultiEngineCandidateResult(
                candidate_path=sample_candidate.file_path,
                candidate_id=1,
                matches=(),
                engines_queried=(ENGINE_NAME_SHAZAM,),
                elapsed_seconds=0.1,
            )
        )
    elif outcome == "error":
        mock_service.match_candidate = AsyncMock(
            side_effect=RuntimeError("Fatal scan failure")
        )

    worker = MatcherWorker(
        matcher_service=mock_service,
        candidates=[sample_candidate],
    )
    finished: list[bool] = []
    worker.finished.connect(lambda: finished.append(True))
    if outcome == "cancel":
        worker.cancel()

    worker.run()

    mock_service.aclose.assert_awaited_once()
    assert finished == [True]


def test_matcher_worker_variation_progress_and_webhook_dispatch(
    qapp: QApplication, sample_candidate: ScanCandidateRecord
) -> None:
    """Verify MatcherWorker emits real-time match signals/logs and dispatches one summary after completion."""
    mock_service = MagicMock(spec=MultiEngineMatcherService)
    mock_webhook = MagicMock(spec=DiscordWebhookService)
    mock_webhook.is_configured = True
    mock_webhook.send_scan_summary = AsyncMock(return_value=True)

    hit_1 = ScanMatchRecord(
        candidate_id=1,
        engine=ENGINE_NAME_AUDFPRINT,
        matched_database="archive.pklz",
        matched_track="Found Track Local",
        aligned_hashes=24,
        confidence=0.91,
    )
    hit_2 = ScanMatchRecord(
        candidate_id=1,
        engine=ENGINE_NAME_SHAZAM,
        matched_database="Shazam",
        matched_track="Found Track Cloud",
        confidence=0.98,
    )

    candidate_res = MultiEngineCandidateResult(
        candidate_path=sample_candidate.file_path,
        candidate_id=1,
        matches=(hit_1, hit_2),
        engines_queried=(ENGINE_NAME_AUDFPRINT, ENGINE_NAME_SHAZAM),
        elapsed_seconds=0.5,
    )

    events_order: list[str] = []

    async def _mock_match_candidate(*args, on_engine_finished=None, on_variation_started=None, **kwargs):
        if on_variation_started:
            on_variation_started("Speed Drift (+4.17%)")
        if on_engine_finished:
            on_engine_finished(ENGINE_NAME_AUDFPRINT, [hit_1])
            on_engine_finished(ENGINE_NAME_SHAZAM, [hit_2])
        # Summary must NOT have been dispatched while match_candidate is still running
        assert mock_webhook.send_scan_summary.await_count == 0
        events_order.append("match_candidate_done")
        return candidate_res

    async def _record_summary(**kwargs) -> bool:
        events_order.append("summary_dispatched")
        return True

    mock_webhook.send_scan_summary = AsyncMock(side_effect=_record_summary)
    mock_service.match_candidate = AsyncMock(side_effect=_mock_match_candidate)

    worker = MatcherWorker(
        matcher_service=mock_service,
        candidates=[sample_candidate],
        webhook_service=mock_webhook,
    )

    variation_events: list[tuple[str, str]] = []
    match_events: list[ScanMatchRecord] = []
    log_events: list[str] = []
    worker.variation_progress.connect(
        lambda name, label: variation_events.append((name, label))
    )
    worker.match_detected.connect(match_events.append)
    worker.log_emitted.connect(log_events.append)

    worker.run()

    assert variation_events == [("song.mp3", "Speed Drift (+4.17%)")]
    assert match_events == [hit_1, hit_2]
    assert any("[MATCH - AUDFPRINT]" in line for line in log_events)
    assert any("[MATCH - SHAZAM]" in line for line in log_events)
    assert events_order == ["match_candidate_done", "summary_dispatched"]
    mock_webhook.send_scan_summary.assert_awaited_once_with(
        candidate_name="song.mp3",
        matches=(hit_1, hit_2),
        engines_queried=(ENGINE_NAME_AUDFPRINT, ENGINE_NAME_SHAZAM),
        elapsed_seconds=0.5,
    )


def test_matcher_worker_zero_match_candidate_skips_summary_webhook(
    qapp: QApplication, sample_candidate: ScanCandidateRecord
) -> None:
    """Verify zero-match single-candidate scan skips send_scan_summary."""
    mock_service = MagicMock(spec=MultiEngineMatcherService)
    mock_webhook = MagicMock(spec=DiscordWebhookService)
    mock_webhook.is_configured = True
    mock_webhook.send_scan_summary = AsyncMock(return_value=True)

    mock_service.match_candidate = AsyncMock(
        return_value=MultiEngineCandidateResult(
            candidate_path=sample_candidate.file_path,
            candidate_id=1,
            matches=(),
            engines_queried=(ENGINE_NAME_AUDFPRINT,),
            elapsed_seconds=0.2,
        )
    )

    worker = MatcherWorker(
        matcher_service=mock_service,
        candidates=[sample_candidate],
        webhook_service=mock_webhook,
    )
    worker.run()

    mock_webhook.send_scan_summary.assert_not_called()


def test_matcher_worker_awaits_slow_webhook_before_teardown(
    qapp: QApplication, sample_candidate: ScanCandidateRecord
) -> None:
    """Verify MatcherWorker awaits pending summary webhook coroutines before loop teardown."""
    mock_service = MagicMock(spec=MultiEngineMatcherService)
    completed_summaries: list[tuple[str, int]] = []

    class _SlowWebhook:
        is_configured = True

        async def send_scan_summary(
            self,
            candidate_name: str,
            matches,
            engines_queried=(),
            elapsed_seconds=None,
        ) -> bool:
            for _ in range(3):
                await asyncio.sleep(0)
            completed_summaries.append((candidate_name, len(matches)))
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

    assert completed_summaries == [("song.mp3", 1)]
    assert any("Discord summary dispatched" in msg for msg in log_events)


def test_matcher_worker_engine_error_notice_and_webhook_failure_resilience(
    qapp: QApplication,
    sample_candidate: ScanCandidateRecord,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify notice/error logging, non-fatal webhook exception isolation, and Discord URL redaction without .webhook_url."""
    mock_service = MagicMock(spec=MultiEngineMatcherService)
    leaked_discord_url = "https://discord.com/api/webhooks/123456/secret_discord_tok"

    class _FailingWebhookNoUrlAttr:
        is_configured = True

        async def send_scan_summary(
            self,
            candidate_name: str,
            matches,
            engines_queried=(),
            elapsed_seconds=None,
        ) -> bool:
            raise RuntimeError(f"webhook socket closed for {leaked_discord_url}")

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
        webhook_service=_FailingWebhookNoUrlAttr(),  # type: ignore[arg-type]
    )

    logs: list[str] = []
    errors: list[str] = []
    finished: list[bool] = []
    completed: list[list] = []
    worker.log_emitted.connect(logs.append)
    worker.error_occurred.connect(errors.append)
    worker.scan_completed.connect(completed.append)
    worker.finished.connect(lambda: finished.append(True))

    with caplog.at_level("WARNING"):
        worker.run()

    assert finished == [True]
    assert errors == []
    assert len(completed) == 1
    assert any("[!] Long Scan cloud queries omitted" in m for m in logs)
    assert any("[ERROR - SHAZAM]" in m for m in logs)
    assert any("Discord summary error" in m for m in logs)
    joined_logs = "\n".join(logs)
    assert leaked_discord_url not in joined_logs
    assert "secret_discord_tok" not in joined_logs
    assert REDACTED_SECRET_PLACEHOLDER in joined_logs
    assert leaked_discord_url not in caplog.text
    assert "secret_discord_tok" not in caplog.text
    assert REDACTED_SECRET_PLACEHOLDER in caplog.text


def test_matcher_worker_redacts_custom_relay_url_and_handles_false_return(
    qapp: QApplication,
    sample_candidate: ScanCandidateRecord,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify custom relay URLs are scrubbed in logs and False returns do not fail scans."""
    custom_relay_url = "https://relay.internal/hooks/custom_secret_42"
    match_record = ScanMatchRecord(
        candidate_id=1,
        engine=ENGINE_NAME_AUDFPRINT,
        matched_database="db.pklz",
        matched_track="Found Track",
        aligned_hashes=20,
        confidence=0.9,
    )
    candidate_res = MultiEngineCandidateResult(
        candidate_path=sample_candidate.file_path,
        candidate_id=1,
        matches=(match_record,),
        engines_queried=(ENGINE_NAME_AUDFPRINT,),
        elapsed_seconds=0.1,
    )

    class _CustomRelayFailingWebhook:
        is_configured = True
        webhook_url = custom_relay_url

        async def send_scan_summary(
            self,
            candidate_name: str,
            matches,
            engines_queried=(),
            elapsed_seconds=None,
        ) -> bool:
            raise RuntimeError(f"POST failed for {custom_relay_url}")

    mock_service = MagicMock(spec=MultiEngineMatcherService)
    mock_service.match_candidate = AsyncMock(return_value=candidate_res)
    mock_service.aclose = AsyncMock()

    worker = MatcherWorker(
        matcher_service=mock_service,
        candidates=[sample_candidate],
        webhook_service=_CustomRelayFailingWebhook(),  # type: ignore[arg-type]
    )
    logs: list[str] = []
    errors: list[str] = []
    worker.log_emitted.connect(logs.append)
    worker.error_occurred.connect(errors.append)

    with caplog.at_level("WARNING"):
        worker.run()

    assert errors == []
    joined_logs = "\n".join(logs)
    assert custom_relay_url not in joined_logs
    assert "custom_secret_42" not in joined_logs
    assert REDACTED_SECRET_PLACEHOLDER in joined_logs
    assert custom_relay_url not in caplog.text
    assert "custom_secret_42" not in caplog.text
    assert REDACTED_SECRET_PLACEHOLDER in caplog.text

    # False return path
    mock_webhook_false = MagicMock(spec=DiscordWebhookService)
    mock_webhook_false.is_configured = True
    mock_webhook_false.send_scan_summary = AsyncMock(return_value=False)

    worker_false = MatcherWorker(
        matcher_service=mock_service,
        candidates=[sample_candidate],
        webhook_service=mock_webhook_false,
    )
    false_logs: list[str] = []
    false_errors: list[str] = []
    false_completed: list[list] = []
    worker_false.log_emitted.connect(false_logs.append)
    worker_false.error_occurred.connect(false_errors.append)
    worker_false.scan_completed.connect(false_completed.append)

    worker_false.run()

    assert false_errors == []
    assert len(false_completed) == 1
    assert any("Discord summary failed" in line for line in false_logs)


def test_matcher_worker_cancels_mid_batch(
    qapp: QApplication,
    sample_candidate: ScanCandidateRecord,
    second_candidate: ScanCandidateRecord,
) -> None:
    """Verify worker cancellation mid-batch routes through batch_match and emits cancelled status."""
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
        candidates=[sample_candidate, second_candidate],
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
    qapp: QApplication,
    sample_candidate: ScanCandidateRecord,
    second_candidate: ScanCandidateRecord,
) -> None:
    """MatcherWorker dispatches one summary per completed batch candidate with matches and skips zero-match candidates."""
    mock_service = MagicMock(spec=MultiEngineMatcherService)
    mock_webhook = MagicMock(spec=DiscordWebhookService)
    mock_webhook.is_configured = True
    mock_webhook.send_scan_summary = AsyncMock(return_value=True)

    hit_2a = ScanMatchRecord(
        candidate_id=2,
        engine=ENGINE_NAME_AUDFPRINT,
        matched_database="lib.pklz",
        matched_track="Matched Second Track",
        aligned_hashes=21,
        confidence=0.88,
    )
    hit_2b = ScanMatchRecord(
        candidate_id=2,
        engine=ENGINE_NAME_AUDFPRINT,
        matched_database="lib2.pklz",
        matched_track="Matched Second Track Alt",
        aligned_hashes=18,
        confidence=0.82,
    )
    res_1 = MultiEngineCandidateResult(
        candidate_path=sample_candidate.file_path,
        candidate_id=1,
        matches=(),
        engines_queried=(ENGINE_NAME_AUDFPRINT,),
        elapsed_seconds=0.1,
    )
    res_2 = MultiEngineCandidateResult(
        candidate_path=second_candidate.file_path,
        candidate_id=2,
        matches=(hit_2a, hit_2b),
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
            on_variation_started(second_candidate, "Speed Drift (+4.17%)")
        if on_engine_finished:
            on_engine_finished(
                second_candidate,
                ENGINE_NAME_AUDFPRINT,
                [hit_2a, hit_2b],
                "Speed Drift (+4.17%)",
            )
        if on_candidate_completed:
            on_candidate_completed(res_1)
            on_candidate_completed(res_2)
        return [res_1, res_2]

    mock_service.batch_match = AsyncMock(side_effect=_fake_batch_match)
    mock_service.aclose = AsyncMock()

    worker = MatcherWorker(
        matcher_service=mock_service,
        candidates=[sample_candidate, second_candidate],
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
    assert len(match_events) == 2
    assert completed_events == [res_1, res_2]
    assert scan_completed_events == [[res_1, res_2]]
    mock_webhook.send_scan_summary.assert_awaited_once_with(
        candidate_name=str(second_candidate.file_path),
        matches=(hit_2a, hit_2b),
        engines_queried=(ENGINE_NAME_AUDFPRINT,),
        elapsed_seconds=0.2,
    )


def test_matcher_worker_mid_batch_cancel_delivers_completed_and_suppresses_cancelled(
    qapp: QApplication,
    sample_candidate: ScanCandidateRecord,
    second_candidate: ScanCandidateRecord,
) -> None:
    """Verify cancelling mid-batch delivers already-completed summaries and suppresses cancelled candidate."""
    mock_service = MagicMock(spec=MultiEngineMatcherService)
    delivered: list[str] = []

    class _SlowBatchWebhook:
        is_configured = True

        async def send_scan_summary(
            self,
            candidate_name: str,
            matches,
            engines_queried=(),
            elapsed_seconds=None,
        ) -> bool:
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            delivered.append(candidate_name)
            return True

    hit_1 = ScanMatchRecord(
        candidate_id=1,
        engine=ENGINE_NAME_AUDFPRINT,
        matched_database="db.pklz",
        matched_track="Completed Track",
        aligned_hashes=22,
        confidence=0.90,
    )
    partial_hit_2 = ScanMatchRecord(
        candidate_id=2,
        engine=ENGINE_NAME_AUDFPRINT,
        matched_database="db.pklz",
        matched_track="Partial Cancelled Track",
        aligned_hashes=19,
        confidence=0.85,
    )
    res_1 = MultiEngineCandidateResult(
        candidate_path=sample_candidate.file_path,
        candidate_id=1,
        matches=(hit_1,),
        engines_queried=(ENGINE_NAME_AUDFPRINT,),
        elapsed_seconds=0.15,
    )

    async def _cancel_mid_batch(
        candidates,
        options,
        cancel_token=None,
        on_engine_finished=None,
        on_candidate_completed=None,
        **kwargs,
    ):
        if on_engine_finished:
            on_engine_finished(sample_candidate, ENGINE_NAME_AUDFPRINT, [hit_1], "Raw Audio")
        if on_candidate_completed:
            on_candidate_completed(res_1)
        # Candidate 2 produces a partial hit, then user cancels before candidate 2 completes
        if on_engine_finished:
            on_engine_finished(second_candidate, ENGINE_NAME_AUDFPRINT, [partial_hit_2], "Raw Audio")
        worker.cancel()
        raise RecognitionEngineCancelledError("Batch cancelled mid-candidate 2")

    mock_service.batch_match = AsyncMock(side_effect=_cancel_mid_batch)
    mock_service.aclose = AsyncMock()

    worker = MatcherWorker(
        matcher_service=mock_service,
        candidates=[sample_candidate, second_candidate],
        webhook_service=_SlowBatchWebhook(),  # type: ignore[arg-type]
    )
    worker.run()

    assert delivered == [str(sample_candidate.file_path)]


def test_matcher_worker_legacy_local_dispatches_one_summary_per_completed_candidate(
    qapp: QApplication,
    tmp_path: Path,
    sample_candidate: ScanCandidateRecord,
    second_candidate: ScanCandidateRecord,
) -> None:
    """Verify legacy LocalMatcherService dispatches one consolidated summary per completed candidate."""
    mock_local = MagicMock(spec=LocalMatcherService)
    mock_webhook = MagicMock(spec=DiscordWebhookService)
    mock_webhook.is_configured = True
    mock_webhook.send_scan_summary = AsyncMock(return_value=True)

    hit_1a = ScanMatchRecord(
        candidate_id=1,
        engine=ENGINE_NAME_AUDFPRINT,
        matched_database="db1.pklz",
        matched_track="Track One A",
        aligned_hashes=25,
        confidence=0.92,
    )
    hit_1b = ScanMatchRecord(
        candidate_id=1,
        engine=ENGINE_NAME_AUDFPRINT,
        matched_database="db2.pklz",
        matched_track="Track One B",
        aligned_hashes=18,
        confidence=0.81,
    )
    res_1 = LocalMatchResult(
        candidate_path=sample_candidate.file_path,
        candidate_id=1,
        matches=(hit_1a, hit_1b),
        databases_searched=2,
        elapsed_seconds=0.35,
    )
    res_2 = LocalMatchResult(
        candidate_path=second_candidate.file_path,
        candidate_id=2,
        matches=(),
        databases_searched=2,
        elapsed_seconds=0.10,
    )

    def _fake_local_batch(
        candidates,
        target_databases,
        options=None,
        cancel_event=None,
        progress_callback=None,
        on_step_progress=None,
    ):
        if progress_callback:
            progress_callback(1, 2, sample_candidate, res_1)
            progress_callback(2, 2, second_candidate, res_2)
        return [res_1, res_2]

    mock_local.batch_match.side_effect = _fake_local_batch

    worker = MatcherWorker(
        matcher_service=mock_local,
        candidates=[sample_candidate, second_candidate],
        target_databases=[tmp_path / "db1.pklz"],
        webhook_service=mock_webhook,
    )
    worker.run()

    mock_webhook.send_scan_summary.assert_awaited_once_with(
        candidate_name="song.mp3",
        matches=(hit_1a, hit_1b),
        engines_queried=(ENGINE_NAME_AUDFPRINT,),
        elapsed_seconds=0.35,
    )


def test_matcher_worker_routes_multi_candidate_legacy_local_through_batch_match(
    qapp: QApplication,
    tmp_path: Path,
    sample_candidate: ScanCandidateRecord,
    second_candidate: ScanCandidateRecord,
) -> None:
    """MatcherWorker routes len > 1 legacy LocalMatcherService scans through LocalMatcherService.batch_match."""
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
        candidate_path=second_candidate.file_path,
        candidate_id=2,
        matches=(),
        databases_searched=1,
        elapsed_seconds=0.1,
    )

    def _fake_local_batch(
        candidates,
        target_databases,
        options=None,
        cancel_event=None,
        progress_callback=None,
        on_step_progress=None,
    ):
        if progress_callback:
            progress_callback(1, 2, sample_candidate, res_1)
            progress_callback(2, 2, second_candidate, res_2)
        return [res_1, res_2]

    mock_local.batch_match.side_effect = _fake_local_batch

    worker = MatcherWorker(
        matcher_service=mock_local,
        candidates=[sample_candidate, second_candidate],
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


def test_format_scan_progress_status_all_phases_and_path_sanitization() -> None:
    """format_scan_progress_status formats every ScanPhase with bare filenames and tabular metrics."""
    extract_status, extract_metric = format_scan_progress_status(
        ScanProgressUpdate(
            phase=ScanPhase.EXTRACTING,
            completed_steps=1,
            total_steps=4,
            phase_current=1,
            phase_total=2,
            detail_label=r"C:\Users\demo\Music\clip_01.mp3",
            candidate_name=r"C:\Users\demo\Music\clip_01.mp3",
        )
    )
    assert extract_status == ui_strings.SCANNER_PHASE_EXTRACTING_FMT.format(
        detail="clip_01.mp3"
    )
    assert r"C:\Users" not in extract_status
    assert extract_metric == ui_strings.SCANNER_PROGRESS_COUNTER_METRIC_FMT.format(
        current=1, total=2, percent=25
    )

    db_status, db_metric = format_scan_progress_status(
        ScanProgressUpdate(
            phase=ScanPhase.MATCHING_DB,
            completed_steps=2,
            total_steps=4,
            phase_current=2,
            phase_total=5,
            detail_label="/mnt/archive/euro_80s.pklz",
        )
    )
    assert db_status == ui_strings.SCANNER_PHASE_MATCHING_DB_FMT.format(
        detail="euro_80s.pklz"
    )
    assert "/mnt/archive" not in db_status
    assert db_metric == ui_strings.SCANNER_PROGRESS_DB_METRIC_FMT.format(
        current=2, total=5, percent=50
    )

    cloud_status, cloud_metric = format_scan_progress_status(
        ScanProgressUpdate(
            phase=ScanPhase.CLOUD_QUERY,
            completed_steps=3,
            total_steps=4,
            phase_current=1,
            phase_total=2,
            detail_label="Shazam",
            candidate_name=r"D:\clips\snippet.wav",
        )
    )
    assert cloud_status == ui_strings.SCANNER_PHASE_CLOUD_QUERY_CANDIDATE_FMT.format(
        detail="Shazam", candidate="snippet.wav"
    )
    assert cloud_metric == ui_strings.SCANNER_PROGRESS_COUNTER_METRIC_FMT.format(
        current=1, total=2, percent=75
    )

    synth_status, synth_metric = format_scan_progress_status(
        ScanProgressUpdate(
            phase=ScanPhase.SYNTHESIZING,
            completed_steps=3,
            total_steps=6,
            phase_current=2,
            phase_total=10,
            detail_label="Speed Drift (+4.17%)",
            candidate_name="song.mp3",
        )
    )
    assert synth_status == ui_strings.SCANNER_PHASE_SYNTHESIZING_CANDIDATE_FMT.format(
        candidate="song.mp3", detail="Speed Drift (+4.17%)"
    )
    assert synth_metric == ui_strings.SCANNER_PROGRESS_VAR_METRIC_FMT.format(
        current=2, total=10, percent=50
    )

    long_db_status, long_db_metric = format_scan_progress_status(
        ScanProgressUpdate(
            phase=ScanPhase.LONG_MATCHING_DB,
            completed_steps=5,
            total_steps=6,
            phase_current=3,
            phase_total=4,
            detail_label="synth_db.pklz",
        )
    )
    assert long_db_status == ui_strings.SCANNER_PHASE_LONG_MATCHING_DB_FMT.format(
        detail="synth_db.pklz"
    )
    assert long_db_metric == ui_strings.SCANNER_PROGRESS_DB_METRIC_FMT.format(
        current=3, total=4, percent=83
    )

    long_cloud_status, long_cloud_metric = format_scan_progress_status(
        ScanProgressUpdate(
            phase=ScanPhase.LONG_CLOUD_QUERY,
            completed_steps=6,
            total_steps=6,
            phase_current=0,
            phase_total=0,
            detail_label="shazam (Pitch +1.0st)",
            candidate_name="song.mp3",
        )
    )
    assert long_cloud_status == ui_strings.SCANNER_PHASE_LONG_CLOUD_QUERY_CANDIDATE_FMT.format(
        detail="shazam (Pitch +1.0st)", candidate="song.mp3"
    )
    assert long_cloud_metric == ui_strings.SCANNER_PROGRESS_PCT_FMT.format(percent=100)


def test_matcher_worker_forwards_step_progress_single_and_batch_multi_engine(
    qapp: QApplication,
    sample_candidate: ScanCandidateRecord,
    second_candidate: ScanCandidateRecord,
) -> None:
    """MatcherWorker forwards on_step_progress to step_progress, progress_updated, and status_changed."""
    # Single-candidate multi-engine
    mock_single = MagicMock(spec=MultiEngineMatcherService)
    mock_single.aclose = AsyncMock()
    u1 = ScanProgressUpdate(
        phase=ScanPhase.EXTRACTING,
        completed_steps=1,
        total_steps=3,
        phase_current=1,
        phase_total=1,
        detail_label="song.mp3",
        candidate_name="song.mp3",
    )
    u2 = ScanProgressUpdate(
        phase=ScanPhase.MATCHING_DB,
        completed_steps=2,
        total_steps=3,
        phase_current=1,
        phase_total=2,
        detail_label="db1.pklz",
        candidate_name="song.mp3",
    )

    async def _single_match(*args, on_step_progress=None, **kwargs):
        assert on_step_progress is not None
        on_step_progress(u1)
        on_step_progress(u2)
        return MultiEngineCandidateResult(
            candidate_path=sample_candidate.file_path,
            candidate_id=1,
            matches=(),
            engines_queried=(ENGINE_NAME_AUDFPRINT,),
            elapsed_seconds=0.1,
        )

    mock_single.match_candidate = AsyncMock(side_effect=_single_match)
    worker_single = MatcherWorker(
        matcher_service=mock_single,
        candidates=[sample_candidate],
    )
    steps: list[ScanProgressUpdate] = []
    progresses: list[tuple[int, int, str]] = []
    statuses: list[str] = []
    worker_single.step_progress.connect(steps.append)
    worker_single.progress_updated.connect(lambda c, t, n: progresses.append((c, t, n)))
    worker_single.status_changed.connect(statuses.append)
    worker_single.run()

    assert steps == [u1, u2]
    assert (1, 3, "song.mp3") in progresses
    assert (2, 3, "song.mp3") in progresses
    assert ui_strings.SCANNER_PHASE_MATCHING_DB_FMT.format(detail="db1.pklz") in statuses
    assert ui_strings.SCANNER_STATUS_COMPLETED in statuses

    # Batch multi-engine
    mock_batch = MagicMock(spec=MultiEngineMatcherService)
    mock_batch.aclose = AsyncMock()
    ub1 = ScanProgressUpdate(
        phase=ScanPhase.EXTRACTING,
        completed_steps=1,
        total_steps=6,
        phase_current=1,
        phase_total=2,
        detail_label="song.mp3",
        candidate_name="song.mp3",
    )
    ub2 = ScanProgressUpdate(
        phase=ScanPhase.MATCHING_DB,
        completed_steps=6,
        total_steps=6,
        phase_current=2,
        phase_total=2,
        detail_label="db2.pklz",
    )
    res_1 = MultiEngineCandidateResult(
        candidate_path=sample_candidate.file_path,
        candidate_id=1,
        matches=(),
        engines_queried=(ENGINE_NAME_AUDFPRINT,),
        elapsed_seconds=0.1,
    )
    res_2 = MultiEngineCandidateResult(
        candidate_path=second_candidate.file_path,
        candidate_id=2,
        matches=(),
        engines_queried=(ENGINE_NAME_AUDFPRINT,),
        elapsed_seconds=0.1,
    )

    async def _batch_match(
        candidates,
        options,
        on_candidate_completed=None,
        on_step_progress=None,
        **kwargs,
    ):
        assert on_step_progress is not None
        on_step_progress(ub1)
        on_step_progress(ub2)
        if on_candidate_completed:
            on_candidate_completed(res_1)
            on_candidate_completed(res_2)
        return [res_1, res_2]

    mock_batch.batch_match = AsyncMock(side_effect=_batch_match)
    worker_batch = MatcherWorker(
        matcher_service=mock_batch,
        candidates=[sample_candidate, second_candidate],
    )
    b_steps: list[ScanProgressUpdate] = []
    b_progresses: list[tuple[int, int, str]] = []
    worker_batch.step_progress.connect(b_steps.append)
    worker_batch.progress_updated.connect(lambda c, t, n: b_progresses.append((c, t, n)))
    worker_batch.run()

    assert b_steps == [ub1, ub2]
    assert (1, 6, "song.mp3") in b_progresses
    assert (6, 6, "db2.pklz") in b_progresses
    # Candidate completion should not overwrite granular step progress with (1, 2) regression
    assert (1, 2, "song.mp3") not in b_progresses


def test_matcher_worker_forwards_step_progress_legacy_local_single_and_batch(
    qapp: QApplication,
    tmp_path: Path,
    sample_candidate: ScanCandidateRecord,
    second_candidate: ScanCandidateRecord,
) -> None:
    """MatcherWorker forwards on_progress and on_step_progress for legacy LocalMatcherService."""
    # Single legacy local
    mock_local_single = MagicMock(spec=LocalMatcherService)
    u_single = ScanProgressUpdate(
        phase=ScanPhase.MATCHING_DB,
        completed_steps=2,
        total_steps=2,
        phase_current=1,
        phase_total=1,
        detail_label="local.pklz",
        candidate_name="song.mp3",
    )

    def _fake_single(candidate, target_databases, options=None, cancel_event=None, on_progress=None):
        assert on_progress is not None
        on_progress(u_single)
        return LocalMatchResult(
            candidate_path=candidate.file_path,
            candidate_id=candidate.id,
            matches=(),
            databases_searched=1,
            elapsed_seconds=0.1,
        )

    mock_local_single.match_single_candidate.side_effect = _fake_single
    w_single = MatcherWorker(
        matcher_service=mock_local_single,
        candidates=[sample_candidate],
        target_databases=[tmp_path / "local.pklz"],
    )
    single_steps: list[ScanProgressUpdate] = []
    w_single.step_progress.connect(single_steps.append)
    w_single.run()
    assert single_steps == [u_single]

    # Batch legacy local
    mock_local_batch = MagicMock(spec=LocalMatcherService)
    u_batch = ScanProgressUpdate(
        phase=ScanPhase.MATCHING_DB,
        completed_steps=4,
        total_steps=4,
        phase_current=1,
        phase_total=1,
        detail_label="local.pklz",
    )

    def _fake_batch(
        candidates,
        target_databases,
        options=None,
        cancel_event=None,
        progress_callback=None,
        on_step_progress=None,
    ):
        assert on_step_progress is not None
        on_step_progress(u_batch)
        res_1 = LocalMatchResult(
            candidate_path=sample_candidate.file_path,
            candidate_id=1,
            matches=(),
            databases_searched=1,
            elapsed_seconds=0.1,
        )
        res_2 = LocalMatchResult(
            candidate_path=second_candidate.file_path,
            candidate_id=2,
            matches=(),
            databases_searched=1,
            elapsed_seconds=0.1,
        )
        if progress_callback:
            progress_callback(1, 2, sample_candidate, res_1)
            progress_callback(2, 2, second_candidate, res_2)
        return [res_1, res_2]

    mock_local_batch.batch_match.side_effect = _fake_batch
    w_batch = MatcherWorker(
        matcher_service=mock_local_batch,
        candidates=[sample_candidate, second_candidate],
        target_databases=[tmp_path / "local.pklz"],
    )
    batch_steps: list[ScanProgressUpdate] = []
    batch_progresses: list[tuple[int, int, str]] = []
    w_batch.step_progress.connect(batch_steps.append)
    w_batch.progress_updated.connect(lambda c, t, n: batch_progresses.append((c, t, n)))
    w_batch.run()
    assert batch_steps == [u_batch]
    assert (4, 4, "local.pklz") in batch_progresses
    assert (1, 2, "song.mp3") not in batch_progresses
