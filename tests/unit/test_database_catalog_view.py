"""Behavioral Qt tests for DatabaseCatalogView."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, create_autospec, patch

from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDropEvent
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QPushButton, QSizePolicy, QTreeWidget, QTreeWidgetItem

from src.core.config.models import (
    AppSettings,
    LibrarySourceRecord,
    LibrarySourceType,
    PklzCatalogEntry,
    WorkspacePaths,
)
from src.core.database.catalog_repository import CatalogRepository
from src.core.database.connection import DatabaseManager
from src.core.database.settings_repository import SettingsRepository
from src.core.fingerprinter.builder import FingerprintBuilderService, PklzInspectionStats
from src.core.fingerprinter.catalog_service import CatalogService
from src.ui import strings as ui_strings
from src.ui.components.flow_layout import FlowLayout
from src.ui.theme import SLIM_PROGRESS_HEIGHT
from src.ui.views.database_catalog_view import DatabaseCatalogView, WrappedPathDisplay
from tests.helpers.qt_helpers import wait_for_thread_completion

_CATALOG_THREAD_ATTRS = ("_sync_thread", "_copy_thread", "_track_thread")


def _iter_archive_items(tree: QTreeWidget) -> list[QTreeWidgetItem]:
    """Recursively collect all archive leaf items (those carrying a file path in UserRole)."""
    leaves: list[QTreeWidgetItem] = []

    def _walk(item: QTreeWidgetItem) -> None:
        if item.data(0, Qt.ItemDataRole.UserRole):
            leaves.append(item)
        for idx in range(item.childCount()):
            child = item.child(idx)
            if child is not None:
                _walk(child)

    for idx in range(tree.topLevelItemCount()):
        top = tree.topLevelItem(idx)
        if top is not None:
            _walk(top)
    return leaves


def _visible_track_names(view: DatabaseCatalogView) -> list[str]:
    """Read visible track DisplayRole strings from the Inspector proxy model."""
    return [
        str(view._track_proxy.data(view._track_proxy.index(i, 0), Qt.ItemDataRole.DisplayRole))
        for i in range(view._track_proxy.rowCount())
    ]


def _make_stub_builder() -> MagicMock:
    """Create a FingerprintBuilderService stub returning deterministic PklzInspectionStats."""
    builder = MagicMock(spec=FingerprintBuilderService)

    def _inspect(path: Path, compute_sha256: bool = True) -> PklzInspectionStats:
        return PklzInspectionStats(
            file_path=path,
            track_count=2,
            total_hashes=100,
            stored_hashes=100,
            dropped_hashes=0,
            dropped_percent=0.0,
            sample_rate=11025,
            hashbits=20,
            bucketsize=100,
            maxtime=16384,
            file_size_bytes=path.stat().st_size if path.is_file() else 128,
            sha256_hash="abcd1234" * 8 if compute_sha256 else "",
            track_names=("Track A", "Track B"),
        )

    builder.inspect_pklz.side_effect = _inspect
    return builder


def _build_catalog_stack(
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> tuple[CatalogService, SettingsRepository, Path]:
    settings_repo = SettingsRepository(memory_db, base_dir=tmp_path)
    settings = AppSettings.default(tmp_path)
    settings.paths.ensure_directories()
    settings_repo.save(settings)

    catalog_repo = CatalogRepository(memory_db)
    service = CatalogService(catalog_repo=catalog_repo, builder=_make_stub_builder())
    service.ensure_builtin_source(settings.paths.db_dir)
    return service, settings_repo, settings.paths.db_dir


def test_catalog_view_shows_actionable_empty_state_and_builtin_source_chip(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Empty catalog renders actionable dropzone and non-removable Built-in Library chip."""
    service, settings_repo, _ = _build_catalog_stack(memory_db, tmp_path)
    view = DatabaseCatalogView(catalog_service=service, settings_repo=settings_repo)
    try:
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)

        assert view._archive_stack.currentIndex() == 0

        builtin_chips = [
            frame
            for frame in view._source_strip.findChildren(QFrame)
            if any(
                btn.text() == ui_strings.CATALOG_SOURCE_BUILTIN
                for btn in frame.findChildren(QPushButton, "source_chip_label_btn")
            )
        ]
        assert len(builtin_chips) == 1
        assert builtin_chips[0].findChild(QPushButton, "unlink_source_btn") is None

        btn_texts = {btn.text() for btn in view.findChildren(QPushButton)}
        assert ui_strings.CATALOG_BTN_SYNC_ALL in btn_texts
        assert ui_strings.CATALOG_BTN_ADD_PKLZ in btn_texts
        assert ui_strings.CATALOG_BTN_LINK_FOLDER in btn_texts
    finally:
        view.shutdown_worker()


def test_catalog_view_source_strip_renders_and_unlinks_external_folder(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Linked external folders appear with an unlink button and unlinking removes entries."""
    service, settings_repo, _ = _build_catalog_stack(memory_db, tmp_path)
    ext_dir = tmp_path / "external_libs"
    ext_dir.mkdir()
    ext_file = ext_dir / "euro_01.pklz"
    ext_file.write_bytes(b"PKLZDATA")

    service.link_folder(ext_dir)

    view = DatabaseCatalogView(catalog_service=service, settings_repo=settings_repo)
    try:
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)

        assert view._archive_stack.currentIndex() == 1
        assert view._tree_widget.topLevelItemCount() == 1

        unlink_buttons = view._source_strip.findChildren(QPushButton, "unlink_source_btn")
        assert len(unlink_buttons) == 1

        updated_signals: list[bool] = []
        view.catalog_updated.connect(lambda: updated_signals.append(True))

        unlink_buttons[0].click()

        assert len(updated_signals) == 1
        assert view._tree_widget.topLevelItemCount() == 0
        assert view._archive_stack.currentIndex() == 0
        assert ext_file.is_file()
    finally:
        view.shutdown_worker()


def test_catalog_view_add_files_and_link_folder_run_asynchronously(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """+ Add .pklz... and + Link Folder... index archives off-thread and emit catalog_updated."""
    service, settings_repo, _ = _build_catalog_stack(memory_db, tmp_path)
    standalone = tmp_path / "standalone.pklz"
    standalone.write_bytes(b"PKLZ1")

    folder = tmp_path / "linked_folder"
    folder.mkdir()
    (folder / "folder_db.pklz").write_bytes(b"PKLZ2")

    view = DatabaseCatalogView(catalog_service=service, settings_repo=settings_repo)
    try:
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)

        updated_count = 0

        def _inc() -> None:
            nonlocal updated_count
            updated_count += 1

        view.catalog_updated.connect(_inc)

        with patch(
            "src.ui.views.database_catalog_view.QFileDialog.getOpenFileNames",
            return_value=([str(standalone)], "PKLZ (*.pklz)"),
        ):
            view.on_add_pklz_files()
            wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)

        assert view._tree_widget.topLevelItemCount() == 1
        assert updated_count == 1

        with patch(
            "src.ui.views.database_catalog_view.QFileDialog.getExistingDirectory",
            return_value=str(folder),
        ):
            view.on_link_folder()
            wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)

        assert view._tree_widget.topLevelItemCount() == 2
        assert updated_count == 2
    finally:
        view.shutdown_worker()


def test_catalog_view_drag_and_drop_links_pklz_file(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Dropping a .pklz file onto DatabaseCatalogView links it asynchronously."""
    service, settings_repo, _ = _build_catalog_stack(memory_db, tmp_path)
    dropped = tmp_path / "dropped.pklz"
    dropped.write_bytes(b"PKLZDROP")

    view = DatabaseCatalogView(catalog_service=service, settings_repo=settings_repo)
    try:
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)

        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(dropped))])
        drop_event = QDropEvent(
            QPointF(10.0, 10.0),
            Qt.DropAction.CopyAction,
            mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        view.dropEvent(drop_event)
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)

        assert view._tree_widget.topLevelItemCount() == 1
    finally:
        view.shutdown_worker()


