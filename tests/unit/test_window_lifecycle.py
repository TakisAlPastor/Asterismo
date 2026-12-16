"""Unit tests for MainWindow/DependencyDoctorDialog bounded QThread shutdown and runner isolation."""
from __future__ import annotations

import gc
import threading
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, create_autospec, patch

import pytest
from PySide6.QtCore import QObject, QThread, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication

import src.main as main_module
from src.core.config import WORKER_SHUTDOWN_TIMEOUT_MS
from src.core.config.models import AppSettings, SecretCredentials, WorkspacePaths
from src.core.config.secrets_store import SecretsStore
from src.core.database.candidate_repository import CandidateRepository
from src.core.database.catalog_repository import CatalogRepository
from src.core.database.settings_repository import SettingsRepository
from src.core.matcher.candidate_reconciler import CandidateReconciler
from src.core.matcher.local_matcher import LocalMatcherService
from src.core.process.binary_locator import BinaryLocator
from src.core.process.dependency_doctor import DependencyDoctorService
from src.core.process.runner import SilentProcessRunner
from src.ui.main_window import MainWindow
from src.ui.views.dependency_doctor_view import DependencyDoctorDialog
from src.ui.workers.lifecycle import _DETACHED_THREADS, is_thread_running, shutdown_qthread


class _BlockingWorker(QObject):
    """Test worker blocking on an event to simulate cooperative or unresponsive QThreads."""

    ping = Signal(str)
    finished = Signal()

    def __init__(self, release_event: threading.Event) -> None:
        super().__init__()
        self._release_event = release_event
        self.started_event = threading.Event()

    def run(self) -> None:
        self.started_event.set()
        self._release_event.wait(timeout=5.0)
        self.ping.emit("done")
        self.finished.emit()


