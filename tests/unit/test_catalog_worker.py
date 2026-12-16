"""Unit tests for CatalogSyncWorker, CatalogCopyWorker, and CatalogTrackLoaderWorker contracts."""
from __future__ import annotations

from pathlib import Path
from typing import Iterator
from unittest.mock import create_autospec

from PySide6.QtCore import QEventLoop, QThread, Qt, QTimer
from PySide6.QtWidgets import QApplication
import pytest

from src.core.config.models import LibrarySyncResult, PklzCatalogEntry
from src.core.database.catalog_repository import CatalogRepository
from src.core.database.connection import DatabaseManager
from src.core.database.migrations import ALL_MIGRATIONS, MigrationManager
from src.core.fingerprinter.builder import PklzInspectionStats
from src.core.fingerprinter.catalog_service import CatalogService
from src.ui import strings as ui_strings
from src.ui.workers.catalog_worker import (
    CatalogCopyWorker,
    CatalogSyncMode,
    CatalogSyncWorker,
    CatalogTrackLoaderWorker,
)


def _run_worker_in_qthread(
    qapp: QApplication,
    worker: object,
    *,
    timeout_ms: int = 5000,
) -> None:
    """Move a QObject worker to a real QThread, run it, and wait for clean teardown."""
    thread = QThread()
    worker.moveToThread(thread)  # type: ignore[attr-defined]
    loop = QEventLoop()
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)

    thread.started.connect(worker.run)  # type: ignore[attr-defined]
    worker.finished.connect(thread.quit)  # type: ignore[attr-defined]
    thread.finished.connect(loop.quit)

    timer.start(timeout_ms)
    thread.start()
    loop.exec()
    timer.stop()

    assert thread.wait(timeout_ms), "Worker QThread did not exit within timeout"
    qapp.processEvents()


class _FakeInspectionBuilder:
    """Boundary fake for external audfprint .pklz inspection."""

    def __init__(self, tracks_by_name: dict[str, tuple[str, ...]] | None = None) -> None:
        self._tracks_by_name = tracks_by_name or {}

    def inspect_pklz(
        self, file_path: Path, compute_sha256: bool = True
    ) -> PklzInspectionStats:
        resolved = file_path.resolve()
        tracks = self._tracks_by_name.get(resolved.name, (f"{resolved.stem}_track.mp3",))
        size = resolved.stat().st_size
        return PklzInspectionStats(
            file_path=resolved,
            track_count=len(tracks),
            total_hashes=len(tracks) * 100,
            stored_hashes=len(tracks) * 100,
            dropped_hashes=0,
            dropped_percent=0.0,
            sample_rate=11025,
            hashbits=20,
            bucketsize=100,
            maxtime=16384,
            file_size_bytes=size,
            sha256_hash=f"sha256_{resolved.name}_{size}" if compute_sha256 else "",
            track_names=tracks,
        )


@pytest.fixture
def catalog_stack(
    tmp_path: Path,
) -> Iterator[tuple[CatalogRepository, CatalogService, Path]]:
    """Real file-backed SQLite DB, CatalogRepository, CatalogService, and builtin db_dir."""
    db = DatabaseManager(tmp_path / "catalog_state.db")
    MigrationManager(db, migrations=ALL_MIGRATIONS).apply_all()
    repo = CatalogRepository(db)
    builder = _FakeInspectionBuilder()
    service = CatalogService(
        catalog_repo=repo,
        builder=builder,  # type: ignore[arg-type]
    )
    builtin_dir = tmp_path / "builtin_dbs"
    builtin_dir.mkdir()
    yield repo, service, builtin_dir
    db.close()


