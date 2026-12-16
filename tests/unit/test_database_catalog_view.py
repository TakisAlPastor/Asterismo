"""Behavioral Qt tests for DatabaseCatalogView (Seam 6)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from PySide6.QtCore import QEventLoop, QMimeData, QPoint, QPointF, Qt, QTimer, QUrl
from PySide6.QtGui import QDropEvent, QKeyEvent
from PySide6.QtWidgets import QApplication, QFrame, QPushButton
import shiboken6

from src.core.config.models import (
    AppSettings,
    LibrarySourceType,
    PklzCatalogEntry,
    WorkspacePaths,
)
from src.core.database.catalog_repository import CatalogRepository
from src.core.database.connection import DatabaseManager
from src.core.database.settings_repository import SettingsRepository
from src.core.fingerprinter.catalog_service import CatalogService
from src.core.fingerprinter.builder import FingerprintBuilderService, PklzInspectionStats
from src.ui import strings as ui_strings
from src.ui.views.database_catalog_view import DatabaseCatalogView


def _wait_for_view_workers(
    qapp: QApplication,
    view: DatabaseCatalogView,
    timeout_ms: int = 3000,
) -> None:
    """Process events until sync, copy, and track threads on DatabaseCatalogView finish."""
    for attr in ("_sync_thread", "_copy_thread", "_track_thread"):
        thread = getattr(view, attr, None)
        if thread is not None and shiboken6.isValid(thread) and not thread.isFinished():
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
    _wait_for_view_workers(qapp, view)

    # Empty state stack page active
    assert view._archive_stack.currentIndex() == 0

    # Built-in chip present and non-removable; linked folder chip removable
    builtin_chips = [
        f for f in view.findChildren(QFrame)
        if f.property("class") == "source-chip-builtin"
    ]
    assert len(builtin_chips) == 1
    assert any(
        ui_strings.CATALOG_SOURCE_BUILTIN in lbl.text()
        for lbl in builtin_chips[0].findChildren(object)
        if hasattr(lbl, "text")
    )

    # Topbar actions present
    btn_texts = {btn.text() for btn in view.findChildren(QPushButton)}
    assert ui_strings.CATALOG_BTN_SYNC_ALL in btn_texts
    assert ui_strings.CATALOG_BTN_ADD_PKLZ in btn_texts
    assert ui_strings.CATALOG_BTN_LINK_FOLDER in btn_texts

    view.shutdown_worker()


def test_catalog_view_source_strip_renders_and_unlinks_external_folder(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Linked external folders appear as removable source chips and unlinking removes entries."""
    service, settings_repo, _ = _build_catalog_stack(memory_db, tmp_path)
    ext_dir = tmp_path / "external_libs"
    ext_dir.mkdir()
    ext_file = ext_dir / "euro_01.pklz"
    ext_file.write_bytes(b"PKLZDATA")

    service.link_folder(ext_dir)

    view = DatabaseCatalogView(catalog_service=service, settings_repo=settings_repo)
    _wait_for_view_workers(qapp, view)

    assert view._archive_stack.currentIndex() == 1
    assert view._tree_widget.topLevelItemCount() == 1

    ext_chips = [
        f for f in view.findChildren(QFrame)
        if f.property("class") == "source-chip"
    ]
    assert len(ext_chips) == 1

    updated_signals: list[bool] = []
    view.catalog_updated.connect(lambda: updated_signals.append(True))

    unlink_btn = ext_chips[0].findChild(QPushButton, "unlink_source_btn")
    assert unlink_btn is not None
    unlink_btn.click()

    assert len(updated_signals) == 1
    assert view._tree_widget.topLevelItemCount() == 0
    assert view._archive_stack.currentIndex() == 0
    assert ext_file.is_file()  # Physical file untouched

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
    _wait_for_view_workers(qapp, view)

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
        _wait_for_view_workers(qapp, view)

    assert view._tree_widget.topLevelItemCount() == 1
    assert updated_count == 1

    with patch(
        "src.ui.views.database_catalog_view.QFileDialog.getExistingDirectory",
        return_value=str(folder),
    ):
        view.on_link_folder()
        _wait_for_view_workers(qapp, view)

    assert view._tree_widget.topLevelItemCount() == 2
    assert updated_count == 2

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
    _wait_for_view_workers(qapp, view)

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
    _wait_for_view_workers(qapp, view)

    assert view._tree_widget.topLevelItemCount() == 1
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
    _wait_for_view_workers(qapp, view)

    # Built-in entry cannot be copied to built-in; external entry can
    assert view._can_copy_to_builtin(ext_file) is True
    assert view._can_copy_to_builtin(builtin_file) is False

    # Reveal in File Manager calls QDesktopServices.openUrl on enclosing directory
    with patch("src.ui.views.database_catalog_view.QDesktopServices.openUrl") as mock_open:
        view.reveal_entry_in_file_manager(ext_file)
        mock_open.assert_called_once()
        assert Path(mock_open.call_args[0][0].toLocalFile()) == ext_file.parent

    # Copy to Built-in Library runs asynchronously and preserves original file
    view.start_copy_to_builtin(ext_file)
    _wait_for_view_workers(qapp, view)
    assert ext_file.is_file()
    assert (builtin_dir / "ext_db.pklz").is_file()

    # Remove from Catalog removes record without deleting physical file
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
    offline_file.unlink()  # Simulate disconnected drive

    view = DatabaseCatalogView(catalog_service=service, settings_repo=settings_repo)
    _wait_for_view_workers(qapp, view)

    # _apply_filter must NOT call Path.is_file() on the Qt main thread
    with patch.object(Path, "is_file", side_effect=AssertionError("is_file called in filter")):
        view._apply_filter("usb_drive")

    assert view._tree_widget.topLevelItemCount() == 1
    item = view._tree_widget.topLevelItem(0)
    assert ui_strings.SCANNER_DB_OFFLINE_PREFIX in item.text(0)

    # Selecting offline entry inspects tracks directly from SQLite cache
    view._tree_widget.setCurrentItem(item)
    qapp.processEvents()
    assert view._tracks_list.count() == 2
    assert not view._offline_badge.isHidden()

    view.shutdown_worker()


def test_catalog_view_bounded_three_worker_shutdown(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """shutdown_worker cooperatively stops sync, copy, and track loader workers cleanly."""
    service, settings_repo, _ = _build_catalog_stack(memory_db, tmp_path)
    view = DatabaseCatalogView(catalog_service=service, settings_repo=settings_repo)
    _wait_for_view_workers(qapp, view)

    assert view.shutdown_worker(timeout_ms=1000) is True
    assert view._sync_thread is None
    assert view._copy_thread is None
    assert view._track_thread is None
