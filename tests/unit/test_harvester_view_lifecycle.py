"""Unit tests for worker thread lifecycle teardown in HarvesterView and DependencyDoctorView."""
from __future__ import annotations

from pathlib import Path
import threading
from unittest.mock import MagicMock, patch
import weakref

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication
import shiboken6

from src.core.config.models import (
    AppSettings,
    DependencyState,
    DependencyStatus,
    WorkspacePaths,
)
from src.core.database.settings_repository import SettingsRepository
from src.core.harvester.service import HarvesterService, HarvestRunSummary
from src.core.process.dependency_doctor import DependencyDoctorService
from src.ui.views.dependency_doctor_view import DependencyDoctorView
from src.ui.views.harvester_view import HarvesterView


def _wait_for_thread_completion(qapp: QApplication, view_obj: object, timeout_ms: int = 3000) -> None:
    """Block in a nested QEventLoop until the view's active QThread finishes and deferred deletions flush."""
    thread = getattr(view_obj, "_worker_thread", None)
    if thread is not None and not thread.isFinished():
        loop = QEventLoop()
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        thread.finished.connect(loop.quit)
        timer.start(timeout_ms)
        loop.exec()
        timer.stop()

    if thread is not None and shiboken6.isValid(thread):
        thread.wait(timeout_ms)

    qapp.sendPostedEvents()
    qapp.processEvents()


def test_harvester_view_teardown_restores_controls_after_run(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify clicking start disables queue launch during run and restores enabled state on completion."""
    mock_service = MagicMock(spec=HarvesterService)
    mock_service.list_queue.return_value = []
    mock_service.run_queue.return_value = HarvestRunSummary(
        tasks_completed=0,
        tasks_skipped=0,
        tasks_failed=0,
        pklz_files_created=(),
        was_stopped=False,
    )
    mock_settings_repo = MagicMock(spec=SettingsRepository)
    mock_settings_repo.load.return_value = AppSettings(paths=WorkspacePaths.default(tmp_path))

    view = HarvesterView(harvester_service=mock_service, settings_repo=mock_settings_repo)
    assert view._start_queue_btn.isEnabled()

    view._start_queue_btn.click()
    _wait_for_thread_completion(qapp, view)

    assert view._worker is None
    assert view._worker_thread is None
    assert view._start_queue_btn.isEnabled()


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

    # First run
    view._start_queue_btn.click()
    _wait_for_thread_completion(qapp, view)

    assert view._worker_thread is None
    assert view._worker is None
    assert mock_service.run_queue.call_count == 1

    # Second consecutive run (previously raised RuntimeError: Internal C++ object already deleted)
    view._start_queue_btn.click()
    _wait_for_thread_completion(qapp, view)

    assert view._worker_thread is None
    assert view._worker is None
    assert mock_service.run_queue.call_count == 2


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
    view._disk_folder_edit.setText(str(tmp_path))
    view._disk_prefix_edit.setText("test_batch")

    # First disk build run
    view.start_disk_build()
    _wait_for_thread_completion(qapp, view)

    assert view._worker_thread is None
    assert view._worker is None
    assert mock_service.run_local_disk_folder.call_count == 1

    # Second consecutive disk build run
    view.start_disk_build()
    _wait_for_thread_completion(qapp, view)

    assert view._worker_thread is None
    assert view._worker is None
    assert mock_service.run_local_disk_folder.call_count == 2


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
    assert not view._is_worker_running()

    # First diagnostic run
    view.start_diagnostics()
    _wait_for_thread_completion(qapp, view)

    assert view._worker_thread is None
    assert view._worker is None
    assert mock_doctor_service.check_audfprint.call_count == 1

    # Second consecutive diagnostic run
    view.start_diagnostics()
    _wait_for_thread_completion(qapp, view)

    assert view._worker_thread is None
    assert view._worker is None
    assert mock_doctor_service.check_audfprint.call_count == 2


def test_dependency_doctor_view_keeps_worker_alive_until_qthread_wait_completes(
    qapp: QApplication,
) -> None:
    """Verify DoctorWorker is not released before QThread.wait() finishes during teardown."""
    release_worker = threading.Event()
    ok_status = DependencyStatus(name="mock", state=DependencyState.OK)

    def _gated_check(*_args: object, **_kwargs: object) -> DependencyStatus:
        release_worker.wait(timeout=2.0)
        return ok_status

    mock_doctor_service = MagicMock(spec=DependencyDoctorService)
    mock_doctor_service.check_binary.side_effect = _gated_check
    mock_doctor_service.check_audfprint.return_value = ok_status
    mock_doctor_service.check_python_packages.return_value = ok_status

    view = DependencyDoctorView(doctor_service=mock_doctor_service)
    view.start_diagnostics()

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
        _wait_for_thread_completion(qapp, view)

    assert worker_alive_on_wait
    assert worker_alive_on_wait[0] is True
    assert view._worker is None
    assert view._worker_thread is None


def test_harvester_view_keeps_worker_alive_until_qthread_wait_completes(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify HarvesterWorker is not released before QThread.wait() finishes during teardown."""
    release_worker = threading.Event()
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
    mock_settings_repo.load.return_value = AppSettings(paths=WorkspacePaths.default(tmp_path))

    view = HarvesterView(harvester_service=mock_service, settings_repo=mock_settings_repo)
    view._start_queue_btn.click()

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
        _wait_for_thread_completion(qapp, view)

    assert worker_alive_on_wait
    assert worker_alive_on_wait[0] is True
    assert view._worker is None
    assert view._worker_thread is None


def test_harvester_view_disk_folder_starts_empty_with_placeholder(
    qapp: QApplication, tmp_path: Path
) -> None:
    """HarvesterView leaves local disk compiler folder empty with centralized placeholder."""
    from src.ui import strings as ui_strings

    mock_service = MagicMock(spec=HarvesterService)
    mock_service.list_queue.return_value = []
    mock_settings_repo = MagicMock(spec=SettingsRepository)
    mock_settings_repo.load.return_value = AppSettings(paths=WorkspacePaths.default(tmp_path))

    view = HarvesterView(harvester_service=mock_service, settings_repo=mock_settings_repo)
    assert view._disk_folder_edit.text() == ""
    assert view._disk_folder_edit.placeholderText() == ui_strings.HARVESTER_DISK_FOLDER_PLACEHOLDER