def test_catalog_sync_worker_executes_all_modes_off_main_thread(
    qapp: QApplication,
    tmp_path: Path,
    catalog_stack: tuple[CatalogRepository, CatalogService, Path],
) -> None:
    """Verify CatalogSyncWorker supports add_files, link_folder, sync_all, and probe_availability off-thread."""
    _repo, service, builtin_dir = catalog_stack
    main_thread = qapp.thread()

    # 1. add_files mode
    standalone = tmp_path / "external_single.pklz"
    standalone.write_bytes(b"PKLZ_SINGLE")

    emitter_threads: list[QThread] = []
    add_results: list[LibrarySyncResult] = []
    add_errors: list[str] = []
    add_finished: list[bool] = []
    add_worker = CatalogSyncWorker(
        catalog_service=service,
        mode=CatalogSyncMode.ADD_FILES,
        builtin_db_dir=builtin_dir,
        paths=[standalone],
    )
    add_worker.status_changed.connect(
        lambda _msg: emitter_threads.append(QThread.currentThread()),
        Qt.ConnectionType.DirectConnection,
    )
    add_worker.sync_completed.connect(add_results.append)
    add_worker.error_occurred.connect(add_errors.append)
    add_worker.finished.connect(lambda: add_finished.append(True))

    _run_worker_in_qthread(qapp, add_worker)
    assert emitter_threads and all(t is not main_thread for t in emitter_threads)
    assert add_errors == []
    assert add_finished == [True]
    assert len(add_results) == 1
    assert add_results[0].new_or_updated == 1
    assert standalone.resolve() in add_results[0].added_paths

    # 2. link_folder mode
    ext_folder = tmp_path / "linked_pack"
    ext_folder.mkdir()
    folder_db = ext_folder / "pack-1.pklz"
    folder_db.write_bytes(b"PKLZ_FOLDER")

    link_results: list[LibrarySyncResult] = []
    link_errors: list[str] = []
    link_worker = CatalogSyncWorker(
        catalog_service=service,
        mode=CatalogSyncMode.LINK_FOLDER,
        builtin_db_dir=builtin_dir,
        folder=ext_folder,
    )
    link_worker.sync_completed.connect(link_results.append)
    link_worker.error_occurred.connect(link_errors.append)

    _run_worker_in_qthread(qapp, link_worker)
    assert link_errors == []
    assert len(link_results) == 1
    assert link_results[0].new_or_updated == 1
    assert folder_db.resolve() in link_results[0].added_paths

    # 3. sync_all mode discovers newly added builtin .pklz and preserves offline entries
    builtin_db = builtin_dir / "builtin-1.pklz"
    builtin_db.write_bytes(b"PKLZ_BUILTIN")
    standalone.unlink()

    sync_results: list[LibrarySyncResult] = []
    sync_errors: list[str] = []
    sync_worker = CatalogSyncWorker(
        catalog_service=service,
        mode=CatalogSyncMode.SYNC_ALL,
        builtin_db_dir=builtin_dir,
    )
    sync_worker.sync_completed.connect(sync_results.append)
    sync_worker.error_occurred.connect(sync_errors.append)

    _run_worker_in_qthread(qapp, sync_worker)
    assert sync_errors == []
    assert len(sync_results) == 1
    assert sync_results[0].new_or_updated == 1
    assert sync_results[0].offline_entries == 1
    assert sync_results[0].availability_map[standalone.resolve()] is False
    assert sync_results[0].availability_map[folder_db.resolve()] is True
    assert sync_results[0].availability_map[builtin_db.resolve()] is True

    # 4. probe_availability mode runs read-only without acquiring mutation gate
    probed: list[dict[Path, bool]] = []
    probe_errors: list[str] = []
    probe_worker = CatalogSyncWorker(
        catalog_service=service,
        mode=CatalogSyncMode.PROBE_AVAILABILITY,
    )
    probe_worker.availability_probed.connect(probed.append)
    probe_worker.error_occurred.connect(probe_errors.append)

    assert service.try_acquire_mutation() is True
    try:
        _run_worker_in_qthread(qapp, probe_worker)
    finally:
        service.release_mutation()

    assert probe_errors == []
    assert len(probed) == 1
    assert probed[0][standalone.resolve()] is False
    assert probed[0][builtin_db.resolve()] is True


def test_catalog_sync_worker_rejects_when_mutation_gate_busy_without_releasing(
    qapp: QApplication,
    catalog_stack: tuple[CatalogRepository, CatalogService, Path],
) -> None:
    """Verify CatalogSyncWorker rejects busy mutation gate without releasing the holder's lock."""
    _repo, service, builtin_dir = catalog_stack

    assert service.try_acquire_mutation() is True
    try:
        worker = CatalogSyncWorker(
            catalog_service=service,
            mode=CatalogSyncMode.SYNC_ALL,
            builtin_db_dir=builtin_dir,
        )
        completed: list[object] = []
        errors: list[str] = []
        finished: list[bool] = []

        worker.sync_completed.connect(completed.append)
        worker.error_occurred.connect(errors.append)
        worker.finished.connect(lambda: finished.append(True))

        _run_worker_in_qthread(qapp, worker)

        assert completed == []
        assert errors == [ui_strings.CATALOG_MUTATION_BUSY]
        assert finished == [True]
        # Original holder must still own the mutation gate.
        assert service.try_acquire_mutation() is False
    finally:
        service.release_mutation()


