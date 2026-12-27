"""Behavioral Qt tests for SettingsView simplified storage paths and actions."""

from __future__ import annotations

import asyncio
from pathlib import Path
import threading
import time
from unittest.mock import MagicMock, patch

from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QPushButton

from src.core.config.constants import (
    REDACTED_SECRET_PLACEHOLDER,
    SETTINGS_SAVED_FEEDBACK_DURATION_MS,
)
from src.core.config.models import (
    AppSettings,
    BrowserCookieSource,
    ScanMode,
    SecretCredentials,
    ThemeMode,
)
from src.core.config.secrets_store import SecretsStore
from src.core.database.connection import DatabaseManager
from src.core.database.settings_repository import SettingsRepository
from src.core.harvester.service import HarvesterService
from src.ui import strings as ui_strings
from src.ui.views.harvester_view import HarvesterView
from src.ui.views.settings_view import SettingsView


def test_settings_view_omits_input_audio_and_exposes_four_storage_paths_with_open(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """SettingsView renders 4 storage locations without Input Audio and offers Browse + Open."""
    settings_repo = SettingsRepository(memory_db, base_dir=tmp_path)
    secrets_store = SecretsStore(tmp_path / ".secrets.json")

    view = SettingsView(
        settings_repo=settings_repo,
        secrets_store=secrets_store,
        base_dir=tmp_path,
    )

    labels = [lbl.text() for lbl in view.findChildren(QLabel)]
    assert not any("Input Audio" in text for text in labels)
    assert ui_strings.SETTINGS_PATH_BUILTIN_DB in labels
    assert ui_strings.SETTINGS_PATH_ARCHIVE in labels
    assert ui_strings.SETTINGS_PATH_OUTPUT in labels
    assert ui_strings.SETTINGS_PATH_LOGS in labels

    browse_buttons = [
        btn for btn in view.findChildren(QPushButton)
        if btn.text() == ui_strings.SETTINGS_BTN_BROWSE
    ]
    open_buttons = [
        btn for btn in view.findChildren(QPushButton)
        if btn.text() == ui_strings.SETTINGS_BTN_OPEN
    ]
    assert len(browse_buttons) == 4
    assert len(open_buttons) == 4

    with patch("src.ui.views.settings_view.QDesktopServices.openUrl") as mock_open:
        open_buttons[0].click()
        mock_open.assert_called_once()
        opened_url = mock_open.call_args[0][0]
        assert isinstance(opened_url, QUrl)
        assert Path(opened_url.toLocalFile()) == AppSettings.default(tmp_path).paths.db_dir


def test_settings_view_save_and_reset_persist_four_paths_without_input_dir(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Saving and resetting SettingsView round-trips db/archive/output/logs without input_dir."""
    settings_repo = SettingsRepository(memory_db, base_dir=tmp_path)
    secrets_store = SecretsStore(tmp_path / ".secrets.json")

    view = SettingsView(
        settings_repo=settings_repo,
        secrets_store=secrets_store,
        base_dir=tmp_path,
    )

    custom_db = tmp_path / "custom_db"
    custom_archive = tmp_path / "custom_archive"
    custom_output = tmp_path / "custom_output"
    custom_logs = tmp_path / "custom_logs"
    view._db_dir_edit.setText(str(custom_db))
    view._archive_dir_edit.setText(str(custom_archive))
    view._output_dir_edit.setText(str(custom_output))
    view._logs_dir_edit.setText(str(custom_logs))

    saved_events: list[AppSettings] = []
    view.settings_saved.connect(saved_events.append)
    view.save_data()

    assert len(saved_events) == 1
    assert saved_events[0].paths.db_dir == custom_db
    assert saved_events[0].paths.archive_dir == custom_archive
    assert saved_events[0].paths.output_dir == custom_output
    assert saved_events[0].paths.logs_dir == custom_logs
    for directory in (custom_db, custom_archive, custom_output, custom_logs):
        assert directory.is_dir()
    assert not (tmp_path / "input").exists()

    defaults = AppSettings.default(tmp_path).paths
    view.reset_defaults()
    assert view._db_dir_edit.text() == str(defaults.db_dir)
    assert view._archive_dir_edit.text() == str(defaults.archive_dir)
    assert view._output_dir_edit.text() == str(defaults.output_dir)
    assert view._logs_dir_edit.text() == str(defaults.logs_dir)


def test_harvester_quick_options_persist_and_are_not_overwritten_by_settings_view(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Quick options changed in HarvesterView persist and survive SettingsView.save_data()."""
    settings_repo = SettingsRepository(memory_db, base_dir=tmp_path)
    secrets_store = SecretsStore(tmp_path / ".secrets.json")
    mock_harvester = MagicMock(spec=HarvesterService)
    mock_harvester.list_queue.return_value = []

    hv = HarvesterView(harvester_service=mock_harvester, settings_repo=settings_repo)
    sv = SettingsView(
        settings_repo=settings_repo,
        secrets_store=secrets_store,
        base_dir=tmp_path,
    )

    hv._keep_cb.setChecked(True)
    hv._split_cb.setChecked(True)
    hv._threshold_spin.setValue(1200)
    hv._segment_spin.setValue(600)
    hv._cookie_combo.setCurrentText(BrowserCookieSource.FIREFOX.value)

    saved = settings_repo.load()
    assert saved.keep_downloaded_audio is True
    assert saved.split_long_audio is True
    assert saved.split_threshold_seconds == 1200
    assert saved.split_segment_seconds == 600
    assert saved.cookies_browser == BrowserCookieSource.FIREFOX

    sv.save_data()

    after_sv = settings_repo.load()
    assert after_sv.keep_downloaded_audio is True
    assert after_sv.split_long_audio is True
    assert after_sv.split_threshold_seconds == 1200
    assert after_sv.split_segment_seconds == 600
    assert after_sv.cookies_browser == BrowserCookieSource.FIREFOX

    hv._split_cb.setChecked(False)
    assert settings_repo.load().split_long_audio is False


def _make_settings_view(
    memory_db: DatabaseManager,
    tmp_path: Path,
    secrets: SecretCredentials | None = None,
    webhook_service_factory: object | None = None,
) -> tuple[SettingsView, SettingsRepository, SecretsStore]:
    """Create a SettingsView backed by in-memory SQLite and a temporary secrets file."""
    settings_repo = SettingsRepository(memory_db, base_dir=tmp_path)
    secrets_store = SecretsStore(tmp_path / ".secrets.json")
    if secrets is not None:
        secrets_store.save(secrets)
    kwargs: dict[str, object] = {}
    if webhook_service_factory is not None:
        kwargs["webhook_service_factory"] = webhook_service_factory
    view = SettingsView(
        settings_repo=settings_repo,
        secrets_store=secrets_store,
        base_dir=tmp_path,
        **kwargs,  # type: ignore[arg-type]
    )
    return view, settings_repo, secrets_store


def _wait_until(qapp: QApplication, predicate: object, timeout_s: float = 2.0) -> bool:
    """Pump Qt events until predicate returns True or timeout_s elapses."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        qapp.processEvents()
        if callable(predicate) and predicate():
            return True
        time.sleep(0.01)
    qapp.processEvents()
    return bool(callable(predicate) and predicate())


def test_settings_view_initial_load_is_clean_with_hidden_topbar_pill(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Initial load_data() starts clean with the topbar status pill hidden."""
    view, _, _ = _make_settings_view(memory_db, tmp_path)

    assert view.is_dirty is False
    assert view._save_status_pill.isHidden()


def test_settings_view_edit_shows_unsaved_pill_and_revert_hides_it(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Editing any setting shows pill-warn 'Unsaved changes'; reverting clears it."""
    view, _, _ = _make_settings_view(memory_db, tmp_path)
    original_theme = view._theme_combo.currentText()
    original_downloads = view._downloads_spin.value()
    original_db_dir = view._db_dir_edit.text()

    # Edit combo box -> dirty
    view._theme_combo.setCurrentText(ThemeMode.LIGHT.value)
    assert view.is_dirty is True
    assert not view._save_status_pill.isHidden()
    assert view._save_status_pill.text() == ui_strings.SETTINGS_STATUS_UNSAVED
    assert view._save_status_pill.property("class") == "pill-warn"

    # Revert combo box -> clean and hidden
    view._theme_combo.setCurrentText(original_theme)
    assert view.is_dirty is False
    assert view._save_status_pill.isHidden()

    # Edit spinbox -> dirty, revert -> clean
    view._downloads_spin.setValue(original_downloads + 1)
    assert view.is_dirty is True
    assert view._save_status_pill.text() == ui_strings.SETTINGS_STATUS_UNSAVED
    view._downloads_spin.setValue(original_downloads)
    assert view.is_dirty is False
    assert view._save_status_pill.isHidden()

    # Edit path with surrounding whitespace matching trimmed saved value -> clean
    view._db_dir_edit.setText(f"  {original_db_dir}  ")
    assert view.is_dirty is False
    assert view._save_status_pill.isHidden()

    # Edit secret field -> dirty, revert -> clean
    view._acoustid_edit.setText("temporary-key")
    assert view.is_dirty is True
    assert view._save_status_pill.property("class") == "pill-warn"
    view._acoustid_edit.setText("")
    assert view.is_dirty is False
    assert view._save_status_pill.isHidden()


def test_settings_view_reset_defaults_marks_dirty_only_when_differing_and_preserves_secrets(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """reset_defaults() leaves clean when already at defaults, marks dirty when differing, and keeps secrets."""
    initial_secrets = SecretCredentials(
        acoustid_api_key="acoustid-secret-123",
        audiotag_api_key="audiotag-secret-456",
        discord_webhook_url="https://discord.com/api/webhooks/123456/secret-token",
    )
    view, settings_repo, _ = _make_settings_view(
        memory_db, tmp_path, secrets=initial_secrets
    )

    # Saved settings already match defaults -> reset_defaults stays clean
    view.reset_defaults()
    assert view.is_dirty is False
    assert view._save_status_pill.isHidden()
    assert view._acoustid_edit.text() == initial_secrets.acoustid_api_key
    assert view._audiotag_edit.text() == initial_secrets.audiotag_api_key
    assert view._discord_edit.text() == initial_secrets.discord_webhook_url

    # Persist non-default settings, reload, then reset_defaults -> dirty, secrets intact
    custom = AppSettings.default(tmp_path)
    custom_settings = AppSettings(
        paths=custom.paths,
        theme=ThemeMode.LIGHT,
        scan_mode=ScanMode.LONG,
        max_concurrent_downloads=8,
        fp_worker_count=custom.fp_worker_count,
        long_scan_semitones=custom.long_scan_semitones,
        long_scan_speed_drifts=custom.long_scan_speed_drifts,
    )
    settings_repo.save(custom_settings)
    view.load_data()
    assert view.is_dirty is False

    view.reset_defaults()
    assert view.is_dirty is True
    assert not view._save_status_pill.isHidden()
    assert view._save_status_pill.property("class") == "pill-warn"
    assert view._save_status_pill.text() == ui_strings.SETTINGS_STATUS_UNSAVED
    assert view._acoustid_edit.text() == initial_secrets.acoustid_api_key
    assert view._audiotag_edit.text() == initial_secrets.audiotag_api_key
    assert view._discord_edit.text() == initial_secrets.discord_webhook_url


def test_settings_view_save_shows_temporary_ok_pill_and_cancels_timer_on_edit(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Successful save shows pill-ok 'Settings saved', auto-clears on timeout, and cancels timer on mid-timer edit."""
    view, _, _ = _make_settings_view(memory_db, tmp_path)
    logs: list[str] = []
    saved_events: list[AppSettings] = []
    view.log_requested.connect(logs.append)
    view.settings_saved.connect(saved_events.append)

    view._theme_combo.setCurrentText(ThemeMode.LIGHT.value)
    assert view.is_dirty is True

    view.save_data()
    assert view.is_dirty is False
    assert len(saved_events) == 1
    assert ui_strings.SETTINGS_LOG_SAVED in logs
    assert not view._save_status_pill.isHidden()
    assert view._save_status_pill.property("class") == "pill-ok"
    assert view._save_status_pill.text() == ui_strings.SETTINGS_STATUS_SAVED
    assert view._saved_feedback_timer.isActive()
    assert view._saved_feedback_timer.interval() == SETTINGS_SAVED_FEEDBACK_DURATION_MS

    # Simulate timer expiration -> pill hides
    view._on_saved_feedback_timeout()
    assert view._save_status_pill.isHidden()

    # Save again, then edit mid-timer -> timer stops and pill switches to pill-warn
    view._downloads_spin.setValue(view._downloads_spin.value() + 1)
    view.save_data()
    assert view._saved_feedback_timer.isActive()
    assert view._save_status_pill.property("class") == "pill-ok"

    view._downloads_spin.setValue(view._downloads_spin.value() + 1)
    assert not view._saved_feedback_timer.isActive()
    assert view.is_dirty is True
    assert not view._save_status_pill.isHidden()
    assert view._save_status_pill.property("class") == "pill-warn"
    assert view._save_status_pill.text() == ui_strings.SETTINGS_STATUS_UNSAVED


def test_settings_view_save_failure_shows_error_pill_preserves_dirty_and_sanitizes_log(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Persistence OSError shows pill-error 'Save failed', preserves dirty state, sanitizes secrets, and skips settings_saved."""
    view, _, secrets_store = _make_settings_view(memory_db, tmp_path)
    logs: list[str] = []
    saved_events: list[AppSettings] = []
    view.log_requested.connect(logs.append)
    view.settings_saved.connect(saved_events.append)

    raw_webhook = "https://discord.com/api/webhooks/999888/super-secret-token"
    raw_acoustid = "my-secret-acoustid-key-xyz"
    view._acoustid_edit.setText(raw_acoustid)
    view._discord_edit.setText(raw_webhook)
    assert view.is_dirty is True

    with patch.object(
        secrets_store,
        "save",
        side_effect=OSError(f"Permission denied writing {raw_webhook} and {raw_acoustid}"),
    ):
        view.save_data()

    assert view.is_dirty is True
    assert len(saved_events) == 0
    assert not view._save_status_pill.isHidden()
    assert view._save_status_pill.property("class") == "pill-error"
    assert view._save_status_pill.text() == ui_strings.SETTINGS_STATUS_SAVE_FAILED
    assert not view._saved_feedback_timer.isActive()
    assert len(logs) == 1
    assert raw_webhook not in logs[0]
    assert raw_acoustid not in logs[0]
    assert REDACTED_SECRET_PLACEHOLDER in logs[0]


def test_settings_view_credential_pills_reflect_persisted_state_on_load_without_exposing_secrets(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Credential pills reflect persisted .secrets.json presence on load and never leak secrets."""
    raw_acoustid = "acoustid-live-secret-999"
    initial_secrets = SecretCredentials(
        acoustid_api_key=raw_acoustid,
        audiotag_api_key="",
        discord_webhook_url="   ",
    )
    view, _, _ = _make_settings_view(memory_db, tmp_path, secrets=initial_secrets)

    assert view._acoustid_status_pill.text() == ui_strings.SETTINGS_CREDENTIAL_CONFIGURED
    assert view._acoustid_status_pill.property("class") == "pill-ok"
    assert raw_acoustid not in view._acoustid_status_pill.text()
    assert raw_acoustid not in view._acoustid_status_pill.toolTip()

    assert view._audiotag_status_pill.text() == ui_strings.SETTINGS_CREDENTIAL_NOT_SET
    assert view._audiotag_status_pill.property("class") == "pill-neutral"

    assert view._discord_status_pill.text() == ui_strings.SETTINGS_CREDENTIAL_NOT_SET
    assert view._discord_status_pill.property("class") == "pill-neutral"

    assert view._webhook_feedback_pill.isHidden()


def test_settings_view_credential_pills_update_only_on_save_not_while_typing(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Typing a credential does not flip its pill until save succeeds; clearing and saving reverts it."""
    view, _, _ = _make_settings_view(memory_db, tmp_path)

    assert view._audiotag_status_pill.text() == ui_strings.SETTINGS_CREDENTIAL_NOT_SET
    assert view._audiotag_status_pill.property("class") == "pill-neutral"

    # Typing before saving marks topbar dirty, but credential pill stays 'Not set'
    raw_audiotag = "audiotag-secret-token-777"
    view._audiotag_edit.setText(raw_audiotag)
    assert view.is_dirty is True
    assert view._save_status_pill.text() == ui_strings.SETTINGS_STATUS_UNSAVED
    assert view._audiotag_status_pill.text() == ui_strings.SETTINGS_CREDENTIAL_NOT_SET
    assert view._audiotag_status_pill.property("class") == "pill-neutral"

    # Saving flips the pill to Configured (pill-ok) without leaking raw secret
    view.save_data()
    assert view._audiotag_status_pill.text() == ui_strings.SETTINGS_CREDENTIAL_CONFIGURED
    assert view._audiotag_status_pill.property("class") == "pill-ok"
    assert raw_audiotag not in view._audiotag_status_pill.text()
    assert raw_audiotag not in view._audiotag_status_pill.toolTip()

    # Clearing and saving reverts the pill to Not set (pill-neutral)
    view._audiotag_edit.setText("   ")
    assert view._audiotag_status_pill.text() == ui_strings.SETTINGS_CREDENTIAL_CONFIGURED
    view.save_data()
    assert view._audiotag_status_pill.text() == ui_strings.SETTINGS_CREDENTIAL_NOT_SET
    assert view._audiotag_status_pill.property("class") == "pill-neutral"


def test_settings_view_credentials_grid_uses_inline_eye_actions_and_right_aligned_webhook_test(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Cloud Recognition & Notifications uses inline eye toggle actions, Test Webhook beside Discord URL, and feedback pill below."""
    view, _, _ = _make_settings_view(memory_db, tmp_path)

    grid = view._secrets_grid
    assert grid.columnStretch(2) == 1

    # Rows 0..1: Label (col 0) | Status Pill (col 1) | QLineEdit with trailing eye action (col 2)
    for row_idx, (pill, edit) in enumerate(
        (
            (view._acoustid_status_pill, view._acoustid_edit),
            (view._audiotag_status_pill, view._audiotag_edit),
        )
    ):
        assert grid.itemAtPosition(row_idx, 1).widget() is pill
        assert grid.itemAtPosition(row_idx, 2).widget() is edit
        actions = edit.actions()
        assert len(actions) == 1
        assert actions[0].toolTip() == ui_strings.SETTINGS_BTN_SHOW
        assert edit.echoMode() == QLineEdit.EchoMode.Password
        actions[0].trigger()
        assert edit.echoMode() == QLineEdit.EchoMode.Normal
        assert actions[0].toolTip() == ui_strings.SETTINGS_BTN_HIDE
        actions[0].trigger()
        assert edit.echoMode() == QLineEdit.EchoMode.Password

    # Row 2: Discord pill in col 1; [Discord QLineEdit with trailing eye | Test Webhook] in col 2
    assert grid.itemAtPosition(2, 1).widget() is view._discord_status_pill
    discord_row_item = grid.itemAtPosition(2, 2)
    assert discord_row_item is not None
    discord_row_layout = discord_row_item.layout()
    assert discord_row_layout is not None
    row2_widgets = [
        discord_row_layout.itemAt(i).widget()
        for i in range(discord_row_layout.count())
        if discord_row_layout.itemAt(i).widget() is not None
    ]
    assert row2_widgets == [view._discord_edit, view._test_webhook_btn]
    assert len(view._discord_edit.actions()) == 1

    # Row 3: Inline webhook feedback pill directly below Discord input
    assert grid.itemAtPosition(3, 2).widget() is view._webhook_feedback_pill

    # Theme switching retints inline visibility icons without error
    view.apply_theme(ThemeMode.LIGHT)
    view.apply_theme(ThemeMode.DARK)


def test_settings_view_empty_webhook_shows_inline_warning_without_spawning_thread(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Empty or whitespace Discord webhook URL shows pill-warn and logs notice without spawning a thread."""
    factory = MagicMock()
    view, _, _ = _make_settings_view(
        memory_db, tmp_path, webhook_service_factory=factory
    )
    logs: list[str] = []
    view.log_requested.connect(logs.append)

    view._discord_edit.setText("   ")
    view.test_discord_webhook()

    assert view._webhook_thread is None
    assert factory.call_count == 0
    assert view._test_webhook_btn.isEnabled() is True
    assert view._test_webhook_btn.text() == ui_strings.SETTINGS_BTN_TEST_WEBHOOK
    assert not view._webhook_feedback_pill.isHidden()
    assert view._webhook_feedback_pill.property("class") == "pill-warn"
    assert view._webhook_feedback_pill.text() == ui_strings.SETTINGS_WEBHOOK_EMPTY_WARNING
    assert ui_strings.SETTINGS_LOG_WEBHOOK_EMPTY in logs


def test_settings_view_async_webhook_success_overlapping_guard_edit_clear_and_consecutive_runs(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Async webhook test disables button, ignores overlap, shows verified pill, clears on edit, and supports consecutive runs."""
    started = threading.Event()
    release = threading.Event()
    call_count = 0

    class _FakeSuccessService:
        def __init__(self, url: str) -> None:
            self.url = url

        async def send_test_notification(self) -> tuple[bool, str]:
            nonlocal call_count
            call_count += 1
            started.set()
            while not release.is_set():
                await asyncio.sleep(0.01)
            return True, "Test notification delivered."

    view, _, _ = _make_settings_view(
        memory_db, tmp_path, webhook_service_factory=_FakeSuccessService
    )
    logs: list[str] = []
    view.log_requested.connect(logs.append)

    webhook_url = "https://discord.com/api/webhooks/111222/token-abc"
    view._discord_edit.setText(webhook_url)

    # First run
    view.test_discord_webhook()
    assert view._test_webhook_btn.isEnabled() is False
    assert view._test_webhook_btn.text() == ui_strings.SETTINGS_BTN_TESTING_WEBHOOK
    assert view._webhook_feedback_pill.isHidden()
    assert started.wait(timeout=1.5)

    # Overlapping click while active must be ignored
    view.test_discord_webhook()
    assert call_count == 1

    # Release worker and wait for completion + teardown
    release.set()
    assert _wait_until(
        qapp,
        lambda: view._test_webhook_btn.isEnabled() and view._webhook_thread is None,
    )
    assert view._test_webhook_btn.text() == ui_strings.SETTINGS_BTN_TEST_WEBHOOK
    assert not view._webhook_feedback_pill.isHidden()
    assert view._webhook_feedback_pill.property("class") == "pill-ok"
    assert view._webhook_feedback_pill.text() == ui_strings.SETTINGS_WEBHOOK_VERIFIED
    assert any("Test notification delivered." in entry for entry in logs)

    # Editing URL immediately hides stale feedback pill and clears tooltip
    view._discord_edit.setText(f"{webhook_url}-edited")
    assert view._webhook_feedback_pill.isHidden()
    assert view._webhook_feedback_pill.toolTip() == ""

    # Consecutive second run must succeed without deleted-QThread errors
    started.clear()
    view.test_discord_webhook()
    assert _wait_until(
        qapp,
        lambda: call_count == 2
        and view._test_webhook_btn.isEnabled()
        and view._webhook_thread is None,
    )
    assert not view._webhook_feedback_pill.isHidden()
    assert view._webhook_feedback_pill.property("class") == "pill-ok"


def test_settings_view_async_webhook_failure_redacts_url_in_tooltip_and_log(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Webhook failure renders pill-error with secret-redacted tooltip and log entry."""
    raw_url = "https://discord.com/api/webhooks/555666/top-secret-token"

    class _FakeFailureService:
        def __init__(self, url: str) -> None:
            self.url = url

        async def send_test_notification(self) -> tuple[bool, str]:
            return False, f"Network timeout posting to {self.url}"

    view, _, _ = _make_settings_view(
        memory_db, tmp_path, webhook_service_factory=_FakeFailureService
    )
    logs: list[str] = []
    view.log_requested.connect(logs.append)

    view._discord_edit.setText(raw_url)
    view.test_discord_webhook()
    assert _wait_until(
        qapp,
        lambda: view._test_webhook_btn.isEnabled() and view._webhook_thread is None,
    )

    assert not view._webhook_feedback_pill.isHidden()
    assert view._webhook_feedback_pill.property("class") == "pill-error"
    assert view._webhook_feedback_pill.text() == ui_strings.SETTINGS_WEBHOOK_FAILED
    assert raw_url not in view._webhook_feedback_pill.toolTip()
    assert REDACTED_SECRET_PLACEHOLDER in view._webhook_feedback_pill.toolTip()
    assert len(logs) == 1
    assert raw_url not in logs[0]
    assert REDACTED_SECRET_PLACEHOLDER in logs[0]


def test_settings_view_request_cancel_and_shutdown_worker_stop_timer_and_active_worker(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """request_cancel() / shutdown_worker() stop save-feedback timer and cancel active webhook worker cleanly."""
    started = threading.Event()

    class _FakeBlockingService:
        def __init__(self, url: str) -> None:
            self.url = url

        async def send_test_notification(self) -> tuple[bool, str]:
            started.set()
            await asyncio.sleep(30.0)
            return True, "Should never finish"

    view, _, _ = _make_settings_view(
        memory_db, tmp_path, webhook_service_factory=_FakeBlockingService
    )
    view._discord_edit.setText("https://discord.com/api/webhooks/777888/blocking-token")
    view.save_data()
    assert view._saved_feedback_timer.isActive()

    view.test_discord_webhook()
    assert started.wait(timeout=1.5)

    stopped = view.shutdown_worker(timeout_ms=2000)
    assert stopped is True
    assert not view._saved_feedback_timer.isActive()
    assert view._shutting_down is True
    assert view._webhook_thread is None
    assert view._webhook_worker is None
    assert view._webhook_feedback_pill.isHidden()


def test_settings_view_download_resilience_panel_defaults_dirty_tracking_save_and_reset(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Download Resilience panel exposes validated defaults, tracks dirty state, persists, and resets without touching secrets."""
    initial_secrets = SecretCredentials(
        acoustid_api_key="keep-acoustid",
        audiotag_api_key="keep-audiotag",
        discord_webhook_url="https://discord.com/api/webhooks/1/keep",
    )
    view, settings_repo, _ = _make_settings_view(
        memory_db, tmp_path, secrets=initial_secrets
    )

    labels = [lbl.text() for lbl in view.findChildren(QLabel)]
    assert ui_strings.SETTINGS_SECTION_DOWNLOAD_RESILIENCE in labels
    assert ui_strings.SETTINGS_LABEL_MAX_DOWNLOADS in labels
    assert ui_strings.SETTINGS_LABEL_SOCKET_TIMEOUT in labels
    assert ui_strings.SETTINGS_LABEL_MAX_RETRIES in labels
    assert ui_strings.SETTINGS_LABEL_REQUEST_DELAY in labels
    assert view._force_ipv4_cb.text() == ui_strings.SETTINGS_LABEL_FORCE_IPV4

    # Default values
    assert view._downloads_spin.value() == 2
    assert view._socket_timeout_spin.value() == 30
    assert view._max_retries_spin.value() == 5
    assert view._request_delay_spin.value() == 0.5
    assert view._force_ipv4_cb.isChecked() is True
    assert view.is_dirty is False

    # Each new control triggers dirty tracking and reverting clears it
    view._socket_timeout_spin.setValue(60)
    assert view.is_dirty is True
    view._socket_timeout_spin.setValue(30)
    assert view.is_dirty is False

    view._max_retries_spin.setValue(8)
    assert view.is_dirty is True
    view._max_retries_spin.setValue(5)
    assert view.is_dirty is False

    view._request_delay_spin.setValue(1.25)
    assert view.is_dirty is True
    view._request_delay_spin.setValue(0.5)
    assert view.is_dirty is False

    view._force_ipv4_cb.setChecked(False)
    assert view.is_dirty is True
    view._force_ipv4_cb.setChecked(True)
    assert view.is_dirty is False

    # Save custom resilience values and verify persistence
    view._downloads_spin.setValue(4)
    view._socket_timeout_spin.setValue(45)
    view._max_retries_spin.setValue(10)
    view._request_delay_spin.setValue(1.5)
    view._force_ipv4_cb.setChecked(False)
    view.save_data()

    assert view.is_dirty is False
    saved = settings_repo.load()
    assert saved.max_concurrent_downloads == 4
    assert saved.download_socket_timeout_seconds == 45
    assert saved.download_max_retries == 10
    assert saved.download_request_delay_seconds == 1.5
    assert saved.download_force_ipv4 is False

    # Reset to Defaults restores resilience defaults and preserves secrets
    view.reset_defaults()
    assert view.is_dirty is True
    assert view._downloads_spin.value() == 2
    assert view._socket_timeout_spin.value() == 30
    assert view._max_retries_spin.value() == 5
    assert view._request_delay_spin.value() == 0.5
    assert view._force_ipv4_cb.isChecked() is True
    assert view._acoustid_edit.text() == initial_secrets.acoustid_api_key
    assert view._audiotag_edit.text() == initial_secrets.audiotag_api_key
    assert view._discord_edit.text() == initial_secrets.discord_webhook_url