def test_catalog_view_context_actions_remove_reveal_and_copy_to_builtin(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Context actions enable Copy only for external entries, copy async, reveal, and remove metadata-only."""
    service, settings_repo, builtin_dir = _build_catalog_stack(memory_db, tmp_path)
    ext_file = tmp_path / "ext_db.pklz"
    ext_file.write_bytes(b"EXTERNAL_PKLZ")
    builtin_file = builtin_dir / "builtin_db.pklz"
    builtin_file.write_bytes(b"BUILTIN_PKLZ")

    service.add_pklz_files([ext_file, builtin_file])

    view = DatabaseCatalogView(catalog_service=service, settings_repo=settings_repo)
    try:
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)

        assert view._can_copy_to_builtin(ext_file) is True
        assert view._can_copy_to_builtin(builtin_file) is False

        with patch("src.ui.views.database_catalog_view.QDesktopServices.openUrl") as mock_open:
            view.reveal_entry_in_file_manager(ext_file)
            mock_open.assert_called_once()
            assert Path(mock_open.call_args[0][0].toLocalFile()) == ext_file.parent

        view.start_copy_to_builtin(ext_file)
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)
        assert ext_file.is_file()
        assert (builtin_dir / "ext_db.pklz").is_file()

        removed_file = builtin_dir / "builtin_db.pklz"
        for item in _iter_archive_items(view._tree_widget):
            if Path(item.data(0, Qt.ItemDataRole.UserRole)) == removed_file:
                view._tree_widget.setCurrentItem(item)
                break

        view.remove_selected_entry()
        assert removed_file.is_file()
        remaining_paths = {
            Path(item.data(0, Qt.ItemDataRole.UserRole))
            for item in _iter_archive_items(view._tree_widget)
        }
        assert removed_file not in remaining_paths
    finally:
        view.shutdown_worker()


def test_catalog_view_offline_tracks_from_cache_and_zero_is_file_in_filter(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Filtering does not call Path.is_file(), and offline entries inspect cached tracks."""
    service, settings_repo, _ = _build_catalog_stack(memory_db, tmp_path)
    offline_file = tmp_path / "usb_drive_db.pklz"
    offline_file.write_bytes(b"USB_PKLZ")
    service.add_pklz_files([offline_file])
    offline_file.unlink()

    view = DatabaseCatalogView(catalog_service=service, settings_repo=settings_repo)
    try:
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)

        with patch.object(Path, "is_file", side_effect=AssertionError("is_file called in filter")):
            view._apply_filter("usb_drive")

        leaves = _iter_archive_items(view._tree_widget)
        assert len(leaves) == 1
        item = leaves[0]
        assert ui_strings.SCANNER_DB_OFFLINE_PREFIX in item.text(0)

        view._tree_widget.setCurrentItem(item)
        qapp.processEvents()
        assert view._track_proxy.rowCount() == 2
        assert not view._offline_badge.isHidden()
    finally:
        view.shutdown_worker()


def test_catalog_view_bounded_shutdown_stops_active_track_worker(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    """shutdown_worker cooperatively cancels and stops an active track-loader worker cleanly."""
    db_file = tmp_path / "slow.pklz"
    db_file.write_bytes(b"PKLZ")

    entry = PklzCatalogEntry(
        id=1,
        file_path=db_file,
        file_name=db_file.name,
        prefix_label="slow",
        batch_index=1,
        track_count=1,
        total_hashes=10,
        file_size_bytes=4,
        sha256_hash="sha_slow",
    )
    mock_service = create_autospec(CatalogService, instance=True)
    mock_service.list_catalog.return_value = [entry]
    mock_service.list_sources.return_value = []
    mock_service.probe_availability.return_value = {db_file: True}
    mock_service.get_catalog_summary.return_value = {
        "total_databases": 1,
        "total_tracks": 1,
        "total_hashes": 10,
        "total_size_bytes": 4,
    }
    mock_service.get_cached_database_track_names.return_value = None

    started = threading.Event()
    release = threading.Event()

    def _slow_tracks(_path: Path) -> list[str]:
        started.set()
        release.wait(timeout=3.0)
        return ["Slow Track"]

    mock_service.get_database_track_names.side_effect = _slow_tracks

    settings_repo = create_autospec(SettingsRepository, instance=True)
    settings_repo.load.return_value = AppSettings(paths=WorkspacePaths.default(tmp_path))

    view = DatabaseCatalogView(catalog_service=mock_service, settings_repo=settings_repo)
    try:
        leaves = _iter_archive_items(view._tree_widget)
        assert len(leaves) == 1
        view._tree_widget.setCurrentItem(leaves[0])
        qapp.processEvents()
        assert started.wait(timeout=2.0)
        assert view._track_thread is not None

        release.set()
        assert view.shutdown_worker(timeout_ms=2000) is True
        assert view._sync_thread is None
        assert view._copy_thread is None
        assert view._track_thread is None
    finally:
        release.set()
        view.shutdown_worker(timeout_ms=2000)


def test_database_catalog_view_rapid_selection_latest_wins_and_cache_hit(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify cache hit skips QThread, rapid clicks queue only latest request, and stale results are discarded."""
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
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)
        items_by_name = {
            Path(it.data(0, Qt.ItemDataRole.UserRole)).name: it
            for it in _iter_archive_items(view._tree_widget)
        }

        # 1. Cache hit renders immediately without spawning a thread
        view._tree_widget.setCurrentItem(items_by_name["db_cached.pklz"])
        qapp.processEvents()
        assert view._track_thread is None
        assert _visible_track_names(view) == [
            "Cached Track 1",
            "Cached Track 2",
        ]

        # 2. Uncached db_a starts background worker and displays loading text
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

        assert view._track_thread is first_thread
        assert view._pending_track_request is not None
        assert view._pending_track_request[1].resolve() == db_c.resolve()

        # Release db_a and pump Qt events until queued db_c runs and tears down cleanly
        release_a.set()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and (
            not finished_c.is_set() or view._track_thread is not None
        ):
            qapp.sendPostedEvents()
            qapp.processEvents()
            time.sleep(0.005)

        assert finished_c.is_set()
        assert db_b.resolve() not in loaded_paths
        assert loaded_paths == [db_a.resolve(), db_c.resolve()]
        assert _visible_track_names(view) == [
            "Track C1",
            "Track C2",
        ]
        assert view._tracks_count_label.text() == ui_strings.CATALOG_TRACKS_COUNT_FMT.format(count=2)

        # 4. _shutting_down guard blocks late spawns and clears pending requests
        view.request_cancel()
        assert view._shutting_down is True
        assert view._pending_track_request is None
    finally:
        release_a.set()
        view.shutdown_worker(timeout_ms=2000)


def test_catalog_view_coalesces_live_entry_burst_and_flushes_on_completion(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Rapid entry_indexed bursts coalesce via fixed-window timer, update mid-sync, and flush on completion."""
    service, settings_repo, _ = _build_catalog_stack(memory_db, tmp_path)

    folder = tmp_path / "burst_folder"
    folder.mkdir()
    pklz_files = []
    for idx in range(1, 7):
        p = folder / f"pack_{idx:02d}.pklz"
        p.write_bytes(b"PKLZ" * idx)
        pklz_files.append(p)

    mid_sync_reached = threading.Event()
    release_rest = threading.Event()
    orig_inspect = service._builder.inspect_pklz.side_effect

    def _gated_inspect(path: Path, compute_sha256: bool = True) -> PklzInspectionStats:
        if path.name == "pack_04.pklz":
            mid_sync_reached.set()
            release_rest.wait(timeout=3.0)
        return orig_inspect(path, compute_sha256=compute_sha256)

    service._builder.inspect_pklz.side_effect = _gated_inspect

    view = DatabaseCatalogView(catalog_service=service, settings_repo=settings_repo)
    try:
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)
        view._live_refresh_timer.setInterval(40)

        emitted_entries: list[PklzCatalogEntry] = []
        view.catalog_entry_indexed.connect(emitted_entries.append)

        list_calls = 0
        orig_list = service.list_catalog

        def _counting_list() -> list[PklzCatalogEntry]:
            nonlocal list_calls
            list_calls += 1
            return orig_list()

        with patch.object(service, "list_catalog", side_effect=_counting_list):
            with patch(
                "src.ui.views.database_catalog_view.QFileDialog.getExistingDirectory",
                return_value=str(folder),
            ):
                view.on_link_folder()

            assert mid_sync_reached.wait(timeout=2.0)

            # Pump Qt events past the coalescing interval while the worker is paused mid-sync
            deadline = time.monotonic() + 0.35
            while time.monotonic() < deadline and len(_iter_archive_items(view._tree_widget)) < 3:
                qapp.sendPostedEvents()
                qapp.processEvents()
                time.sleep(0.01)

            # First 3 entries arrived and refreshed mid-sync without waiting for completion
            assert len(_iter_archive_items(view._tree_widget)) >= 3
            assert int(view._card_databases[1].text().replace(",", "")) >= 3
            assert len(emitted_entries) >= 3
            # Coalesced: fewer SQLite refreshes than individual entries emitted
            assert list_calls < len(emitted_entries) or list_calls <= 2

            release_rest.set()
            wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)

            # Final authoritative flush happened immediately and cancelled any pending timer
            assert not view._live_refresh_timer.isActive()
            assert len(_iter_archive_items(view._tree_widget)) == 6
            assert view._card_databases[1].text() == "6"
            assert len(emitted_entries) == 6

            calls_after_completion = list_calls
            # Wait past timer interval to confirm no trailing duplicate reload fires
            end_wait = time.monotonic() + 0.1
            while time.monotonic() < end_wait:
                qapp.processEvents()
                time.sleep(0.01)
            assert list_calls == calls_after_completion
    finally:
        release_rest.set()
        view.shutdown_worker(timeout_ms=2000)


