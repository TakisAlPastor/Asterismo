"""Behavioral Qt tests for SettingsView simplified storage paths and actions."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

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
) -> tuple[SettingsView, SettingsRepository, SecretsStore]:
    """Create a SettingsView backed by in-memory SQLite and a temporary secrets file."""
    settings_repo = SettingsRepository(memory_db, base_dir=tmp_path)
    secrets_store = SecretsStore(tmp_path / ".secrets.json")
    if secrets is not None:
        secrets_store.save(secrets)
    view = SettingsView(
        settings_repo=settings_repo,
        secrets_store=secrets_store,
        base_dir=tmp_path,
    )
    return view, settings_repo, secrets_store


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


def test_settings_view_credentials_grid_uses_aligned_four_column_layout_and_dedicated_test_row(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Cloud Recognition & Notifications uses 4 aligned columns and a dedicated Row 3 for Test Webhook."""
    view, _, _ = _make_settings_view(memory_db, tmp_path)

    grid = view._secrets_grid
    assert grid.columnStretch(2) == 1

    # Rows 0..2: Label (col 0) | Status Pill (col 1) | QLineEdit (col 2) | Show/Hide (col 3)
    expected_rows = [
        (view._acoustid_status_pill, view._acoustid_edit),
        (view._audiotag_status_pill, view._audiotag_edit),
        (view._discord_status_pill, view._discord_edit),
    ]
    for row_idx, (pill, edit) in enumerate(expected_rows):
        assert grid.itemAtPosition(row_idx, 1).widget() is pill
        assert grid.itemAtPosition(row_idx, 2).widget() is edit
        toggle_btn = grid.itemAtPosition(row_idx, 3).widget()
        assert isinstance(toggle_btn, QPushButton)
        assert toggle_btn.text() == ui_strings.SETTINGS_BTN_SHOW

    # Row 3 spans cols 2-3 with Test Webhook button and inline feedback pill
    row3_item = grid.itemAtPosition(3, 2)
    assert row3_item is not None
    row3_layout = row3_item.layout()
    assert row3_layout is not None
    row3_widgets = [
        row3_layout.itemAt(i).widget()
        for i in range(row3_layout.count())
        if row3_layout.itemAt(i).widget() is not None
    ]
    assert view._test_webhook_btn in row3_widgets
    assert view._webhook_feedback_pill in row3_widgets
