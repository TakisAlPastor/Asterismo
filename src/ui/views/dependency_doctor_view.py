"""Dependency Doctor dashboard view and dialog for checking and repairing external tools."""

from __future__ import annotations

import shutil
import sys
from PySide6.QtCore import QThread, QTimer, Signal, Slot
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.core.config.constants import (
    DEP_KEY_FFMPEG,
    DEP_KEY_FFPROBE,
    DEP_KEY_FPCALC,
    DEP_KEY_WINGET,
    WINGET_CHROMAPRINT_PACKAGE_ID,
    WINGET_FFMPEG_PACKAGE_ID,
    WORKER_SHUTDOWN_TIMEOUT_MS,
)
from src.core.config.models import DependencyState, DependencyStatus
from src.core.process.dependency_doctor import DependencyDoctorService
from src.ui import strings as ui_strings
from src.ui.theme import (
    CARD_BORDER_RADIUS,
    DARK_PALETTE,
    FONT_SIZE_SMALL,
    FONT_SIZE_SUBHEADER,
    LAYOUT_MARGIN_STD,
    LAYOUT_SPACING_STD,
)
from src.ui.workers.doctor_worker import DoctorWorker
from src.ui.workers.lifecycle import (
    finalize_finished_qthread,
    is_thread_running,
    shutdown_qthread,
)

BYTES_PER_MEGABYTE = 1024 * 1024
COPY_FEEDBACK_RESET_MS = 1800


def detect_native_install_command(platform_name: str | None = None) -> str:
    """Return a non-privileged copyable package-manager install command for Linux/macOS."""
    plat = platform_name or sys.platform
    if plat == "win32":
        return ""
    if plat == "darwin":
        return ui_strings.DOCTOR_CMD_MACOS_BREW
    if shutil.which("apt") or shutil.which("apt-get"):
        return ui_strings.DOCTOR_CMD_LINUX_APT
    if shutil.which("dnf"):
        return ui_strings.DOCTOR_CMD_LINUX_DNF
    if shutil.which("pacman"):
        return ui_strings.DOCTOR_CMD_LINUX_PACMAN
    return ui_strings.DOCTOR_CMD_LINUX_APT