def test_catalog_sync_worker_releases_mutation_gate_on_cancel_and_error(
    qapp: QApplication,
    tmp_path: Path,
    catalog_stack: tuple[CatalogRepository, CatalogService, Path],
) -> None:
    """Verify CatalogSyncWorker always releases the mutation gate on mid-flight cancel and error."""
    _repo, service, builtin_dir = catalog_stack

    # 1. Mid-flight cooperative cancellation
    file_a = tmp_path / "a.pklz"
    file_b = tmp_path / "b.pklz"
    file_a.write_bytes(b"PKLZ_A")
    file_b.write_bytes(b"PKLZ_B")

    cancel_worker = CatalogSyncWorker(
        catalog_service=service,
        mode=CatalogSyncMode.ADD_FILES,
        paths=[file_a, file_b],
    )
    statuses: list[str] = []
    completed: list[object] = []
    errors: list[str] = []
    finished: list[bool] = []

    cancel_worker.progress_updated.connect(
        lambda _cur, _tot, _name: cancel_worker.cancel(),
        Qt.ConnectionType.DirectConnection,
    )
    cancel_worker.status_changed.connect(statuses.append)
    cancel_worker.sync_completed.connect(completed.append)
    cancel_worker.error_occurred.connect(errors.append)
    cancel_worker.finished.connect(lambda: finished.append(True))

    _run_worker_in_qthread(qapp, cancel_worker)

    assert completed == []
    assert errors == []
    assert ui_strings.CATALOG_SYNC_CANCELLED in statuses
    assert finished == [True]
    # Gate must have been released in finally.
    assert service.try_acquire_mutation() is True
    service.release_mutation()

    # 2. Error path (missing folder)
    err_worker = CatalogSyncWorker(
        catalog_service=service,
        mode=CatalogSyncMode.LINK_FOLDER,
        folder=tmp_path / "missing_folder",
    )
    err_completed: list[object] = []
    err_messages: list[str] = []
    err_finished: list[bool] = []

    err_worker.sync_completed.connect(err_completed.append)
    err_worker.error_occurred.connect(err_messages.append)
    err_worker.finished.connect(lambda: err_finished.append(True))

    _run_worker_in_qthread(qapp, err_worker)

    assert err_completed == []
    assert len(err_messages) == 1
    assert "Directory not found" in err_messages[0]
    assert err_finished == [True]
    # Gate must have been released in finally.
    assert service.try_acquire_mutation() is True
    service.release_mutation()


def test_catalog_copy_worker_copies_external_archive_off_main_thread(
    qapp: QApplication,
    tmp_path: Path,
    catalog_stack: tuple[CatalogRepository, CatalogService, Path],
) -> None:
    """Verify CatalogCopyWorker atomically copies an external .pklz off-thread and releases the gate."""
    _repo, service, builtin_dir = catalog_stack
    main_thread = qapp.thread()

    ext_file = tmp_path / "external_pack-1.pklz"
    ext_file.write_bytes(b"PKLZ_EXTERNAL_BYTES")
    service.add_pklz_files([ext_file])

    worker = CatalogCopyWorker(
        catalog_service=service,
        source_path=ext_file,
        builtin_db_dir=builtin_dir,
    )
    emitter_threads: list[QThread] = []
    statuses: list[str] = []
    completed: list[PklzCatalogEntry] = []
    errors: list[str] = []
    finished: list[bool] = []

    worker.status_changed.connect(
        lambda msg: (
            emitter_threads.append(QThread.currentThread()),
            statuses.append(msg),
        ),
        Qt.ConnectionType.DirectConnection,
    )
    worker.copy_completed.connect(completed.append)
    worker.error_occurred.connect(errors.append)
    worker.finished.connect(lambda: finished.append(True))

    _run_worker_in_qthread(qapp, worker)

    assert emitter_threads and all(t is not main_thread for t in emitter_threads)
    assert statuses == [ui_strings.CATALOG_COPYING_FMT.format(name=ext_file.name)]
    assert errors == []
    assert finished == [True]
    assert len(completed) == 1
    copied_entry = completed[0]
    assert copied_entry.file_path.parent == builtin_dir.resolve()
    assert copied_entry.file_path.read_bytes() == b"PKLZ_EXTERNAL_BYTES"
    assert ext_file.is_file()
    assert service.try_acquire_mutation() is True
    service.release_mutation()