def test_catalog_view_live_refresh_preserves_selection_filter_scroll_and_updates_offline_cache(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """External live entry marks offline path online without disk I/O and preserves filter, selection, and scroll."""
    service, settings_repo, _ = _build_catalog_stack(memory_db, tmp_path)

    files: list[Path] = []
    for idx in range(1, 26):
        p = tmp_path / f"euro_pack_{idx:02d}.pklz"
        p.write_bytes(b"PKLZDATA")
        files.append(p)
    service.add_pklz_files(files)

    view = DatabaseCatalogView(catalog_service=service, settings_repo=settings_repo)
    view.resize(900, 360)
    view.show()
    try:
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)
        view._live_refresh_timer.setInterval(30)

        # Mark one entry offline in memory cache and re-render
        target_offline_entry = service.list_catalog()[0]
        view._availability_cache[target_offline_entry.file_path] = False
        view.refresh_catalog(probe_availability=False)
        assert view._card_offline[1].text() == "1"

        # Apply filter, select a middle row, and scroll down
        view._search_input.setText("euro_pack")
        qapp.processEvents()
        leaves = _iter_archive_items(view._tree_widget)
        selected_item = leaves[12]
        assert selected_item is not None
        selected_path = selected_item.data(0, Qt.ItemDataRole.UserRole)
        view._tree_widget.setCurrentItem(selected_item)
        vbar = view._tree_widget.verticalScrollBar()
        vbar.setValue(max(1, vbar.maximum() // 2))
        qapp.processEvents()
        saved_scroll = vbar.value()

        # External live entry notification must NOT re-emit catalog_entry_indexed and must NOT touch Path.is_file
        re_emitted: list[object] = []
        view.catalog_entry_indexed.connect(re_emitted.append)

        with patch.object(Path, "is_file", side_effect=AssertionError("is_file called on UI thread")):
            view.on_external_catalog_entry_indexed(target_offline_entry)
            deadline = time.monotonic() + 0.3
            while time.monotonic() < deadline and view._live_refresh_timer.isActive():
                qapp.processEvents()
                time.sleep(0.01)
            qapp.processEvents()

        assert re_emitted == []
        assert view._availability_cache[target_offline_entry.file_path] is True
        assert view._card_offline[1].text() == "0"
        assert view._search_input.text() == "euro_pack"
        current_items = view._tree_widget.selectedItems()
        assert len(current_items) == 1
        assert current_items[0].data(0, Qt.ItemDataRole.UserRole) == selected_path
        if saved_scroll > 0:
            assert vbar.value() == saved_scroll
    finally:
        view.close()
        view.shutdown_worker(timeout_ms=2000)


def test_catalog_view_refresh_computes_summary_with_single_query(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    """refresh_catalog computes metric cards directly from list_catalog() without calling get_catalog_summary()."""
    entries = [
        PklzCatalogEntry(
            id=1,
            file_path=tmp_path / "a.pklz",
            file_name="a.pklz",
            prefix_label="a",
            batch_index=1,
            track_count=10,
            total_hashes=500,
            file_size_bytes=2048,
            sha256_hash="sha_a",
        ),
        PklzCatalogEntry(
            id=2,
            file_path=tmp_path / "b.pklz",
            file_name="b.pklz",
            prefix_label="b",
            batch_index=2,
            track_count=15,
            total_hashes=750,
            file_size_bytes=4096,
            sha256_hash="sha_b",
        ),
    ]
    mock_service = create_autospec(CatalogService, instance=True)
    mock_service.list_catalog.return_value = entries
    mock_service.list_sources.return_value = []
    mock_service.probe_availability.return_value = {e.file_path: True for e in entries}
    mock_service.get_catalog_summary.side_effect = AssertionError(
        "get_catalog_summary should not be called by refresh_catalog"
    )

    settings_repo = create_autospec(SettingsRepository, instance=True)
    settings_repo.load.return_value = AppSettings(paths=WorkspacePaths.default(tmp_path))

    view = DatabaseCatalogView(catalog_service=mock_service, settings_repo=settings_repo)
    try:
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)
        mock_service.list_catalog.reset_mock()

        view.refresh_catalog(probe_availability=False)

        assert mock_service.list_catalog.call_count == 1
        assert mock_service.get_catalog_summary.call_count == 0
        assert view._card_databases[1].text() == "2"
        assert view._card_tracks[1].text() == "25"
        assert view._card_size[1].text() == "6.0 KB"
    finally:
        view.shutdown_worker(timeout_ms=2000)


def test_catalog_view_shutdown_stops_coalescing_timer_and_disconnects_entry_indexed(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    """shutdown_worker stops pending coalescing timers and prevents late refreshes."""
    mock_service = create_autospec(CatalogService, instance=True)
    mock_service.list_catalog.return_value = []
    mock_service.list_sources.return_value = []
    mock_service.probe_availability.return_value = {}

    settings_repo = create_autospec(SettingsRepository, instance=True)
    settings_repo.load.return_value = AppSettings(paths=WorkspacePaths.default(tmp_path))

    view = DatabaseCatalogView(catalog_service=mock_service, settings_repo=settings_repo)
    try:
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)
        view._live_refresh_timer.setInterval(30)
        mock_service.list_catalog.reset_mock()

        view.schedule_live_refresh()
        assert view._live_refresh_timer.isActive()

        assert view.shutdown_worker(timeout_ms=2000) is True
        assert not view._live_refresh_timer.isActive()

        end_wait = time.monotonic() + 0.1
        while time.monotonic() < end_wait:
            qapp.processEvents()
            time.sleep(0.01)

        assert mock_service.list_catalog.call_count == 0
    finally:
        view.shutdown_worker(timeout_ms=2000)


def test_catalog_view_status_strip_and_slim_progress_during_sync_and_probe(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Status strip and borderless 4px slim-progress show centralized progress during mutations, stay hidden on probe and idle."""
    service, settings_repo, _ = _build_catalog_stack(memory_db, tmp_path)

    long_name = "super_long_eurodance_1994_vinyl_rip_archive_collection_volume_01.pklz"
    long_file = tmp_path / long_name
    long_file.write_bytes(b"PKLZLONG")

    started = threading.Event()
    release = threading.Event()
    orig_inspect = service._builder.inspect_pklz.side_effect

    def _gated_inspect(path: Path, compute_sha256: bool = True) -> PklzInspectionStats:
        started.set()
        release.wait(timeout=3.0)
        return orig_inspect(path, compute_sha256=compute_sha256)

    service._builder.inspect_pklz.side_effect = _gated_inspect

    view = DatabaseCatalogView(catalog_service=service, settings_repo=settings_repo)
    try:
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)

        # Idle state: hidden strip & borderless slim-progress rail
        assert view._status_bar.property("class") == "scan-status-bar"
        assert view._status_bar.isHidden()
        assert view._progress_bar.property("class") == "slim-progress"
        assert view._progress_bar.height() == SLIM_PROGRESS_HEIGHT or (
            view._progress_bar.maximumHeight() == SLIM_PROGRESS_HEIGHT
            and view._progress_bar.minimumHeight() == SLIM_PROGRESS_HEIGHT
        )
        assert view._progress_bar.isHidden()
        assert view._status_label.sizePolicy().horizontalPolicy() == QSizePolicy.Policy.Ignored
        assert view._progress_metric_label.property("class") == "mono"

        # Read-only availability probe keeps strip and progress bar hidden
        view.probe_availability_async()
        assert view._status_bar.isHidden()
        assert view._progress_bar.isHidden()
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)
        assert view._status_bar.isHidden()
        assert view._progress_bar.isHidden()

        # Active mutation shows strip + progress bar with centralized copy, tooltip, and tabular metric
        with patch(
            "src.ui.views.database_catalog_view.QFileDialog.getOpenFileNames",
            return_value=([str(long_file)], "PKLZ (*.pklz)"),
        ):
            view.on_add_pklz_files()

        assert started.wait(timeout=2.0)
        qapp.sendPostedEvents()
        qapp.processEvents()

        assert not view._status_bar.isHidden()
        assert not view._progress_bar.isHidden()

        # Drive progress slot with a full path to verify bare filename extraction, tooltip, and tabular counter
        view._on_sync_progress(1, 4, str(long_file))
        expected_status = ui_strings.CATALOG_INDEXING_ITEM_FMT.format(filename=long_name)
        expected_metric = ui_strings.CATALOG_PROGRESS_METRIC_FMT.format(
            current=1, total=4, percent=25
        )
        assert view._status_label.text() == expected_status
        assert view._status_label.toolTip() == expected_status
        assert view._progress_metric_label.text() == expected_metric
        assert view._progress_bar.value() == 25

        release.set()
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)

        # Teardown hides strip & progress rail cleanly when idle
        assert view._status_bar.isHidden()
        assert view._progress_bar.isHidden()
        assert view._progress_metric_label.text() == ""
    finally:
        release.set()
        view.shutdown_worker(timeout_ms=2000)


def test_catalog_view_copy_to_builtin_shows_indeterminate_progress_and_hides_on_teardown(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Copy to Built-in Library shows status strip and indeterminate slim progress, then hides on teardown."""
    service, settings_repo, _ = _build_catalog_stack(memory_db, tmp_path)
    ext_file = tmp_path / "external_copy_target.pklz"
    ext_file.write_bytes(b"EXT_COPY_DATA")
    service.add_pklz_files([ext_file])

    started = threading.Event()
    release = threading.Event()
    orig_copy = service.copy_to_library

    def _gated_copy(*args, **kwargs):
        started.set()
        release.wait(timeout=3.0)
        return orig_copy(*args, **kwargs)

    view = DatabaseCatalogView(catalog_service=service, settings_repo=settings_repo)
    try:
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)

        with patch.object(service, "copy_to_library", side_effect=_gated_copy):
            view.start_copy_to_builtin(ext_file)
            assert started.wait(timeout=2.0)
            qapp.sendPostedEvents()
            qapp.processEvents()

            expected_copy_text = ui_strings.CATALOG_COPYING_FMT.format(name=ext_file.name)
            assert not view._status_bar.isHidden()
            assert not view._progress_bar.isHidden()
            assert view._progress_bar.minimum() == 0
            assert view._progress_bar.maximum() == 0
            assert view._status_label.text() == expected_copy_text
            assert view._status_label.toolTip() == expected_copy_text

            release.set()
            wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)

        assert view._status_bar.isHidden()
        assert view._progress_bar.isHidden()
        assert view._progress_bar.maximum() == 100
    finally:
        release.set()
        view.shutdown_worker(timeout_ms=2000)


def test_catalog_view_clean_missing_uses_centralized_string(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """clean_missing_entries formats status and log copy via CATALOG_CLEANED_MISSING_FMT."""
    service, settings_repo, _ = _build_catalog_stack(memory_db, tmp_path)
    missing_file = tmp_path / "vanished.pklz"
    missing_file.write_bytes(b"PKLZ")
    service.add_pklz_files([missing_file])
    missing_file.unlink()

    view = DatabaseCatalogView(catalog_service=service, settings_repo=settings_repo)
    try:
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)
        logs: list[str] = []
        view.log_requested.connect(logs.append)

        view.clean_missing_entries()
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)

        expected = ui_strings.CATALOG_CLEANED_MISSING_FMT.format(count=1)
        assert any(expected in line for line in logs)
    finally:
        view.shutdown_worker(timeout_ms=2000)


