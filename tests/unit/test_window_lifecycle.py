"""Unit tests for MainWindow bounded QThread shutdown, runner isolation, and cross-view wiring."""
from __future__ import annotations

import threading
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, create_autospec, patch

from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication

import src.main as main_module
from src.core.config import WORKER_SHUTDOWN_TIMEOUT_MS
from src.core.config.models import (
    AppSettings,
    PklzCatalogEntry,
    ScanCandidateRecord,
    ScanCandidateStatus,
    SecretCredentials,
    WorkspacePaths,
)
from src.core.config.secrets_store import SecretsStore
from src.core.database.candidate_repository import CandidateRepository
from src.core.database.catalog_repository import CatalogRepository
from src.core.database.settings_repository import SettingsRepository
from src.core.fingerprinter.catalog_service import CatalogService
from src.core.harvester.service import HarvesterService
from src.core.matcher.candidate_reconciler import (
    CandidateReconciler,
    CandidateVerificationResult,
)
from src.core.matcher.local_matcher import LocalMatcherService
from src.core.process.binary_locator import BinaryLocator
from src.core.process.dependency_doctor import DependencyDoctorService
from src.core.process.runner import SilentProcessRunner
from src.ui import strings as ui_strings
from src.ui.main_window import MainWindow
from src.ui.views.scanner_view import ScannerView
from src.ui.workers import lifecycle as worker_lifecycle


def _build_cross_wired_window(
    tmp_path: Path,
    *,
    include_catalog: bool = True,
    include_harvester: bool = False,
) -> tuple[MainWindow, MagicMock, MagicMock, ScannerView]:
    """Construct a MainWindow with autospec catalog/scanner/harvester backends for wiring tests."""
    settings_repo = create_autospec(SettingsRepository, instance=True)
    settings_repo.load.return_value = AppSettings(
        paths=WorkspacePaths.default(tmp_path)
    )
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

    harvester_service = None
    if include_harvester:
        harvester_service = create_autospec(HarvesterService, instance=True)
        harvester_service.list_queue.return_value = []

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
        harvester_service=harvester_service,
        catalog_service=catalog_service if include_catalog else None,
        scanner_view=real_scanner_view,
    )
    return window, catalog_service, catalog_repo, real_scanner_view


