"""Unit tests for worker thread lifecycle teardown in HarvesterView and DependencyDoctorView."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from src.core.config.models import (
    AppSettings,
    BrowserCookieSource,
    DependencyState,
    DependencyStatus,
    HarvestTaskStatus,
    WorkspacePaths,
)
from src.core.database.catalog_repository import CatalogRepository
from src.core.database.connection import DatabaseManager
from src.core.database.harvest_repository import HarvestRepository
from src.core.database.settings_repository import SettingsRepository
from src.core.fingerprinter.builder import FingerprintBuilderService
from src.core.harvester.audio_splitter import AudioSplitterService
from src.core.harvester.service import HarvesterService, HarvestRunSummary
from src.core.harvester.web_crawler import WebDirectoryCrawler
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


def test_harvester_view_queue_management_and_split_settings(
    qapp: QApplication, memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify UI controls add, select/remove, clear completed tasks, and persist clamped split settings."""
    harvest_repo = HarvestRepository(memory_db)
    settings_repo = SettingsRepository(memory_db, base_dir=tmp_path)
    paths = WorkspacePaths.default(tmp_path)
    paths.ensure_directories()
    settings_repo.save(AppSettings(paths=paths))

    service = HarvesterService(
        harvest_repo=harvest_repo,
        catalog_repo=CatalogRepository(memory_db),
        settings_repo=settings_repo,
        splitter=MagicMock(spec=AudioSplitterService),
        builder=MagicMock(spec=FingerprintBuilderService),
        crawler=MagicMock(spec=WebDirectoryCrawler),
    )

    view = HarvesterView(harvester_service=service, settings_repo=settings_repo)

    # 1. Add links via UI input + Add button
    view._url_input.setText("https://archive.org/details/alpha https://example.com/audio/")
    view._add_btn.click()
    assert view._url_input.text() == ""
    assert view._queue_table.rowCount() == 2

    # 2. Remove first row via selection + Remove Selected button
    view._queue_table.selectRow(0)
    view._remove_btn.click()
    assert view._queue_table.rowCount() == 1

    # 3. Mark remaining task COMPLETED in DB, add another PENDING, then Clear Completed
    remaining = service.list_queue()[0]
    harvest_repo.update_task_status(remaining.id, HarvestTaskStatus.COMPLETED)
    service.add_links(["https://archive.org/details/beta"])
    view.refresh_queue_table()
    assert view._queue_table.rowCount() == 2

    view._clear_done_btn.click()
    assert view._queue_table.rowCount() == 1
    assert "beta" in view._queue_table.item(0, 1).text()

    # 4. Split settings controls & invariant clamping (segment <= threshold)
    view._cookie_combo.setCurrentText(BrowserCookieSource.CHROME.value)
    view._split_cb.setChecked(False)
    assert not view._threshold_spin.isEnabled()
    assert not view._segment_spin.isEnabled()

    view._split_cb.setChecked(True)
    view._threshold_spin.setValue(300)
    view._segment_spin.setValue(450)
    assert view._threshold_spin.value() == 450

    view._threshold_spin.setValue(200)
    assert view._segment_spin.value() == 200

    persisted = settings_repo.load()
    assert persisted.cookies_browser == BrowserCookieSource.CHROME
    assert persisted.split_long_audio is True
    assert persisted.split_threshold_seconds == 200
    assert persisted.split_segment_seconds == 200