def test_catalog_view_tree_flat_toggle_numeric_sorting_delete_noop_and_availability_rerender(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Tree|Flat toggle renders distinct columns, numeric/natural sort, Delete no-op on folders, and full re-render on probe."""
    service, settings_repo, _ = _build_catalog_stack(memory_db, tmp_path)
    db_root = tmp_path / "DB"
    sub_dir = db_root / "watzatsong"
    sub_dir.mkdir(parents=True)
    f2 = sub_dir / "batch-2.pklz"
    f10 = sub_dir / "batch-10.pklz"
    f2.write_bytes(b"A" * 900)
    f10.write_bytes(b"B" * 2500)

    service._repo.upsert_source(db_root, LibrarySourceType.FOLDER, is_builtin=False)
    service._repo.upsert_entry(
        file_path=f2,
        prefix_label="wzs",
        batch_index=2,
        track_count=20,
        total_hashes=200,
        file_size_bytes=900_000,
        sha256_hash="2" * 64,
    )
    service._repo.upsert_entry(
        file_path=f10,
        prefix_label="wzs",
        batch_index=10,
        track_count=100,
        total_hashes=1000,
        file_size_bytes=2_000_000,
        sha256_hash="a" * 64,
    )

    view = DatabaseCatalogView(catalog_service=service, settings_repo=settings_repo)
    try:
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)

        # Default Tree mode: 4 columns, collapsed root, rolled-up metrics
        assert view._view_mode == "tree"
        assert view._tree_widget.columnCount() == 4
        assert view._tree_widget.topLevelItemCount() == 1
        db_item = view._tree_widget.topLevelItem(0)
        assert db_item.text(0) == "DB"
        assert db_item.text(1) == "120"
        assert db_item.isExpanded() is False

        # Delete shortcut on folder node is a no-op
        view._tree_widget.setCurrentItem(db_item)
        view.remove_selected_entry()
        assert len(service.list_catalog()) == 2

        # Expand state preserved across refresh
        db_item.setExpanded(True)
        view.refresh_catalog(probe_availability=False)
        assert view._tree_widget.topLevelItem(0).isExpanded() is True

        # Switch to Flat mode: 5 columns with Location = "DB / watzatsong" and numeric/natural sort
        view.set_view_mode("flat")
        assert view._tree_widget.columnCount() == 5
        assert view._tree_widget.topLevelItemCount() == 2

        view._tree_widget.sortItems(2, Qt.SortOrder.AscendingOrder)  # Tracks
        assert [view._tree_widget.topLevelItem(i).text(0) for i in range(2)] == [
            "batch-2.pklz",
            "batch-10.pklz",
        ]
        assert view._tree_widget.topLevelItem(0).text(1) == "DB / watzatsong"

        view._tree_widget.sortItems(0, Qt.SortOrder.AscendingOrder)  # Natural Name
        assert [view._tree_widget.topLevelItem(i).text(0) for i in range(2)] == [
            "batch-2.pklz",
            "batch-10.pklz",
        ]

        # Availability probe marking f10 offline triggers full re-render in Tree mode
        view.set_view_mode("tree")
        view._on_availability_probed({f2.resolve(): True, f10.resolve(): False})
        assert view._card_offline[1].text() == "1"
        leaves = _iter_archive_items(view._tree_widget)
        off_leaf = next(it for it in leaves if "batch-10.pklz" in it.text(0))
        assert ui_strings.SCANNER_DB_OFFLINE_PREFIX in off_leaf.text(0)
    finally:
        view.shutdown_worker(timeout_ms=2000)


def test_catalog_view_flow_layout_source_chip_filtering_no_mkdir_and_lexical_builtin(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Source strip uses FlowLayout, chip labels toggle deepest-source-wins filtering, _open_directory never calls mkdir, and _can_copy_to_builtin is lexical."""
    service, settings_repo, builtin_dir = _build_catalog_stack(memory_db, tmp_path)
    parent_dir = tmp_path / "DB"
    nested_dir = parent_dir / "watzatsong"
    nested_dir.mkdir(parents=True)

    f_builtin = builtin_dir / "builtin.pklz"
    f_parent = parent_dir / "parent.pklz"
    f_nested = nested_dir / "nested.pklz"
    for f in (f_builtin, f_parent, f_nested):
        f.write_bytes(b"PKLZ")

    service.link_folder(parent_dir)
    service.link_folder(nested_dir)
    service.add_pklz_files([f_builtin])

    view = DatabaseCatalogView(catalog_service=service, settings_repo=settings_repo)
    try:
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)
        assert isinstance(view._chips_layout, FlowLayout)

        # Click 'DB' chip -> deepest-source-wins keeps parent.pklz, excludes nested.pklz & builtin.pklz
        label_btns = {
            btn.text(): btn
            for btn in view._source_strip.findChildren(QPushButton, "source_chip_label_btn")
        }
        assert {"Built-in Library", "DB", "watzatsong"} <= set(label_btns.keys())

        label_btns["DB"].click()
        assert [Path(it.data(0, Qt.ItemDataRole.UserRole)).name for it in _iter_archive_items(view._tree_widget)] == [
            "parent.pklz"
        ]

        # Flat mode respects the same deepest-source-wins chip filter
        view.set_view_mode("flat")
        assert [view._tree_widget.topLevelItem(i).text(0) for i in range(view._tree_widget.topLevelItemCount())] == [
            "parent.pklz"
        ]

        # Clicking 'DB' chip again clears filter
        label_btns = {
            btn.text(): btn
            for btn in view._source_strip.findChildren(QPushButton, "source_chip_label_btn")
        }
        label_btns["DB"].click()
        assert view._active_source_filter is None
        assert view._tree_widget.topLevelItemCount() == 3

        # Unlinking active filtered source clears filter cleanly
        label_btns = {
            btn.text(): btn
            for btn in view._source_strip.findChildren(QPushButton, "source_chip_label_btn")
        }
        label_btns["watzatsong"].click()
        assert view._active_source_filter == nested_dir.resolve()
        view.unlink_folder(nested_dir.resolve())
        assert view._active_source_filter is None

        # _open_directory never calls Path.mkdir and _can_copy_to_builtin never calls Path.resolve
        resolved_parent = f_parent.resolve()
        resolved_builtin = f_builtin.resolve()
        opened: list[Path] = []
        with monkeypatch.context() as mp:
            mp.setattr(Path, "mkdir", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("mkdir forbidden")))
            mp.setattr(Path, "resolve", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("resolve forbidden")))
            mp.setattr(
                "src.ui.views.database_catalog_view.QDesktopServices.openUrl",
                lambda url: opened.append(Path(url.toLocalFile())) or True,
            )
            view._open_directory(parent_dir)
            can_copy_ext = view._can_copy_to_builtin(resolved_parent)
            can_copy_bi = view._can_copy_to_builtin(resolved_builtin)

        assert opened == [parent_dir]
        assert can_copy_ext is True
        assert can_copy_bi is False
    finally:
        view.shutdown_worker(timeout_ms=2000)


