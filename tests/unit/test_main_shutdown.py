"""Unit tests for deterministic DatabaseManager shutdown in src/main.py."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from PySide6.QtWidgets import QApplication
import pytest

import src.main as main_module
from src.core.database.connection import DatabaseManager
from src.ui.main_window import MainWindow


class TestMainShutdown:
    """Verify bootstrap_application() and main() close DatabaseManager deterministically."""

    def test_bootstrap_closes_db_manager_on_startup_failure(
        self,
        qapp: QApplication,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """If startup fails after DatabaseManager opens a connection, db_manager.close() runs before propagating."""
        created_managers: list[DatabaseManager] = []
        original_db_manager = main_module.DatabaseManager

        def _tracking_db_manager(target: Path | str) -> DatabaseManager:
            manager = original_db_manager(target)
            created_managers.append(manager)
            return manager

        def _failing_main_window(*args: object, **kwargs: object) -> MainWindow:
            raise RuntimeError("Simulated MainWindow init failure")

        monkeypatch.setattr(main_module, "DatabaseManager", _tracking_db_manager)
        monkeypatch.setattr(main_module, "MainWindow", _failing_main_window)

        with pytest.raises(RuntimeError, match="Simulated MainWindow init failure"):
            main_module.bootstrap_application(base_dir=tmp_path)

        assert len(created_managers) == 1
        assert created_managers[0].open_connection_count == 0
        assert created_managers[0].is_connected is False

    def test_bootstrap_connects_about_to_quit_and_preserves_signature(
        self,
        qapp: QApplication,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """bootstrap_application() returns (QApplication, MainWindow) and wires app.aboutToQuit -> db_manager.close."""
        created_managers: list[DatabaseManager] = []
        original_db_manager = main_module.DatabaseManager

        def _tracking_db_manager(target: Path | str) -> DatabaseManager:
            manager = original_db_manager(target)
            created_managers.append(manager)
            return manager

        monkeypatch.setattr(main_module, "DatabaseManager", _tracking_db_manager)

        result = main_module.bootstrap_application(base_dir=tmp_path)
        assert isinstance(result, tuple)
        assert len(result) == 2
        app, window = result
        try:
            assert app is qapp
            assert isinstance(window, MainWindow)
            assert len(created_managers) == 1
            db_manager = created_managers[0]
            assert db_manager.open_connection_count >= 1

            # Emitting aboutToQuit must close the database manager deterministically
            app.aboutToQuit.emit()
            assert db_manager.open_connection_count == 0
            assert db_manager.is_connected is False
        finally:
            window.close()
            for mgr in created_managers:
                mgr.close()

    def test_main_closes_db_manager_in_finally_on_normal_exit(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """main() closes db_manager in finally: and returns app.exec() exit code."""
        fake_app = MagicMock()
        fake_app.exec.return_value = 0
        fake_window = MagicMock()
        fake_db = MagicMock()

        monkeypatch.setattr(
            main_module,
            "_bootstrap_with_resources",
            lambda: (fake_app, fake_window, fake_db),
        )

        exit_code = main_module.main()

        assert exit_code == 0
        fake_window.show.assert_called_once()
        fake_app.exec.assert_called_once()
        fake_db.close.assert_called_once()

    def test_main_closes_db_manager_in_finally_on_exception(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """main() closes db_manager in finally: even if app.exec() raises."""
        fake_app = MagicMock()
        fake_app.exec.side_effect = RuntimeError("Event loop crash")
        fake_window = MagicMock()
        fake_db = MagicMock()

        monkeypatch.setattr(
            main_module,
            "_bootstrap_with_resources",
            lambda: (fake_app, fake_window, fake_db),
        )

        with pytest.raises(RuntimeError, match="Event loop crash"):
            main_module.main()

        fake_window.show.assert_called_once()
        fake_db.close.assert_called_once()

    def test_main_dispatches_audfprint_worker_without_bootstrap(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """main(['--audfprint-worker', '--version']) runs worker and never calls _bootstrap_with_resources()."""
        bootstrap_mock = MagicMock()
        monkeypatch.setattr(main_module, "_bootstrap_with_resources", bootstrap_mock)

        exit_code = main_module.main(["--audfprint-worker", "--version"])

        assert exit_code == 0
        bootstrap_mock.assert_not_called()
