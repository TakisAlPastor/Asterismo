"""Unit tests for MainWindow non-blocking startup missing-binary banner."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, create_autospec, patch

import pytest
from PySide6.QtWidgets import QApplication

from src.core.config.constants import BIN_NAME_FFMPEG, BIN_NAME_FFPROBE
from src.core.config.models import AppSettings, SecretCredentials, WorkspacePaths
from src.core.config.secrets_store import SecretsStore
from src.core.database.settings_repository import SettingsRepository
from src.core.process.binary_locator import BinaryLocator
from src.core.process.dependency_doctor import DependencyDoctorService
from src.core.process.runner import SilentProcessRunner
from src.ui import strings as ui_strings
from src.ui.main_window import MainWindow
from src.ui.views.dependency_doctor_view import (
    DependencyDoctorDialog,
    DependencyDoctorView,
)


def _build_window(
    tmp_path: Path,
    locator: BinaryLocator,
    *,
    process_runner: SilentProcessRunner | None = None,
) -> MainWindow:
    settings_repo = create_autospec(SettingsRepository, instance=True)
    settings_repo.load.return_value = AppSettings(paths=WorkspacePaths.default(tmp_path))
    secrets_store = create_autospec(SecretsStore, instance=True)
    secrets_store.load.return_value = SecretCredentials()

    app_runner = process_runner or SilentProcessRunner()
    doctor_runner = SilentProcessRunner()
    doctor_service = DependencyDoctorService(
        binary_locator=locator,
        process_runner=doctor_runner,
    )
    return MainWindow(
        base_dir=tmp_path,
        settings_repo=settings_repo,
        secrets_store=secrets_store,
        doctor_service=doctor_service,
        process_runner=app_runner,
        binary_locator=locator,
    )


class TestStartupMissingBinaryBanner:
    """Tests for the non-blocking startup missing-binary banner in MainWindow."""

    @pytest.mark.parametrize(
        ("missing_bins", "present_bins"),
        [
            ((BIN_NAME_FFMPEG,), (BIN_NAME_FFPROBE,)),
            ((BIN_NAME_FFPROBE,), (BIN_NAME_FFMPEG,)),
            ((BIN_NAME_FFMPEG, BIN_NAME_FFPROBE), ()),
        ],
        ids=["missing_ffmpeg", "missing_ffprobe", "missing_both"],
    )
    def test_banner_visible_and_dismissible_when_required_binaries_missing(
        self,
        qapp: QApplication,
        tmp_path: Path,
        missing_bins: tuple[str, ...],
        present_bins: tuple[str, ...],
    ) -> None:
        locator = BinaryLocator(bin_dir=tmp_path / "empty_bin")

        def _locate(name: str) -> Path | None:
            if name in present_bins:
                return tmp_path / "empty_bin" / name
            return None

        with (
            patch.object(locator, "locate", side_effect=_locate),
            patch("subprocess.Popen") as mock_popen,
            patch("subprocess.run") as mock_run,
        ):
            window = _build_window(tmp_path, locator)
            try:
                assert window._missing_binary_banner.isHidden() is False
                expected_text = ui_strings.STARTUP_BANNER_MESSAGE_FMT.format(
                    missing=", ".join(missing_bins)
                )
                assert window._missing_binary_label.text() == expected_text
                mock_popen.assert_not_called()
                mock_run.assert_not_called()

                window._dismiss_banner_btn.click()
                assert window._missing_binary_banner.isHidden() is True
            finally:
                window.close()

    def test_banner_hidden_when_both_ffmpeg_and_ffprobe_present(
        self, qapp: QApplication, tmp_path: Path
    ) -> None:
        locator = BinaryLocator(bin_dir=tmp_path / "bin")
        fake_ffmpeg = tmp_path / "bin" / "ffmpeg"
        fake_ffprobe = tmp_path / "bin" / "ffprobe"

        def _locate(name: str) -> Path | None:
            if name == BIN_NAME_FFMPEG:
                return fake_ffmpeg
            if name == BIN_NAME_FFPROBE:
                return fake_ffprobe
            return None

        with (
            patch.object(locator, "locate", side_effect=_locate),
            patch.object(locator, "locate_all", return_value=[]),
        ):
            window = _build_window(tmp_path, locator)
            try:
                assert window._missing_binary_banner.isHidden() is True
            finally:
                window.close()

    def test_banner_opens_dependency_doctor_and_hides_after_binaries_resolved(
        self, qapp: QApplication, tmp_path: Path
    ) -> None:
        locator = BinaryLocator(bin_dir=tmp_path / "bin")
        state = {"installed": False}

        def _locate(name: str) -> Path | None:
            if state["installed"] and name in {BIN_NAME_FFMPEG, BIN_NAME_FFPROBE}:
                return tmp_path / "bin" / name
            return None

        with patch.object(locator, "locate", side_effect=_locate):
            window = _build_window(tmp_path, locator)
            try:
                assert window._missing_binary_banner.isHidden() is False

                fake_dialog = create_autospec(DependencyDoctorDialog, instance=True)
                fake_doctor_view = create_autospec(DependencyDoctorView, instance=True)
                fake_doctor_view.log_requested = MagicMock(
                    spec=["connect", "disconnect", "emit"]
                )
                fake_dialog.doctor_view = fake_doctor_view

                def _fake_exec() -> int:
                    state["installed"] = True
                    return 0

                fake_dialog.exec.side_effect = _fake_exec

                with patch(
                    "src.ui.main_window.DependencyDoctorDialog",
                    return_value=fake_dialog,
                ) as mock_dialog_cls:
                    window._open_doctor_banner_btn.click()

                mock_dialog_cls.assert_called_once()
                fake_doctor_view.start_diagnostics.assert_called_once()
                fake_dialog.exec.assert_called_once()
                assert window._missing_binary_banner.isHidden() is True
            finally:
                window.close()