class DependencyCard(QFrame):
    """Visual card displaying the diagnostic state of an external dependency."""

    def __init__(self, key: str, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.key = key
        self.setProperty("class", "card")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(
            LAYOUT_MARGIN_STD, LAYOUT_MARGIN_STD, LAYOUT_MARGIN_STD, LAYOUT_MARGIN_STD
        )
        layout.setSpacing(6)

        # Header: Name and Status Badge
        top_layout = QHBoxLayout()
        self._title_label = QLabel(title, self)
        self._title_label.setStyleSheet(
            f"font-weight: 600; font-size: {FONT_SIZE_SUBHEADER}px;"
        )
        top_layout.addWidget(self._title_label)
        top_layout.addStretch()

        self._badge = QLabel(ui_strings.DOCTOR_CARD_BADGE_UNKNOWN, self)
        self._badge.setStyleSheet(
            f"background-color: #64748b; color: #ffffff; padding: 2px 8px; "
            f"border-radius: {CARD_BORDER_RADIUS // 2}px; font-weight: bold; font-size: {FONT_SIZE_SMALL}px;"
        )
        top_layout.addWidget(self._badge)
        layout.addLayout(top_layout)

        # Path details
        self._path_label = QLabel(ui_strings.DOCTOR_CARD_PATH_NOT_CHECKED, self)
        self._path_label.setStyleSheet(
            f"color: #94a3b8; font-size: {FONT_SIZE_SMALL}px;"
        )
        layout.addWidget(self._path_label)

        # Version & Info details
        self._version_label = QLabel(ui_strings.DOCTOR_CARD_VERSION_INITIAL, self)
        self._version_label.setStyleSheet(f"font-size: {FONT_SIZE_SMALL}px;")
        layout.addWidget(self._version_label)

        # Status text
        self._details_label = QLabel("", self)
        self._details_label.setWordWrap(True)
        self._details_label.setStyleSheet(
            f"color: #cbd5e1; font-size: {FONT_SIZE_SMALL}px;"
        )
        layout.addWidget(self._details_label)

    def update_status(self, status: DependencyStatus) -> None:
        """Update the card with fresh status data."""
        self._badge.setText(status.state.value.upper())
        if status.state == DependencyState.OK:
            bg_color = DARK_PALETTE.status_ok
        elif status.state == DependencyState.MISSING:
            bg_color = DARK_PALETTE.status_missing
        else:
            bg_color = DARK_PALETTE.status_broken

        self._badge.setStyleSheet(
            f"background-color: {bg_color}; color: #ffffff; padding: 2px 8px; "
            f"border-radius: {CARD_BORDER_RADIUS // 2}px; font-weight: bold; font-size: {FONT_SIZE_SMALL}px;"
        )

        path_text = (
            ui_strings.DOCTOR_CARD_PATH_FMT.format(path=status.path)
            if status.path
            else ui_strings.DOCTOR_CARD_PATH_NONE
        )
        self._path_label.setText(path_text)
        self._version_label.setText(
            ui_strings.DOCTOR_CARD_VERSION_FMT.format(version=status.version or "N/A")
        )
        self._details_label.setText(status.details)


class DependencyDoctorView(QWidget):
    """Focused diagnostic and hybrid provisioning view for external binary tools."""

    log_requested = Signal(str)

    def __init__(
        self,
        doctor_service: DependencyDoctorService,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._doctor_service = doctor_service
        self._worker_thread: QThread | None = None
        self._worker: DoctorWorker | None = None
        self._shutting_down: bool = False
        self._pending_recheck: bool = False
        self._download_supported: bool = (
            self._doctor_service.is_verified_download_supported()
        )
        self._cards: dict[str, DependencyCard] = {}
        self._last_results: dict[str, DependencyStatus] = {}

        self._init_ui()

    def _init_ui(self) -> None:
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(
            LAYOUT_MARGIN_STD, LAYOUT_MARGIN_STD, LAYOUT_MARGIN_STD, LAYOUT_MARGIN_STD
        )
        main_layout.setSpacing(LAYOUT_SPACING_STD)

        # Title & Subtitle
        title_label = QLabel(ui_strings.DOCTOR_VIEW_TITLE, self)
        title_label.setProperty("class", "title")
        main_layout.addWidget(title_label)

        desc_label = QLabel(ui_strings.DOCTOR_VIEW_DESCRIPTION, self)
        desc_label.setWordWrap(True)
        desc_label.setProperty("class", "muted")
        main_layout.addWidget(desc_label)

        # Action Toolbar
        action_layout = QHBoxLayout()
        self._run_check_btn = QPushButton(ui_strings.DOCTOR_BTN_RUN_CHECK, self)
        self._run_check_btn.clicked.connect(self.start_diagnostics)
        action_layout.addWidget(self._run_check_btn)

        self._download_missing_btn = QPushButton(
            ui_strings.DOCTOR_BTN_DOWNLOAD_MISSING, self
        )
        self._download_missing_btn.setProperty("class", "primary")
        self._download_missing_btn.setEnabled(False)
        if not self._download_supported:
            self._download_missing_btn.setToolTip(
                ui_strings.DOCTOR_UNSUPPORTED_PLATFORM_TOOLTIP
            )
        self._download_missing_btn.clicked.connect(self.start_verified_download)
        action_layout.addWidget(self._download_missing_btn)

        self._cancel_download_btn = QPushButton(
            ui_strings.DOCTOR_BTN_CANCEL_DOWNLOAD, self
        )
        self._cancel_download_btn.setVisible(False)
        self._cancel_download_btn.clicked.connect(self.cancel_active_operation)
        action_layout.addWidget(self._cancel_download_btn)

        # Windows winget secondary actions
        is_windows = sys.platform == "win32"
        self._winget_ffmpeg_btn = QPushButton(ui_strings.DOCTOR_BTN_WINGET_FFMPEG, self)
        self._winget_ffmpeg_btn.setEnabled(False)
        self._winget_ffmpeg_btn.setVisible(is_windows)
        self._winget_ffmpeg_btn.clicked.connect(
            lambda: self.start_winget_provision(WINGET_FFMPEG_PACKAGE_ID)
        )
        action_layout.addWidget(self._winget_ffmpeg_btn)

        self._winget_fpcalc_btn = QPushButton(ui_strings.DOCTOR_BTN_WINGET_FPCALC, self)
        self._winget_fpcalc_btn.setEnabled(False)
        self._winget_fpcalc_btn.setVisible(is_windows)
        self._winget_fpcalc_btn.clicked.connect(
            lambda: self.start_winget_provision(WINGET_CHROMAPRINT_PACKAGE_ID)
        )
        action_layout.addWidget(self._winget_fpcalc_btn)

        action_layout.addStretch()
        main_layout.addLayout(action_layout)

        # Progress bar & status feedback
        self._progress_bar = QProgressBar(self)
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setValue(0)
        self._progress_bar.setVisible(False)
        main_layout.addWidget(self._progress_bar)

        self._status_label = QLabel(ui_strings.DOCTOR_STATUS_IDLE, self)
        self._status_label.setWordWrap(True)
        self._status_label.setStyleSheet(
            f"color: #94a3b8; font-size: {FONT_SIZE_SMALL}px;"
        )
        self._status_label.setVisible(False)
        main_layout.addWidget(self._status_label)

        # Copyable non-privileged package-manager command bar (Linux & macOS)
        self._native_cmd_bar = QFrame(self)
        self._native_cmd_bar.setProperty("class", "card")
        native_layout = QHBoxLayout(self._native_cmd_bar)
        native_layout.setContentsMargins(8, 6, 8, 6)
        native_layout.setSpacing(8)

        native_label = QLabel(ui_strings.DOCTOR_NATIVE_INSTALL_LABEL, self._native_cmd_bar)
        native_label.setStyleSheet(f"color: #cbd5e1; font-size: {FONT_SIZE_SMALL}px;")
        native_layout.addWidget(native_label)

        self._native_cmd_edit = QLineEdit(
            detect_native_install_command(), self._native_cmd_bar
        )
        self._native_cmd_edit.setReadOnly(True)
        native_layout.addWidget(self._native_cmd_edit, stretch=1)

        self._copy_cmd_btn = QPushButton(
            ui_strings.DOCTOR_BTN_COPY_COMMAND, self._native_cmd_bar
        )
        self._copy_cmd_btn.clicked.connect(self._copy_native_command)
        native_layout.addWidget(self._copy_cmd_btn)

        self._native_cmd_bar.setVisible(not is_windows)
        main_layout.addWidget(self._native_cmd_bar)

        # Cards Scroll Area
        scroll_area = QScrollArea(self)
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QFrame.Shape.NoFrame)

        container = QWidget()
        grid_layout = QGridLayout(container)
        grid_layout.setSpacing(LAYOUT_SPACING_STD)

        components = [
            (DEP_KEY_FFMPEG, ui_strings.DOCTOR_CARD_FFMPEG_TITLE, 0, 0),
            (DEP_KEY_FFPROBE, ui_strings.DOCTOR_CARD_FFPROBE_TITLE, 0, 1),
            (DEP_KEY_FPCALC, ui_strings.DOCTOR_CARD_FPCALC_TITLE, 1, 0),
        ]

        for key, title, row, col in components:
            card = DependencyCard(key, title, container)
            self._cards[key] = card
            grid_layout.addWidget(card, row, col)

        scroll_area.setWidget(container)
        main_layout.addWidget(scroll_area)

    def _copy_native_command(self) -> None:
        """Copy the suggested system package-manager command to the clipboard."""
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self._native_cmd_edit.text())
        self._copy_cmd_btn.setText(ui_strings.DOCTOR_BTN_COPIED)
        QTimer.singleShot(
            COPY_FEEDBACK_RESET_MS,
            lambda: self._copy_cmd_btn.setText(ui_strings.DOCTOR_BTN_COPY_COMMAND),
        )

    def _missing_components_for_download(self) -> list[str] | None:
        """Compute manifest component names missing from the last diagnostic sweep."""
        if not self._last_results:
            return None
        missing: list[str] = []
        ffmpeg_ok = self._last_results.get(
            DEP_KEY_FFMPEG,
            DependencyStatus(name=DEP_KEY_FFMPEG, state=DependencyState.MISSING),
        ).is_ok
        ffprobe_ok = self._last_results.get(
            DEP_KEY_FFPROBE,
            DependencyStatus(name=DEP_KEY_FFPROBE, state=DependencyState.MISSING),
        ).is_ok
        fpcalc_ok = self._last_results.get(
            DEP_KEY_FPCALC,
            DependencyStatus(name=DEP_KEY_FPCALC, state=DependencyState.MISSING),
        ).is_ok

        if not (ffmpeg_ok and ffprobe_ok):
            missing.append("ffmpeg")
        if not fpcalc_ok:
            missing.append("fpcalc")
        return missing

    def _refresh_action_buttons(self) -> None:
        """Update toolbar button enabled states based on last diagnostic results."""
        if self._is_worker_running():
            self._set_actions_enabled(False)
            return

        self._run_check_btn.setEnabled(True)
        self._cancel_download_btn.setVisible(False)
        self._cancel_download_btn.setEnabled(True)

        missing = self._missing_components_for_download()
        has_missing = missing is None or len(missing) > 0

        if not self._download_supported:
            self._download_missing_btn.setEnabled(False)
            self._download_missing_btn.setToolTip(
                ui_strings.DOCTOR_UNSUPPORTED_PLATFORM_TOOLTIP
            )
        elif not has_missing:
            self._download_missing_btn.setEnabled(False)
            self._download_missing_btn.setToolTip(
                ui_strings.DOCTOR_ALL_BINARIES_PRESENT_TOOLTIP
            )
        else:
            self._download_missing_btn.setEnabled(True)
            self._download_missing_btn.setToolTip("")

        if sys.platform == "win32":
            winget_ok = self._last_results.get(
                DEP_KEY_WINGET,
                DependencyStatus(name=DEP_KEY_WINGET, state=DependencyState.MISSING),
            ).is_ok
            ffmpeg_ok = self._last_results.get(
                DEP_KEY_FFMPEG,
                DependencyStatus(name=DEP_KEY_FFMPEG, state=DependencyState.MISSING),
            ).is_ok
            fpcalc_ok = self._last_results.get(
                DEP_KEY_FPCALC,
                DependencyStatus(name=DEP_KEY_FPCALC, state=DependencyState.MISSING),
            ).is_ok
            self._winget_ffmpeg_btn.setEnabled(winget_ok and not ffmpeg_ok)
            self._winget_fpcalc_btn.setEnabled(winget_ok and not fpcalc_ok)

    def _is_worker_running(self) -> bool:
        """Check if a background worker thread is currently active."""
        return is_thread_running(self._worker_thread)

    def is_worker_running(self) -> bool:
        """Public accessor for checking whether a doctor worker thread is active."""
        return self._is_worker_running()

    def request_cancel(self) -> None:
        """Request cooperative cancellation on the active DoctorWorker if any."""
        if self._worker is not None:
            self._worker.cancel()

    @Slot()
    def cancel_active_operation(self) -> None:
        """User-triggered cancellation of an active download or provisioning job."""
        self._cancel_download_btn.setEnabled(False)
        self._status_label.setText(ui_strings.DOCTOR_LOG_CANCEL_REQUESTED)
        self._status_label.setVisible(True)
        self.log_requested.emit(ui_strings.DOCTOR_LOG_CANCEL_REQUESTED)
        self.request_cancel()

    def shutdown_worker(self, timeout_ms: int = WORKER_SHUTDOWN_TIMEOUT_MS) -> bool:
        """Mark view as shutting down, cancel active DoctorWorker, and wait boundedly."""
        self._shutting_down = True
        self._pending_recheck = False
        self.request_cancel()

        thread = self._worker_thread
        worker = self._worker

        def _disconnect() -> None:
            if worker is not None:
                for sig, slot in (
                    (worker.log_emitted, self.log_requested),
                    (worker.check_completed, self.on_check_completed),
                    (worker.progress_updated, self.on_download_progress),
                    (worker.provision_completed, self.on_provision_completed),
                ):
                    try:
                        sig.disconnect(slot)
                    except RuntimeError:
                        pass
            if thread is not None:
                try:
                    thread.finished.disconnect(self._on_worker_teardown)
                except RuntimeError:
                    pass

        stopped = shutdown_qthread(
            thread,
            worker,
            timeout_ms=timeout_ms,
            disconnect_signals=_disconnect,
        )
        self._worker = None
        self._worker_thread = None
        return stopped

    @Slot()
    def _on_worker_teardown(self) -> None:
        """Reset worker and thread references once execution terminates."""
        thread = self._worker_thread
        self._worker = None
        self._worker_thread = None
        finalize_finished_qthread(thread)
        if not self._shutting_down:
            self._progress_bar.setVisible(False)
            self._cancel_download_btn.setVisible(False)
            if self._pending_recheck:
                self._pending_recheck = False
                self.start_diagnostics()
            else:
                self._refresh_action_buttons()

    @Slot()
    def start_diagnostics(self) -> None:
        """Spawn DoctorWorker in background QThread to run binary diagnostic check."""
        if self._shutting_down or self._is_worker_running():
            return

        self._set_actions_enabled(False)
        self.log_requested.emit(ui_strings.DOCTOR_LOG_START_SWEEP)

        self._worker_thread = QThread(self)
        self._worker = DoctorWorker(self._doctor_service)
        self._worker.moveToThread(self._worker_thread)

        self._worker_thread.started.connect(self._worker.run_diagnostics)
        self._worker.log_emitted.connect(self.log_requested)
        self._worker.check_completed.connect(self.on_check_completed)
        self._worker.finished.connect(self._worker_thread.quit)
        self._worker.finished.connect(self._worker.deleteLater)
        self._worker_thread.finished.connect(self._on_worker_teardown)

        self._worker_thread.start()

    @Slot()
    def start_verified_download(self) -> None:
        """Spawn background DoctorWorker to download and verify missing binaries."""
        if (
            self._shutting_down
            or self._is_worker_running()
            or not self._download_supported
        ):
            return

        components = self._missing_components_for_download()
        if components is not None and len(components) == 0:
            return

        self._set_actions_enabled(False)
        self._cancel_download_btn.setVisible(True)
        self._cancel_download_btn.setEnabled(True)
        self._progress_bar.setRange(0, 0)
        self._progress_bar.setVisible(True)
        self._status_label.setText(ui_strings.DOCTOR_STATUS_PREPARING)
        self._status_label.setVisible(True)

        self._worker_thread = QThread(self)
        worker = DoctorWorker(self._doctor_service, download_components=components)
        self._worker = worker
        worker.moveToThread(self._worker_thread)

        self._worker_thread.started.connect(worker.run_verified_download)
        worker.log_emitted.connect(self.log_requested)
        worker.progress_updated.connect(self.on_download_progress)
        worker.provision_completed.connect(self.on_provision_completed)
        worker.finished.connect(self._worker_thread.quit)
        worker.finished.connect(worker.deleteLater)
        self._worker_thread.finished.connect(self._on_worker_teardown)

        self._worker_thread.start()

    @Slot(str)
    def start_winget_provision(self, package_id: str) -> None:
        """Spawn background worker to provision an approved package via winget."""
        if self._shutting_down or self._is_worker_running():
            return

        self._set_actions_enabled(False)
        self.log_requested.emit(
            ui_strings.DOCTOR_LOG_START_WINGET_FMT.format(package_id=package_id)
        )

        self._worker_thread = QThread(self)
        worker = DoctorWorker(self._doctor_service)
        self._worker = worker
        worker.moveToThread(self._worker_thread)

        self._worker_thread.started.connect(
            lambda w=worker, pkg=package_id: w.run_winget_provision(pkg)
        )
        worker.log_emitted.connect(self.log_requested)
        worker.provision_completed.connect(self.on_provision_completed)
        worker.finished.connect(self._worker_thread.quit)
        worker.finished.connect(worker.deleteLater)
        self._worker_thread.finished.connect(self._on_worker_teardown)

        self._worker_thread.start()

    @Slot(int, int, str)
    def on_download_progress(self, done_bytes: int, total_bytes: int, stage: str) -> None:
        """Update progress bar and stage label during verified binary downloads."""
        if self._shutting_down:
            return
        self._progress_bar.setVisible(True)
        self._status_label.setVisible(True)
        if total_bytes > 0:
            percent = min(100, int((done_bytes * 100) / total_bytes))
            self._progress_bar.setRange(0, 100)
            self._progress_bar.setValue(percent)
            self._status_label.setText(
                ui_strings.DOCTOR_STATUS_PROGRESS_FMT.format(
                    stage=stage,
                    done_mb=done_bytes / BYTES_PER_MEGABYTE,
                    total_mb=total_bytes / BYTES_PER_MEGABYTE,
                )
            )
        else:
            self._progress_bar.setRange(0, 0)
            if done_bytes > 0:
                self._status_label.setText(
                    ui_strings.DOCTOR_STATUS_PROGRESS_INDETERMINATE_FMT.format(
                        stage=stage,
                        done_mb=done_bytes / BYTES_PER_MEGABYTE,
                    )
                )
            else:
                self._status_label.setText(stage)

    @Slot(dict)
    def on_check_completed(self, results: dict[str, DependencyStatus]) -> None:
        """Handle completed diagnostic status results on the main thread."""
        self._last_results = results
        for key, status in results.items():
            if key in self._cards:
                self._cards[key].update_status(status)

        self._refresh_action_buttons()

    @Slot(bool, str)
    def on_provision_completed(self, success: bool, message: str) -> None:
        """Handle completion of verified download or winget provisioning."""
        if self._shutting_down:
            return
        self._progress_bar.setVisible(False)
        self._cancel_download_btn.setVisible(False)
        if success:
            self._status_label.setText(ui_strings.DOCTOR_STATUS_COMPLETE)
            self._status_label.setVisible(True)
            if self._is_worker_running():
                self._pending_recheck = True
            else:
                self.start_diagnostics()
        else:
            if message == ui_strings.DOCTOR_STATUS_CANCELLED:
                self._status_label.setText(ui_strings.DOCTOR_STATUS_CANCELLED)
            else:
                self._status_label.setText(
                    ui_strings.DOCTOR_STATUS_FAILED_FMT.format(message=message)
                )
            self._status_label.setVisible(True)

    def _set_actions_enabled(self, enabled: bool) -> None:
        self._run_check_btn.setEnabled(enabled)
        if not enabled:
            self._download_missing_btn.setEnabled(False)
            self._winget_ffmpeg_btn.setEnabled(False)
            self._winget_fpcalc_btn.setEnabled(False)

    def get_card(self, key: str) -> DependencyCard | None:
        """Card accessor helper for testing."""
        return self._cards.get(key)