def test_catalog_copy_worker_busy_gate_cancel_and_error_release_gate(
    qapp: QApplication,
    tmp_path: Path,
    catalog_stack: tuple[CatalogRepository, CatalogService, Path],
) -> None:
    """Verify CatalogCopyWorker enforces mutation gate, cooperative cancel, and finally release on error."""
    _repo, service, builtin_dir = catalog_stack

    ext_file = tmp_path / "ext-1.pklz"
    ext_file.write_bytes(b"PKLZ_DATA")

    # 1. Busy gate rejection does not release holder's lock
    assert service.try_acquire_mutation() is True
    try:
        busy_worker = CatalogCopyWorker(
            catalog_service=service,
            source_path=ext_file,
            builtin_db_dir=builtin_dir,
        )
        busy_completed: list[object] = []
        busy_errors: list[str] = []
        busy_finished: list[bool] = []
        busy_worker.copy_completed.connect(busy_completed.append)
        busy_worker.error_occurred.connect(busy_errors.append)
        busy_worker.finished.connect(lambda: busy_finished.append(True))

        _run_worker_in_qthread(qapp, busy_worker)

        assert busy_completed == []
        assert busy_errors == [ui_strings.CATALOG_MUTATION_BUSY]
        assert busy_finished == [True]
        assert service.try_acquire_mutation() is False
    finally:
        service.release_mutation()

    # 2. Pre-cancelled worker exits cleanly without copying
    cancel_worker = CatalogCopyWorker(
        catalog_service=service,
        source_path=ext_file,
        builtin_db_dir=builtin_dir,
    )
    cancel_worker.cancel()
    cancel_completed: list[object] = []
    cancel_errors: list[str] = []
    cancel_finished: list[bool] = []
    cancel_worker.copy_completed.connect(cancel_completed.append)
    cancel_worker.error_occurred.connect(cancel_errors.append)
    cancel_worker.finished.connect(lambda: cancel_finished.append(True))

    _run_worker_in_qthread(qapp, cancel_worker)

    assert cancel_completed == []
    assert cancel_errors == []
    assert cancel_finished == [True]
    assert not (builtin_dir / ext_file.name).exists()
    assert service.try_acquire_mutation() is True
    service.release_mutation()

    # 3. Error path (archive already inside builtin_db_dir) releases gate in finally
    already_builtin = builtin_dir / "inside-1.pklz"
    already_builtin.write_bytes(b"PKLZ_INSIDE")
    err_worker = CatalogCopyWorker(
        catalog_service=service,
        source_path=already_builtin,
        builtin_db_dir=builtin_dir,
    )
    err_completed: list[object] = []
    err_messages: list[str] = []
    err_finished: list[bool] = []
    err_worker.copy_completed.connect(err_completed.append)
    err_worker.error_occurred.connect(err_messages.append)
    err_worker.finished.connect(lambda: err_finished.append(True))

    _run_worker_in_qthread(qapp, err_worker)

    assert err_completed == []
    assert len(err_messages) == 1
    assert "already inside" in err_messages[0].lower()
    assert err_finished == [True]
    assert service.try_acquire_mutation() is True
    service.release_mutation()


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
    mock_service.list_sources.return_value = []
    mock_service.probe_availability.return_value = {
        p: True for p in (db_a, db_b, db_c, db_cached)
    }
    mock_service.get_catalog_summary.return_value = {
        "total_databases": 4,
        "total_tracks": 8,
        "total_hashes": 400,
        "total_size_bytes": 16,
    }

    def _cached_lookup(file_path: Path, allow_offline: bool = False) -> list[str] | None:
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
