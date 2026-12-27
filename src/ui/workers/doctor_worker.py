"""Thread-safe background worker for DependencyDoctor operations."""

from __future__ import annotations

import threading
from collections.abc import Sequence
from PySide6.QtCore import QObject, Signal, Slot

from src.core.config.constants import (
    BIN_NAME_FFMPEG,
    BIN_NAME_FFPROBE,
    BIN_NAME_FPCALC,
    BIN_NAME_WINGET,
    DEP_KEY_AUDFPRINT,
    DEP_KEY_FFMPEG,
    DEP_KEY_FFPROBE,
    DEP_KEY_FPCALC,
    DEP_KEY_JS_RUNTIME,
    DEP_KEY_PYTHON,
    DEP_KEY_WINGET,
)
from src.core.config.models import DependencyStatus
from src.core.process.binary_provisioner import ProvisioningCancelledError
from src.core.process.dependency_doctor import DependencyDoctorService
from src.ui import strings as ui_strings


class DoctorWorker(QObject):
    """Background QObject worker executing diagnostic sweeps and winget provisioning."""

    # Typed Qt 6 signals
    log_emitted = Signal(str)
    check_completed = Signal(dict)
    progress_updated = Signal(int, int, str)
    provision_completed = Signal(bool, str)
    finished = Signal()

    def __init__(
        self,
        doctor_service: DependencyDoctorService,
        download_components: Sequence[str] | None = None,
    ) -> None:
        super().__init__()
        self._doctor = doctor_service
        self._download_components: tuple[str, ...] | None = (
            tuple(download_components) if download_components is not None else None
        )
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        """Request cooperative cancellation of active diagnostics or provisioning."""
        self._cancel_event.set()

    @Slot()
    def run_diagnostics(self) -> None:
        """Perform diagnostic sweep across all dependencies without blocking GUI."""
        try:
            if self._cancel_event.is_set():
                return

            self.log_emitted.emit(
                "Starting Dependency Doctor diagnostic sweep...")

            results: dict[str, DependencyStatus] = {}

            # FFmpeg
            if self._cancel_event.is_set():
                return
            self.log_emitted.emit("Checking FFmpeg binary...")
            results[DEP_KEY_FFMPEG] = self._doctor.check_binary(
                DEP_KEY_FFMPEG, BIN_NAME_FFMPEG, "-version"
            )
            self._log_status(results[DEP_KEY_FFMPEG])

            # FFprobe
            if self._cancel_event.is_set():
                return
            self.log_emitted.emit("Checking FFprobe binary...")
            results[DEP_KEY_FFPROBE] = self._doctor.check_binary(
                DEP_KEY_FFPROBE, BIN_NAME_FFPROBE, "-version"
            )
            self._log_status(results[DEP_KEY_FFPROBE])

            # fpcalc
            if self._cancel_event.is_set():
                return
            self.log_emitted.emit("Checking Chromaprint fpcalc binary...")
            results[DEP_KEY_FPCALC] = self._doctor.check_binary(
                DEP_KEY_FPCALC, BIN_NAME_FPCALC, "-v"
            )
            self._log_status(results[DEP_KEY_FPCALC])

            # JavaScript runtime (YouTube EJS)
            if self._cancel_event.is_set():
                return
            self.log_emitted.emit("Checking JavaScript runtime (YouTube EJS)...")
            results[DEP_KEY_JS_RUNTIME] = self._doctor.check_js_runtime()
            self._log_status(results[DEP_KEY_JS_RUNTIME])

            # audfprint
            if self._cancel_event.is_set():
                return
            self.log_emitted.emit(
                "Verifying vendored audfprint & Asterismo patches...")
            results[DEP_KEY_AUDFPRINT] = self._doctor.check_audfprint()
            self._log_status(results[DEP_KEY_AUDFPRINT])

            # Python & libraries
            if self._cancel_event.is_set():
                return
            self.log_emitted.emit(
                "Checking Python environment and required libraries...")
            results[DEP_KEY_PYTHON] = self._doctor.check_python_packages()
            self._log_status(results[DEP_KEY_PYTHON])

            # winget
            if self._cancel_event.is_set():
                return
            self.log_emitted.emit("Checking Microsoft winget availability...")
            results[DEP_KEY_WINGET] = self._doctor.check_binary(
                DEP_KEY_WINGET, BIN_NAME_WINGET, "--version"
            )
            self._log_status(results[DEP_KEY_WINGET])

            if self._cancel_event.is_set():
                return
            self.log_emitted.emit("Diagnostic sweep complete.")
            self.check_completed.emit(results)
        except Exception as exc:
            if not self._cancel_event.is_set():
                self.log_emitted.emit(f"Error during diagnostic check: {exc}")
        finally:
            self.finished.emit()

    @Slot(str)
    def run_winget_provision(self, package_id: str) -> None:
        """Execute winget silent install for an approved package."""
        try:
            if self._cancel_event.is_set():
                return
            self.log_emitted.emit(
                f"Starting silent installation of {package_id} via winget...")
            result = self._doctor.provision_via_winget(package_id)
            if self._cancel_event.is_set():
                return
            if result.is_success:
                msg = f"Package {package_id} installed successfully via winget."
                self.log_emitted.emit(msg)
                self.provision_completed.emit(True, msg)
            else:
                err_msg = f"Winget returned non-zero code {result.returncode}: {result.stderr.strip()}"
                self.log_emitted.emit(err_msg)
                self.provision_completed.emit(False, err_msg)
        except Exception as exc:
            if not self._cancel_event.is_set():
                err_msg = f"Failed to provision {package_id}: {exc}"
                self.log_emitted.emit(err_msg)
                self.provision_completed.emit(False, err_msg)
        finally:
            self.finished.emit()

    @Slot()
    @Slot(object)
    def run_verified_download(self, components: Sequence[str] | None = None) -> None:
        """Download, verify SHA-256, and atomically install missing external binaries."""
        target_components = (
            self._download_components if components is None else components
        )
        try:
            if self._cancel_event.is_set():
                self.log_emitted.emit(ui_strings.DOCTOR_LOG_DOWNLOAD_CANCELLED)
                self.provision_completed.emit(False, ui_strings.DOCTOR_STATUS_CANCELLED)
                return

            self.log_emitted.emit(ui_strings.DOCTOR_LOG_START_DOWNLOAD)

            def _on_progress(done: int, total: int | None, stage: str) -> None:
                self.progress_updated.emit(done, -1 if total is None else total, stage)

            installed = self._doctor.provision_verified_binaries(
                components=target_components,
                cancel_event=self._cancel_event,
                progress_callback=_on_progress,
                log_callback=self.log_emitted.emit,
            )
            names = ", ".join(p.name for p in installed)
            self.log_emitted.emit(
                ui_strings.DOCTOR_LOG_DOWNLOAD_SUCCESS_FMT.format(message=names)
            )
            self.provision_completed.emit(True, names)
        except ProvisioningCancelledError:
            self.log_emitted.emit(ui_strings.DOCTOR_LOG_DOWNLOAD_CANCELLED)
            self.provision_completed.emit(False, ui_strings.DOCTOR_STATUS_CANCELLED)
        except Exception as exc:
            err_msg = str(exc)
            self.log_emitted.emit(
                ui_strings.DOCTOR_LOG_DOWNLOAD_FAILED_FMT.format(message=err_msg)
            )
            self.provision_completed.emit(False, err_msg)
        finally:
            self.finished.emit()

    def _log_status(self, status: DependencyStatus) -> None:
        """Helper to format and emit clean status messages."""
        path_str = f" [{status.path}]" if status.path else ""
        ver_str = f" ({status.version})" if status.version else ""
        self.log_emitted.emit(
            f"-> {status.name.upper()}: State={status.state.value.upper()}{path_str}{ver_str} - {status.details}"
        )
