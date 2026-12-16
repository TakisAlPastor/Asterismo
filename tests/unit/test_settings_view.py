"""Behavioral Qt tests for SettingsView simplified storage paths and actions."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from src.core.config.models import AppSettings
from src.core.config.secrets_store import SecretsStore
from src.core.database.connection import DatabaseManager
from src.core.database.settings_repository import SettingsRepository
from src.ui import strings as ui_strings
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

    # Clicking Open triggers cross-platform QDesktopServices.openUrl on the folder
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
    view._db_dir_edit.setText(str(custom_db))

    saved_events: list[AppSettings] = []
    view.settings_saved.connect(saved_events.append)
    view.save_data()

    assert len(saved_events) == 1
    assert saved_events[0].paths.db_dir == custom_db
    assert custom_db.is_dir()
    assert not (tmp_path / "input").exists()

    view.reset_defaults()
    assert view._db_dir_edit.text() == str(AppSettings.default(tmp_path).paths.db_dir)
