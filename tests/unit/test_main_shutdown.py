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
        monkeypatch.setattr(main_module.sys, "executable", "/tmp/.mount_Aster123/usr/bin/Asterismo")
        monkeypatch.setenv("APPIMAGE", "/home/user/Applications/Asterismo.AppImage")
        monkeypatch.setenv("XDG_DATA_HOME", str(xdg_dir))

        resolved = main_module.resolve_runtime_base_dir()
        assert resolved == (xdg_dir / main_module.APP_NAME).resolve()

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
        monkeypatch.setattr(main_module.sys, "executable", "/tmp/.mount_Aster123/usr/bin/Asterismo")
        monkeypatch.setenv("APPIMAGE", "/home/user/Applications/Asterismo.AppImage")
        if xdg_value is None:
            monkeypatch.delenv("XDG_DATA_HOME", raising=False)
        else:
            monkeypatch.setenv("XDG_DATA_HOME", xdg_value)
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

        resolved = main_module.resolve_runtime_base_dir()
        assert resolved == (fake_home / ".local" / "share" / main_module.APP_NAME).resolve()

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

        resolved = main_module.resolve_runtime_base_dir()
        assert resolved == exe_path.resolve().parent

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

        resolved = main_module.resolve_runtime_base_dir()
        assert resolved == exe_path.resolve().parent

    def test_unfrozen_source_mode_resolves_repo_root_even_if_appimage_set(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(main_module.sys, "frozen", False, raising=False)
        monkeypatch.setenv("APPIMAGE", "/home/user/Applications/Asterismo.AppImage")

        resolved = main_module.resolve_runtime_base_dir()
        expected = Path(main_module.__file__).resolve().parent.parent
        assert resolved == expected

    def test_explicit_base_dir_skips_automatic_resolution(
        self,
        qapp: QApplication,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        resolver_mock = MagicMock(side_effect=AssertionError("should not be called"))
        monkeypatch.setattr(main_module, "resolve_runtime_base_dir", resolver_mock)

        app, window, db_manager = main_module._bootstrap_with_resources(base_dir=tmp_path)
        try:
            assert app is qapp
            assert window is not None
            resolver_mock.assert_not_called()
        finally:
            window.close()
            db_manager.close()
