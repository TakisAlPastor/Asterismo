"""Unit tests for src/main.py bootstrap, worker dispatch, and runtime base dir resolution."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from PySide6.QtWidgets import QApplication
import pytest

import src.main as main_module
from src.core.database.connection import DatabaseManager
from src.ui.main_window import MainWindow


class TestMainBootstrap:
    """Verify public bootstrap_application() and main() contracts and deterministic shutdown."""

    def test_bootstrap_closes_db_manager_on_startup_failure(
        self,
        qapp: QApplication,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """If startup fails after DatabaseManager opens a connection, db_manager.close() runs."""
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
        """bootstrap_application() returns (QApplication, MainWindow) and closes DB on aboutToQuit."""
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

            app.aboutToQuit.emit()
            assert db_manager.open_connection_count == 0
            assert db_manager.is_connected is False
        finally:
            window.close()
            for mgr in created_managers:
                mgr.close()

    def test_main_closes_db_manager_on_normal_exit(
        self,
        qapp: QApplication,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """main() closes DatabaseManager and returns QApplication.exec() exit code."""
        created_managers: list[DatabaseManager] = []
        original_db_manager = main_module.DatabaseManager

        def _tracking_db_manager(target: Path | str) -> DatabaseManager:
            manager = original_db_manager(target)
            created_managers.append(manager)
            return manager

        monkeypatch.setattr(main_module, "resolve_runtime_base_dir", lambda: tmp_path)
        monkeypatch.setattr(main_module, "DatabaseManager", _tracking_db_manager)
        monkeypatch.setattr(qapp, "exec", lambda: 0)

        exit_code = main_module.main([])

        assert exit_code == 0
        assert len(created_managers) == 1
        assert created_managers[0].open_connection_count == 0
        assert created_managers[0].is_connected is False

    def test_main_closes_db_manager_on_event_loop_exception(
        self,
        qapp: QApplication,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """main() closes DatabaseManager even when QApplication.exec() raises."""
        created_managers: list[DatabaseManager] = []
        original_db_manager = main_module.DatabaseManager

        def _tracking_db_manager(target: Path | str) -> DatabaseManager:
            manager = original_db_manager(target)
            created_managers.append(manager)
            return manager

        def _crashing_exec() -> int:
            raise RuntimeError("Event loop crash")

        monkeypatch.setattr(main_module, "resolve_runtime_base_dir", lambda: tmp_path)
        monkeypatch.setattr(main_module, "DatabaseManager", _tracking_db_manager)
        monkeypatch.setattr(qapp, "exec", _crashing_exec)

        with pytest.raises(RuntimeError, match="Event loop crash"):
            main_module.main([])

        assert len(created_managers) == 1
        assert created_managers[0].open_connection_count == 0
        assert created_managers[0].is_connected is False

    def test_main_dispatches_audfprint_worker_without_opening_db(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """main(['--audfprint-worker', '--version']) runs worker without touching DatabaseManager."""
        db_mock = MagicMock(side_effect=AssertionError("DatabaseManager must not be opened"))
        monkeypatch.setattr(main_module, "DatabaseManager", db_mock)

        exit_code = main_module.main(["--audfprint-worker", "--version"])

        assert exit_code == 0
        db_mock.assert_not_called()


class TestRuntimeBaseDirResolution:
    """Verify AppImage-safe writable runtime base directory resolution."""

    def test_frozen_linux_appimage_uses_xdg_data_home_when_set(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        xdg_dir = tmp_path / "custom-xdg"
        monkeypatch.setattr(main_module.sys, "frozen", True, raising=False)
        monkeypatch.setattr(main_module.sys, "platform", "linux")
        monkeypatch.setattr(
            main_module.sys, "executable", "/tmp/.mount_Aster123/usr/bin/Asterismo"
        )
        monkeypatch.setenv("APPIMAGE", "/home/user/Applications/Asterismo.AppImage")
        monkeypatch.setenv("XDG_DATA_HOME", str(xdg_dir))

        assert main_module.resolve_runtime_base_dir() == (xdg_dir / main_module.APP_NAME).resolve()

    @pytest.mark.parametrize("xdg_value", [None, "", "   "])
    def test_frozen_linux_appimage_falls_back_to_home_local_share(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        xdg_value: str | None,
    ) -> None:
        fake_home = tmp_path / "home"
        monkeypatch.setattr(main_module.sys, "frozen", True, raising=False)
        monkeypatch.setattr(main_module.sys, "platform", "linux")
        monkeypatch.setattr(
            main_module.sys, "executable", "/tmp/.mount_Aster123/usr/bin/Asterismo"
        )
        monkeypatch.setenv("APPIMAGE", "/home/user/Applications/Asterismo.AppImage")
        if xdg_value is None:
            monkeypatch.delenv("XDG_DATA_HOME", raising=False)
        else:
            monkeypatch.setenv("XDG_DATA_HOME", xdg_value)
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

        expected = (fake_home / ".local" / "share" / main_module.APP_NAME).resolve()
        assert main_module.resolve_runtime_base_dir() == expected

    def test_frozen_windows_portable_uses_executable_parent_even_if_appimage_set(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        exe_path = tmp_path / "Asterismo" / "Asterismo.exe"
        exe_path.parent.mkdir(parents=True)
        monkeypatch.setattr(main_module.sys, "frozen", True, raising=False)
        monkeypatch.setattr(main_module.sys, "platform", "win32")
        monkeypatch.setattr(main_module.sys, "executable", str(exe_path))
        monkeypatch.setenv("APPIMAGE", "/some/appimage")

        assert main_module.resolve_runtime_base_dir() == exe_path.resolve().parent

    @pytest.mark.parametrize("appimage_value", [None, "", "   "])
    def test_frozen_non_appimage_linux_portable_uses_executable_parent(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        appimage_value: str | None,
    ) -> None:
        exe_path = tmp_path / "portable" / "Asterismo"
        exe_path.parent.mkdir(parents=True)
        monkeypatch.setattr(main_module.sys, "frozen", True, raising=False)
        monkeypatch.setattr(main_module.sys, "platform", "linux")
        monkeypatch.setattr(main_module.sys, "executable", str(exe_path))
        if appimage_value is None:
            monkeypatch.delenv("APPIMAGE", raising=False)
        else:
            monkeypatch.setenv("APPIMAGE", appimage_value)

        assert main_module.resolve_runtime_base_dir() == exe_path.resolve().parent

    def test_unfrozen_source_mode_resolves_repo_root_even_if_appimage_set(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(main_module.sys, "frozen", False, raising=False)
        monkeypatch.setenv("APPIMAGE", "/home/user/Applications/Asterismo.AppImage")

        expected = Path(main_module.__file__).resolve().parent.parent
        assert main_module.resolve_runtime_base_dir() == expected

    def test_explicit_base_dir_skips_automatic_resolution(
        self,
        qapp: QApplication,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        resolver_mock = MagicMock(side_effect=AssertionError("should not be called"))
        monkeypatch.setattr(main_module, "resolve_runtime_base_dir", resolver_mock)

        app, window = main_module.bootstrap_application(base_dir=tmp_path)
        try:
            assert app is qapp
            assert window is not None
            resolver_mock.assert_not_called()
        finally:
            window.close()
            app.aboutToQuit.emit()
