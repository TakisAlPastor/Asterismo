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


def _find_tree_item_by_prefix(tree, prefix: str):
    """Recursively locate the first QTreeWidgetItem whose column 0 text starts with prefix."""
    def _walk(item):
        if item.text(0).startswith(prefix):
            return item
        for idx in range(item.childCount()):
            found = _walk(item.child(idx))
            if found is not None:
                return found
        return None

    for idx in range(tree.topLevelItemCount()):
        found = _walk(tree.topLevelItem(idx))
        if found is not None:
            return found
    return None


def test_main_window_live_multi_folder_sync_grows_both_trees_in_place_with_hover_and_live_inspector(
    qapp: QApplication,
    memory_db,
    tmp_path: Path,
) -> None:
    """Live background CatalogSyncWorker linking a multi-folder directory grows both views in place without crashes while hovering/expanding and updates Folder Inspector live."""
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    from src.core.fingerprinter.builder import FingerprintBuilderService, PklzInspectionStats
    from tests.helpers.qt_helpers import wait_for_thread_completion

    settings_repo = SettingsRepository(memory_db, base_dir=tmp_path)
    settings_repo.save(AppSettings(paths=WorkspacePaths.default(tmp_path)))
    cat_repo = CatalogRepository(memory_db)
    secrets_store = create_autospec(SecretsStore, instance=True)
    secrets_store.load.return_value = SecretCredentials()

    ext_root = tmp_path / "LiveLibrary"
    (ext_root / "alpha").mkdir(parents=True)
    (ext_root / "beta").mkdir(parents=True)
    f_a1 = ext_root / "alpha" / "a1.pklz"
    f_a2 = ext_root / "alpha" / "a2.pklz"
    f_b1 = ext_root / "beta" / "b1.pklz"
    f_b2 = ext_root / "beta" / "b2.pklz"
    for f_path, payload in (
        (f_a1, b"PKLZ-A1"),
        (f_a2, b"PKLZ-A2"),
        (f_b1, b"PKLZ-B1"),
        (f_b2, b"PKLZ-B2"),
    ):
        f_path.write_bytes(payload)

    tracks_by_name = {
        "a1.pklz": 3,
        "a2.pklz": 5,
        "b1.pklz": 4,
        "b2.pklz": 6,
    }
    mid_sync_reached = threading.Event()
    release_remaining = threading.Event()

    mock_builder = create_autospec(FingerprintBuilderService, instance=True)

    def _gated_inspect(path: Path, compute_sha256: bool = True) -> PklzInspectionStats:
        if path.name == "a2.pklz":
            mid_sync_reached.set()
            release_remaining.wait(timeout=5.0)
        count = tracks_by_name[path.name]
        return PklzInspectionStats(
            file_path=path,
            file_size_bytes=path.stat().st_size,
            track_count=count,
            total_hashes=count * 100,
            stored_hashes=count * 100,
            dropped_hashes=0,
            dropped_percent=0.0,
            sample_rate=11025,
            hashbits=20,
            bucketsize=100,
            maxtime=16384,
            sha256_hash=f"sha-{path.stem}" if compute_sha256 else "",
        )

    mock_builder.inspect_pklz.side_effect = _gated_inspect
    catalog_service = CatalogService(catalog_repo=cat_repo, builder=mock_builder)

    candidate_repo = create_autospec(CandidateRepository, instance=True)
    candidate_repo.list_candidates.return_value = []
    candidate_repo.get_match_counts_by_candidate.return_value = {}
    matcher_service = create_autospec(LocalMatcherService, instance=True)
    reconciler = create_autospec(CandidateReconciler, instance=True)

    real_scanner_view = ScannerView(
        candidate_repo=candidate_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
        catalog_service=catalog_service,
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
        catalog_view = window.catalog_view
        assert catalog_view is not None
        wait_for_thread_completion(catalog_view, ("_sync_thread", "_track_thread"), timeout_ms=3000)
        wait_for_thread_completion(real_scanner_view, ("_catalog_thread", "_cand_thread"), timeout_ms=3000)

        # Start live background CatalogSyncWorker linking the multi-folder directory
        with patch(
            "src.ui.views.database_catalog_view.QFileDialog.getExistingDirectory",
            return_value=str(ext_root),
        ):
            catalog_view.on_link_folder()

        assert mid_sync_reached.wait(timeout=3.0)

        # Wait for the coalesced 175 ms live refresh to render the first archive in BOTH views
        assert _wait_until(
            qapp,
            lambda: (
                _find_tree_item_by_prefix(catalog_view._tree_widget, "LiveLibrary") is not None
                and _find_tree_item_by_prefix(catalog_view._tree_widget, "a1.pklz") is not None
                and _find_tree_item_by_prefix(real_scanner_view._db_tree, "LiveLibrary") is not None
                and _find_tree_item_by_prefix(real_scanner_view._db_tree, "a1.pklz") is not None
            ),
            timeout_s=3.0,
        )

        cat_root = _find_tree_item_by_prefix(catalog_view._tree_widget, "LiveLibrary")
        cat_alpha = _find_tree_item_by_prefix(catalog_view._tree_widget, "alpha")
        scan_root = _find_tree_item_by_prefix(real_scanner_view._db_tree, "LiveLibrary")
        scan_alpha = _find_tree_item_by_prefix(real_scanner_view._db_tree, "alpha")
        assert all(x is not None for x in (cat_root, cat_alpha, scan_root, scan_alpha))

        # Expand branches and select root in Catalog Folder Inspector mid-sync
        cat_root.setExpanded(True)
        cat_alpha.setExpanded(True)
        catalog_view._tree_widget.setCurrentItem(cat_root)
        scan_root.setExpanded(True)
        scan_alpha.setExpanded(True)
        qapp.processEvents()

        assert catalog_view._inspector_stack.currentIndex() == 2
        assert catalog_view._folder_metric_dbs.text() == "1"
        assert catalog_view._folder_metric_tracks.text() == "3"

        def _hover_item(tree, item) -> None:
            rect = tree.visualItemRect(item)
            pos = QPointF(rect.center()) if not rect.isEmpty() else QPointF(8.0, 8.0)
            ev = QMouseEvent(
                QEvent.Type.MouseMove,
                pos,
                pos,
                Qt.MouseButton.NoButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
            tree.mouseMoveEvent(ev)

        _hover_item(catalog_view._tree_widget, cat_alpha)
        _hover_item(real_scanner_view._db_tree, scan_alpha)

        with (
            patch.object(
                catalog_view._tree_widget, "clear", wraps=catalog_view._tree_widget.clear
            ) as spy_cat_clear,
            patch.object(
                real_scanner_view._db_tree, "clear", wraps=real_scanner_view._db_tree.clear
            ) as spy_scan_clear,
        ):
            release_remaining.set()

            # Interleave hover and leave events while remaining files stream in
            assert _wait_until(
                qapp,
                lambda: (
                    _hover_item(catalog_view._tree_widget, cat_root) is None
                    and _hover_item(real_scanner_view._db_tree, scan_root) is None
                    and catalog_view._sync_thread is None
                    and _find_tree_item_by_prefix(catalog_view._tree_widget, "b2.pklz") is not None
                    and _find_tree_item_by_prefix(real_scanner_view._db_tree, "b2.pklz") is not None
                ),
                timeout_s=4.0,
            )
            catalog_view._tree_widget.leaveEvent(QEvent(QEvent.Type.Leave))
            real_scanner_view._db_tree.leaveEvent(QEvent(QEvent.Type.Leave))
            qapp.processEvents()

            spy_cat_clear.assert_not_called()
            spy_scan_clear.assert_not_called()

        # In-place identity and expand state preserved across both views
        assert _find_tree_item_by_prefix(catalog_view._tree_widget, "LiveLibrary") is cat_root
        assert _find_tree_item_by_prefix(catalog_view._tree_widget, "alpha") is cat_alpha
        assert _find_tree_item_by_prefix(real_scanner_view._db_tree, "LiveLibrary") is scan_root
        assert _find_tree_item_by_prefix(real_scanner_view._db_tree, "alpha") is scan_alpha
        assert cat_root.isExpanded() is True
        assert cat_alpha.isExpanded() is True
        assert scan_root.isExpanded() is True
        assert scan_alpha.isExpanded() is True

        # Both folders and all four archives exist in both views
        for name in ("alpha", "beta", "a1.pklz", "a2.pklz", "b1.pklz", "b2.pklz"):
            assert _find_tree_item_by_prefix(catalog_view._tree_widget, name) is not None
            assert _find_tree_item_by_prefix(real_scanner_view._db_tree, name) is not None

        # Folder Inspector updated live in place with rolled-up totals (4 DBs, 18 tracks)
        assert catalog_view._inspector_stack.currentIndex() == 2
        assert catalog_view._tree_widget.currentItem() is cat_root
        assert catalog_view._folder_metric_dbs.text() == "4"
        assert catalog_view._folder_metric_tracks.text() == "18"
    finally:
        release_remaining.set()
        window.close()
