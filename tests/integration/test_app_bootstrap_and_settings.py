"""End-to-end integration tests for application bootstrap, navigation, and settings persistence."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from src.core.config.models import ScanMode, ThemeMode
from src.main import bootstrap_application
from src.ui.main_window import MainWindow

pytestmark = pytest.mark.integration


class TestAppBootstrapAndSettings:
    """End-to-end integration verification of UI shell and SQLite/secrets persistence across restarts."""

    def test_bootstrap_and_navigation(self, qapp: QApplication, tmp_path: Path) -> None:
        _app, window = bootstrap_application(base_dir=tmp_path)
        try:
            assert isinstance(window, MainWindow)
            assert window.view_stack.count() == 4
            assert window.log_console is not None
            assert (tmp_path / ".state" / "asterismo_state.db").is_file()
            assert not (tmp_path / "databases" / "asterismo_state.db").exists()

            for idx in range(4):
                window._sidebar.setCurrentRow(idx)
                assert window.view_stack.currentIndex() == idx
        finally:
            window.close()

    def test_settings_view_ui_roundtrip_persistence(
        self, qapp: QApplication, tmp_path: Path
    ) -> None:
        _app, window = bootstrap_application(base_dir=tmp_path)
        try:
            settings_view = window.settings_view

            new_db = tmp_path / "custom_db"
            new_archive = tmp_path / "custom_archive"
            new_output = tmp_path / "custom_output"
            settings_view._db_dir_edit.setText(str(new_db))
            settings_view._archive_dir_edit.setText(str(new_archive))
            settings_view._output_dir_edit.setText(str(new_output))
            settings_view._theme_combo.setCurrentText(ThemeMode.LIGHT.value)
            settings_view._scan_combo.setCurrentText(ScanMode.LONG.value)
            settings_view._downloads_spin.setValue(6)
            settings_view._workers_spin.setValue(8)

            settings_view._acoustid_edit.setText("test_acoustid_key_999")
            settings_view._audiotag_edit.setText("test_audiotag_key_888")
            settings_view._discord_edit.setText("https://discord.com/api/webhooks/test")

            settings_view.save_data()
        finally:
            window.close()

        _app2, window2 = bootstrap_application(base_dir=tmp_path)
        try:
            sv2 = window2.settings_view

            assert sv2._db_dir_edit.text() == str(new_db)
            assert sv2._archive_dir_edit.text() == str(new_archive)
            assert sv2._output_dir_edit.text() == str(new_output)
            assert sv2._theme_combo.currentText() == ThemeMode.LIGHT.value
            assert sv2._scan_combo.currentText() == ScanMode.LONG.value
            assert sv2._downloads_spin.value() == 6
            assert sv2._workers_spin.value() == 8

            assert sv2._acoustid_edit.text() == "test_acoustid_key_999"
            assert sv2._audiotag_edit.text() == "test_audiotag_key_888"
            assert sv2._discord_edit.text() == "https://discord.com/api/webhooks/test"
        finally:
            window2.close()

    def test_custom_paths_do_not_recreate_default_directories_on_reopen(
        self, qapp: QApplication, tmp_path: Path
    ) -> None:
        """Verify that changing paths does not recreate default directories on subsequent launches."""
        _app, window = bootstrap_application(base_dir=tmp_path)
        custom_db = tmp_path / "custom_db"
        custom_archive = tmp_path / "custom_archive"
        custom_output = tmp_path / "custom_output"
        try:
            settings_view = window.settings_view
            settings_view._db_dir_edit.setText(str(custom_db))
            settings_view._archive_dir_edit.setText(str(custom_archive))
            settings_view._output_dir_edit.setText(str(custom_output))
            settings_view.save_data()
        finally:
            window.close()

        assert custom_db.is_dir()
        assert custom_archive.is_dir()
        assert custom_output.is_dir()
        assert not (tmp_path / "input").exists()

        default_archive = tmp_path / "archive"
        default_output = tmp_path / "output"
        if default_archive.exists():
            default_archive.rmdir()
        if default_output.exists():
            default_output.rmdir()

        assert not default_archive.exists()
        assert not default_output.exists()

        _app2, window2 = bootstrap_application(base_dir=tmp_path)
        try:
            assert not (tmp_path / "input").exists(), "Retired input dir was created unexpectedly"
            assert not default_archive.exists(), "Default archive dir was recreated unexpectedly"
            assert not default_output.exists(), "Default output dir was recreated unexpectedly"
            assert custom_db.is_dir()
            assert custom_archive.is_dir()
            assert custom_output.is_dir()
        finally:
            window2.close()