class DependencyDoctorDialog(QDialog):
    """Modal dialog wrapper for DependencyDoctorView accessible from Settings."""

    def __init__(
        self,
        doctor_service: DependencyDoctorService,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._doctor_service = doctor_service
        self._shutdown_done = False
        self.setWindowTitle(ui_strings.DOCTOR_DIALOG_TITLE)
        self.resize(780, 520)

        dialog_layout = QVBoxLayout(self)
        dialog_layout.setContentsMargins(0, 0, 0, 0)

        self._view = DependencyDoctorView(doctor_service, self)
        dialog_layout.addWidget(self._view)

    def _shutdown_active_worker(self) -> None:
        """Idempotently cancel and shut down any active doctor worker and doctor subprocesses."""
        if self._shutdown_done:
            return
        self._shutdown_done = True

        was_running = self._view.is_worker_running()
        self._view.request_cancel()
        if was_running:
            self._doctor_service.process_runner.terminate_all()
        self._view.shutdown_worker(WORKER_SHUTDOWN_TIMEOUT_MS)

    def closeEvent(self, event: QCloseEvent) -> None:
        """Ensure active doctor worker is stopped before dialog closes."""
        self._shutdown_active_worker()
        super().closeEvent(event)

    def done(self, result: int) -> None:
        """Ensure active doctor worker is stopped on accept/reject/Escape."""
        self._shutdown_active_worker()
        super().done(result)

    @property
    def doctor_view(self) -> DependencyDoctorView:
        return self._view
