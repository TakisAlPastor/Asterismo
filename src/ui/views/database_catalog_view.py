"""Database Catalog View for managing linked .pklz libraries and inspecting tracks."""
from __future__ import annotations

import logging
from pathlib import Path
import time
from PySide6.QtCore import QPoint, Qt, QThread, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDropEvent,
    QKeySequence,
    QShortcut,
)
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.core.config.constants import (
    CATALOG_LIVE_REFRESH_INTERVAL_MS,
    WORKER_SHUTDOWN_TIMEOUT_MS,
)
from src.core.config.models import (
    LibrarySourceRecord,
    LibrarySourceType,
    LibrarySyncResult,
    PklzCatalogEntry,
    ThemeMode,
)
from src.core.database.settings_repository import SettingsRepository
from src.core.fingerprinter.catalog_service import CatalogService, CatalogServiceError
from src.core.matcher.drop_classifier import classify_dropped_paths
from src.core.process.env_utils import extract_crossplatform_filename
from src.ui import icons
from src.ui import strings as ui_strings
from src.ui.theme import (
    LAYOUT_MARGIN_SMALL,
    LAYOUT_MARGIN_STD,
    LAYOUT_SPACING_SMALL,
    LAYOUT_SPACING_STD,
    SLIM_PROGRESS_HEIGHT,
    get_palette,
)
from src.ui.workers.catalog_worker import (
    CatalogCopyWorker,
    CatalogSyncMode,
    CatalogSyncWorker,
    CatalogTrackLoaderWorker,
)
from src.ui.workers.lifecycle import (
    attach_worker_lifecycle,
    finalize_finished_qthread,
    is_thread_running,
    shutdown_qthread,
)

logger = logging.getLogger(__name__)


def _format_size(bytes_val: int) -> str:
    """Format bytes into readable size representation."""
    if bytes_val < 1024:
        return f"{bytes_val} B"
    if bytes_val < 1024 * 1024:
        return f"{bytes_val / 1024:.1f} KB"
    if bytes_val < 1024 * 1024 * 1024:
        return f"{bytes_val / (1024 * 1024):.1f} MB"
    return f"{bytes_val / (1024 * 1024 * 1024):.2f} GB"


def _set_drag_active(widget: QWidget, active: bool) -> None:
    """Update dynamic QSS dragActive property and re-polish cleanly."""
    if widget.property("dragActive") == active:
        return
    widget.setProperty("dragActive", active)
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)


