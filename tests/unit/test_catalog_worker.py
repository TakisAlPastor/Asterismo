"""Unit tests for CatalogWorker signal, cancellation, and error contracts."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import create_autospec

from PySide6.QtWidgets import QApplication

from src.core.fingerprinter.catalog_service import (
    CatalogService,
    CatalogServiceCancelledError,
    ReconciliationResult,
)
from src.ui.workers.catalog_worker import CatalogWorker


def test_catalog_worker_signals(tmp_path: Path) -> None:
    """Verify CatalogWorker emits reconciliation_completed with the service result."""
    mock_service = create_autospec(CatalogService, instance=True)
    expected_result = ReconciliationResult(
        discovered_files=3,
        new_or_updated=2,
        pruned_entries=1,
        failed_files=(),
        total_tracks=100,
        total_hashes=5000,
        total_size_bytes=2048,
    )
    mock_service.reconcile_directory.return_value = expected_result

    worker = CatalogWorker(catalog_service=mock_service, root_dir=tmp_path)

    completed_payload: list[object] = []
    worker.reconciliation_completed.connect(completed_payload.append)

    worker.run()
    assert len(completed_payload) == 1
    assert completed_payload[0] == expected_result


def test_catalog_worker_reconciliation_cancel_and_error(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify CatalogWorker emits completion, cancellation status, and error signals properly."""
    mock_service = create_autospec(CatalogService, instance=True)
    expected_result = ReconciliationResult(
        discovered_files=2,
        new_or_updated=2,
        pruned_entries=0,
        failed_files=(),
        total_tracks=10,
        total_hashes=500,
        total_size_bytes=4096,
    )

    def _reconcile_ok(*, progress_callback=None, **kwargs):
        if progress_callback is not None:
            progress_callback(1, 2, "lib1.pklz")
        return expected_result

    mock_service.reconcile_directory.side_effect = _reconcile_ok

    worker = CatalogWorker(catalog_service=mock_service, root_dir=tmp_path)
    progress: list[tuple[int, int, str]] = []
    statuses: list[str] = []
    completed: list[object] = []
    errors: list[str] = []
    finished: list[bool] = []

    worker.progress_updated.connect(lambda c, t, m: progress.append((c, t, m)))
    worker.status_changed.connect(statuses.append)
    worker.reconciliation_completed.connect(completed.append)
    worker.error_occurred.connect(errors.append)
    worker.finished.connect(lambda: finished.append(True))

    worker.run()
    assert progress == [(1, 2, "lib1.pklz")]
    assert completed == [expected_result]
    assert errors == []
    assert finished == [True]

    # Cancellation path
    statuses.clear()
    finished.clear()
    mock_service.reconcile_directory.side_effect = CatalogServiceCancelledError("aborted")
    worker.cancel()
    worker.run()
    assert "Reconciliation cancelled." in statuses
    assert finished == [True]

    # Unexpected error path
    errors.clear()
    finished.clear()
    mock_service.reconcile_directory.side_effect = RuntimeError("disk io error")
    worker.run()
    assert errors == ["disk io error"]
    assert finished == [True]