def test_catalog_view_dual_inspector_archive_folder_track_search_and_zero_io_offline(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
    monkeypatch,
) -> None:
    """3-page Dual Inspector supports archive metadata/SHA copy/clean track search/zero-IO offline, folder scoped actions, and mutation gating."""
    service, settings_repo, builtin_dir = _build_catalog_stack(memory_db, tmp_path)
    db_root = tmp_path / "DB"
    sub_dir = db_root / "watzatsong"
    sub_dir.mkdir(parents=True)

    f_builtin = builtin_dir / "bi.pklz"
    f_ext = sub_dir / "ext.pklz"
    f_standalone = tmp_path / "alone.pklz"
    for f in (f_builtin, f_ext, f_standalone):
        f.write_bytes(b"PKLZDATA")

    service._repo.upsert_source(db_root, LibrarySourceType.FOLDER, is_builtin=False)
    e_bi = service._repo.upsert_entry(
        file_path=f_builtin, prefix_label="bi", track_count=1, total_hashes=10, file_size_bytes=8, sha256_hash="1" * 64
    )
    e_ext = service._repo.upsert_entry(
        file_path=f_ext, prefix_label="wzs", track_count=2, total_hashes=200, file_size_bytes=512, sha256_hash="f" * 64
    )
    e_alone = service._repo.upsert_entry(
        file_path=f_standalone, prefix_label="alone", track_count=1, total_hashes=50, file_size_bytes=128, sha256_hash="9" * 64
    )
    service._repo.upsert_track_cache(
        e_ext.id,
        [r"C:\rips\Unknown 1986.mp3", "/home/user/Demo.flac"],
    )
    service._repo.upsert_track_cache(e_bi.id, ["Builtin Track.wav"])
    service._repo.upsert_track_cache(e_alone.id, ["Standalone Track.mp3"])

    # Make f_ext offline on disk
    f_ext.unlink()

    view = DatabaseCatalogView(catalog_service=service, settings_repo=settings_repo)
    try:
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)

        # Page 0: Empty when nothing selected
        assert view._inspector_stack.currentIndex() == 0
        empty_labels = view._inspector_stack.widget(0).findChildren(QLabel)
        assert any(lbl.text() == ui_strings.CATALOG_EMPTY_INSPECTOR for lbl in empty_labels)

        # Select offline archive f_ext with Path.resolve/is_file/stat forbidden -> zero-disk-I/O inspection!
        leaves = _iter_archive_items(view._tree_widget)
        ext_item = next(it for it in leaves if "ext.pklz" in it.text(0))

        def _forbid(*_a, **_k):
            raise AssertionError("Disk I/O forbidden during offline archive inspection")

        with monkeypatch.context() as mp:
            mp.setattr(Path, "resolve", _forbid)
            mp.setattr(Path, "is_file", _forbid)
            mp.setattr(Path, "stat", _forbid)
            view._tree_widget.setCurrentItem(ext_item)
            qapp.processEvents()

        assert view._inspector_stack.currentIndex() == 1
        assert not view._offline_badge.isHidden()
        assert view._details_sha256_label.text() == f"{'f' * 8}\u2026{'f' * 8}"
        assert view._details_sha256_label.toolTip() == "f" * 64
        assert view._details_path_label.text() == str(f_ext)
        assert view._details_path_label.toolTip() == str(f_ext)
        assert view._inspector_remove_btn.property("class") == "ghost-danger"
        assert view._inspector_reveal_btn.isEnabled() is False
        assert view._inspector_copy_builtin_btn.isEnabled() is False
        assert _visible_track_names(view) == ["Unknown 1986.mp3", "Demo.flac"]
        assert (
            view._track_proxy.data(view._track_proxy.index(0, 0), Qt.ItemDataRole.ToolTipRole)
            == r"C:\rips\Unknown 1986.mp3"
        )

        # Live track search filters by clean filename and updates counter
        view._track_filter_input.setText("1986")
        assert _visible_track_names(view) == ["Unknown 1986.mp3"]
        assert view._tracks_count_label.text() == ui_strings.CATALOG_TRACKS_FILTERED_COUNT_FMT.format(
            visible=1, total=2
        )

        # Copy SHA-256 button copies full 64-char digest to clipboard and starts transient timer
        view._btn_copy_sha256.click()
        assert QApplication.clipboard().text() == "f" * 64
        assert view._btn_copy_sha256.text() == ui_strings.CATALOG_INSPECTOR_BTN_COPIED
        assert view._sha_copy_timer.isActive() is True

        # Page 2: Folder Inspector level-scoped buttons
        # 1. External root DB: Open, Sync, Unlink all visible
        db_root_item = next(
            view._tree_widget.topLevelItem(i)
            for i in range(view._tree_widget.topLevelItemCount())
            if view._tree_widget.topLevelItem(i).text(0) == "DB"
        )
        view._tree_widget.setCurrentItem(db_root_item)
        assert view._inspector_stack.currentIndex() == 2
        assert not view._folder_open_btn.isHidden()
        assert not view._folder_sync_btn.isHidden()
        assert not view._folder_unlink_btn.isHidden()
        assert view._folder_unlink_btn.property("class") == "ghost-danger"
        assert view._folder_path_label.text() == str(db_root)
        assert view._folder_metric_offline.text() == "1"

        # Mutation gating disables Inspector mutation buttons
        view._set_mutation_controls_enabled(False)
        assert view._folder_sync_btn.isEnabled() is False
        assert view._folder_unlink_btn.isEnabled() is False
        view._set_mutation_controls_enabled(True)
        assert view._folder_sync_btn.isEnabled() is True
        assert view._folder_unlink_btn.isEnabled() is True

        # 2. Subfolder watzatsong: Open only (Sync & Unlink hidden)
        wzs_item = db_root_item.child(0)
        view._tree_widget.setCurrentItem(wzs_item)
        assert not view._folder_open_btn.isHidden()
        assert view._folder_sync_btn.isHidden()
        assert view._folder_unlink_btn.isHidden()

        # 3. Built-in Library root: Open + Sync (Unlink hidden)
        bi_root_item = next(
            view._tree_widget.topLevelItem(i)
            for i in range(view._tree_widget.topLevelItemCount())
            if view._tree_widget.topLevelItem(i).text(0) == ui_strings.CATALOG_SOURCE_BUILTIN
        )
        view._tree_widget.setCurrentItem(bi_root_item)
        assert not view._folder_open_btn.isHidden()
        assert not view._folder_sync_btn.isHidden()
        assert view._folder_unlink_btn.isHidden()

        # 4. Standalone Files root: metrics only (path, Open, Sync, Unlink all hidden)
        standalone_item = next(
            view._tree_widget.topLevelItem(i)
            for i in range(view._tree_widget.topLevelItemCount())
            if view._tree_widget.topLevelItem(i).text(0) == ui_strings.CATALOG_SOURCE_STANDALONE
        )
        view._tree_widget.setCurrentItem(standalone_item)
        assert view._folder_path_label.isHidden()
        assert view._folder_open_btn.isHidden()
        assert view._folder_sync_btn.isHidden()
        assert view._folder_unlink_btn.isHidden()

        # Shutdown stops transient SHA copy timer
        view.request_cancel()
        assert view._sha_copy_timer.isActive() is False
    finally:
        view.shutdown_worker(timeout_ms=2000)


