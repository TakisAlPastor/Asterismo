"""Unit tests for CatalogSyncWorker, CatalogCopyWorker, and CatalogTrackLoaderWorker contracts."""
from __future__ import annotations

from pathlib import Path
from typing import Iterator
from unittest.mock import create_autospec

from PySide6.QtCore import QThread, Qt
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
from tests.helpers.qt_helpers import run_worker_in_qthread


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

    run_worker_in_qthread(add_worker)
    qapp.processEvents()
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

    run_worker_in_qthread(link_worker)
    qapp.processEvents()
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

    run_worker_in_qthread(sync_worker)
    qapp.processEvents()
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
        run_worker_in_qthread(probe_worker)
        qapp.processEvents()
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

        run_worker_in_qthread(worker)
        qapp.processEvents()

        assert completed == []
        assert errors == [ui_strings.CATALOG_MUTATION_BUSY]
        assert finished == [True]
        assert service.try_acquire_mutation() is False
    finally:
        service.release_mutation()


def test_catalog_sync_worker_releases_mutation_gate_on_mid_flight_cancel(
    qapp: QApplication,
    tmp_path: Path,
    catalog_stack: tuple[CatalogRepository, CatalogService, Path],
) -> None:
    """Verify CatalogSyncWorker releases the mutation gate on mid-flight cooperative cancellation."""
    _repo, service, _builtin_dir = catalog_stack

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

    run_worker_in_qthread(cancel_worker)
    qapp.processEvents()

    assert completed == []
    assert errors == []
    assert ui_strings.CATALOG_SYNC_CANCELLED in statuses
    assert finished == [True]
    assert service.try_acquire_mutation() is True
    service.release_mutation()


def test_catalog_sync_worker_releases_mutation_gate_on_error(
    qapp: QApplication,
    tmp_path: Path,
    catalog_stack: tuple[CatalogRepository, CatalogService, Path],
) -> None:
    """Verify CatalogSyncWorker releases the mutation gate when the sync operation raises."""
    _repo, service, _builtin_dir = catalog_stack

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

    run_worker_in_qthread(err_worker)
    qapp.processEvents()

    assert err_completed == []
    assert len(err_messages) == 1
    assert "Directory not found" in err_messages[0]
    assert err_finished == [True]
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

    run_worker_in_qthread(worker)
    qapp.processEvents()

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


def test_catalog_copy_worker_rejects_when_mutation_gate_busy_without_releasing(
    qapp: QApplication,
    tmp_path: Path,
    catalog_stack: tuple[CatalogRepository, CatalogService, Path],
) -> None:
    """Verify CatalogCopyWorker rejects busy mutation gate without releasing the holder's lock."""
    _repo, service, builtin_dir = catalog_stack
    ext_file = tmp_path / "ext-1.pklz"
    ext_file.write_bytes(b"PKLZ_DATA")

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

        run_worker_in_qthread(busy_worker)
        qapp.processEvents()

        assert busy_completed == []
        assert busy_errors == [ui_strings.CATALOG_MUTATION_BUSY]
        assert busy_finished == [True]
        assert service.try_acquire_mutation() is False
    finally:
        service.release_mutation()


def test_catalog_copy_worker_pre_cancelled_exits_without_copying(
    qapp: QApplication,
    tmp_path: Path,
    catalog_stack: tuple[CatalogRepository, CatalogService, Path],
) -> None:
    """Verify pre-cancelled CatalogCopyWorker exits cleanly without copying and leaves gate free."""
    _repo, service, builtin_dir = catalog_stack
    ext_file = tmp_path / "ext-1.pklz"
    ext_file.write_bytes(b"PKLZ_DATA")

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

    run_worker_in_qthread(cancel_worker)
    qapp.processEvents()

    assert cancel_completed == []
    assert cancel_errors == []
    assert cancel_finished == [True]
    assert not (builtin_dir / ext_file.name).exists()
    assert service.try_acquire_mutation() is True
    service.release_mutation()


