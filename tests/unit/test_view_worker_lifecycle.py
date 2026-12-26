"""Unit tests for worker thread lifecycle teardown in HarvesterView and DependencyDoctorView."""
from __future__ import annotations

import threading
import weakref
from pathlib import Path
from unittest.mock import MagicMock, create_autospec, patch

import pytest
from PySide6.QtWidgets import QApplication

from src.core.config.constants import (
    BIN_NAME_FFMPEG,
    BIN_NAME_FFPROBE,
    BIN_NAME_FPCALC,
    DEP_KEY_FFMPEG,
    DEP_KEY_FFPROBE,
    DEP_KEY_FPCALC,
)
from src.core.config.models import (
    AppSettings,
    DependencyState,
    DependencyStatus,
    PklzCatalogEntry,
    WorkspacePaths,
)
from src.core.database.settings_repository import SettingsRepository
from src.core.harvester.service import (
    HarvesterCallbacks,
    HarvesterService,
    HarvestRunSummary,
)
from src.core.process.binary_locator import BinaryLocator
from src.core.process.dependency_doctor import DependencyDoctorService
from src.core.process.runner import ProcessResult, SilentProcessRunner
from src.ui.views.dependency_doctor_view import (
    DependencyDoctorDialog,
    DependencyDoctorView,
)
from src.ui.views.harvester_view import HarvesterView
from tests.helpers.qt_helpers import wait_for_signal, wait_for_thread_completion