def test_wrapped_path_display_expands_height_without_clipping_windows_and_posix_paths(
    qapp: QApplication,
) -> None:
    """WrappedPathDisplay wraps unbroken Windows and POSIX paths cleanly and grows vertically without clipping."""
    widget = WrappedPathDisplay()
    widget.show()
    for sample_path in (
        r"C:\Users\researcher\Archives\Lostwave\watzatsong\deeply_nested_unbroken_archive_batch_2026_01.pklz",
        "/home/researcher/Documents/Archives/Lostwave/watzatsong/deeply_nested_unbroken_archive_batch_2026_01.pklz",
    ):
        widget.setText(sample_path)
        assert widget.text() == sample_path
        assert widget.toolTip() == sample_path
        wide_h = widget.heightForWidth(700)
        narrow_h = widget.heightForWidth(260)
        assert narrow_h > wide_h
        widget.resize(260, narrow_h)
        qapp.processEvents()
        assert widget.height() >= narrow_h
    widget.close()


def test_catalog_view_tree_live_refresh_reuses_items_preserves_state_and_resets_offline_color(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Same-mode Tree live refresh reuses QTreeWidgetItem identity, avoids spurious setCurrentItem, and resets amber foreground."""
    service, settings_repo, _ = _build_catalog_stack(memory_db, tmp_path)
    ext_root = tmp_path / "ext_live"
    sub = ext_root / "sub"
    sub.mkdir(parents=True)
    f1 = sub / "batch-2.pklz"
    f2 = sub / "batch-10.pklz"
    f1.write_bytes(b"PKLZ1")
    f2.write_bytes(b"PKLZ2")
    service.link_folder(ext_root)

    view = DatabaseCatalogView(catalog_service=service, settings_repo=settings_repo)
    try:
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)
        view.resize(1120, 740)
        view.show()
        qapp.processEvents()

        # Mark both archives offline first so both archive and folder get amber ForegroundRole
        view._on_availability_probed({f1: False, f2: False})
        qapp.processEvents()

        root_item = view._tree_widget.topLevelItem(0)
        assert root_item is not None
        root_item.setExpanded(True)
        sub_item = root_item.child(0)
        assert sub_item is not None
        sub_item.setExpanded(True)

        leaves_before = _iter_archive_items(view._tree_widget)
        assert len(leaves_before) == 2
        f1_item = next(
            it for it in leaves_before if Path(it.data(0, Qt.ItemDataRole.UserRole)) == f1
        )
        f2_item = next(
            it for it in leaves_before if Path(it.data(0, Qt.ItemDataRole.UserRole)) == f2
        )
        assert f1_item.data(0, Qt.ItemDataRole.ForegroundRole) is not None
        assert sub_item.data(0, Qt.ItemDataRole.ForegroundRole) is not None

        # Select f1 and sort ascending by name (natural order: batch-2 before batch-10)
        view._tree_widget.sortItems(0, Qt.SortOrder.AscendingOrder)
        view._tree_widget.setCurrentItem(f1_item)
        qapp.processEvents()

        # Spy on setCurrentItem and clear during live refresh
        with (
            patch.object(
                view._tree_widget,
                "clear",
                wraps=view._tree_widget.clear,
            ) as clear_spy,
            patch.object(
                view._tree_widget,
                "setCurrentItem",
                wraps=view._tree_widget.setCurrentItem,
            ) as set_current_spy,
        ):
            # Transition both archives back online + add a third archive
            f3 = sub / "batch-3.pklz"
            f3.write_bytes(b"PKLZ3")
            service.add_pklz_files([f3])
            view._availability_cache[f1] = True
            view._availability_cache[f2] = True
            view._availability_cache[f3] = True
            view.refresh_catalog(probe_availability=False)
            qapp.processEvents()

            assert clear_spy.call_count == 0
            assert set_current_spy.call_count == 0

        # Exact QTreeWidgetItem identity preserved for root, subfolder, and existing leaves
        assert view._tree_widget.topLevelItem(0) is root_item
        assert root_item.child(0) is sub_item
        assert root_item.isExpanded() is True
        assert sub_item.isExpanded() is True

        # Natural sort preserved (batch-2, batch-3, batch-10)
        child_names = [sub_item.child(i).text(0) for i in range(sub_item.childCount())]
        assert child_names == ["batch-2.pklz", "batch-3.pklz", "batch-10.pklz"]
        assert sub_item.child(0) is f1_item
        assert sub_item.child(2) is f2_item

        # Selection preserved and amber ForegroundRole cleared on online transition
        assert view._tree_widget.currentItem() is f1_item
        assert f1_item.data(0, Qt.ItemDataRole.ForegroundRole) is None
        assert f2_item.data(0, Qt.ItemDataRole.ForegroundRole) is None
        assert sub_item.data(0, Qt.ItemDataRole.ForegroundRole) is None
    finally:
        view.close()
        view.shutdown_worker(timeout_ms=2000)


def test_catalog_view_flat_live_refresh_reuses_items_and_mode_toggle_preserves_selection(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Flat mode reuses items on live refresh, resets offline styling, and Tree <-> Flat toggles preserve selection."""
    service, settings_repo, _ = _build_catalog_stack(memory_db, tmp_path)
    ext_root = tmp_path / "ext_flat"
    sub = ext_root / "nested"
    sub.mkdir(parents=True)
    f1 = sub / "alpha.pklz"
    f2 = sub / "beta.pklz"
    f1.write_bytes(b"PKLZ_A")
    f2.write_bytes(b"PKLZ_B")
    service.link_folder(ext_root)

    view = DatabaseCatalogView(catalog_service=service, settings_repo=settings_repo)
    try:
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)

        # Select alpha.pklz in Tree mode
        tree_alpha = next(
            it
            for it in _iter_archive_items(view._tree_widget)
            if Path(it.data(0, Qt.ItemDataRole.UserRole)) == f1
        )
        view._tree_widget.setCurrentItem(tree_alpha)
        qapp.processEvents()
        assert view._selected_archive_entry is not None
        assert view._selected_archive_entry.file_path == f1

        # Toggle Tree -> Flat: selected archive must stay selected
        view.set_view_mode("flat")
        qapp.processEvents()
        selected_flat = view._tree_widget.selectedItems()
        assert len(selected_flat) == 1
        flat_alpha = selected_flat[0]
        assert Path(flat_alpha.data(0, Qt.ItemDataRole.UserRole)) == f1
        assert view._tree_widget.columnCount() == 5

        # Mark alpha offline then back online in Flat mode without clearing
        view._availability_cache[f1] = False
        view.refresh_catalog(probe_availability=False)
        assert flat_alpha.data(0, Qt.ItemDataRole.ForegroundRole) is not None

        with patch.object(
            view._tree_widget,
            "clear",
            wraps=view._tree_widget.clear,
        ) as clear_spy:
            view._availability_cache[f1] = True
            view.refresh_catalog(probe_availability=False)
            assert clear_spy.call_count == 0

        # Same QTreeWidgetItem instance reused in Flat mode with amber foreground cleared
        assert view._tree_widget.selectedItems() == [flat_alpha]
        assert flat_alpha.data(0, Qt.ItemDataRole.ForegroundRole) is None

        # Toggle Flat -> Tree: selected archive must stay selected
        view.set_view_mode("tree")
        qapp.processEvents()
        selected_tree = view._tree_widget.selectedItems()
        assert len(selected_tree) == 1
        assert Path(selected_tree[0].data(0, Qt.ItemDataRole.UserRole)) == f1
        assert view._tree_widget.columnCount() == 4
    finally:
        view.shutdown_worker(timeout_ms=2000)