def test_catalog_copy_worker_releases_mutation_gate_on_error(
    qapp: QApplication,
    catalog_stack: tuple[CatalogRepository, CatalogService, Path],
) -> None:
    """Verify CatalogCopyWorker releases the mutation gate when copy fails (already inside builtin_dir)."""
    _repo, service, builtin_dir = catalog_stack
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

    run_worker_in_qthread(err_worker)
    qapp.processEvents()

    assert err_completed == []
    assert len(err_messages) == 1
    assert "already inside" in err_messages[0].lower()
    assert err_finished == [True]
    assert service.try_acquire_mutation() is True
    service.release_mutation()


def test_catalog_track_loader_worker_emits_tracks_on_success(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    """Verify CatalogTrackLoaderWorker emits (request_id, names) and finished on success."""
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


def test_catalog_track_loader_worker_emits_error_on_failure(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    """Verify CatalogTrackLoaderWorker emits (request_id, err) and finished on failure."""
    mock_service = create_autospec(CatalogService, instance=True)
    db_file = tmp_path / "pack-1.pklz"
    mock_service.get_database_track_names.side_effect = RuntimeError("corrupt archive")

    worker = CatalogTrackLoaderWorker(
        catalog_service=mock_service,
        request_id=8,
        file_path=db_file,
    )
    loaded: list[tuple[int, list[str]]] = []
    errors: list[tuple[int, str]] = []
    finished: list[bool] = []

    worker.tracks_loaded.connect(lambda req_id, names: loaded.append((req_id, names)))
    worker.error_occurred.connect(lambda req_id, msg: errors.append((req_id, msg)))
    worker.finished.connect(lambda: finished.append(True))

    worker.run()
    assert loaded == []
    assert errors == [(8, "corrupt archive")]
    assert finished == [True]


def test_catalog_sync_worker_emits_entry_indexed_for_new_and_updated_only(
    qapp: QApplication,
    tmp_path: Path,
    catalog_stack: tuple[CatalogRepository, CatalogService, Path],
) -> None:
    """CatalogSyncWorker.entry_indexed emits per new/updated entry across mutation modes and stays silent on skips/probes."""
    _repo, service, builtin_dir = catalog_stack

    # 1. ADD_FILES emits for newly added files, silent when re-added unchanged
    f1 = tmp_path / "solo_a-1.pklz"
    f2 = tmp_path / "solo_b-1.pklz"
    f1.write_bytes(b"PKLZ_A")
    f2.write_bytes(b"PKLZ_B")

    add_entries: list[PklzCatalogEntry] = []
    add_worker = CatalogSyncWorker(
        catalog_service=service,
        mode=CatalogSyncMode.ADD_FILES,
        builtin_db_dir=builtin_dir,
        paths=[f1, f2],
    )
    add_worker.entry_indexed.connect(add_entries.append)
    run_worker_in_qthread(add_worker)
    qapp.processEvents()
    assert [e.file_path for e in add_entries] == [f1.resolve(), f2.resolve()]

    unchanged_entries: list[PklzCatalogEntry] = []
    add_again_worker = CatalogSyncWorker(
        catalog_service=service,
        mode=CatalogSyncMode.ADD_FILES,
        builtin_db_dir=builtin_dir,
        paths=[f1, f2],
    )
    add_again_worker.entry_indexed.connect(unchanged_entries.append)
    run_worker_in_qthread(add_again_worker)
    qapp.processEvents()
    assert unchanged_entries == []

    # 2. LINK_FOLDER emits only for newly discovered files
    ext_dir = tmp_path / "ext_pack"
    ext_dir.mkdir()
    ext_existing = ext_dir / "existing-1.pklz"
    ext_new = ext_dir / "new_pack-1.pklz"
    ext_existing.write_bytes(b"EXT_OLD")
    ext_new.write_bytes(b"EXT_NEW")
    service.add_pklz_files([ext_existing])

    link_entries: list[PklzCatalogEntry] = []
    link_worker = CatalogSyncWorker(
        catalog_service=service,
        mode=CatalogSyncMode.LINK_FOLDER,
        builtin_db_dir=builtin_dir,
        folder=ext_dir,
    )
    link_worker.entry_indexed.connect(link_entries.append)
    run_worker_in_qthread(link_worker)
    qapp.processEvents()
    assert [e.file_path for e in link_entries] == [ext_new.resolve()]

    # 3. SYNC_ALL emits for resized and newly added files only
    ext_new.write_bytes(b"EXT_NEW_RESIZED_PAYLOAD")
    builtin_new = builtin_dir / "builtin_fresh-1.pklz"
    builtin_new.write_bytes(b"BUILTIN_FRESH")

    sync_entries: list[PklzCatalogEntry] = []
    sync_worker = CatalogSyncWorker(
        catalog_service=service,
        mode=CatalogSyncMode.SYNC_ALL,
        builtin_db_dir=builtin_dir,
    )
    sync_worker.entry_indexed.connect(sync_entries.append)
    run_worker_in_qthread(sync_worker)
    qapp.processEvents()
    assert {e.file_path for e in sync_entries} == {
        ext_new.resolve(),
        builtin_new.resolve(),
    }

    # 4. PROBE_AVAILABILITY never emits entry_indexed
    probe_entries: list[PklzCatalogEntry] = []
    probe_worker = CatalogSyncWorker(
        catalog_service=service,
        mode=CatalogSyncMode.PROBE_AVAILABILITY,
    )
    probe_worker.entry_indexed.connect(probe_entries.append)
    run_worker_in_qthread(probe_worker)
    qapp.processEvents()
    assert probe_entries == []


def test_catalog_track_loader_worker_forwards_cancel_event_and_supports_legacy_stub(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    """CatalogTrackLoaderWorker forwards cancel_event when accepted, handles cancel cleanly, and preserves legacy stubs."""
    import threading
    from src.core.fingerprinter.catalog_service import CatalogServiceCancelledError

    db_file = tmp_path / "pack-1.pklz"

    # 1. Legacy stub without cancel_event parameter still succeeds without TypeError
    class _LegacyTrackService:
        def get_database_track_names(self, file_path: Path) -> list[str]:
            return [f"track_from_{file_path.name}"]

    legacy_worker = CatalogTrackLoaderWorker(
        catalog_service=_LegacyTrackService(),  # type: ignore[arg-type]
        request_id=11,
        file_path=db_file,
    )
    loaded: list[tuple[int, list[str]]] = []
    errors: list[tuple[int, str]] = []
    legacy_worker.tracks_loaded.connect(lambda req_id, names: loaded.append((req_id, names)))
    legacy_worker.error_occurred.connect(lambda req_id, msg: errors.append((req_id, msg)))
    legacy_worker.run()
    assert loaded == [(11, ["track_from_pack-1.pklz"])]
    assert errors == []

    # 2. Modern service accepting cancel_event receives worker's cancel_event; cancel emits no error
    received_events: list[threading.Event | None] = []

    class _CancelAwareTrackService:
        def get_database_track_names(
            self,
            file_path: Path,
            cancel_event: threading.Event | None = None,
        ) -> list[str]:
            received_events.append(cancel_event)
            raise CatalogServiceCancelledError("cancelled while waiting for heavy slot")

    cancel_worker = CatalogTrackLoaderWorker(
        catalog_service=_CancelAwareTrackService(),  # type: ignore[arg-type]
        request_id=12,
        file_path=db_file,
    )
    cancel_loaded: list[tuple[int, list[str]]] = []
    cancel_errors: list[tuple[int, str]] = []
    cancel_finished: list[bool] = []
    cancel_worker.tracks_loaded.connect(lambda req_id, names: cancel_loaded.append((req_id, names)))
    cancel_worker.error_occurred.connect(lambda req_id, msg: cancel_errors.append((req_id, msg)))
    cancel_worker.finished.connect(lambda: cancel_finished.append(True))
    cancel_worker.run()

    assert len(received_events) == 1
    assert isinstance(received_events[0], threading.Event)
    assert cancel_loaded == []
    assert cancel_errors == []
    assert cancel_finished == [True]