def test_harvester_view_teardown_disables_controls_mid_run_and_restores_after(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify clicking start disables queue launch during run and restores enabled state on completion."""
    started = threading.Event()
    release = threading.Event()

    def _gated_run(*_args: object, **_kwargs: object) -> HarvestRunSummary:
        started.set()
        release.wait(timeout=2.0)
        return HarvestRunSummary(
            tasks_completed=0,
            tasks_skipped=0,
            tasks_failed=0,
            pklz_files_created=(),
            was_stopped=False,
        )

    mock_service = MagicMock(spec=HarvesterService)
    mock_service.list_queue.return_value = []
    mock_service.run_queue.side_effect = _gated_run
    mock_settings_repo = MagicMock(spec=SettingsRepository)
    mock_settings_repo.load.return_value = AppSettings(paths=WorkspacePaths.default(tmp_path))

    view = HarvesterView(harvester_service=mock_service, settings_repo=mock_settings_repo)
    try:
        assert view._start_queue_btn.isEnabled() is True

        view._start_queue_btn.click()
        assert started.wait(timeout=2.0)
        assert view._start_queue_btn.isEnabled() is False

        release.set()
        wait_for_thread_completion(view)

        assert view._worker is None
        assert view._worker_thread is None
        assert view._start_queue_btn.isEnabled() is True
    finally:
        release.set()
        view.shutdown_worker()


def test_harvester_view_consecutive_queue_runs_do_not_crash(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify running start_queue_harvest twice consecutively does not raise RuntimeError on deleted QThread."""
    mock_service = MagicMock(spec=HarvesterService)
    mock_service.list_queue.return_value = []
    mock_service.run_queue.return_value = HarvestRunSummary(
        tasks_completed=1,
        tasks_skipped=0,
        tasks_failed=0,
        pklz_files_created=(),
        was_stopped=False,
    )
    mock_settings_repo = MagicMock(spec=SettingsRepository)
    mock_settings_repo.load.return_value = AppSettings(paths=WorkspacePaths.default(tmp_path))

    view = HarvesterView(harvester_service=mock_service, settings_repo=mock_settings_repo)
    try:
        view._start_queue_btn.click()
        wait_for_thread_completion(view)

        assert view._worker_thread is None
        assert view._worker is None
        assert mock_service.run_queue.call_count == 1

        view._start_queue_btn.click()
        wait_for_thread_completion(view)

        assert view._worker_thread is None
        assert view._worker is None
        assert mock_service.run_queue.call_count == 2
    finally:
        view.shutdown_worker()


def test_harvester_view_consecutive_disk_builds_do_not_crash(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify running start_disk_build twice consecutively cleans up QThread references cleanly."""
    mock_service = MagicMock(spec=HarvesterService)
    mock_service.list_queue.return_value = []
    mock_service.run_local_disk_folder.return_value = []
    mock_settings_repo = MagicMock(spec=SettingsRepository)
    mock_settings_repo.load.return_value = AppSettings(paths=WorkspacePaths.default(tmp_path))

    view = HarvesterView(harvester_service=mock_service, settings_repo=mock_settings_repo)
    try:
        view._disk_folder_edit.setText(str(tmp_path))
        view._disk_prefix_edit.setText("test_batch")

        view.start_disk_build()
        wait_for_thread_completion(view)

        assert view._worker_thread is None
        assert view._worker is None
        assert mock_service.run_local_disk_folder.call_count == 1

        view.start_disk_build()
        wait_for_thread_completion(view)

        assert view._worker_thread is None
        assert view._worker is None
        assert mock_service.run_local_disk_folder.call_count == 2
    finally:
        view.shutdown_worker()


def test_dependency_doctor_view_consecutive_diagnostics_do_not_crash(
    qapp: QApplication,
) -> None:
    """Verify DependencyDoctorView resets _worker_thread on completion and supports re-entrant runs."""
    ok_status = DependencyStatus(name="mock", state=DependencyState.OK)
    mock_doctor_service = MagicMock(spec=DependencyDoctorService)
    mock_doctor_service.check_binary.return_value = ok_status
    mock_doctor_service.check_audfprint.return_value = ok_status
    mock_doctor_service.check_python_packages.return_value = ok_status

    view = DependencyDoctorView(doctor_service=mock_doctor_service)
    try:
        assert not view._is_worker_running()

        view.start_diagnostics()
        wait_for_thread_completion(view)

        assert view._worker_thread is None
        assert view._worker is None
        assert mock_doctor_service.check_audfprint.call_count == 1

        view.start_diagnostics()
        wait_for_thread_completion(view)

        assert view._worker_thread is None
        assert view._worker is None
        assert mock_doctor_service.check_audfprint.call_count == 2
    finally:
        view.shutdown_worker()


@pytest.mark.parametrize("view_kind", ["doctor", "harvester"])
def test_view_keeps_worker_alive_until_qthread_wait_completes(
    qapp: QApplication,
    tmp_path: Path,
    view_kind: str,
) -> None:
    """Verify worker object is not released before QThread.wait() finishes during teardown."""
    release_worker = threading.Event()

    if view_kind == "doctor":
        ok_status = DependencyStatus(name="mock", state=DependencyState.OK)

        def _gated_check(*_args: object, **_kwargs: object) -> DependencyStatus:
            release_worker.wait(timeout=2.0)
            return ok_status

        mock_doctor_service = MagicMock(spec=DependencyDoctorService)
        mock_doctor_service.check_binary.side_effect = _gated_check
        mock_doctor_service.check_audfprint.return_value = ok_status
        mock_doctor_service.check_python_packages.return_value = ok_status

        view: DependencyDoctorView | HarvesterView = DependencyDoctorView(
            doctor_service=mock_doctor_service
        )
        view.start_diagnostics()
    else:
        summary = HarvestRunSummary(
            tasks_completed=0,
            tasks_skipped=0,
            tasks_failed=0,
            pklz_files_created=(),
            was_stopped=False,
        )

        def _gated_run(*_args: object, **_kwargs: object) -> HarvestRunSummary:
            release_worker.wait(timeout=2.0)
            return summary

        mock_service = MagicMock(spec=HarvesterService)
        mock_service.list_queue.return_value = []
        mock_service.run_queue.side_effect = _gated_run
        mock_settings_repo = MagicMock(spec=SettingsRepository)
        mock_settings_repo.load.return_value = AppSettings(
            paths=WorkspacePaths.default(tmp_path)
        )

        view = HarvesterView(
            harvester_service=mock_service, settings_repo=mock_settings_repo
        )
        view._start_queue_btn.click()

    try:
        thread = view._worker_thread
        worker = view._worker
        assert thread is not None
        assert worker is not None
        worker_ref = weakref.ref(worker)
        del worker

        worker_alive_on_wait: list[bool] = []
        original_wait = thread.wait

        def _spy_wait(timeout_ms: int = -1) -> bool:
            worker_alive_on_wait.append(worker_ref() is not None)
            return original_wait(timeout_ms)

        with patch.object(thread, "wait", side_effect=_spy_wait):
            release_worker.set()
            wait_for_thread_completion(view)

        assert worker_alive_on_wait
        assert worker_alive_on_wait[0] is True
        assert view._worker is None
        assert view._worker_thread is None
    finally:
        release_worker.set()
        view.shutdown_worker()


def test_dependency_doctor_modal_diagnostics_reports_concrete_states(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    """DoctorWorker modal diagnostics surface concrete OK, BROKEN, and MISSING states."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_ffmpeg = bin_dir / BIN_NAME_FFMPEG
    fake_ffprobe = bin_dir / BIN_NAME_FFPROBE
    fake_ffmpeg.write_text("#!/bin/sh\n", encoding="utf-8")
    fake_ffprobe.write_text("#!/bin/sh\n", encoding="utf-8")

    fake_locator = create_autospec(BinaryLocator, instance=True)
    fake_locator.locate.side_effect = lambda name: {
        BIN_NAME_FFMPEG: fake_ffmpeg,
        BIN_NAME_FFPROBE: fake_ffprobe,
        BIN_NAME_FPCALC: None,
    }.get(name)

    fake_runner = create_autospec(SilentProcessRunner, instance=True)

    def _fake_run(cmd: list[str], timeout: float = 10.0, **_kwargs: object) -> ProcessResult:
        if str(fake_ffmpeg) in cmd[0]:
            return ProcessResult(
                returncode=0,
                stdout="ffmpeg version 7.1\nrubberband",
                stderr="",
                command=tuple(cmd),
            )
        return ProcessResult(
            returncode=1,
            stdout="",
            stderr="shared library missing",
            command=tuple(cmd),
        )

    fake_runner.run.side_effect = _fake_run
    doctor_service = DependencyDoctorService(
        binary_locator=fake_locator,
        process_runner=fake_runner,
    )

    dialog = DependencyDoctorDialog(doctor_service)
    try:
        doctor_view = dialog.doctor_view
        doctor_view.start_diagnostics()

        assert doctor_view._worker_thread is not None
        assert wait_for_signal(doctor_view._worker_thread.finished, timeout_ms=5000) is True
        qapp.sendPostedEvents()
        qapp.processEvents()

        assert doctor_view._last_results[DEP_KEY_FFMPEG].state is DependencyState.OK
        assert doctor_view._last_results[DEP_KEY_FFPROBE].state is DependencyState.BROKEN
        assert doctor_view._last_results[DEP_KEY_FPCALC].state is DependencyState.MISSING
    finally:
        dialog.close()


@pytest.mark.parametrize("mode", ["queue", "disk"])
def test_harvester_view_forwards_catalog_entry_indexed_in_queue_and_disk_modes(
    qapp: QApplication,
    tmp_path: Path,
    mode: str,
) -> None:
    """Verify HarvesterView forwards HarvesterWorker.catalog_entry_added to catalog_entry_indexed."""
    entry = PklzCatalogEntry(
        id=1,
        file_path=tmp_path / "harvested_batch_001.pklz",
        file_name="harvested_batch_001.pklz",
        prefix_label="harvested",
        batch_index=1,
        track_count=4,
        total_hashes=120,
        file_size_bytes=2048,
        sha256_hash="abc123",
    )

    def _run_queue(*_args: object, callbacks: HarvesterCallbacks | None = None) -> HarvestRunSummary:
        if callbacks is not None and callbacks.on_catalog_entry_added is not None:
            callbacks.on_catalog_entry_added(entry)
        return HarvestRunSummary(
            tasks_completed=1,
            tasks_skipped=0,
            tasks_failed=0,
            pklz_files_created=(entry.file_path,),
            was_stopped=False,
        )

    def _run_disk(
        *_args: object,
        callbacks: HarvesterCallbacks | None = None,
        **_kwargs: object,
    ) -> list[object]:
        if callbacks is not None and callbacks.on_catalog_entry_added is not None:
            callbacks.on_catalog_entry_added(entry)
        return []

    mock_service = MagicMock(spec=HarvesterService)
    mock_service.list_queue.return_value = []
    mock_service.run_queue.side_effect = _run_queue
    mock_service.run_local_disk_folder.side_effect = _run_disk

    mock_settings_repo = MagicMock(spec=SettingsRepository)
    mock_settings_repo.load.return_value = AppSettings(
        paths=WorkspacePaths.default(tmp_path)
    )

    view = HarvesterView(harvester_service=mock_service, settings_repo=mock_settings_repo)
    received: list[PklzCatalogEntry] = []
    view.catalog_entry_indexed.connect(received.append)

    try:
        if mode == "queue":
            view.start_queue_harvest()
        else:
            view._disk_folder_edit.setText(str(tmp_path))
            view._disk_prefix_edit.setText("harvested")
            view.start_disk_build()

        wait_for_thread_completion(view)
        qapp.sendPostedEvents()
        qapp.processEvents()

        assert received == [entry]
    finally:
        view.shutdown_worker()


def test_harvester_view_shutdown_worker_disconnects_catalog_entry_indexed(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    """Verify HarvesterView.shutdown_worker disconnects worker.catalog_entry_added before teardown finishes."""
    started = threading.Event()
    release = threading.Event()
    late_entry = PklzCatalogEntry(
        id=2,
        file_path=tmp_path / "late_batch.pklz",
        file_name="late_batch.pklz",
        prefix_label="late",
        batch_index=1,
        track_count=1,
        total_hashes=10,
        file_size_bytes=128,
        sha256_hash="late",
    )

    def _gated_run(
        *_args: object,
        callbacks: HarvesterCallbacks | None = None,
    ) -> HarvestRunSummary:
        started.set()
        release.wait(timeout=2.0)
        # Emit after shutdown_worker has disconnected signals but while worker is still exiting.
        if callbacks is not None and callbacks.on_catalog_entry_added is not None:
            callbacks.on_catalog_entry_added(late_entry)
        return HarvestRunSummary(
            tasks_completed=0,
            tasks_skipped=0,
            tasks_failed=0,
            pklz_files_created=(),
            was_stopped=True,
        )

    mock_service = MagicMock(spec=HarvesterService)
    mock_service.list_queue.return_value = []
    mock_service.run_queue.side_effect = _gated_run

    mock_settings_repo = MagicMock(spec=SettingsRepository)
    mock_settings_repo.load.return_value = AppSettings(
        paths=WorkspacePaths.default(tmp_path)
    )

    view = HarvesterView(harvester_service=mock_service, settings_repo=mock_settings_repo)
    received: list[object] = []
    view.catalog_entry_indexed.connect(received.append)

    try:
        view.start_queue_harvest()
        assert started.wait(timeout=2.0)
        thread = view._worker_thread
        assert thread is not None

        original_wait = thread.wait

        def _release_during_wait(timeout_ms: int = -1) -> bool:
            release.set()
            return original_wait(timeout_ms)

        with patch.object(thread, "wait", side_effect=_release_during_wait):
            assert view.shutdown_worker() is True

        qapp.sendPostedEvents()
        qapp.processEvents()

        assert received == []
        assert view._worker is None
        assert view._worker_thread is None
    finally:
        release.set()
        view.shutdown_worker()


def test_dependency_doctor_provision_handoff_defers_recheck_until_teardown_and_ignores_stale_sender(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    """Verify provision_completed defers start_diagnostics until teardown and stale thread.finished cannot hijack slot."""
    ok_status = DependencyStatus(name="mock", state=DependencyState.OK)
    diag_started = threading.Event()
    diag_release = threading.Event()

    def _gated_check(*_args: object, **_kwargs: object) -> DependencyStatus:
        diag_started.set()
        diag_release.wait(timeout=3.0)
        return ok_status

    mock_doctor_service = MagicMock(spec=DependencyDoctorService)
    mock_doctor_service.provision_verified_binaries.return_value = [tmp_path / "ffmpeg"]
    mock_doctor_service.check_binary.side_effect = _gated_check
    mock_doctor_service.check_audfprint.return_value = ok_status
    mock_doctor_service.check_python_packages.return_value = ok_status

    view = DependencyDoctorView(doctor_service=mock_doctor_service)
    # Ensure download button/path is enabled even on platforms without automatic download
    view._download_supported = True
    try:
        events: list[str] = []
        original_start_diag = view.start_diagnostics

        def _spy_start_diag() -> None:
            # Must only be invoked AFTER teardown has cleared the previous thread slot
            assert view._worker_thread is None
            events.append("start_diagnostics")
            original_start_diag()

        with patch.object(view, "start_diagnostics", side_effect=_spy_start_diag):
            view.start_verified_download()
            download_thread = view._worker_thread
            assert download_thread is not None

            # DirectConnection to thread.quit exits download_thread before main-thread event pumping.
            assert download_thread.wait(2000) is True
            assert download_thread.isRunning() is False

            # Pump queued provision_completed(True, ...) followed by download_thread.finished.
            # provision_completed must defer start_diagnostics until _on_worker_teardown clears the slot.
            qapp.sendPostedEvents()
            qapp.processEvents()

        assert events == ["start_diagnostics"]
        diag_thread = view._worker_thread
        assert diag_thread is not None
        assert diag_thread is not download_thread
        assert diag_started.wait(timeout=2.0)

        # A stale QThread finishing must NOT clear or tear down the active diagnostics slot
        from PySide6.QtCore import QThread

        stale_thread = QThread()
        stale_thread.finished.connect(view._on_worker_teardown)
        stale_thread.start()
        stale_thread.quit()
        assert stale_thread.wait(2000) is True
        qapp.sendPostedEvents()
        qapp.processEvents()

        assert view._worker_thread is diag_thread

        diag_release.set()
        wait_for_thread_completion(view)
        assert view._worker_thread is None
        assert view._worker is None
        assert mock_doctor_service.check_audfprint.call_count == 1
    finally:
        diag_release.set()
        view.shutdown_worker()