def test_bootstrap_assigns_isolated_process_runner_to_dependency_doctor(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify _bootstrap_with_resources gives DependencyDoctorService a dedicated SilentProcessRunner."""
    app, window, db_manager = main_module._bootstrap_with_resources(base_dir=tmp_path)
    try:
        assert window._doctor_service.process_runner is not window._process_runner
        assert window._doctor_service.binary_locator is window._binary_locator
    finally:
        window.close()
        db_manager.close()


def test_main_window_on_settings_saved_updates_shared_binary_locator_bin_dir(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify MainWindow.on_settings_saved updates both self._binary_locator and distinct doctor locator."""
    settings_repo = create_autospec(SettingsRepository, instance=True)
    settings_repo.load.return_value = AppSettings(paths=WorkspacePaths.default(tmp_path))
    secrets_store = create_autospec(SecretsStore, instance=True)
    secrets_store.load.return_value = SecretCredentials()

    app_locator = BinaryLocator(bin_dir=tmp_path / "old_app_bin")
    doctor_locator = BinaryLocator(bin_dir=tmp_path / "old_doc_bin")
    doctor_service = DependencyDoctorService(
        binary_locator=doctor_locator,
        process_runner=SilentProcessRunner(),
    )
    window = MainWindow(
        base_dir=tmp_path,
        settings_repo=settings_repo,
        secrets_store=secrets_store,
        doctor_service=doctor_service,
        process_runner=SilentProcessRunner(),
        binary_locator=app_locator,
    )
    try:
        new_bin = tmp_path / "new_bin"
        new_settings = AppSettings(
            paths=replace(WorkspacePaths.default(tmp_path), bin_dir=new_bin)
        )
        window.on_settings_saved(new_settings)
        assert app_locator.bin_dir == new_bin.resolve()
        assert doctor_locator.bin_dir == new_bin.resolve()
    finally:
        window.close()


def test_main_window_close_event_orders_cancel_terminate_wait_and_terminates_both_runners(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify MainWindow.closeEvent cancels views before terminate_all() on both runners, then shuts down views."""
    events: list[str] = []

    settings_repo = create_autospec(SettingsRepository, instance=True)
    settings_repo.load.return_value = AppSettings(paths=WorkspacePaths.default(tmp_path))
    secrets_store = create_autospec(SecretsStore, instance=True)
    secrets_store.load.return_value = SecretCredentials()

    app_runner = SilentProcessRunner()
    doctor_runner = SilentProcessRunner()
    doctor_service = DependencyDoctorService(
        binary_locator=BinaryLocator(bin_dir=tmp_path / "bin"),
        process_runner=doctor_runner,
    )

    window = MainWindow(
        base_dir=tmp_path,
        settings_repo=settings_repo,
        secrets_store=secrets_store,
        doctor_service=doctor_service,
        process_runner=app_runner,
    )

    # Attach lightweight view doubles with request_cancel / shutdown_worker hooks
    for attr_name, label in (
        ("_harvester_view", "harvester"),
        ("_catalog_view", "catalog"),
        ("_scanner_view", "scanner"),
    ):
        stub_view = MagicMock()
        stub_view.request_cancel.side_effect = lambda lbl=label: events.append(f"cancel:{lbl}")
        stub_view.shutdown_worker.side_effect = lambda timeout_ms, lbl=label: (
            events.append(f"shutdown:{lbl}:{timeout_ms > 0}") or True
        )
        setattr(window, attr_name, stub_view)

    with (
        patch.object(app_runner, "terminate_all", side_effect=lambda *a, **kw: events.append("term:app")),
        patch.object(doctor_runner, "terminate_all", side_effect=lambda *a, **kw: events.append("term:doctor")),
    ):
        close_ev = QCloseEvent()
        window.closeEvent(close_ev)
        assert close_ev.isAccepted()

    # All cancellations must precede subprocess terminations, which precede shutdown_worker waits
    cancel_indices = [i for i, e in enumerate(events) if e.startswith("cancel:")]
    term_indices = [i for i, e in enumerate(events) if e.startswith("term:")]
    shutdown_indices = [i for i, e in enumerate(events) if e.startswith("shutdown:")]

    assert len(cancel_indices) == 3
    assert len(term_indices) == 2
    assert len(shutdown_indices) == 3
    assert max(cancel_indices) < min(term_indices)
    assert max(term_indices) < min(shutdown_indices)
    assert all(e.endswith(":True") for e in events if e.startswith("shutdown:"))


def test_shutdown_qthread_detaches_unresponsive_thread_without_sigabrt_on_gc(
    qapp: QApplication,
) -> None:
    """Verify unresponsive QThread detaches into _DETACHED_THREADS, disconnects signals, and survives GC."""
    release = threading.Event()
    parent_obj = QObject()
    thread = QThread(parent_obj)
    worker = _BlockingWorker(release)
    worker.moveToThread(thread)

    received: list[str] = []
    thread.started.connect(worker.run)
    worker.ping.connect(received.append)
    worker.finished.connect(thread.quit)

    thread.start()
    assert worker.started_event.wait(timeout=2.0)
    assert is_thread_running(thread) is True

    disconnected = {"called": False}

    def _disconnect() -> None:
        disconnected["called"] = True
        try:
            worker.ping.disconnect(received.append)
        except RuntimeError:
            pass

    stopped = shutdown_qthread(
        thread,
        worker,
        timeout_ms=50,
        disconnect_signals=_disconnect,
    )
    assert stopped is False
    assert disconnected["called"] is True
    assert thread.parent() is None
    assert any(t is thread for t, _ in _DETACHED_THREADS)

    # Deleting parent and forcing GC while thread is still running must NOT abort the process
    del parent_obj
    gc.collect()

    # Now let the thread finish and verify _DETACHED_THREADS cleans itself up
    release.set()
    assert thread.wait(2000) is True
    qapp.sendPostedEvents()
    qapp.processEvents()
    assert not any(t is thread for t, _ in _DETACHED_THREADS)
    assert received == []


def test_shutdown_qthread_and_is_thread_running_handle_none_and_deleted_wrappers(
    qapp: QApplication,
) -> None:
    """Verify lifecycle helpers safely handle None and already-deleted QThread wrappers."""
    assert is_thread_running(None) is False
    assert shutdown_qthread(None, None, timeout_ms=WORKER_SHUTDOWN_TIMEOUT_MS) is True

    thread = QThread()
    thread.deleteLater()
    qapp.sendPostedEvents()
    qapp.processEvents()
    assert is_thread_running(thread) is False
    assert shutdown_qthread(thread, None, timeout_ms=100) is True


def test_dependency_doctor_dialog_shuts_down_idempotently_without_killing_app_runner(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify closing/rejecting DependencyDoctorDialog stops DoctorWorker without touching app_runner."""
    app_runner = SilentProcessRunner()
    doctor_runner = SilentProcessRunner()
    doctor_service = DependencyDoctorService(
        binary_locator=BinaryLocator(bin_dir=tmp_path / "bin"),
        process_runner=doctor_runner,
    )

    gate = threading.Event()
    started = threading.Event()

    def _slow_probe(*args: object, **kwargs: object):
        started.set()
        gate.wait(timeout=3.0)
        from src.core.config.models import DependencyState, DependencyStatus
        return DependencyStatus(name="ffmpeg", state=DependencyState.OK, details="ok")

    dialog = DependencyDoctorDialog(doctor_service=doctor_service)
    with (
        patch.object(app_runner, "terminate_all") as mock_app_term,
        patch.object(doctor_runner, "terminate_all", side_effect=lambda *a, **kw: gate.set()) as mock_doc_term,
        patch.object(doctor_service, "check_binary", side_effect=_slow_probe),
    ):
        dialog.doctor_view.start_diagnostics()
        assert started.wait(timeout=2.0)

        # Reject (Escape) triggers teardown once
        dialog.reject()
        mock_app_term.assert_not_called()
        mock_doc_term.assert_called_once()
        assert dialog.doctor_view._shutting_down is True

        # Subsequent closeEvent is idempotent and does not re-terminate
        close_ev = QCloseEvent()
        dialog.closeEvent(close_ev)
        assert close_ev.isAccepted()
        mock_doc_term.assert_called_once()
        mock_app_term.assert_not_called()


def test_main_window_cross_view_signal_wiring(qapp: QApplication, tmp_path: Path) -> None:
    """Verify MainWindow cross-wires catalog_updated, settings_saved, and tab switching."""
    from src.core.fingerprinter.catalog_service import CatalogService
    from src.ui.views.scanner_view import ScannerView

    settings_repo = create_autospec(SettingsRepository, instance=True)
    settings_repo.load.return_value = AppSettings(
        paths=WorkspacePaths.default(tmp_path)
    )
    secrets_store = create_autospec(SecretsStore, instance=True)
    secrets_store.load.return_value = SecretCredentials()

    catalog_service = create_autospec(CatalogService, instance=True)
    catalog_service.list_catalog.return_value = []
    catalog_service.get_catalog_summary.return_value = {
        "total_databases": 0,
        "total_tracks": 0,
        "total_hashes": 0,
        "total_size_bytes": 0,
    }

    candidate_repo = create_autospec(CandidateRepository, instance=True)
    candidate_repo.list_candidates.return_value = []
    candidate_repo.get_match_counts_by_candidate.return_value = {}
    catalog_repo = create_autospec(CatalogRepository, instance=True)
    catalog_repo.list_entries.return_value = []
    matcher_service = create_autospec(LocalMatcherService, instance=True)
    reconciler = create_autospec(CandidateReconciler, instance=True)

    real_scanner_view = ScannerView(
        candidate_repo=candidate_repo,
        catalog_repo=catalog_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )

    window = MainWindow(
        base_dir=tmp_path,
        settings_repo=settings_repo,
        secrets_store=secrets_store,
        doctor_service=create_autospec(DependencyDoctorService, instance=True),
        process_runner=create_autospec(SilentProcessRunner, instance=True),
        catalog_service=catalog_service,
        scanner_view=real_scanner_view,
    )
    try:
        real_catalog_view = window.catalog_view
        assert real_catalog_view is not None

        # 1. catalog_updated is wired bidirectionally between CatalogView and ScannerView
        catalog_repo.list_entries.reset_mock()
        real_catalog_view.catalog_updated.emit()
        assert catalog_repo.list_entries.called

        catalog_service.list_catalog.reset_mock()
        real_scanner_view.catalog_updated.emit()
        assert catalog_service.list_catalog.called

        # 2. settings_saved ensures built-in source for new db_dir and reloads both views
        catalog_repo.list_entries.reset_mock()
        catalog_service.ensure_builtin_source.reset_mock()
        new_db_dir = tmp_path / "new_db_dir"
        new_settings = AppSettings(
            paths=replace(WorkspacePaths.default(tmp_path), db_dir=new_db_dir)
        )
        window.on_settings_saved(new_settings)

        catalog_service.ensure_builtin_source.assert_called_once_with(new_db_dir)
        assert catalog_repo.list_entries.called

        # 3. Switching tabs away and back to Scanner (row 0) triggers reload
        window._sidebar.setCurrentRow(2)
        catalog_repo.list_entries.reset_mock()
        window._sidebar.setCurrentRow(0)
        assert catalog_repo.list_entries.called

        # 4. Log console starts collapsed by default and toggles cleanly
        assert window.log_console.isHidden() is True
        window.toggle_log_console()
        assert window.log_console.isHidden() is False
        window.toggle_log_console()
        assert window.log_console.isHidden() is True
    finally:
        window.close()


def test_main_window_injects_catalog_service_into_scanner_view(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify MainWindow passes catalog_service when constructing ScannerView internally."""
    from src.core.fingerprinter.catalog_service import CatalogService

    settings_repo = create_autospec(SettingsRepository, instance=True)
    settings_repo.load.return_value = AppSettings(paths=WorkspacePaths.default(tmp_path))
    secrets_store = create_autospec(SecretsStore, instance=True)
    secrets_store.load.return_value = SecretCredentials()

    catalog_service = create_autospec(CatalogService, instance=True)
    catalog_service.list_catalog.return_value = []
    catalog_service.list_sources.return_value = []
    catalog_service.get_catalog_summary.return_value = {
        "total_databases": 0,
        "total_tracks": 0,
        "total_hashes": 0,
        "total_size_bytes": 0,
    }
    candidate_repo = create_autospec(CandidateRepository, instance=True)
    candidate_repo.list_candidates.return_value = []
    candidate_repo.get_match_counts_by_candidate.return_value = {}
    catalog_repo = create_autospec(CatalogRepository, instance=True)
    catalog_repo.list_entries.return_value = []

    window = MainWindow(
        base_dir=tmp_path,
        settings_repo=settings_repo,
        secrets_store=secrets_store,
        doctor_service=create_autospec(DependencyDoctorService, instance=True),
        process_runner=create_autospec(SilentProcessRunner, instance=True),
        catalog_service=catalog_service,
        candidate_repo=candidate_repo,
        catalog_repo=catalog_repo,
        matcher_service=create_autospec(LocalMatcherService, instance=True),
        candidate_reconciler=create_autospec(CandidateReconciler, instance=True),
    )
    try:
        assert window.scanner_view is not None
        assert window.scanner_view._catalog_service is catalog_service
        assert window.scanner_view._btn_add_dbs.isEnabled() is True
    finally:
        window.close()


def test_finalize_finished_qthread_waits_before_delete_later(qapp: QApplication) -> None:
    """Verify finalize_finished_qthread joins the OS thread via wait() before calling deleteLater()."""
    from src.ui.workers.lifecycle import finalize_finished_qthread

    events: list[str] = []
    thread = QThread()

    with (
        patch.object(thread, "wait", side_effect=lambda ms=0: (events.append(f"wait:{ms}"), True)[1]),
        patch.object(thread, "deleteLater", side_effect=lambda: events.append("deleteLater")),
    ):
        assert finalize_finished_qthread(thread, timeout_ms=250) is True

    assert events == ["wait:250", "deleteLater"]

    # If wait() returns False, deleteLater() must NOT be called (avoids ~QThread abort)
    events.clear()
    with (
        patch.object(thread, "wait", side_effect=lambda ms=0: (events.append(f"wait:{ms}"), False)[1]),
        patch.object(thread, "deleteLater", side_effect=lambda: events.append("deleteLater")),
    ):
        assert finalize_finished_qthread(thread, timeout_ms=50) is False

    assert events == ["wait:50"]
    thread.deleteLater()
    qapp.sendPostedEvents()
    qapp.processEvents()


def test_finalize_finished_qthread_retains_worker_on_wait_timeout(qapp: QApplication) -> None:
    """Verify finalize_finished_qthread retains (thread, worker) in _DETACHED_THREADS if wait() times out."""
    from src.ui.workers.lifecycle import finalize_finished_qthread

    thread = QThread()
    worker = QObject()
    entry = (thread, worker)
    try:
        with (
            patch.object(thread, "wait", return_value=False),
            patch.object(thread, "deleteLater") as mock_delete_later,
        ):
            assert finalize_finished_qthread(thread, worker=worker, timeout_ms=50) is False

        assert entry in _DETACHED_THREADS
        mock_delete_later.assert_not_called()
    finally:
        _DETACHED_THREADS.discard(entry)
        worker.deleteLater()
        thread.deleteLater()
        qapp.sendPostedEvents()
        qapp.processEvents()


def test_main_window_close_shuts_down_multi_worker_catalog_and_scanner_views_boundedly(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify MainWindow.closeEvent cancels and shuts down both track-loader and candidate-verify workers within budget."""
    from src.core.config.models import (
        PklzCatalogEntry,
        ScanCandidateRecord,
        ScanCandidateStatus,
    )
    from src.core.fingerprinter.catalog_service import CatalogService
    from src.core.matcher.candidate_reconciler import CandidateVerificationResult
    from src.ui.views.scanner_view import ScannerView

    db_file = tmp_path / "slow_db.pklz"
    db_file.write_bytes(b"PKLZ")

    settings_repo = create_autospec(SettingsRepository, instance=True)
    settings_repo.load.return_value = AppSettings(
        paths=WorkspacePaths.default(tmp_path)
    )
    secrets_store = create_autospec(SecretsStore, instance=True)
    secrets_store.load.return_value = SecretCredentials()

    track_started = threading.Event()
    track_release = threading.Event()
    verify_started = threading.Event()
    verify_release = threading.Event()

    catalog_service = create_autospec(CatalogService, instance=True)
    catalog_service.list_sources.return_value = []
    catalog_service.probe_availability.return_value = {db_file: True}
    catalog_service.list_catalog.return_value = [
        PklzCatalogEntry(
            id=1,
            file_path=db_file,
            file_name=db_file.name,
            prefix_label="slow",
            batch_index=1,
            track_count=1,
            total_hashes=10,
            file_size_bytes=4,
            sha256_hash="sha",
        )
    ]
    catalog_service.get_catalog_summary.return_value = {
        "total_databases": 1,
        "total_tracks": 1,
        "total_hashes": 10,
        "total_size_bytes": 4,
    }
    catalog_service.get_cached_database_track_names.return_value = None

    def _slow_tracks(_path: Path) -> list[str]:
        track_started.set()
        track_release.wait(timeout=3.0)
        return ["T1"]

    catalog_service.get_database_track_names.side_effect = _slow_tracks

    candidate_repo = create_autospec(CandidateRepository, instance=True)
    candidate_repo.list_candidates.return_value = [
        ScanCandidateRecord(
            id=1,
            file_path=tmp_path / "clip.mp3",
            file_name="clip.mp3",
            relative_path="clip.mp3",
            file_size_bytes=100,
            status=ScanCandidateStatus.PENDING,
        )
    ]
    candidate_repo.get_match_counts_by_candidate.return_value = {}
    catalog_repo = create_autospec(CatalogRepository, instance=True)
    catalog_repo.list_entries.return_value = []
    matcher_service = create_autospec(LocalMatcherService, instance=True)

    reconciler = create_autospec(CandidateReconciler, instance=True)

    def _slow_verify(*_args: object, **_kwargs: object) -> CandidateVerificationResult:
        verify_started.set()
        verify_release.wait(timeout=3.0)
        return CandidateVerificationResult(
            checked_candidates=1,
            missing_candidates=0,
            restored_candidates=0,
            total_candidates=1,
        )

    reconciler.verify_existing_candidates.side_effect = _slow_verify

    real_scanner_view = ScannerView(
        candidate_repo=candidate_repo,
        catalog_repo=catalog_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )
    window = MainWindow(
        base_dir=tmp_path,
        settings_repo=settings_repo,
        secrets_store=secrets_store,
        doctor_service=create_autospec(DependencyDoctorService, instance=True),
        process_runner=SilentProcessRunner(),
        catalog_service=catalog_service,
        scanner_view=real_scanner_view,
    )

    try:
        # Trigger track loader in catalog view; scanner verification already started on init
        assert verify_started.wait(timeout=2.0)
        assert window.catalog_view is not None
        item = window.catalog_view._tree_widget.topLevelItem(0)
        window.catalog_view._tree_widget.setCurrentItem(item)
        qapp.processEvents()
        assert track_started.wait(timeout=2.0)

        # Release both workers slightly after close begins so they exit cooperatively
        def _release_soon() -> None:
            time.sleep(0.05)
            track_release.set()
            verify_release.set()

        releaser = threading.Thread(target=_release_soon)
        releaser.start()

        close_ev = QCloseEvent()
        start_t = time.monotonic()
        window.closeEvent(close_ev)
        elapsed_ms = (time.monotonic() - start_t) * 1000.0
        releaser.join(timeout=2.0)

        assert close_ev.isAccepted()
        assert elapsed_ms < WORKER_SHUTDOWN_TIMEOUT_MS
        assert window.catalog_view._shutting_down is True
        assert window.catalog_view._track_thread is None
        assert real_scanner_view._shutting_down is True
        assert real_scanner_view._cand_thread is None
    finally:
        track_release.set()
        verify_release.set()
