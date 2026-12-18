"""Behavioral Qt tests for SettingsView simplified storage paths and actions."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from src.core.config.models import AppSettings, BrowserCookieSource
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