def test_catalog_view_live_refresh_updates_selected_folder_inspector_and_handles_removal(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Live refreshes update Folder Inspector metrics/actions in place and fall back to Empty when node disappears."""
    service, settings_repo, _ = _build_catalog_stack(memory_db, tmp_path)
    ext_root = tmp_path / "ext_stream"
    sub = ext_root / "watzatsong"
    sub.mkdir(parents=True)
    f1 = sub / "pack_1.pklz"
    f1.write_bytes(b"PKLZ1" * 20)
    service.link_folder(ext_root)

    view = DatabaseCatalogView(catalog_service=service, settings_repo=settings_repo)
    try:
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)

        root_item = view._tree_widget.topLevelItem(0)
        assert root_item is not None
        root_item.setExpanded(True)
        sub_item = root_item.child(0)
        assert sub_item is not None
        view._tree_widget.setCurrentItem(sub_item)
        qapp.processEvents()

        assert view._inspector_stack.currentIndex() == 2  # Folder Inspector
        assert view._folder_metric_dbs.text() == "1"
        assert view._folder_metric_tracks.text() == "2"
        assert view._folder_metric_offline.text() == "0"
        assert view._folder_open_btn.isEnabled() is True

        # Stream a second archive into the selected subfolder
        f2 = sub / "pack_2.pklz"
        f2.write_bytes(b"PKLZ2" * 20)
        service.add_pklz_files([f2])
        view._availability_cache[f2] = True

        with patch.object(Path, "is_file", side_effect=AssertionError("UI disk I/O")):
            view.refresh_catalog(probe_availability=False)
            qapp.processEvents()

        assert view._inspector_stack.currentIndex() == 2
        assert view._tree_widget.currentItem() is sub_item
        assert view._folder_metric_dbs.text() == "2"
        assert view._folder_metric_tracks.text() == "4"
        assert view._folder_metric_offline.text() == "0"

        # Mark all archives in subfolder offline -> offline count updates and Open disables
        with patch.object(Path, "is_file", side_effect=AssertionError("UI disk I/O")):
            view._on_availability_probed({f1: False, f2: False})
            qapp.processEvents()

        assert view._folder_metric_offline.text() == "2"
        assert view._folder_open_btn.isEnabled() is False

        # Filter out the selected subfolder -> Inspector transitions to Empty page
        view._search_input.setText("nonexistent_xyz_query")
        qapp.processEvents()
        assert view._inspector_stack.currentIndex() == 0
    finally:
        view.shutdown_worker(timeout_ms=2000)


def test_catalog_view_live_archive_inspector_preserves_filter_scroll_and_skips_disk_io(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Archive Inspector preserves active track filter on unrelated/metadata updates, skips disk I/O, and preserves scroll on True->False flip."""
    service, settings_repo, _ = _build_catalog_stack(memory_db, tmp_path)
    ext_root = tmp_path / "ext_arch"
    ext_root.mkdir(parents=True)
    f1 = ext_root / "selected.pklz"
    f1.write_bytes(b"PKLZ_SELECTED")
    service.link_folder(ext_root)

    # Seed track names into catalog cache with enough items to scroll
    many_tracks = [f"/music/Track_{i:02d}_1986.mp3" for i in range(40)]
    entry_f1 = service._repo.get_by_path(f1)
    assert entry_f1 is not None and entry_f1.id is not None
    service._repo.upsert_track_cache(entry_f1.id, many_tracks)

    view = DatabaseCatalogView(catalog_service=service, settings_repo=settings_repo)
    try:
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)
        view.resize(1120, 740)
        view.show()
        qapp.processEvents()

        f1_item = next(
            it
            for it in _iter_archive_items(view._tree_widget)
            if Path(it.data(0, Qt.ItemDataRole.UserRole)) == f1
        )
        view._tree_widget.setCurrentItem(f1_item)
        wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)
        qapp.processEvents()

        assert view._inspector_stack.currentIndex() == 1  # Archive Inspector
        assert view._track_model.rowCount() == 40

        # User types a track filter and scrolls the track list
        view._track_filter_input.setText("1986")
        qapp.processEvents()
        assert view._track_proxy.rowCount() == 40

        tracks_vbar = view._tracks_view.verticalScrollBar()
        if tracks_vbar is not None and tracks_vbar.maximum() > 0:
            tracks_vbar.setValue(tracks_vbar.maximum())
            qapp.processEvents()
        saved_track_scroll = tracks_vbar.value() if tracks_vbar is not None else 0

        # 1. Unrelated archive streams in -> filter and track model untouched
        f_other = ext_root / "unrelated.pklz"
        f_other.write_bytes(b"PKLZ_OTHER")
        service.add_pklz_files([f_other])
        view._availability_cache[f_other] = True

        with patch.object(
            view._track_model, "set_tracks", wraps=view._track_model.set_tracks
        ) as set_tracks_spy:
            view.refresh_catalog(probe_availability=False)
            qapp.processEvents()
            assert set_tracks_spy.call_count == 0
        assert view._track_filter_input.text() == "1986"

        # 2. Availability flips True -> False while tracks are already loaded:
        #    offline badge appears, Reveal disables, filter & track scroll stay untouched, no set_tracks reload
        with (
            patch.object(Path, "is_file", side_effect=AssertionError("UI disk I/O")),
            patch.object(
                view._track_model, "set_tracks", wraps=view._track_model.set_tracks
            ) as set_tracks_spy,
        ):
            view._on_availability_probed({f1: False})
            qapp.processEvents()
            assert set_tracks_spy.call_count == 0

        assert view._offline_badge.isVisible() is True
        assert view._inspector_reveal_btn.isEnabled() is False
        assert view._track_filter_input.text() == "1986"
        if tracks_vbar is not None and saved_track_scroll > 0:
            assert tracks_vbar.value() == saved_track_scroll

        # 3. Selected archive metadata updates while back online ->
        #    header/stats refresh, filter preserved & re-applied, skip_disk_check=True used
        updated_tracks = [
            "/music/New_1986_Hit.mp3",
            "/music/Other_1999.mp3",
        ]
        service._repo.upsert_entry(
            f1,
            "selected",
            batch_index=1,
            track_count=2,
            total_hashes=999,
            file_size_bytes=4096,
            sha256_hash="beef5678" * 8,
        )
        service._repo.upsert_track_cache(entry_f1.id, updated_tracks)
        view._availability_cache[f1] = True

        with (
            patch.object(
                service,
                "get_cached_database_track_names",
                wraps=service.get_cached_database_track_names,
            ) as cache_spy,
            patch.object(Path, "is_file", side_effect=AssertionError("UI disk I/O")),
            patch.object(Path, "stat", side_effect=AssertionError("UI disk I/O")),
        ):
            view.refresh_catalog(probe_availability=False)
            qapp.processEvents()

            assert cache_spy.call_count == 1
            assert cache_spy.call_args.kwargs.get("skip_disk_check") is True

        assert view._offline_badge.isVisible() is False
        assert "999" in view._details_stats_label.text()
        assert view._track_filter_input.text() == "1986"
        assert _visible_track_names(view) == ["New_1986_Hit.mp3"]

        # 4. Snapshot clears when switching to Folder Inspector and back to same Archive
        root_item = view._tree_widget.topLevelItem(0)
        assert root_item is not None
        view._tree_widget.setCurrentItem(root_item)
        qapp.processEvents()
        assert view._inspector_stack.currentIndex() == 2

        view._tree_widget.setCurrentItem(f1_item)
        qapp.processEvents()
        assert view._inspector_stack.currentIndex() == 1
    finally:
        view.close()
        view.shutdown_worker(timeout_ms=2000)