def test_bootstrap_assigns_isolated_process_runner_to_dependency_doctor(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify _bootstrap_with_resources gives DependencyDoctorService a dedicated SilentProcessRunner."""
    _app, window, db_manager = main_module._bootstrap_with_resources(base_dir=tmp_path)
    try:
        assert window._doctor_service.process_runner is not window._process_runner
        assert window._doctor_service.binary_locator is window._binary_locator
        # Shared PklzMemoryCoordinator is injected across builder, catalog, and matcher services
        coord = window._catalog_service.memory_coordinator
        assert window._matcher_service.memory_coordinator is coord
        assert window._harvester_service._builder.memory_coordinator is coord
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

    # Shut down live child views before substituting mock doubles to avoid leaking threads.
    for attr_name in ("_harvester_view", "_catalog_view", "_scanner_view", "_settings_view"):
        live_view = getattr(window, attr_name, None)
        if live_view is not None:
            shutdown = getattr(live_view, "shutdown_worker", None)
            if callable(shutdown):
                shutdown()

    for attr_name, label in (
        ("_harvester_view", "harvester"),
        ("_catalog_view", "catalog"),
        ("_scanner_view", "scanner"),
        ("_settings_view", "settings"),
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

    cancel_indices = [i for i, e in enumerate(events) if e.startswith("cancel:")]
    term_indices = [i for i, e in enumerate(events) if e.startswith("term:")]
    shutdown_indices = [i for i, e in enumerate(events) if e.startswith("shutdown:")]

    assert len(cancel_indices) == 4
    assert len(term_indices) == 2
    assert len(shutdown_indices) == 4
    assert "cancel:settings" in events
    assert "shutdown:settings:True" in events
    assert max(cancel_indices) < min(term_indices)
    assert max(term_indices) < min(shutdown_indices)
    assert all(e.endswith(":True") for e in events if e.startswith("shutdown:"))


def test_main_window_wires_catalog_updated_bidirectionally(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify catalog_updated emits refresh both CatalogView and ScannerView bidirectionally."""
    window, catalog_service, catalog_repo, real_scanner_view = _build_cross_wired_window(tmp_path)
    try:
        real_catalog_view = window.catalog_view
        assert real_catalog_view is not None

        catalog_repo.list_entries.reset_mock()
        real_catalog_view.catalog_updated.emit()
        assert catalog_repo.list_entries.called

        catalog_service.list_catalog.reset_mock()
        real_scanner_view.catalog_updated.emit()
        assert catalog_service.list_catalog.called
    finally:
        window.close()


def test_main_window_on_settings_saved_updates_builtin_source_and_reloads_views(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify settings_saved ensures built-in source for new db_dir and reloads catalog views."""
    window, catalog_service, catalog_repo, _real_scanner_view = _build_cross_wired_window(tmp_path)
    try:
        catalog_repo.list_entries.reset_mock()
        catalog_service.ensure_builtin_source.reset_mock()
        new_db_dir = tmp_path / "new_db_dir"
        new_settings = AppSettings(
            paths=replace(WorkspacePaths.default(tmp_path), db_dir=new_db_dir)
        )
        window.on_settings_saved(new_settings)

        catalog_service.ensure_builtin_source.assert_called_once_with(new_db_dir)
        assert catalog_repo.list_entries.called
    finally:
        window.close()


def test_main_window_switching_back_to_scanner_tab_reloads_catalog(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify returning to the Scanner tab triggers a catalog reload."""
    window, _catalog_service, catalog_repo, _real_scanner_view = _build_cross_wired_window(tmp_path)
    try:
        window._sidebar.setCurrentRow(2)
        catalog_repo.list_entries.reset_mock()
        window._sidebar.setCurrentRow(0)
        assert catalog_repo.list_entries.called
    finally:
        window.close()


def test_main_window_log_console_starts_collapsed_and_toggles(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify the shell log console starts collapsed by default and toggles cleanly."""
    window, _catalog_service, _catalog_repo, _real_scanner_view = _build_cross_wired_window(tmp_path)
    try:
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


def test_main_window_close_shuts_down_multi_worker_catalog_and_scanner_views_boundedly(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify MainWindow.closeEvent cancels and shuts down both track-loader and candidate-verify workers within budget."""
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
    close_entered = threading.Event()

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
        assert verify_started.wait(timeout=2.0)
        assert window.catalog_view is not None
        root_item = window.catalog_view._tree_widget.topLevelItem(0)
        assert root_item is not None
        archive_item = root_item.child(0) if root_item.childCount() > 0 else root_item
        window.catalog_view._tree_widget.setCurrentItem(archive_item)
        qapp.processEvents()
        assert track_started.wait(timeout=2.0)

        original_request_cancel = window.catalog_view.request_cancel

        def _spy_request_cancel() -> None:
            close_entered.set()
            original_request_cancel()

        def _release_on_close() -> None:
            close_entered.wait(timeout=2.0)
            track_release.set()
            verify_release.set()

        releaser = threading.Thread(target=_release_on_close)
        releaser.start()

        with patch.object(window.catalog_view, "request_cancel", side_effect=_spy_request_cancel):
            close_ev = QCloseEvent()
            start_t = time.monotonic()
            window.closeEvent(close_ev)
            elapsed_ms = (time.monotonic() - start_t) * 1000.0

        releaser.join(timeout=2.0)

        assert close_entered.is_set()
        assert close_ev.isAccepted()
        assert elapsed_ms < WORKER_SHUTDOWN_TIMEOUT_MS
        assert window.catalog_view._shutting_down is True
        assert window.catalog_view._track_thread is None
        assert real_scanner_view._shutting_down is True
        assert real_scanner_view._cand_thread is None
    finally:
        close_entered.set()
        track_release.set()
        verify_release.set()


def _wait_until(qapp: QApplication, predicate: object, timeout_s: float = 1.5) -> bool:
    """Pump Qt events until `predicate()` returns True or `timeout_s` elapses."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        qapp.processEvents()
        if callable(predicate) and predicate():
            return True
        time.sleep(0.01)
    qapp.processEvents()
    return bool(callable(predicate) and predicate())


def _make_entry(tmp_path: Path, name: str, entry_id: int) -> PklzCatalogEntry:
    return PklzCatalogEntry(
        id=entry_id,
        file_path=tmp_path / name,
        file_name=name,
        prefix_label="live",
        batch_index=entry_id,
        track_count=3,
        total_hashes=100,
        file_size_bytes=512,
        sha256_hash=f"sha-{entry_id}",
    )


def test_main_window_propagates_catalog_entry_indexed_across_all_views_without_loops(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify throttled live propagation across CatalogView, ScannerView, and HarvesterView with zero loops."""
    window, catalog_service, catalog_repo, real_scanner_view = _build_cross_wired_window(
        tmp_path, include_catalog=True, include_harvester=True
    )
    try:
        real_catalog_view = window.catalog_view
        real_harvester_view = window.harvester_view
        assert real_catalog_view is not None
        assert real_harvester_view is not None

        catalog_emissions: list[object] = []
        scanner_emissions: list[object] = []
        harvester_emissions: list[object] = []
        real_catalog_view.catalog_entry_indexed.connect(catalog_emissions.append)
        real_scanner_view.catalog_entry_indexed.connect(scanner_emissions.append)
        real_harvester_view.catalog_entry_indexed.connect(harvester_emissions.append)

        # 1. DatabaseCatalogView -> ScannerView (throttled live refresh, no re-emission)
        entry_a = _make_entry(tmp_path, "from_catalog.pklz", 1)
        catalog_repo.list_entries.reset_mock()
        real_catalog_view.catalog_entry_indexed.emit(entry_a)
        assert not catalog_repo.list_entries.called
        assert _wait_until(qapp, lambda: catalog_repo.list_entries.called)
        assert len(catalog_emissions) == 1
        assert scanner_emissions == []
        assert harvester_emissions == []

        # 2. ScannerView -> DatabaseCatalogView (throttled live refresh, no re-emission)
        entry_b = _make_entry(tmp_path, "from_scanner.pklz", 2)
        catalog_service.list_catalog.reset_mock()
        real_scanner_view.catalog_entry_indexed.emit(entry_b)
        assert not catalog_service.list_catalog.called
        assert _wait_until(qapp, lambda: catalog_service.list_catalog.called)
        assert len(catalog_emissions) == 1
        assert len(scanner_emissions) == 1
        assert harvester_emissions == []

        # 3. HarvesterView -> DatabaseCatalogView & ScannerView (both refresh live, no loops)
        entry_c = _make_entry(tmp_path, "from_harvester.pklz", 3)
        catalog_service.list_catalog.reset_mock()
        catalog_repo.list_entries.reset_mock()
        real_harvester_view.catalog_entry_indexed.emit(entry_c)
        assert not catalog_service.list_catalog.called
        assert not catalog_repo.list_entries.called
        assert _wait_until(
            qapp,
            lambda: catalog_service.list_catalog.called and catalog_repo.list_entries.called,
        )
        assert len(catalog_emissions) == 1
        assert len(scanner_emissions) == 1
        assert len(harvester_emissions) == 1
    finally:
        window.close()


def test_main_window_wires_harvester_to_scanner_when_catalog_view_is_none(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify HarvesterView live and completion signals reach ScannerView even without DatabaseCatalogView."""
    window, _catalog_service, catalog_repo, real_scanner_view = _build_cross_wired_window(
        tmp_path, include_catalog=False, include_harvester=True
    )
    try:
        assert window.catalog_view is None
        real_harvester_view = window.harvester_view
        assert real_harvester_view is not None

        scanner_emissions: list[object] = []
        real_scanner_view.catalog_entry_indexed.connect(scanner_emissions.append)

        # Incremental live propagation from Harvester -> Scanner
        entry = _make_entry(tmp_path, "harvester_only.pklz", 10)
        catalog_repo.list_entries.reset_mock()
        real_harvester_view.catalog_entry_indexed.emit(entry)
        assert not catalog_repo.list_entries.called
        assert _wait_until(qapp, lambda: catalog_repo.list_entries.called)
        assert scanner_emissions == []

        # Authoritative completion signal from Harvester -> Scanner
        catalog_repo.list_entries.reset_mock()
        real_harvester_view.catalog_updated.emit()
        assert catalog_repo.list_entries.called
    finally:
        window.close()


def test_main_window_close_event_detaches_unresponsive_settings_webhook_worker_safely(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Unresponsive SettingsView webhook thread detaches into _DETACHED_THREADS without SIGABRT."""
    started = threading.Event()
    release = threading.Event()

    class _UnresponsiveWebhookService:
        def __init__(self, url: str) -> None:
            self.url = url

        async def send_test_notification(self) -> tuple[bool, str]:
            started.set()
            # Block the worker OS thread synchronously so cooperative asyncio cancellation cannot interrupt it
            release.wait(timeout=5.0)
            return True, "late"

    settings_repo = create_autospec(SettingsRepository, instance=True)
    settings_repo.load.return_value = AppSettings(paths=WorkspacePaths.default(tmp_path))
    secrets_store = create_autospec(SecretsStore, instance=True)
    secrets_store.load.return_value = SecretCredentials()

    window = MainWindow(
        base_dir=tmp_path,
        settings_repo=settings_repo,
        secrets_store=secrets_store,
        doctor_service=create_autospec(DependencyDoctorService, instance=True),
        process_runner=SilentProcessRunner(),
    )
    window.settings_view._webhook_service_factory = _UnresponsiveWebhookService
    window.settings_view._discord_edit.setText(
        "https://discord.com/api/webhooks/123456/unresponsive-token"
    )
    window.settings_view.test_discord_webhook()
    assert started.wait(timeout=1.5)

    try:
        with patch("src.ui.main_window.WORKER_SHUTDOWN_TIMEOUT_MS", 120):
            close_ev = QCloseEvent()
            window.closeEvent(close_ev)
            assert close_ev.isAccepted()

        assert window.settings_view._shutting_down is True
        assert window.settings_view._webhook_thread is None
        assert len(worker_lifecycle._DETACHED_THREADS) >= 1
    finally:
        release.set()
        assert _wait_until(
            qapp, lambda: len(worker_lifecycle._DETACHED_THREADS) == 0, timeout_s=3.0
        )


def test_main_window_on_settings_saved_refreshes_scanner_credentials_and_status_bar(
    qapp: QApplication, tmp_path: Path
) -> None:
    """MainWindow.on_settings_saved() refreshes ScannerView credential badges and retains QStatusBar notice."""
    window, _catalog_service, _catalog_repo, real_scanner_view = _build_cross_wired_window(
        tmp_path
    )
    try:
        with patch.object(
            real_scanner_view, "refresh_credential_status"
        ) as mock_refresh_creds:
            new_settings = AppSettings(paths=WorkspacePaths.default(tmp_path))
            window.on_settings_saved(new_settings)

        mock_refresh_creds.assert_called_once()
        assert window.statusBar().currentMessage() == ui_strings.SHELL_STATUS_SETTINGS_SAVED
    finally:
        window.close()


def test_main_window_on_settings_saved_propagates_theme_to_harvester_view(
    qapp: QApplication, tmp_path: Path
) -> None:
    """MainWindow.on_settings_saved() calls HarvesterView.apply_theme(settings.theme)."""
    from src.core.config.models import ThemeMode

    window, _catalog_service, _catalog_repo, _real_scanner_view = _build_cross_wired_window(
        tmp_path, include_harvester=True
    )
    try:
        assert window.harvester_view is not None
        with patch.object(window.harvester_view, "apply_theme") as mock_apply_theme:
            new_settings = AppSettings(
                paths=WorkspacePaths.default(tmp_path),
                theme=ThemeMode.LIGHT,
            )
            window.on_settings_saved(new_settings)

        mock_apply_theme.assert_called_once_with(ThemeMode.LIGHT)
    finally:
        window.close()