class DatabaseCatalogView(QWidget):
    """View managing linked .pklz sources, offline-safe metadata, and track introspection."""

    catalog_updated = Signal()
    catalog_entry_indexed = Signal(object)  # PklzCatalogEntry
    log_requested = Signal(str)

    def __init__(
        self,
        catalog_service: CatalogService,
        settings_repo: SettingsRepository,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = catalog_service
        self._settings_repo = settings_repo
        self._theme: ThemeMode = self._settings_repo.load().theme

        self._sync_thread: QThread | None = None
        self._sync_worker: CatalogSyncWorker | None = None
        self._copy_thread: QThread | None = None
        self._copy_worker: CatalogCopyWorker | None = None
        self._track_thread: QThread | None = None
        self._track_worker: CatalogTrackLoaderWorker | None = None

        self._pending_sync_ops: list[
            tuple[CatalogSyncMode, tuple[Path, ...], Path | None]
        ] = []
        self._track_load_request_id: int = 0
        self._pending_track_request: tuple[int, Path] | None = None
        self._shutting_down: bool = False

        self._entries: list[PklzCatalogEntry] = []
        self._availability_cache: dict[Path, bool] = {}

        self._live_refresh_timer = QTimer(self)
        self._live_refresh_timer.setSingleShot(True)
        self._live_refresh_timer.setInterval(CATALOG_LIVE_REFRESH_INTERVAL_MS)
        self._live_refresh_timer.timeout.connect(self._flush_live_refresh)
        self._live_refresh_dirty: bool = False

        self.setAcceptDrops(True)
        self._init_ui()
        self.apply_theme(self._theme)
        self.refresh_catalog(probe_availability=True)

    # --------------------------------------------------------------------------
    # UI Construction
    # --------------------------------------------------------------------------

    def _init_ui(self) -> None:
        """Construct Operate-mode desktop workbench layout for Database Catalog."""
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # 1. Top Action Bar (56px consistent header) & collapsible status strip
        self._init_header(root_layout)
        self._init_status_strip(root_layout)

        # Slim borderless progress rail directly beneath the status strip
        self._progress_bar = QProgressBar(self)
        self._progress_bar.setProperty("class", "slim-progress")
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setVisible(False)
        self._progress_bar.setFixedHeight(SLIM_PROGRESS_HEIGHT)
        self._progress_bar.setTextVisible(False)
        root_layout.addWidget(self._progress_bar)

        # 2. Main Workspace
        workspace = QWidget(self)
        ws_layout = QVBoxLayout(workspace)
        ws_layout.setContentsMargins(
            LAYOUT_MARGIN_STD, LAYOUT_MARGIN_STD, LAYOUT_MARGIN_STD, LAYOUT_MARGIN_STD
        )
        ws_layout.setSpacing(LAYOUT_SPACING_STD)

        # Restrained horizontal metric strip + inline Library Sources strip
        self._init_summary_cards(ws_layout)
        self._init_sources_strip(ws_layout)

        # 3. Main Horizontal Splitter: Archive Tree / Empty Dropzone (left) | Track Inspector (right)
        splitter = QSplitter(Qt.Orientation.Horizontal, workspace)
        splitter.setChildrenCollapsible(False)

        left_widget = QWidget(splitter)
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, LAYOUT_MARGIN_SMALL, 0)
        left_layout.setSpacing(LAYOUT_SPACING_SMALL)

        left_header = QHBoxLayout()
        left_header.setSpacing(LAYOUT_SPACING_SMALL)
        left_lbl = QLabel(ui_strings.CATALOG_SECTION_DATABASES, left_widget)
        left_lbl.setProperty("class", "section-label")
        left_header.addWidget(left_lbl)
        left_header.addStretch(1)

        self._search_input = QLineEdit(left_widget)
        self._search_input.setPlaceholderText("Filter by file name or prefix...")
        self._search_input.setClearButtonEnabled(True)
        self._search_input.setMaximumWidth(280)
        self._search_input.textChanged.connect(self._apply_filter)
        left_header.addWidget(self._search_input)
        left_layout.addLayout(left_header)

        self._archive_stack = QStackedWidget(left_widget)
        self._dropzone = self._build_empty_dropzone(left_widget)
        self._archive_stack.addWidget(self._dropzone)

        self._tree_widget = QTreeWidget(left_widget)
        self._tree_widget.setHeaderLabels(
            ["File Name", "Prefix / Collection", "Tracks", "Hashes", "Size", "SHA256"]
        )
        self._tree_widget.setAlternatingRowColors(True)
        self._tree_widget.setRootIsDecorated(False)
        self._tree_widget.setSortingEnabled(True)
        self._tree_widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._tree_widget.customContextMenuRequested.connect(self._on_tree_context_menu)
        header = self._tree_widget.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self._tree_widget.itemSelectionChanged.connect(self._on_tree_selection_changed)

        delete_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Delete), self._tree_widget)
        delete_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        delete_shortcut.activated.connect(self.remove_selected_entry)

        self._archive_stack.addWidget(self._tree_widget)
        left_layout.addWidget(self._archive_stack, 1)
        splitter.addWidget(left_widget)

        # Right Container: Track Inspector
        right_widget = QFrame(splitter)
        right_widget.setProperty("class", "panel")
        right_layout = QVBoxLayout(right_widget)
        right_layout.setContentsMargins(
            LAYOUT_MARGIN_STD, LAYOUT_MARGIN_STD, LAYOUT_MARGIN_STD, LAYOUT_MARGIN_STD
        )
        right_layout.setSpacing(LAYOUT_SPACING_SMALL)

        title_row = QHBoxLayout()
        title_row.setSpacing(LAYOUT_SPACING_SMALL)
        self._details_title = QLabel(ui_strings.CATALOG_SECTION_TRACKS, right_widget)
        self._details_title.setProperty("class", "section-label")
        title_row.addWidget(self._details_title)
        title_row.addStretch(1)

        self._offline_badge = QLabel(ui_strings.CATALOG_TRACKS_OFFLINE_BADGE, right_widget)
        self._offline_badge.setProperty("class", "pill-warn")
        self._offline_badge.setVisible(False)
        title_row.addWidget(self._offline_badge)
        right_layout.addLayout(title_row)

        self._details_path_label = QLabel(ui_strings.CATALOG_EMPTY_TRACKS, right_widget)
        self._details_path_label.setWordWrap(True)
        self._details_path_label.setProperty("class", "mono")
        right_layout.addWidget(self._details_path_label)

        self._tracks_count_label = QLabel("Registered Tracks: -", right_widget)
        self._tracks_count_label.setProperty("class", "subheader")
        right_layout.addWidget(self._tracks_count_label)

        self._tracks_list = QListWidget(right_widget)
        self._tracks_list.setAlternatingRowColors(True)
        right_layout.addWidget(self._tracks_list, 1)

        splitter.addWidget(right_widget)
        splitter.setSizes([660, 420])
        ws_layout.addWidget(splitter, 1)
        root_layout.addWidget(workspace, 1)

    def _init_header(self, parent_layout: QVBoxLayout) -> None:
        topbar = QFrame(self)
        topbar.setProperty("class", "topbar")
        top_layout = QHBoxLayout(topbar)
        top_layout.setContentsMargins(LAYOUT_MARGIN_STD, 10, LAYOUT_MARGIN_STD, 10)
        top_layout.setSpacing(LAYOUT_SPACING_SMALL)

        title = QLabel(ui_strings.CATALOG_TITLE, topbar)
        title.setProperty("class", "title")
        top_layout.addWidget(title)
        top_layout.addStretch(1)

        self._add_files_btn = QPushButton(ui_strings.CATALOG_BTN_ADD_PKLZ, topbar)
        self._add_files_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._add_files_btn.clicked.connect(self.on_add_pklz_files)
        top_layout.addWidget(self._add_files_btn)

        self._link_folder_btn = QPushButton(ui_strings.CATALOG_BTN_LINK_FOLDER, topbar)
        self._link_folder_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._link_folder_btn.clicked.connect(self.on_link_folder)
        top_layout.addWidget(self._link_folder_btn)

        self._clean_missing_btn = QPushButton(ui_strings.CATALOG_BTN_CLEAN_MISSING, topbar)
        self._clean_missing_btn.setProperty("class", "ghost")
        self._clean_missing_btn.clicked.connect(self.clean_missing_entries)
        top_layout.addWidget(self._clean_missing_btn)

        self._sync_btn = QPushButton(ui_strings.CATALOG_BTN_SYNC_ALL, topbar)
        self._sync_btn.setObjectName("primary_button")
        self._sync_btn.setProperty("class", "primary")
        self._sync_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._sync_btn.clicked.connect(self.start_sync_all)
        top_layout.addWidget(self._sync_btn)

        parent_layout.addWidget(topbar)

    def _init_status_strip(self, parent_layout: QVBoxLayout) -> None:
        """Build the collapsible indexing/copying status strip paired with the slim progress rail."""
        self._status_bar = QFrame(self)
        self._status_bar.setProperty("class", "scan-status-bar")
        self._status_bar.setVisible(False)

        strip_layout = QHBoxLayout(self._status_bar)
        strip_layout.setContentsMargins(LAYOUT_MARGIN_STD, 5, LAYOUT_MARGIN_STD, 5)
        strip_layout.setSpacing(LAYOUT_SPACING_STD)

        self._status_label = QLabel(ui_strings.CATALOG_STATUS_READY, self._status_bar)
        self._status_label.setProperty("class", "muted")
        self._status_label.setMinimumWidth(0)
        self._status_label.setWordWrap(False)
        self._status_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        strip_layout.addWidget(self._status_label, 1)

        self._progress_metric_label = QLabel("", self._status_bar)
        self._progress_metric_label.setProperty("class", "mono")
        self._progress_metric_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self._progress_metric_label.setSizePolicy(
            QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Preferred
        )
        strip_layout.addWidget(self._progress_metric_label, 0)

        parent_layout.addWidget(self._status_bar)

    def _set_status_text(self, text: str) -> None:
        """Update status strip label text and full-text tooltip together."""
        self._status_label.setText(text)
        self._status_label.setToolTip(text)

    def _init_summary_cards(self, parent_layout: QVBoxLayout) -> None:
        strip = QFrame(self)
        strip.setProperty("class", "metric-strip")
        strip_layout = QHBoxLayout(strip)
        strip_layout.setContentsMargins(16, 10, 16, 10)
        strip_layout.setSpacing(24)

        self._card_databases = self._create_metric_card(ui_strings.CATALOG_METRIC_DBS, "0")
        self._card_tracks = self._create_metric_card(ui_strings.CATALOG_METRIC_TRACKS, "0")
        self._card_offline = self._create_metric_card(ui_strings.CATALOG_METRIC_MISSING, "0")
        self._card_size = self._create_metric_card(ui_strings.CATALOG_METRIC_SIZE, "0 B")

        strip_layout.addWidget(self._card_databases[0])
        strip_layout.addWidget(self._card_tracks[0])
        strip_layout.addWidget(self._card_offline[0])
        strip_layout.addWidget(self._card_size[0])
        strip_layout.addStretch(1)

        parent_layout.addWidget(strip)

    def _create_metric_card(self, title: str, initial_value: str) -> tuple[QFrame, QLabel]:
        cell = QFrame(self)
        layout = QVBoxLayout(cell)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        lbl_title = QLabel(title, cell)
        lbl_title.setProperty("class", "metric-label")
        layout.addWidget(lbl_title)

        lbl_value = QLabel(initial_value, cell)
        lbl_value.setProperty("class", "metric-value")
        layout.addWidget(lbl_value)

        return cell, lbl_value

    def _init_sources_strip(self, parent_layout: QVBoxLayout) -> None:
        self._source_strip = QFrame(self)
        self._source_strip.setProperty("class", "source-strip")
        strip_layout = QHBoxLayout(self._source_strip)
        strip_layout.setContentsMargins(12, 8, 12, 8)
        strip_layout.setSpacing(LAYOUT_SPACING_SMALL)

        lbl = QLabel(ui_strings.CATALOG_SOURCES_LABEL, self._source_strip)
        lbl.setProperty("class", "section-label")
        strip_layout.addWidget(lbl)

        self._chips_layout = QHBoxLayout()
        self._chips_layout.setContentsMargins(0, 0, 0, 0)
        self._chips_layout.setSpacing(LAYOUT_SPACING_SMALL)
        strip_layout.addLayout(self._chips_layout)
        strip_layout.addStretch(1)

        parent_layout.addWidget(self._source_strip)

    def _build_empty_dropzone(self, parent: QWidget) -> QFrame:
        zone = QFrame(parent)
        zone.setProperty("class", "dropzone")
        zone.setProperty("dragActive", False)
        layout = QVBoxLayout(zone)
        layout.setContentsMargins(24, 32, 24, 32)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._empty_icon_label = QLabel(zone)
        self._empty_icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._empty_icon_label)

        title = QLabel(ui_strings.CATALOG_EMPTY_DBS_TITLE, zone)
        title.setProperty("class", "subheader")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)

        hint = QLabel(ui_strings.CATALOG_EMPTY_DBS_HINT, zone)
        hint.setProperty("class", "muted")
        hint.setWordWrap(True)
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setMaximumWidth(420)
        layout.addWidget(hint)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(LAYOUT_SPACING_SMALL)
        btn_row.setAlignment(Qt.AlignmentFlag.AlignCenter)

        empty_add_btn = QPushButton(ui_strings.CATALOG_BTN_ADD_PKLZ, zone)
        empty_add_btn.setProperty("class", "primary")
        empty_add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        empty_add_btn.clicked.connect(self.on_add_pklz_files)
        btn_row.addWidget(empty_add_btn)

        empty_link_btn = QPushButton(ui_strings.CATALOG_BTN_LINK_FOLDER, zone)
        empty_link_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        empty_link_btn.clicked.connect(self.on_link_folder)
        btn_row.addWidget(empty_link_btn)

        layout.addLayout(btn_row)
        return zone

    def apply_theme(self, theme: ThemeMode) -> None:
        """Refresh icon tints and palette-driven item colors on theme change."""
        self._theme = theme
        pal = get_palette(theme)
        self._add_files_btn.setIcon(icons.get_icon("file_plus", pal.text_primary, 14))
        self._link_folder_btn.setIcon(icons.get_icon("folder_plus", pal.text_primary, 14))
        self._sync_btn.setIcon(icons.get_icon("refresh", pal.accent_text, 14))
        self._empty_icon_label.setPixmap(icons.get_svg_pixmap("upload", pal.text_muted, 28))
        self._rebuild_source_chips()
        self._apply_filter(self._search_input.text())

    # --------------------------------------------------------------------------
    # Source Chips & Data Binding
    # --------------------------------------------------------------------------

    def _rebuild_source_chips(self) -> None:
        """Render non-removable Built-in Library chip and removable linked external folders."""
        while self._chips_layout.count():
            child = self._chips_layout.takeAt(0)
            widget = child.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

        pal = get_palette(self._theme)
        sources = self._service.list_sources(source_type=LibrarySourceType.FOLDER)

        for source in sources:
            chip = self._create_source_chip(source, pal.text_secondary)
            self._chips_layout.addWidget(chip)

    def _create_source_chip(self, source: LibrarySourceRecord, icon_color: str) -> QFrame:
        chip = QFrame(self._source_strip)
        chip.setProperty(
            "class", "source-chip-builtin" if source.is_builtin else "source-chip"
        )
        chip.setToolTip(str(source.source_path))
        layout = QHBoxLayout(chip)
        layout.setContentsMargins(8, 3, 6, 3)
        layout.setSpacing(4)

        label_text = (
            ui_strings.CATALOG_SOURCE_BUILTIN
            if source.is_builtin
            else (source.source_path.name or str(source.source_path))
        )
        lbl = QLabel(label_text, chip)
        lbl.setProperty("class", "mono" if not source.is_builtin else "muted")
        layout.addWidget(lbl)

        open_btn = QPushButton(chip)
        open_btn.setObjectName("open_source_btn")
        open_btn.setProperty("class", "chip-btn")
        open_btn.setIcon(icons.get_icon("external_link", icon_color, 12))
        open_btn.setToolTip(ui_strings.CATALOG_SOURCE_OPEN_TOOLTIP)
        open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        open_btn.clicked.connect(
            lambda _checked=False, p=source.source_path: self._open_directory(p)
        )
        layout.addWidget(open_btn)

        if not source.is_builtin:
            unlink_btn = QPushButton(chip)
            unlink_btn.setObjectName("unlink_source_btn")
            unlink_btn.setProperty("class", "chip-btn")
            unlink_btn.setIcon(icons.get_icon("close", icon_color, 12))
            unlink_btn.setToolTip(ui_strings.CATALOG_SOURCE_UNLINK_TOOLTIP)
            unlink_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            unlink_btn.clicked.connect(
                lambda _checked=False, p=source.source_path: self.unlink_folder(p)
            )
            layout.addWidget(unlink_btn)

        return chip

    def schedule_live_refresh(self) -> None:
        """Coalesce rapid incremental catalog updates via a fixed-window single-shot timer."""
        if self._shutting_down:
            return
        self._live_refresh_dirty = True
        if not self._live_refresh_timer.isActive():
            self._live_refresh_timer.start()

    @Slot()
    def _flush_live_refresh(self) -> None:
        """Execute a pending coalesced catalog refresh."""
        if self._shutting_down or not self._live_refresh_dirty:
            return
        self._live_refresh_dirty = False
        self.refresh_catalog()

    @Slot(object)
    def on_external_catalog_entry_indexed(self, entry: PklzCatalogEntry) -> None:
        """Receive an incremental catalog entry from a sibling view without re-emitting."""
        if self._shutting_down:
            return
        self._availability_cache[entry.file_path] = True
        self.schedule_live_refresh()

    @Slot()
    def refresh_catalog(self, probe_availability: bool = False) -> None:
        """Query catalog SQLite repository and reload source chips, tree, and counters."""
        self._live_refresh_timer.stop()
        self._live_refresh_dirty = False

        self._entries = self._service.list_catalog()
        total_databases = len(self._entries)
        total_tracks = sum(entry.track_count for entry in self._entries)
        total_size_bytes = sum(entry.file_size_bytes for entry in self._entries)

        offline_count = sum(
            1
            for entry in self._entries
            if not self._availability_cache.get(entry.file_path, True)
        )
        self._card_databases[1].setText(f"{total_databases:,}")
        self._card_tracks[1].setText(f"{total_tracks:,}")
        self._card_offline[1].setText(f"{offline_count:,}")
        self._card_size[1].setText(_format_size(total_size_bytes))

        self._rebuild_source_chips()
        self._archive_stack.setCurrentIndex(1 if self._entries else 0)
        self._apply_filter(self._search_input.text())

        if probe_availability and self._entries and not self._shutting_down:
            self.probe_availability_async()

    @Slot(str)
    def _apply_filter(self, filter_text: str = "") -> None:
        """Filter table items in memory without blocking filesystem calls or losing selection."""
        query = filter_text.strip().lower()
        pal = get_palette(self._theme)

        selected_items = self._tree_widget.selectedItems()
        prev_selected_path: str | None = (
            selected_items[0].data(0, Qt.ItemDataRole.UserRole)
            if selected_items
            else None
        )
        vbar = self._tree_widget.verticalScrollBar()
        prev_scroll = vbar.value() if vbar is not None else 0
        was_sorting = self._tree_widget.isSortingEnabled()

        self._tree_widget.blockSignals(True)
        self._tree_widget.setSortingEnabled(False)
        self._tree_widget.clear()
        restored_item: QTreeWidgetItem | None = None

        for entry in self._entries:
            if (
                query
                and query not in entry.file_name.lower()
                and query not in entry.prefix_label.lower()
            ):
                continue

            is_available = self._availability_cache.get(entry.file_path, True)
            display_name = (
                entry.file_name
                if is_available
                else f"{ui_strings.SCANNER_DB_OFFLINE_PREFIX} {entry.file_name}"
            )

            item = QTreeWidgetItem(
                [
                    display_name,
                    entry.prefix_label,
                    f"{entry.track_count:,}",
                    f"{entry.total_hashes:,}",
                    _format_size(entry.file_size_bytes),
                    entry.sha256_hash[:16] + "..."
                    if len(entry.sha256_hash) > 16
                    else entry.sha256_hash,
                ]
            )
            item.setToolTip(0, str(entry.file_path))
            if not is_available:
                item.setForeground(0, QColor(pal.status_missing_text))
                item.setToolTip(0, f"{ui_strings.SCANNER_DB_OFFLINE_PREFIX} {entry.file_path}")
            raw_path = str(entry.file_path)
            item.setData(0, Qt.ItemDataRole.UserRole, raw_path)
            self._tree_widget.addTopLevelItem(item)
            if prev_selected_path is not None and raw_path == prev_selected_path:
                restored_item = item

        self._tree_widget.setSortingEnabled(was_sorting)
        if restored_item is not None:
            self._tree_widget.setCurrentItem(restored_item)
        if vbar is not None:
            vbar.setValue(min(prev_scroll, vbar.maximum()))
        self._tree_widget.blockSignals(False)

        if prev_selected_path is not None and restored_item is None:
            self._on_tree_selection_changed()

    # --------------------------------------------------------------------------
    # Track Inspector (Offline-Safe Cache + Background Loader)
    # --------------------------------------------------------------------------

    @Slot()
    def _on_tree_selection_changed(self) -> None:
        """Inspect selected .pklz archive tracks from SQLite cache or background thread."""
        items = self._tree_widget.selectedItems()
        if not items:
            self._track_load_request_id += 1
            self._pending_track_request = None
            self._offline_badge.setVisible(False)
            self._details_title.setText(ui_strings.CATALOG_SECTION_TRACKS)
            self._details_path_label.setText(ui_strings.CATALOG_EMPTY_TRACKS)
            self._tracks_count_label.setText("Registered Tracks: -")
            self._tracks_list.clear()
            return

        item = items[0]
        raw_path = item.data(0, Qt.ItemDataRole.UserRole)
        if not raw_path:
            return

        file_path = Path(raw_path)
        self._details_title.setText(file_path.name)
        self._details_path_label.setText(str(file_path))

        is_available = self._availability_cache.get(file_path, True)

        cached_names = self._service.get_cached_database_track_names(
            file_path, allow_offline=True
        )
        if isinstance(cached_names, list):
            self._track_load_request_id += 1
            self._pending_track_request = None
            self._offline_badge.setVisible(not is_available)
            self._populate_track_list(cached_names)
            return

        if not is_available:
            self._track_load_request_id += 1
            self._pending_track_request = None
            self._offline_badge.setVisible(True)
            self._tracks_count_label.setText(ui_strings.CATALOG_TRACKS_FILE_NOT_FOUND)
            self._tracks_list.clear()
            return

        if self._shutting_down:
            return

        self._offline_badge.setVisible(False)
        self._track_load_request_id += 1
        request_id = self._track_load_request_id
        self._tracks_count_label.setText(ui_strings.CATALOG_LOADING_TRACKS)
        self._tracks_list.clear()

        if self._track_thread is not None:
            self._pending_track_request = (request_id, file_path)
        else:
            self._start_track_loader(request_id, file_path)

    def _populate_track_list(self, track_names: list[str]) -> None:
        self._tracks_count_label.setText(
            ui_strings.CATALOG_TRACKS_COUNT_FMT.format(count=len(track_names))
        )
        self._tracks_list.clear()
        for name in track_names:
            self._tracks_list.addItem(name)

    def _start_track_loader(self, request_id: int, file_path: Path) -> None:
        if self._shutting_down:
            return

        self._track_thread = QThread(self)
        self._track_worker = CatalogTrackLoaderWorker(
            catalog_service=self._service,
            request_id=request_id,
            file_path=file_path,
        )
        attach_worker_lifecycle(
            self._track_thread,
            self._track_worker,
            start_slot=self._track_worker.run,
            on_teardown=self._on_track_load_teardown,
        )
        self._track_worker.tracks_loaded.connect(self._on_tracks_loaded)
        self._track_worker.error_occurred.connect(self._on_tracks_load_error)

        self._track_thread.start()

    @Slot(int, list)
    def _on_tracks_loaded(self, request_id: int, track_names: list[str]) -> None:
        if self._shutting_down or request_id != self._track_load_request_id:
            return
        self._populate_track_list(track_names)

    @Slot(int, str)
    def _on_tracks_load_error(self, request_id: int, err: str) -> None:
        if self._shutting_down or request_id != self._track_load_request_id:
            return
        self._tracks_count_label.setText(
            ui_strings.CATALOG_TRACKS_ERROR_FMT.format(error=err)
        )
        self._tracks_list.clear()

    @Slot()
    def _on_track_load_teardown(self) -> None:
        sender = self.sender()
        if sender is not None and sender is not self._track_thread:
            if isinstance(sender, QThread):
                finalize_finished_qthread(sender)
            return

        thread = self._track_thread
        worker = self._track_worker
        self._track_worker = None
        self._track_thread = None
        finalize_finished_qthread(thread, worker=worker)
        del worker

        if not self._shutting_down and self._pending_track_request is not None:
            pending_req_id, pending_path = self._pending_track_request
            self._pending_track_request = None
            self._start_track_loader(pending_req_id, pending_path)

    # --------------------------------------------------------------------------
    # Row Context Menu & Direct Actions
    # --------------------------------------------------------------------------

    def _can_copy_to_builtin(self, file_path: Path) -> bool:
        """Return True when file_path lies outside the built-in library directory."""
        builtin_dir = self._settings_repo.load().paths.db_dir.resolve()
        try:
            return not file_path.resolve().is_relative_to(builtin_dir)
        except OSError:
            return False

    @Slot(QPoint)
    def _on_tree_context_menu(self, pos: QPoint) -> None:
        item = self._tree_widget.itemAt(pos)
        if item is None:
            return
        raw_path = item.data(0, Qt.ItemDataRole.UserRole)
        if not raw_path:
            return
        file_path = Path(raw_path)

        menu = QMenu(self)
        remove_act = menu.addAction(ui_strings.CATALOG_CTX_REMOVE)
        remove_act.triggered.connect(lambda: self.remove_entry(file_path))

        copy_act = menu.addAction(ui_strings.CATALOG_CTX_COPY_BUILTIN)
        can_copy = (
            self._can_copy_to_builtin(file_path)
            and self._availability_cache.get(file_path, True)
            and self._copy_thread is None
        )
        copy_act.setEnabled(can_copy)
        copy_act.triggered.connect(lambda: self.start_copy_to_builtin(file_path))

        menu.addSeparator()
        reveal_act = menu.addAction(ui_strings.CATALOG_CTX_REVEAL)
        reveal_act.triggered.connect(lambda: self.reveal_entry_in_file_manager(file_path))

        menu.exec(self._tree_widget.viewport().mapToGlobal(pos))

    def reveal_entry_in_file_manager(self, file_path: Path) -> None:
        """Open the enclosing folder of a .pklz file in the OS file manager."""
        self._open_directory(file_path.parent)

    def _open_directory(self, folder: Path) -> None:
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    @Slot()
    def remove_selected_entry(self) -> None:
        """Remove currently selected .pklz record from catalog (metadata only)."""
        items = self._tree_widget.selectedItems()
        if not items:
            return
        raw_path = items[0].data(0, Qt.ItemDataRole.UserRole)
        if raw_path:
            self.remove_entry(Path(raw_path))

    def remove_entry(self, file_path: Path) -> None:
        """Remove a single .pklz catalog record without deleting the file on disk."""
        if not self._service.try_acquire_mutation():
            self.log_requested.emit(f"[!] {ui_strings.CATALOG_MUTATION_BUSY}")
            return
        try:
            removed = self._service.remove_entry(file_path)
        finally:
            self._service.release_mutation()

        if removed:
            self._availability_cache.pop(file_path, None)
            self.log_requested.emit(f"Removed '{file_path.name}' from catalog (disk file preserved).")
            self.refresh_catalog()
            self.catalog_updated.emit()

    def unlink_folder(self, folder_path: Path) -> None:
        """Unlink an external folder source and remove its unshared catalog entries."""
        if not self._service.try_acquire_mutation():
            self.log_requested.emit(f"[!] {ui_strings.CATALOG_MUTATION_BUSY}")
            return
        try:
            removed_count = self._service.unlink_source(folder_path, remove_entries=True)
        except CatalogServiceError as exc:
            self.log_requested.emit(f"[X] {exc}")
            return
        finally:
            self._service.release_mutation()

        self.log_requested.emit(
            f"Unlinked folder '{folder_path.name}' ({removed_count} catalog entries removed; disk files preserved)."
        )
        self.refresh_catalog()
        self.catalog_updated.emit()

    @Slot()
    def clean_missing_entries(self) -> None:
        """Purge catalog entries whose files no longer exist on disk."""
        if not self._service.try_acquire_mutation():
            self.log_requested.emit(f"[!] {ui_strings.CATALOG_MUTATION_BUSY}")
            return
        try:
            pruned = self._service.prune_nonexistent(global_prune=True)
        finally:
            self._service.release_mutation()

        msg = ui_strings.CATALOG_CLEANED_MISSING_FMT.format(count=pruned)
        self._set_status_text(msg)
        self.log_requested.emit(f"[OK] {msg}")
        self.refresh_catalog(probe_availability=True)
        self.catalog_updated.emit()

    # --------------------------------------------------------------------------
    # Drag & Drop
    # --------------------------------------------------------------------------

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            _set_drag_active(self._dropzone, True)
            _set_drag_active(self._tree_widget, True)
            return
        event.ignore()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        _set_drag_active(self._dropzone, False)
        _set_drag_active(self._tree_widget, False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        _set_drag_active(self._dropzone, False)
        _set_drag_active(self._tree_widget, False)
        urls = event.mimeData().urls()
        local_paths = [Path(u.toLocalFile()) for u in urls if u.isLocalFile()]
        if not local_paths:
            event.ignore()
            return
        event.acceptProposedAction()
        self.handle_dropped_paths(local_paths)

    def handle_dropped_paths(self, paths: list[Path]) -> None:
        """Classify dropped paths and link .pklz files/folders asynchronously."""
        classified = classify_dropped_paths(paths)
        unsupported_count = (
            len(classified.ignored_paths)
            + len(classified.audio_files)
            + len(classified.audio_folders)
        )
        if unsupported_count > 0:
            self.log_requested.emit(
                ui_strings.CATALOG_DROP_UNSUPPORTED_FMT.format(count=unsupported_count)
            )

        if classified.pklz_files:
            self._enqueue_or_start_sync(
                CatalogSyncMode.ADD_FILES, paths=classified.pklz_files
            )
        for folder in (*classified.pklz_folders, *classified.mixed_folders):
            self._enqueue_or_start_sync(CatalogSyncMode.LINK_FOLDER, folder=folder)

    # --------------------------------------------------------------------------
    # Asynchronous Sync, Add, Link, Probe, and Copy Workers
    # --------------------------------------------------------------------------

    @Slot()
    def on_add_pklz_files(self) -> None:
        """Open native multi-file dialog to link .pklz files in place."""
        files, _ = QFileDialog.getOpenFileNames(
            self,
            ui_strings.SCANNER_DIALOG_ADD_PKLZ_TITLE,
            "",
            "PKLZ Fingerprint Databases (*.pklz);;All Files (*)",
        )
        if files:
            self._enqueue_or_start_sync(
                CatalogSyncMode.ADD_FILES,
                paths=tuple(Path(f) for f in files),
            )

    @Slot()
    def on_link_folder(self) -> None:
        """Open native folder dialog to link an external .pklz directory."""
        folder = QFileDialog.getExistingDirectory(
            self, ui_strings.SCANNER_DIALOG_LINK_FOLDER_TITLE, ""
        )
        if folder:
            self._enqueue_or_start_sync(
                CatalogSyncMode.LINK_FOLDER, folder=Path(folder)
            )

    @Slot()
    def start_sync_all(self) -> None:
        """Trigger background synchronization across all registered library sources."""
        self._enqueue_or_start_sync(CatalogSyncMode.SYNC_ALL)

    def probe_availability_async(self) -> None:
        """Probe .pklz availability off the Qt main thread without holding mutation lock."""
        if self._shutting_down or self._sync_thread is not None:
            return
        self._start_sync_worker(CatalogSyncMode.PROBE_AVAILABILITY)

    def _enqueue_or_start_sync(
        self,
        mode: CatalogSyncMode,
        paths: tuple[Path, ...] = (),
        folder: Path | None = None,
    ) -> None:
        if self._shutting_down:
            return
        if self._sync_thread is not None:
            self._pending_sync_ops.append((mode, paths, folder))
            return
        self._start_sync_worker(mode, paths=paths, folder=folder)

    def _start_sync_worker(
        self,
        mode: CatalogSyncMode,
        paths: tuple[Path, ...] = (),
        folder: Path | None = None,
    ) -> None:
        if self._shutting_down:
            return

        is_mutation = mode != CatalogSyncMode.PROBE_AVAILABILITY
        if is_mutation:
            self._set_mutation_controls_enabled(False)
            self._status_bar.setVisible(True)
            self._progress_metric_label.setText("")
            self._progress_bar.setRange(0, 100)
            self._progress_bar.setVisible(True)
            self._progress_bar.setValue(0)

        builtin_dir = self._settings_repo.load().paths.db_dir
        self._sync_thread = QThread(self)
        self._sync_worker = CatalogSyncWorker(
            catalog_service=self._service,
            mode=mode,
            builtin_db_dir=builtin_dir,
            paths=paths,
            folder=folder,
        )
        attach_worker_lifecycle(
            self._sync_thread,
            self._sync_worker,
            start_slot=self._sync_worker.run,
            on_teardown=self._on_sync_teardown,
        )
        self._sync_worker.progress_updated.connect(self._on_sync_progress)
        self._sync_worker.status_changed.connect(self._on_sync_status_changed)
        self._sync_worker.entry_indexed.connect(self._on_sync_entry_indexed)
        self._sync_worker.sync_completed.connect(self._on_sync_completed)
        self._sync_worker.availability_probed.connect(self._on_availability_probed)
        self._sync_worker.error_occurred.connect(self._on_sync_error)

        self._sync_thread.start()

    @Slot(object)
    def _on_sync_entry_indexed(self, entry: PklzCatalogEntry) -> None:
        if self._shutting_down:
            return
        self._availability_cache[entry.file_path] = True
        self.schedule_live_refresh()
        self.catalog_entry_indexed.emit(entry)

    @Slot(str)
    def _on_sync_status_changed(self, text: str) -> None:
        if self._shutting_down:
            return
        self._set_status_text(text)

    @Slot(int, int, str)
    def _on_sync_progress(self, current: int, total: int, filename: str) -> None:
        if self._shutting_down:
            return
        if total > 0:
            pct = max(0, min(100, int((current / total) * 100)))
            bare_name = extract_crossplatform_filename(filename) or filename
            self._progress_bar.setRange(0, 100)
            self._progress_bar.setValue(pct)
            self._set_status_text(
                ui_strings.CATALOG_INDEXING_ITEM_FMT.format(filename=bare_name)
            )
            self._progress_metric_label.setText(
                ui_strings.CATALOG_PROGRESS_METRIC_FMT.format(
                    current=current, total=total, percent=pct
                )
            )

    @Slot(object)
    def _on_availability_probed(self, availability: dict[Path, bool]) -> None:
        if self._shutting_down:
            return
        self._availability_cache.update(availability)
        offline_count = sum(
            1
            for entry in self._entries
            if not self._availability_cache.get(entry.file_path, True)
        )
        self._card_offline[1].setText(f"{offline_count:,}")

        pal = get_palette(self._theme)
        entries_by_path = {str(e.file_path): e for e in self._entries}
        for i in range(self._tree_widget.topLevelItemCount()):
            item = self._tree_widget.topLevelItem(i)
            if item is None:
                continue
            raw_path = item.data(0, Qt.ItemDataRole.UserRole)
            entry = entries_by_path.get(raw_path)
            if entry is None:
                continue
            is_available = self._availability_cache.get(entry.file_path, True)
            if is_available:
                item.setText(0, entry.file_name)
                item.setForeground(0, QColor(pal.text_primary))
                item.setToolTip(0, str(entry.file_path))
            else:
                item.setText(
                    0, f"{ui_strings.SCANNER_DB_OFFLINE_PREFIX} {entry.file_name}"
                )
                item.setForeground(0, QColor(pal.status_missing_text))
                item.setToolTip(
                    0, f"{ui_strings.SCANNER_DB_OFFLINE_PREFIX} {entry.file_path}"
                )

    @Slot(object)
    def _on_sync_completed(self, result: LibrarySyncResult) -> None:
        if self._shutting_down:
            return
        self._availability_cache.update(result.availability_map)
        msg = ui_strings.CATALOG_SYNC_COMPLETE_FMT.format(
            indexed=result.new_or_updated,
            skipped=result.skipped_unchanged,
            offline=result.offline_entries,
        )
        self._set_status_text(msg)
        self.log_requested.emit(f"[OK] {msg}")
        self.refresh_catalog()
        self.catalog_updated.emit()

    @Slot(str)
    def _on_sync_error(self, err: str) -> None:
        self.log_requested.emit(f"[X] Catalog Sync Error: {err}")

    @Slot()
    def _on_sync_teardown(self) -> None:
        sender = self.sender()
        if sender is not None and sender is not self._sync_thread:
            if isinstance(sender, QThread):
                finalize_finished_qthread(sender)
            return

        thread = self._sync_thread
        worker = self._sync_worker
        self._sync_worker = None
        self._sync_thread = None
        finalize_finished_qthread(thread, worker=worker)
        del worker

        if not self._shutting_down and self._live_refresh_dirty:
            self._flush_live_refresh()

        if not self._shutting_down and self._pending_sync_ops:
            next_mode, next_paths, next_folder = self._pending_sync_ops.pop(0)
            self._start_sync_worker(next_mode, paths=next_paths, folder=next_folder)
            return

        if self._copy_thread is None:
            self._set_mutation_controls_enabled(True)
            self._hide_status_strip()

    def _hide_status_strip(self) -> None:
        """Collapse the status strip and slim progress rail when all mutations are idle."""
        self._status_bar.setVisible(False)
        self._progress_bar.setVisible(False)
        self._progress_metric_label.setText("")
        self._set_status_text(ui_strings.CATALOG_STATUS_READY)

    def start_copy_to_builtin(self, source_path: Path) -> None:
        """Copy an external .pklz archive into the built-in library off the main thread."""
        if self._shutting_down or self._copy_thread is not None:
            return
        if not self._can_copy_to_builtin(source_path):
            return

        self._set_mutation_controls_enabled(False)
        self._status_bar.setVisible(True)
        self._progress_metric_label.setText("")
        self._set_status_text(
            ui_strings.CATALOG_COPYING_FMT.format(name=source_path.name)
        )
        self._progress_bar.setVisible(True)
        self._progress_bar.setRange(0, 0)

        builtin_dir = self._settings_repo.load().paths.db_dir
        self._copy_thread = QThread(self)
        self._copy_worker = CatalogCopyWorker(
            catalog_service=self._service,
            source_path=source_path,
            builtin_db_dir=builtin_dir,
        )
        attach_worker_lifecycle(
            self._copy_thread,
            self._copy_worker,
            start_slot=self._copy_worker.run,
            on_teardown=self._on_copy_teardown,
        )
        self._copy_worker.status_changed.connect(self._on_sync_status_changed)
        self._copy_worker.copy_completed.connect(self._on_copy_completed)
        self._copy_worker.error_occurred.connect(self._on_copy_error)

        self._copy_thread.start()

    @Slot(object)
    def _on_copy_completed(self, entry: PklzCatalogEntry) -> None:
        if self._shutting_down:
            return
        self._availability_cache[entry.file_path] = True
        msg = ui_strings.CATALOG_COPY_COMPLETE_FMT.format(name=entry.file_name)
        self._set_status_text(msg)
        self.log_requested.emit(f"[OK] {msg}")
        self.refresh_catalog()
        self.catalog_updated.emit()

    @Slot(str)
    def _on_copy_error(self, err: str) -> None:
        self.log_requested.emit(f"[X] Copy to Built-in Library Error: {err}")

    @Slot()
    def _on_copy_teardown(self) -> None:
        sender = self.sender()
        if sender is not None and sender is not self._copy_thread:
            if isinstance(sender, QThread):
                finalize_finished_qthread(sender)
            return

        thread = self._copy_thread
        worker = self._copy_worker
        self._copy_worker = None
        self._copy_thread = None
        finalize_finished_qthread(thread, worker=worker)
        del worker

        self._progress_bar.setRange(0, 100)
        if self._sync_thread is None:
            self._set_mutation_controls_enabled(True)
            self._hide_status_strip()

    def _set_mutation_controls_enabled(self, enabled: bool) -> None:
        self._sync_btn.setEnabled(enabled)
        self._add_files_btn.setEnabled(enabled)
        self._link_folder_btn.setEnabled(enabled)
        self._clean_missing_btn.setEnabled(enabled)

    # --------------------------------------------------------------------------
    # Cooperative Cancellation & Bounded 3-Worker Shutdown
    # --------------------------------------------------------------------------

    def request_cancel(self) -> None:
        """Request cooperative cancellation of active sync, copy, and track workers."""
        self._shutting_down = True
        self._live_refresh_timer.stop()
        self._live_refresh_dirty = False
        self._pending_sync_ops.clear()
        self._pending_track_request = None
        if self._sync_worker is not None and is_thread_running(self._sync_thread):
            self._sync_worker.cancel()
        if self._copy_worker is not None and is_thread_running(self._copy_thread):
            self._copy_worker.cancel()
        if self._track_worker is not None and is_thread_running(self._track_thread):
            self._track_worker.cancel()

    def shutdown_worker(self, timeout_ms: int = WORKER_SHUTDOWN_TIMEOUT_MS) -> bool:
        """Stop all 3 catalog worker threads within the shared timeout budget."""
        self.request_cancel()
        deadline = time.monotonic() + max(0, int(timeout_ms)) / 1000.0

        sync_thread = self._sync_thread
        sync_worker = self._sync_worker

        def _disconnect_sync() -> None:
            if sync_worker is not None:
                for sig, slot in (
                    (sync_worker.progress_updated, self._on_sync_progress),
                    (sync_worker.status_changed, self._on_sync_status_changed),
                    (sync_worker.entry_indexed, self._on_sync_entry_indexed),
                    (sync_worker.sync_completed, self._on_sync_completed),
                    (sync_worker.availability_probed, self._on_availability_probed),
                    (sync_worker.error_occurred, self._on_sync_error),
                ):
                    try:
                        sig.disconnect(slot)
                    except RuntimeError:
                        pass
            if sync_thread is not None:
                try:
                    sync_thread.finished.disconnect(self._on_sync_teardown)
                except RuntimeError:
                    pass

        rem_ms = max(0, int((deadline - time.monotonic()) * 1000.0))
        stopped_sync = shutdown_qthread(
            sync_thread,
            sync_worker,
            timeout_ms=rem_ms,
            disconnect_signals=_disconnect_sync,
        )
        self._sync_worker = None
        self._sync_thread = None

        copy_thread = self._copy_thread
        copy_worker = self._copy_worker

        def _disconnect_copy() -> None:
            if copy_worker is not None:
                for sig, slot in (
                    (copy_worker.status_changed, self._on_sync_status_changed),
                    (copy_worker.copy_completed, self._on_copy_completed),
                    (copy_worker.error_occurred, self._on_copy_error),
                ):
                    try:
                        sig.disconnect(slot)
                    except RuntimeError:
                        pass
            if copy_thread is not None:
                try:
                    copy_thread.finished.disconnect(self._on_copy_teardown)
                except RuntimeError:
                    pass

        rem_ms = max(0, int((deadline - time.monotonic()) * 1000.0))
        stopped_copy = shutdown_qthread(
            copy_thread,
            copy_worker,
            timeout_ms=rem_ms,
            disconnect_signals=_disconnect_copy,
        )
        self._copy_worker = None
        self._copy_thread = None

        track_thread = self._track_thread
        track_worker = self._track_worker

        def _disconnect_track() -> None:
            if track_worker is not None:
                for sig, slot in (
                    (track_worker.tracks_loaded, self._on_tracks_loaded),
                    (track_worker.error_occurred, self._on_tracks_load_error),
                ):
                    try:
                        sig.disconnect(slot)
                    except RuntimeError:
                        pass
            if track_thread is not None:
                try:
                    track_thread.finished.disconnect(self._on_track_load_teardown)
                except RuntimeError:
                    pass

        rem_ms = max(0, int((deadline - time.monotonic()) * 1000.0))
        stopped_track = shutdown_qthread(
            track_thread,
            track_worker,
            timeout_ms=rem_ms,
            disconnect_signals=_disconnect_track,
        )
        self._track_worker = None
        self._track_thread = None

        return stopped_sync and stopped_copy and stopped_track