def test_catalog_track_loader_worker_emits_tracks_and_error(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify CatalogTrackLoaderWorker emits (request_id, names) on success and (request_id, err) on failure."""
    from src.ui.workers.catalog_worker import CatalogTrackLoaderWorker

    mock_service = create_autospec(CatalogService, instance=True)
    db_file = tmp_path / "pack-1.pklz"
    mock_service.get_database_track_names.return_value = ["Track A.mp3", "Track B.mp3"]

    worker = CatalogTrackLoaderWorker(
        catalog_service=mock_service,
        request_id=7,
        file_path=db_file,
    )
    loaded: list[tuple[int, list[str]]] = []
    errors: list[tuple[int, str]] = []
    finished: list[bool] = []

    worker.tracks_loaded.connect(lambda req_id, names: loaded.append((req_id, names)))
    worker.error_occurred.connect(lambda req_id, msg: errors.append((req_id, msg)))
    worker.finished.connect(lambda: finished.append(True))

    worker.run()
    assert loaded == [(7, ["Track A.mp3", "Track B.mp3"])]
    assert errors == []
    assert finished == [True]

    # Error path
    loaded.clear()
    finished.clear()
    mock_service.get_database_track_names.side_effect = RuntimeError("corrupt archive")
    worker_err = CatalogTrackLoaderWorker(
        catalog_service=mock_service,
        request_id=8,
        file_path=db_file,
    )
    worker_err.tracks_loaded.connect(lambda req_id, names: loaded.append((req_id, names)))
    worker_err.error_occurred.connect(lambda req_id, msg: errors.append((req_id, msg)))
    worker_err.finished.connect(lambda: finished.append(True))

    worker_err.run()
    assert loaded == []
    assert errors == [(8, "corrupt archive")]
    assert finished == [True]


def test_database_catalog_view_rapid_selection_latest_wins_and_cache_hit(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify cache hit skips QThread, rapid clicks queue only latest request, and stale results are discarded."""
    import threading
    from PySide6.QtCore import QEventLoop, QTimer
    from src.core.config.models import AppSettings, PklzCatalogEntry, WorkspacePaths
    from src.core.database.settings_repository import SettingsRepository
    from src.ui import strings as ui_strings
    from src.ui.views.database_catalog_view import DatabaseCatalogView

    db_a = tmp_path / "db_a.pklz"
    db_b = tmp_path / "db_b.pklz"
    db_c = tmp_path / "db_c.pklz"
    db_cached = tmp_path / "db_cached.pklz"
    for p in (db_a, db_b, db_c, db_cached):
        p.write_bytes(b"PKLZ")

    entries = [
        PklzCatalogEntry(
            id=idx + 1,
            file_path=p,
            file_name=p.name,
            prefix_label="pack",
            batch_index=idx + 1,
            track_count=2,
            total_hashes=100,
            file_size_bytes=4,
            sha256_hash=f"sha_{idx}",
        )
        for idx, p in enumerate((db_a, db_b, db_c, db_cached))
    ]

    mock_service = create_autospec(CatalogService, instance=True)
    mock_service.list_catalog.return_value = entries
    mock_service.get_catalog_summary.return_value = {
        "total_databases": 4,
        "total_tracks": 8,
        "total_hashes": 400,
        "total_size_bytes": 16,
    }

    def _cached_lookup(file_path: Path) -> list[str] | None:
        if file_path.resolve() == db_cached.resolve():
            return ["Cached Track 1", "Cached Track 2"]
        return None

    mock_service.get_cached_database_track_names.side_effect = _cached_lookup

    started_a = threading.Event()
    release_a = threading.Event()
    loaded_paths: list[Path] = []
    finished_c = threading.Event()

    def _disk_load(file_path: Path) -> list[str]:
        loaded_paths.append(file_path.resolve())
        if file_path.resolve() == db_a.resolve():
            started_a.set()
            release_a.wait(timeout=3.0)
            return ["Track A1"]
        if file_path.resolve() == db_c.resolve():
            finished_c.set()
            return ["Track C1", "Track C2"]
        return ["Track B1"]

    mock_service.get_database_track_names.side_effect = _disk_load

    settings_repo = create_autospec(SettingsRepository, instance=True)
    settings_repo.load.return_value = AppSettings(paths=WorkspacePaths.default(tmp_path))

    view = DatabaseCatalogView(catalog_service=mock_service, settings_repo=settings_repo)
    try:
        # Find tree items by file_path
        items_by_name = {}
        for i in range(view._tree_widget.topLevelItemCount()):
            it = view._tree_widget.topLevelItem(i)
            items_by_name[Path(it.data(0, 0x0100)).name] = it  # Qt.ItemDataRole.UserRole

        # 1. Cache hit renders immediately without spawning a thread
        view._tree_widget.setCurrentItem(items_by_name["db_cached.pklz"])
        qapp.processEvents()
        assert view._track_thread is None
        assert [view._tracks_list.item(i).text() for i in range(view._tracks_list.count())] == [
            "Cached Track 1",
            "Cached Track 2",
        ]

        # 2. Uncached db_a starts background worker and displays centralized loading text
        view._tree_widget.setCurrentItem(items_by_name["db_a.pklz"])
        qapp.processEvents()
        assert started_a.wait(timeout=2.0)
        assert view._tracks_count_label.text() == ui_strings.CATALOG_LOADING_TRACKS
        first_thread = view._track_thread
        assert first_thread is not None

        # 3. Rapidly select db_b then db_c while db_a is still loading
        view._tree_widget.setCurrentItem(items_by_name["db_b.pklz"])
        qapp.processEvents()
        view._tree_widget.setCurrentItem(items_by_name["db_c.pklz"])
        qapp.processEvents()

        # Still the exact same single active thread; only db_c is queued
        assert view._track_thread is first_thread
        assert view._pending_track_request is not None
        assert view._pending_track_request[1].resolve() == db_c.resolve()

        # Release db_a -> db_a result must be discarded and db_c launched after teardown
        release_a.set()
        deadline_loop = QEventLoop()
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(deadline_loop.quit)
        timer.start(3000)
        while not (finished_c.is_set() and view._track_thread is None):
            qapp.sendPostedEvents()
            qapp.processEvents()
            if not timer.isActive():
                break
        timer.stop()

        assert db_b.resolve() not in loaded_paths
        assert loaded_paths == [db_a.resolve(), db_c.resolve()]
        assert [view._tracks_list.item(i).text() for i in range(view._tracks_list.count())] == [
            "Track C1",
            "Track C2",
        ]
        assert view._tracks_count_label.text() == ui_strings.CATALOG_TRACKS_COUNT_FMT.format(count=2)

        # 4. _shutting_down guard blocks late spawns and clears pending requests
        view.request_cancel()
        assert view._shutting_down is True
        assert view._pending_track_request is None
    finally:
        view.shutdown_worker(timeout_ms=2000)
