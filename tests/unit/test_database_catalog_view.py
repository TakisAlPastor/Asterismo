"""Behavioral Qt tests for DatabaseCatalogView."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, create_autospec, patch

from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDropEvent
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QPushButton, QSizePolicy

from src.core.config.models import (
    AppSettings,
    PklzCatalogEntry,
    WorkspacePaths,
)
from src.core.database.catalog_repository import CatalogRepository
from src.core.database.connection import DatabaseManager
from src.core.database.settings_repository import SettingsRepository
from src.core.fingerprinter.builder import FingerprintBuilderService, PklzInspectionStats
from src.core.fingerprinter.catalog_service import CatalogService
from src.ui import strings as ui_strings
from src.ui.theme import SLIM_PROGRESS_HEIGHT
from src.ui.views.database_catalog_view import DatabaseCatalogView
from tests.helpers.qt_helpers import wait_for_thread_completion

_CATALOG_THREAD_ATTRS = ("_sync_thread", "_copy_thread", "_track_thread")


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
            for frame in view.findChildren(QFrame)
            if any(
                lbl.text() == ui_strings.CATALOG_SOURCE_BUILTIN
                for lbl in frame.findChildren(QLabel)
            )
            and frame.parent() is view._source_strip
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
        for idx in range(view._tree_widget.topLevelItemCount()):
            item = view._tree_widget.topLevelItem(idx)
            if Path(item.data(0, Qt.ItemDataRole.UserRole)) == removed_file:
                view._tree_widget.setCurrentItem(item)
                break

        view.remove_selected_entry()
        assert removed_file.is_file()
        remaining_paths = {
            Path(view._tree_widget.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole))
            for i in range(view._tree_widget.topLevelItemCount())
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

        assert view._tree_widget.topLevelItemCount() == 1
        item = view._tree_widget.topLevelItem(0)
        assert ui_strings.SCANNER_DB_OFFLINE_PREFIX in item.text(0)

        view._tree_widget.setCurrentItem(item)
        qapp.processEvents()
        assert view._tracks_list.count() == 2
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
        item = view._tree_widget.topLevelItem(0)
        assert item is not None
        view._tree_widget.setCurrentItem(item)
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
        items_by_name = {}
        for i in range(view._tree_widget.topLevelItemCount()):
            it = view._tree_widget.topLevelItem(i)
            items_by_name[Path(it.data(0, Qt.ItemDataRole.UserRole)).name] = it

        # 1. Cache hit renders immediately without spawning a thread
        view._tree_widget.setCurrentItem(items_by_name["db_cached.pklz"])
        qapp.processEvents()
        assert view._track_thread is None
        assert [view._tracks_list.item(i).text() for i in range(view._tracks_list.count())] == [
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
            while time.monotonic() < deadline and view._tree_widget.topLevelItemCount() < 3:
                qapp.sendPostedEvents()
                qapp.processEvents()
                time.sleep(0.01)

            # First 3 entries arrived and refreshed mid-sync without waiting for completion
            assert view._tree_widget.topLevelItemCount() >= 3
            assert int(view._card_databases[1].text().replace(",", "")) >= 3
            assert len(emitted_entries) >= 3
            # Coalesced: fewer SQLite refreshes than individual entries emitted
            assert list_calls < len(emitted_entries) or list_calls <= 2

            release_rest.set()
            wait_for_thread_completion(view, _CATALOG_THREAD_ATTRS)

            # Final authoritative flush happened immediately and cancelled any pending timer
            assert not view._live_refresh_timer.isActive()
            assert view._tree_widget.topLevelItemCount() == 6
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
        selected_item = view._tree_widget.topLevelItem(12)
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
