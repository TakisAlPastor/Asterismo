"""Database Catalog View for managing linked .pklz libraries and inspecting archives/folders."""
from __future__ import annotations

import logging
import math
from pathlib import Path
import time
from PySide6.QtCore import (
    QEvent,
    QModelIndex,
    QPoint,
    QSignalBlocker,
    QSize,
    QSortFilterProxyModel,
    Qt,
    QThread,
    QTimer,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDropEvent,
    QFont,
    QKeySequence,
    QResizeEvent,
    QShortcut,
    QShowEvent,
    QTextOption,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListView,
    QMenu,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTextEdit,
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
from src.core.fingerprinter.library_tree import (
    LibraryNodeKind,
    LibraryTreeNode,
    build_library_tree,
    find_enclosing_source_path,
    format_relative_location,
    natural_sort_key,
)
from src.core.matcher.drop_classifier import classify_dropped_paths
from src.core.process.env_utils import extract_crossplatform_filename
from src.ui import icons
from src.ui import strings as ui_strings
from src.ui.components.flow_layout import FlowLayout
from src.ui.components.library_tree_widget import (
    LibraryTreeWidget,
    SortableTreeWidgetItem,
    TrackListModel,
    sort_group_for_node,
)
from src.ui.components.tree_reconciler import reconcile_tree_nodes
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

_CATALOG_NODE_META_ROLE: int = int(Qt.ItemDataRole.UserRole) + 3
_TREE_ICON_SIZE_PX: int = 14
_SHA_COPY_FEEDBACK_MS: int = 1500
_SHA256_ABBREV_EDGE_CHARS: int = 8
_VIEW_MODE_TREE: str = "tree"
_VIEW_MODE_FLAT: str = "flat"
_INSPECTOR_PAGE_EMPTY: int = 0
_INSPECTOR_PAGE_ARCHIVE: int = 1
_INSPECTOR_PAGE_FOLDER: int = 2


def _abbreviate_sha256(digest: str) -> str:
    """Abbreviate long hex digests as first8…last8 while preserving short values verbatim."""
    cleaned = digest.strip()
    if not cleaned:
        return "-"
    if len(cleaned) <= (_SHA256_ABBREV_EDGE_CHARS * 2 + 1):
        return cleaned
    return (
        f"{cleaned[:_SHA256_ABBREV_EDGE_CHARS]}\u2026"
        f"{cleaned[-_SHA256_ABBREV_EDGE_CHARS:]}"
    )


class WrappedPathDisplay(QTextEdit):
    """Read-only frameless path display that wraps unbroken Windows/POSIX segments without clipping."""

    _MIN_DOC_WIDTH_PX: int = 60
    _FALLBACK_DOC_WIDTH_PX: int = 240
    _MIN_LINE_HEIGHT_PX: int = 16
    _HEIGHT_SAFETY_PX: int = 2

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("class", "meta-path")
        self.setReadOnly(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.setTabChangesFocus(True)
        self.document().setDocumentMargin(0)
        self.setViewportMargins(0, 0, 0, 0)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.setMinimumWidth(0)
        self._sync_height()

    def text(self) -> str:
        """Return the full unwrapped path string."""
        return self.toPlainText()

    def setText(self, value: str) -> None:  # noqa: N802 - QLabel-compatible API
        """Update displayed path, tooltip, and exact wrapped height."""
        self.setPlainText(value)
        self.setToolTip(value)
        self._sync_height()

    def _height_for_doc_width(self, width: int) -> int:
        effective_width = max(width, self._MIN_DOC_WIDTH_PX)
        doc = self.document()
        doc.setDefaultFont(self.font())
        prev_width = doc.textWidth()
        doc.setTextWidth(float(effective_width))
        doc_height = math.ceil(doc.size().height())
        doc.setTextWidth(prev_width)
        min_line_height = max(self.fontMetrics().lineSpacing(), self._MIN_LINE_HEIGHT_PX)
        return max(min_line_height, doc_height) + self._HEIGHT_SAFETY_PX

    def hasHeightForWidth(self) -> bool:  # noqa: N802 - Qt override
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 - Qt override
        return self._height_for_doc_width(width)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        width = self.viewport().width() or self.width() or self._FALLBACK_DOC_WIDTH_PX
        return QSize(width, self._height_for_doc_width(width))

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt override
        min_line_height = max(self.fontMetrics().lineSpacing(), self._MIN_LINE_HEIGHT_PX)
        return QSize(0, min_line_height + self._HEIGHT_SAFETY_PX)

    def _sync_height(self) -> None:
        width = self.viewport().width() if self.viewport().width() > 0 else self.width()
        if width <= 0:
            width = self._FALLBACK_DOC_WIDTH_PX
        doc = self.document()
        doc.setDefaultFont(self.font())
        doc.setTextWidth(float(max(width, self._MIN_DOC_WIDTH_PX)))
        doc_height = math.ceil(doc.size().height())
        min_line_height = max(self.fontMetrics().lineSpacing(), self._MIN_LINE_HEIGHT_PX)
        target_height = max(min_line_height, doc_height) + self._HEIGHT_SAFETY_PX
        if self.minimumHeight() != target_height or self.maximumHeight() != target_height:
            self.setFixedHeight(target_height)
            self.updateGeometry()

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self._sync_height()

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 - Qt override
        super().showEvent(event)
        self._sync_height()

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt override
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._sync_height()


def _format_size(bytes_val: int) -> str:
    """Format bytes into readable size representation."""
    if bytes_val < 1024:
        return f"{bytes_val} B"
    if bytes_val < 1024 * 1024:
        return f"{bytes_val / 1024:.1f} KB"
    if bytes_val < 1024 * 1024 * 1024:
        return f"{bytes_val / (1024 * 1024):.1f} MB"
    return f"{bytes_val / (1024 * 1024 * 1024):.2f} GB"


def _set_dynamic_property(widget: QWidget, prop: str, value: object) -> None:
    """Update a dynamic QSS property and re-polish cleanly."""
    if widget.property(prop) == value:
        return
    widget.setProperty(prop, value)
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)


def _set_drag_active(widget: QWidget, active: bool) -> None:
    """Update dynamic QSS dragActive property and re-polish cleanly."""
    _set_dynamic_property(widget, "dragActive", active)


class DatabaseCatalogView(QWidget):
    """View managing linked .pklz sources, Tree/Flat browsing, and dual archive/folder inspection."""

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
        self._mutation_controls_enabled: bool = True

        self._entries: list[PklzCatalogEntry] = []
        self._sources: list[LibrarySourceRecord] = []
        self._availability_cache: dict[Path, bool] = {}

        self._view_mode: str = _VIEW_MODE_TREE
        self._active_source_filter: Path | None = None
        self._last_filter_query: str = ""
        self._expanded_node_keys: set[str] = set()
        self._selected_archive_entry: PklzCatalogEntry | None = None
        self._selected_archive_snapshot: (
            tuple[Path, str, int, int, int, bool] | None
        ) = None
        self._selected_folder_node: LibraryTreeNode | None = None

        self._live_refresh_timer = QTimer(self)
        self._live_refresh_timer.setSingleShot(True)
        self._live_refresh_timer.setInterval(CATALOG_LIVE_REFRESH_INTERVAL_MS)
        self._live_refresh_timer.timeout.connect(self._flush_live_refresh)
        self._live_refresh_dirty: bool = False

        self._sha_copy_timer = QTimer(self)
        self._sha_copy_timer.setSingleShot(True)
        self._sha_copy_timer.setInterval(_SHA_COPY_FEEDBACK_MS)
        self._sha_copy_timer.timeout.connect(self._reset_sha_copy_button)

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

        # Restrained horizontal metric strip + wrapping Library Sources strip
        self._init_summary_cards(ws_layout)
        self._init_sources_strip(ws_layout)

        # 3. Main Horizontal Splitter: Archive Explorer (left) | Dual Inspector (right)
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

        # Segmented Tree | Flat Toggle
        view_seg = QFrame(left_widget)
        view_seg.setProperty("class", "segmented")
        view_seg_layout = QHBoxLayout(view_seg)
        view_seg_layout.setContentsMargins(2, 2, 2, 2)
        view_seg_layout.setSpacing(2)

        self._view_mode_group = QButtonGroup(self)
        self._btn_view_tree = QPushButton(ui_strings.CATALOG_VIEW_TREE, view_seg)
        self._btn_view_flat = QPushButton(ui_strings.CATALOG_VIEW_FLAT, view_seg)
        for idx, btn in enumerate((self._btn_view_tree, self._btn_view_flat)):
            btn.setCheckable(True)
            btn.setProperty("class", "seg-btn")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._view_mode_group.addButton(btn, idx)
            view_seg_layout.addWidget(btn)
        self._btn_view_tree.setChecked(True)
        self._btn_view_tree.clicked.connect(lambda: self.set_view_mode(_VIEW_MODE_TREE))
        self._btn_view_flat.clicked.connect(lambda: self.set_view_mode(_VIEW_MODE_FLAT))
        left_header.addWidget(view_seg)

        self._search_input = QLineEdit(left_widget)
        self._search_input.setPlaceholderText(ui_strings.CATALOG_DB_SEARCH_PLACEHOLDER)
        self._search_input.setClearButtonEnabled(True)
        self._search_input.setMaximumWidth(260)
        self._search_input.textChanged.connect(self._apply_filter)
        left_header.addWidget(self._search_input)
        left_layout.addLayout(left_header)

        self._archive_stack = QStackedWidget(left_widget)
        self._dropzone = self._build_empty_dropzone(left_widget)
        self._archive_stack.addWidget(self._dropzone)

        self._tree_widget = LibraryTreeWidget(left_widget, theme=self._theme)
        self._tree_widget.setAlternatingRowColors(True)
        self._tree_widget.setSortingEnabled(True)
        self._tree_widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._tree_widget.customContextMenuRequested.connect(self._on_tree_context_menu)
        self._tree_widget.itemSelectionChanged.connect(self._on_tree_selection_changed)
        self._tree_widget.itemExpanded.connect(self._on_tree_item_expanded)
        self._tree_widget.itemCollapsed.connect(self._on_tree_item_collapsed)
        self._configure_tree_columns()

        delete_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Delete), self._tree_widget)
        delete_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        delete_shortcut.activated.connect(self.remove_selected_entry)

        self._archive_stack.addWidget(self._tree_widget)
        left_layout.addWidget(self._archive_stack, 1)
        splitter.addWidget(left_widget)

        # Right Container: 3-page Dual Inspector (Empty / Archive / Folder)
        right_widget = QFrame(splitter)
        right_widget.setProperty("class", "panel")
        right_layout = QVBoxLayout(right_widget)
        right_layout.setContentsMargins(
            LAYOUT_MARGIN_STD, LAYOUT_MARGIN_STD, LAYOUT_MARGIN_STD, LAYOUT_MARGIN_STD
        )
        right_layout.setSpacing(LAYOUT_SPACING_SMALL)

        self._inspector_stack = QStackedWidget(right_widget)
        self._inspector_stack.addWidget(self._build_empty_inspector_page(right_widget))
        self._inspector_stack.addWidget(self._build_archive_inspector_page(right_widget))
        self._inspector_stack.addWidget(self._build_folder_inspector_page(right_widget))
        self._inspector_stack.setCurrentIndex(_INSPECTOR_PAGE_EMPTY)
        right_layout.addWidget(self._inspector_stack, 1)

        splitter.addWidget(right_widget)
        splitter.setSizes([640, 440])
        ws_layout.addWidget(splitter, 1)
        root_layout.addWidget(workspace, 1)

    def _build_empty_inspector_page(self, parent: QWidget) -> QWidget:
        page = QWidget(parent)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        prompt = QLabel(ui_strings.CATALOG_EMPTY_INSPECTOR, page)
        prompt.setProperty("class", "muted")
        prompt.setWordWrap(True)
        prompt.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(prompt)
        return page

    def _build_archive_inspector_page(self, parent: QWidget) -> QWidget:
        page = QWidget(parent)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(LAYOUT_SPACING_SMALL)

        # Header row: filename + offline pill + inline actions
        title_row = QHBoxLayout()
        title_row.setSpacing(LAYOUT_SPACING_SMALL)
        self._details_title = QLabel(ui_strings.CATALOG_INSPECTOR_TITLE_ARCHIVE, page)
        self._details_title.setProperty("class", "subheader")
        self._details_title.setWordWrap(False)
        self._details_title.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        title_row.addWidget(self._details_title, 1)

        self._offline_badge = QLabel(ui_strings.CATALOG_TRACKS_OFFLINE_BADGE, page)
        self._offline_badge.setProperty("class", "pill-warn")
        self._offline_badge.setVisible(False)
        title_row.addWidget(self._offline_badge, 0)
        layout.addLayout(title_row)

        action_row = QHBoxLayout()
        action_row.setSpacing(LAYOUT_SPACING_SMALL)

        self._inspector_reveal_btn = QPushButton(
            ui_strings.CATALOG_INSPECTOR_BTN_REVEAL, page
        )
        self._inspector_reveal_btn.setProperty("class", "ghost")
        self._inspector_reveal_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._inspector_reveal_btn.clicked.connect(self._on_inspector_reveal_archive)
        action_row.addWidget(self._inspector_reveal_btn)

        self._inspector_copy_builtin_btn = QPushButton(
            ui_strings.CATALOG_INSPECTOR_BTN_COPY_BUILTIN, page
        )
        self._inspector_copy_builtin_btn.setProperty("class", "ghost")
        self._inspector_copy_builtin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._inspector_copy_builtin_btn.clicked.connect(
            self._on_inspector_copy_to_builtin
        )
        action_row.addWidget(self._inspector_copy_builtin_btn)

        self._inspector_remove_btn = QPushButton(
            ui_strings.CATALOG_INSPECTOR_BTN_REMOVE, page
        )
        self._inspector_remove_btn.setProperty("class", "ghost-danger")
        self._inspector_remove_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._inspector_remove_btn.clicked.connect(self._on_inspector_remove_archive)
        action_row.addWidget(self._inspector_remove_btn)
        action_row.addStretch(1)
        layout.addLayout(action_row)

        # Compact metadata section (flat separation, no nested cards)
        divider_top = QFrame(page)
        divider_top.setProperty("class", "section-divider")
        layout.addWidget(divider_top)

        path_block = QVBoxLayout()
        path_block.setContentsMargins(0, 2, 0, 2)
        path_block.setSpacing(2)
        path_key = QLabel(ui_strings.CATALOG_INSPECTOR_META_PATH, page)
        path_key.setProperty("class", "meta-key")
        self._details_path_label = WrappedPathDisplay(page)
        path_block.addWidget(path_key)
        path_block.addWidget(self._details_path_label)
        layout.addLayout(path_block)

        meta_grid = QGridLayout()
        meta_grid.setContentsMargins(0, 2, 0, 2)
        meta_grid.setHorizontalSpacing(10)
        meta_grid.setVerticalSpacing(4)
        meta_grid.setColumnStretch(1, 1)

        sha_key = QLabel(ui_strings.CATALOG_INSPECTOR_META_SHA256, page)
        sha_key.setProperty("class", "meta-key")
        sha_row = QHBoxLayout()
        sha_row.setContentsMargins(0, 0, 0, 0)
        sha_row.setSpacing(LAYOUT_SPACING_SMALL)
        self._details_sha256_label = QLabel("", page)
        self._details_sha256_label.setProperty("class", "meta-value")
        self._details_sha256_label.setWordWrap(False)
        self._details_sha256_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        sha_row.addWidget(self._details_sha256_label, 0)

        self._btn_copy_sha256 = QPushButton(
            ui_strings.CATALOG_INSPECTOR_BTN_COPY_SHA256, page
        )
        self._btn_copy_sha256.setProperty("class", "ghost")
        self._btn_copy_sha256.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_copy_sha256.clicked.connect(self._on_copy_sha256_clicked)
        sha_row.addWidget(self._btn_copy_sha256, 0)
        sha_row.addStretch(1)

        meta_grid.addWidget(sha_key, 0, 0, Qt.AlignmentFlag.AlignVCenter)
        meta_grid.addLayout(sha_row, 0, 1)

        stats_key = QLabel(
            f"{ui_strings.CATALOG_INSPECTOR_META_HASHES} / {ui_strings.CATALOG_INSPECTOR_META_SIZE}",
            page,
        )
        stats_key.setProperty("class", "meta-key")
        self._details_stats_label = QLabel("", page)
        self._details_stats_label.setProperty("class", "meta-value")
        meta_grid.addWidget(stats_key, 1, 0)
        meta_grid.addWidget(self._details_stats_label, 1, 1)

        layout.addLayout(meta_grid)

        divider_bottom = QFrame(page)
        divider_bottom.setProperty("class", "section-divider")
        layout.addWidget(divider_bottom)

        # Live track search + counter
        self._tracks_count_label = QLabel("Registered Tracks: -", page)
        self._tracks_count_label.setProperty("class", "section-label")
        layout.addWidget(self._tracks_count_label)

        self._track_filter_input = QLineEdit(page)
        self._track_filter_input.setPlaceholderText(ui_strings.CATALOG_SEARCH_PLACEHOLDER)
        self._track_filter_input.setClearButtonEnabled(True)
        self._track_filter_input.textChanged.connect(self._on_track_filter_changed)
        layout.addWidget(self._track_filter_input)

        # Virtualized track list view backed by TrackListModel + QSortFilterProxyModel
        self._track_model = TrackListModel(self)
        self._track_proxy = QSortFilterProxyModel(self)
        self._track_proxy.setSourceModel(self._track_model)
        self._track_proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)

        self._tracks_view = QListView(page)
        self._tracks_view.setModel(self._track_proxy)
        self._tracks_view.setUniformItemSizes(True)
        self._tracks_view.setAlternatingRowColors(True)
        self._tracks_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._tracks_view.customContextMenuRequested.connect(
            self._on_track_list_context_menu
        )
        layout.addWidget(self._tracks_view, 1)

        return page

    def _build_folder_inspector_page(self, parent: QWidget) -> QWidget:
        page = QWidget(parent)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(LAYOUT_SPACING_STD)

        section_lbl = QLabel(ui_strings.CATALOG_INSPECTOR_TITLE_FOLDER, page)
        section_lbl.setProperty("class", "section-label")
        layout.addWidget(section_lbl)

        self._folder_title_label = QLabel("", page)
        self._folder_title_label.setProperty("class", "header")
        self._folder_title_label.setWordWrap(True)
        layout.addWidget(self._folder_title_label)

        self._folder_path_label = WrappedPathDisplay(page)
        layout.addWidget(self._folder_path_label)

        divider = QFrame(page)
        divider.setProperty("class", "section-divider")
        layout.addWidget(divider)

        metrics_grid = QGridLayout()
        metrics_grid.setContentsMargins(0, 4, 0, 4)
        metrics_grid.setHorizontalSpacing(16)
        metrics_grid.setVerticalSpacing(10)

        self._folder_metric_dbs = self._add_folder_metric_cell(
            page, metrics_grid, 0, 0, ui_strings.CATALOG_FOLDER_METRIC_DBS
        )
        self._folder_metric_tracks = self._add_folder_metric_cell(
            page, metrics_grid, 0, 1, ui_strings.CATALOG_FOLDER_METRIC_TRACKS
        )
        self._folder_metric_hashes = self._add_folder_metric_cell(
            page, metrics_grid, 1, 0, ui_strings.CATALOG_FOLDER_METRIC_HASHES
        )
        self._folder_metric_size = self._add_folder_metric_cell(
            page, metrics_grid, 1, 1, ui_strings.CATALOG_FOLDER_METRIC_SIZE
        )
        self._folder_metric_offline = self._add_folder_metric_cell(
            page, metrics_grid, 2, 0, ui_strings.CATALOG_FOLDER_METRIC_OFFLINE
        )
        layout.addLayout(metrics_grid)

        action_row = QHBoxLayout()
        action_row.setSpacing(LAYOUT_SPACING_SMALL)

        self._folder_open_btn = QPushButton(ui_strings.CATALOG_INSPECTOR_BTN_OPEN, page)
        self._folder_open_btn.setProperty("class", "ghost")
        self._folder_open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._folder_open_btn.clicked.connect(self._on_folder_open_clicked)
        action_row.addWidget(self._folder_open_btn)

        self._folder_sync_btn = QPushButton(ui_strings.CATALOG_INSPECTOR_BTN_SYNC, page)
        self._folder_sync_btn.setProperty("class", "ghost")
        self._folder_sync_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._folder_sync_btn.clicked.connect(self.start_sync_all)
        action_row.addWidget(self._folder_sync_btn)

        self._folder_unlink_btn = QPushButton(
            ui_strings.CATALOG_INSPECTOR_BTN_UNLINK, page
        )
        self._folder_unlink_btn.setProperty("class", "ghost-danger")
        self._folder_unlink_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._folder_unlink_btn.clicked.connect(self._on_folder_unlink_clicked)
        action_row.addWidget(self._folder_unlink_btn)
        action_row.addStretch(1)

        layout.addLayout(action_row)
        layout.addStretch(1)
        return page

    @staticmethod
    def _add_folder_metric_cell(
        parent: QWidget,
        grid: QGridLayout,
        row: int,
        col: int,
        title: str,
    ) -> QLabel:
        box = QVBoxLayout()
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(2)
        key_lbl = QLabel(title, parent)
        key_lbl.setProperty("class", "meta-key")
        val_lbl = QLabel("0", parent)
        val_lbl.setProperty("class", "inspector-metric-value")
        box.addWidget(key_lbl)
        box.addWidget(val_lbl)
        grid.addLayout(box, row, col)
        return val_lbl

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
        strip_layout.addWidget(lbl, 0, Qt.AlignmentFlag.AlignTop)

        self._chips_container = QWidget(self._source_strip)
        self._chips_layout = FlowLayout(
            self._chips_container,
            margin=0,
            h_spacing=LAYOUT_SPACING_SMALL,
            v_spacing=LAYOUT_SPACING_SMALL,
        )
        strip_layout.addWidget(self._chips_container, 1)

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
        self._btn_copy_sha256.setIcon(icons.get_icon("copy", pal.text_secondary, 13))
        self._tree_widget.apply_theme(theme)
        self._rebuild_source_chips()
        self._apply_filter(self._search_input.text())

    # --------------------------------------------------------------------------
    # View Mode & Columns
    # --------------------------------------------------------------------------

    def set_view_mode(self, mode: str) -> None:
        """Switch session-scoped archive explorer between 'tree' and 'flat' modes."""
        normalized = _VIEW_MODE_FLAT if mode == _VIEW_MODE_FLAT else _VIEW_MODE_TREE
        if normalized == self._view_mode:
            return
        self._view_mode = normalized
        with QSignalBlocker(self._btn_view_tree), QSignalBlocker(self._btn_view_flat):
            self._btn_view_tree.setChecked(normalized == _VIEW_MODE_TREE)
            self._btn_view_flat.setChecked(normalized == _VIEW_MODE_FLAT)
        self._configure_tree_columns()
        self._apply_filter(self._search_input.text(), force_clear=True)

    def _configure_tree_columns(self) -> None:
        header = self._tree_widget.header()
        if self._view_mode == _VIEW_MODE_TREE:
            self._tree_widget.setColumnCount(4)
            self._tree_widget.setHeaderLabels(
                [
                    ui_strings.CATALOG_COL_NAME,
                    ui_strings.CATALOG_COL_TRACKS,
                    ui_strings.CATALOG_COL_HASHES,
                    ui_strings.CATALOG_COL_SIZE,
                ]
            )
            self._tree_widget.setRootIsDecorated(True)
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            for col in (1, 2, 3):
                header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        else:
            self._tree_widget.setColumnCount(5)
            self._tree_widget.setHeaderLabels(
                [
                    ui_strings.CATALOG_COL_FILE_NAME,
                    ui_strings.CATALOG_COL_LOCATION,
                    ui_strings.CATALOG_COL_TRACKS,
                    ui_strings.CATALOG_COL_HASHES,
                    ui_strings.CATALOG_COL_SIZE,
                ]
            )
            self._tree_widget.setRootIsDecorated(False)
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
            for col in (2, 3, 4):
                header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        if header.sortIndicatorSection() >= self._tree_widget.columnCount():
            header.setSortIndicator(0, header.sortIndicatorOrder())

    # --------------------------------------------------------------------------
    # Source Chips & Scope Filtering
    # --------------------------------------------------------------------------

    def _rebuild_source_chips(self) -> None:
        """Render non-removable Built-in Library chip and removable linked external folders from cache."""
        while self._chips_layout.count():
            child = self._chips_layout.takeAt(0)
            if child is None:
                continue
            widget = child.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

        pal = get_palette(self._theme)
        for source in self._sources:
            chip = self._create_source_chip(source, pal.text_secondary)
            self._chips_layout.addWidget(chip)

    def _create_source_chip(self, source: LibrarySourceRecord, icon_color: str) -> QFrame:
        chip = QFrame(self._source_strip)
        chip.setProperty(
            "class", "source-chip-builtin" if source.is_builtin else "source-chip"
        )
        is_active = self._active_source_filter == source.source_path
        chip.setProperty("active", is_active)
        chip.setToolTip(str(source.source_path))
        layout = QHBoxLayout(chip)
        layout.setContentsMargins(6, 2, 6, 2)
        layout.setSpacing(4)

        label_text = (
            ui_strings.CATALOG_SOURCE_BUILTIN
            if source.is_builtin
            else (source.source_path.name or str(source.source_path))
        )
        label_btn = QPushButton(label_text, chip)
        label_btn.setObjectName("source_chip_label_btn")
        label_btn.setProperty("class", "chip-label-btn")
        label_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        label_btn.setToolTip(
            f"{ui_strings.CATALOG_SOURCE_FILTER_TOOLTIP}\n{source.source_path}"
        )
        label_btn.clicked.connect(
            lambda _checked=False, p=source.source_path: self.toggle_source_filter(p)
        )
        layout.addWidget(label_btn)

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

    def toggle_source_filter(self, source_path: Path) -> None:
        """Toggle deepest-source-wins scope filtering to a linked folder source."""
        if self._active_source_filter == source_path:
            self._active_source_filter = None
        else:
            self._active_source_filter = source_path
        self._rebuild_source_chips()
        self._apply_filter(self._search_input.text())

    # --------------------------------------------------------------------------
    # Live Refresh & Data Binding
    # --------------------------------------------------------------------------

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
        """Query catalog SQLite repository once for entries and once for sources, then render."""
        self._live_refresh_timer.stop()
        self._live_refresh_dirty = False

        self._entries = self._service.list_catalog()
        raw_sources = self._service.list_sources(source_type=LibrarySourceType.FOLDER)
        self._sources = list(raw_sources) if isinstance(raw_sources, (list, tuple)) else []

        if self._active_source_filter is not None and not any(
            src.source_path == self._active_source_filter for src in self._sources
        ):
            self._active_source_filter = None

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

    @staticmethod
    def _mono_metric_font() -> QFont:
        font = QFont()
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setFixedPitch(True)
        font.setPixelSize(12)
        return font

    def _icon_for_node(self, node: LibraryTreeNode):
        pal = get_palette(self._theme)
        if node.kind is LibraryNodeKind.ARCHIVE:
            color = pal.status_missing_text if not node.is_available else pal.text_secondary
            return icons.get_icon("database", color, _TREE_ICON_SIZE_PX)
        if node.kind is LibraryNodeKind.SOURCE_ROOT:
            return icons.get_icon("folder_root", pal.text_secondary, _TREE_ICON_SIZE_PX)
        if node.kind is LibraryNodeKind.STANDALONE_ROOT:
            return icons.get_icon("folder_standalone", pal.text_secondary, _TREE_ICON_SIZE_PX)
        return icons.get_icon("folder", pal.text_secondary, _TREE_ICON_SIZE_PX)

    @Slot(QTreeWidgetItem)
    def _on_tree_item_expanded(self, item: QTreeWidgetItem) -> None:
        if self._search_input.text().strip():
            return
        node = item.data(0, _CATALOG_NODE_META_ROLE)
        if isinstance(node, LibraryTreeNode) and node.kind is not LibraryNodeKind.ARCHIVE:
            self._expanded_node_keys.add(node.node_key)

    @Slot(QTreeWidgetItem)
    def _on_tree_item_collapsed(self, item: QTreeWidgetItem) -> None:
        if self._search_input.text().strip():
            return
        node = item.data(0, _CATALOG_NODE_META_ROLE)
        if isinstance(node, LibraryTreeNode) and node.kind is not LibraryNodeKind.ARCHIVE:
            self._expanded_node_keys.discard(node.node_key)

    def _filter_tree_node(
        self,
        node: LibraryTreeNode,
        *,
        query: str,
        ancestor_matched: bool,
    ) -> LibraryTreeNode | None:
        """Filter a LibraryTreeNode subtree in memory, retaining descendants on folder match."""
        if not query:
            return node

        self_matched = ancestor_matched or (query in node.name.casefold())
        if node.kind is LibraryNodeKind.ARCHIVE:
            prefix_matched = (
                node.entry is not None and query in node.entry.prefix_label.casefold()
            )
            return node if (self_matched or prefix_matched) else None

        kept_children: list[LibraryTreeNode] = []
        for child in node.children:
            filtered = self._filter_tree_node(
                child, query=query, ancestor_matched=self_matched
            )
            if filtered is not None:
                kept_children.append(filtered)

        if not kept_children:
            return None

        return LibraryTreeNode(
            node_key=node.node_key,
            kind=node.kind,
            name=node.name,
            path=node.path,
            is_builtin=node.is_builtin,
            entry=None,
            is_available=any(c.is_available for c in kept_children),
            children=tuple(kept_children),
            db_count=sum(c.db_count for c in kept_children),
            track_count=sum(c.track_count for c in kept_children),
            online_track_count=sum(c.online_track_count for c in kept_children),
            total_hashes=sum(c.total_hashes for c in kept_children),
            file_size_bytes=sum(c.file_size_bytes for c in kept_children),
            offline_count=sum(c.offline_count for c in kept_children),
        )

    @staticmethod
    def _flatten_archive_leaves(
        roots: tuple[LibraryTreeNode, ...],
    ) -> list[LibraryTreeNode]:
        """Collect all archive leaf LibraryTreeNodes in deterministic depth-first order."""
        leaves: list[LibraryTreeNode] = []

        def _walk(node: LibraryTreeNode) -> None:
            if node.kind is LibraryNodeKind.ARCHIVE and node.entry is not None:
                leaves.append(node)
                return
            for child in node.children:
                _walk(child)

        for root in roots:
            _walk(root)
        return leaves

    def _update_tree_mode_item(
        self,
        item: QTreeWidgetItem,
        node: LibraryTreeNode,
        *,
        mono_font: QFont,
    ) -> None:
        pal = get_palette(self._theme)
        is_archive = node.kind is LibraryNodeKind.ARCHIVE and node.entry is not None
        display_name = (
            (
                node.name
                if node.is_available
                else f"{ui_strings.SCANNER_DB_OFFLINE_PREFIX} {node.name}"
            )
            if is_archive
            else node.name
        )

        item.setText(0, display_name)
        item.setText(1, f"{node.track_count:,}")
        item.setText(2, f"{node.total_hashes:,}")
        item.setText(3, _format_size(node.file_size_bytes))
        item.setIcon(0, self._icon_for_node(node))
        item.setData(0, _CATALOG_NODE_META_ROLE, node)
        if is_archive and node.entry is not None:
            item.setData(0, Qt.ItemDataRole.UserRole, str(node.entry.file_path))

        if isinstance(item, SortableTreeWidgetItem):
            item.set_sort_group(
                sort_group_for_node(node.kind, is_builtin=node.is_builtin)
            )
            item.set_sort_key(0, natural_sort_key(node.name))
            item.set_sort_key(1, int(node.track_count))
            item.set_sort_key(2, int(node.total_hashes))
            item.set_sort_key(3, int(node.file_size_bytes))

        for col in (1, 2, 3):
            item.setTextAlignment(
                col, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            item.setFont(col, mono_font)

        if is_archive and node.entry is not None:
            if not node.is_available:
                item.setForeground(0, QColor(pal.status_missing_text))
                item.setToolTip(
                    0, f"{ui_strings.SCANNER_DB_OFFLINE_PREFIX} {node.entry.file_path}"
                )
            else:
                item.setData(0, Qt.ItemDataRole.ForegroundRole, None)
                item.setToolTip(0, str(node.entry.file_path))
        else:
            item.setToolTip(0, str(node.path) if node.path is not None else node.name)
            if node.db_count > 0 and node.offline_count == node.db_count:
                item.setForeground(0, QColor(pal.status_missing_text))
            else:
                item.setData(0, Qt.ItemDataRole.ForegroundRole, None)

    def _create_tree_mode_item(
        self,
        node: LibraryTreeNode,
        *,
        mono_font: QFont,
    ) -> SortableTreeWidgetItem:
        item = SortableTreeWidgetItem(
            ["", "", "", ""],
            sort_group=sort_group_for_node(node.kind, is_builtin=node.is_builtin),
        )
        self._update_tree_mode_item(item, node, mono_font=mono_font)
        return item

    def _update_flat_mode_item(
        self,
        item: QTreeWidgetItem,
        node: LibraryTreeNode,
        *,
        location: str,
        mono_font: QFont,
    ) -> None:
        assert node.entry is not None
        entry = node.entry
        pal = get_palette(self._theme)
        display_name = (
            entry.file_name
            if node.is_available
            else f"{ui_strings.SCANNER_DB_OFFLINE_PREFIX} {entry.file_name}"
        )

        item.setText(0, display_name)
        item.setText(1, location)
        item.setText(2, f"{entry.track_count:,}")
        item.setText(3, f"{entry.total_hashes:,}")
        item.setText(4, _format_size(entry.file_size_bytes))
        item.setIcon(0, self._icon_for_node(node))
        item.setData(0, Qt.ItemDataRole.UserRole, str(entry.file_path))
        item.setData(0, _CATALOG_NODE_META_ROLE, node)

        if isinstance(item, SortableTreeWidgetItem):
            item.set_sort_group(sort_group_for_node(LibraryNodeKind.ARCHIVE))
            item.set_sort_key(0, natural_sort_key(entry.file_name))
            item.set_sort_key(1, natural_sort_key(location))
            item.set_sort_key(2, int(entry.track_count))
            item.set_sort_key(3, int(entry.total_hashes))
            item.set_sort_key(4, int(entry.file_size_bytes))

        for col in (2, 3, 4):
            item.setTextAlignment(
                col, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            item.setFont(col, mono_font)

        if not node.is_available:
            item.setForeground(0, QColor(pal.status_missing_text))
            item.setToolTip(
                0, f"{ui_strings.SCANNER_DB_OFFLINE_PREFIX} {entry.file_path}"
            )
        else:
            item.setData(0, Qt.ItemDataRole.ForegroundRole, None)
            item.setToolTip(0, str(entry.file_path))

    def _create_flat_mode_item(
        self,
        node: LibraryTreeNode,
        *,
        location: str,
        mono_font: QFont,
    ) -> SortableTreeWidgetItem:
        item = SortableTreeWidgetItem(
            ["", "", "", "", ""],
            sort_group=sort_group_for_node(LibraryNodeKind.ARCHIVE),
        )
        self._update_flat_mode_item(
            item, node, location=location, mono_font=mono_font
        )
        return item

    @Slot(str)
    def _apply_filter(self, filter_text: str = "", *, force_clear: bool = False) -> None:
        """Render Tree or Flat catalog purely in memory with zero disk I/O."""
        query = filter_text.strip().casefold()
        filter_changed = query != self._last_filter_query
        self._last_filter_query = query
        mono_font = self._mono_metric_font()

        selected_items = self._tree_widget.selectedItems()
        prev_selected_key: str | None = None
        if selected_items:
            prev_node = selected_items[0].data(0, _CATALOG_NODE_META_ROLE)
            if isinstance(prev_node, LibraryTreeNode):
                prev_selected_key = prev_node.node_key

        vbar = self._tree_widget.verticalScrollBar()
        prev_scroll = vbar.value() if vbar is not None else 0
        was_sorting = self._tree_widget.isSortingEnabled()

        roots = build_library_tree(
            self._entries,
            self._sources,
            self._availability_cache,
            builtin_label=ui_strings.CATALOG_SOURCE_BUILTIN,
            standalone_label=ui_strings.CATALOG_SOURCE_STANDALONE,
        )
        if self._active_source_filter is not None:
            roots = tuple(r for r in roots if r.path == self._active_source_filter)

        reconciled: dict[str, QTreeWidgetItem] = {}
        with QSignalBlocker(self._tree_widget):
            self._tree_widget.setSortingEnabled(False)
            if force_clear:
                self._tree_widget.clear()

            if self._view_mode == _VIEW_MODE_TREE:
                filtered_roots: list[LibraryTreeNode] = []
                for root_node in roots:
                    filtered_root = self._filter_tree_node(
                        root_node, query=query, ancestor_matched=False
                    )
                    if filtered_root is not None:
                        filtered_roots.append(filtered_root)

                filter_active = bool(query)

                def _on_tree_item_created(
                    item: QTreeWidgetItem, node: LibraryTreeNode
                ) -> None:
                    if node.kind is not LibraryNodeKind.ARCHIVE:
                        item.setExpanded(
                            True
                            if filter_active
                            else (node.node_key in self._expanded_node_keys)
                        )

                reconciled = reconcile_tree_nodes(
                    self._tree_widget,
                    filtered_roots,
                    meta_role=_CATALOG_NODE_META_ROLE,
                    create_item=lambda node: self._create_tree_mode_item(
                        node, mono_font=mono_font
                    ),
                    update_item=lambda item, node: self._update_tree_mode_item(
                        item, node, mono_font=mono_font
                    ),
                    on_item_created=_on_tree_item_created,
                    preserve_order=False,
                )

                if filter_changed and not force_clear:
                    for item in reconciled.values():
                        node = item.data(0, _CATALOG_NODE_META_ROLE)
                        if (
                            isinstance(node, LibraryTreeNode)
                            and node.kind is not LibraryNodeKind.ARCHIVE
                        ):
                            item.setExpanded(
                                True
                                if filter_active
                                else (node.node_key in self._expanded_node_keys)
                            )
            else:
                flat_leaves: list[LibraryTreeNode] = []
                location_by_key: dict[str, str] = {}
                for leaf in self._flatten_archive_leaves(roots):
                    assert leaf.entry is not None
                    entry = leaf.entry
                    location = format_relative_location(
                        entry,
                        self._sources,
                        builtin_label=ui_strings.CATALOG_LOCATION_BUILTIN,
                        standalone_label=ui_strings.CATALOG_LOCATION_STANDALONE,
                    )
                    if (
                        query
                        and query not in entry.file_name.casefold()
                        and query not in entry.prefix_label.casefold()
                        and query not in location.casefold()
                    ):
                        continue
                    location_by_key[leaf.node_key] = location
                    flat_leaves.append(leaf)

                reconciled = reconcile_tree_nodes(
                    self._tree_widget,
                    flat_leaves,
                    meta_role=_CATALOG_NODE_META_ROLE,
                    create_item=lambda node: self._create_flat_mode_item(
                        node,
                        location=location_by_key[node.node_key],
                        mono_font=mono_font,
                    ),
                    update_item=lambda item, node: self._update_flat_mode_item(
                        item,
                        node,
                        location=location_by_key[node.node_key],
                        mono_font=mono_font,
                    ),
                    preserve_order=False,
                )

            self._tree_widget.setSortingEnabled(was_sorting)

            restored_item = (
                reconciled.get(prev_selected_key)
                if prev_selected_key is not None
                else None
            )
            if restored_item is not None and (
                self._tree_widget.currentItem() is not restored_item
                or not restored_item.isSelected()
            ):
                self._tree_widget.setCurrentItem(restored_item)
            if vbar is not None:
                vbar.setValue(min(prev_scroll, vbar.maximum()))

        self._sync_inspector_with_selection()

    # --------------------------------------------------------------------------
    # Dual Inspector (Empty / Archive / Folder)
    # --------------------------------------------------------------------------

    @Slot()
    def _on_tree_selection_changed(self) -> None:
        """Switch Inspector page and load archive tracks or folder summary."""
        items = self._tree_widget.selectedItems()
        if not items:
            self._show_empty_inspector()
            return

        node = items[0].data(0, _CATALOG_NODE_META_ROLE)
        if not isinstance(node, LibraryTreeNode):
            self._show_empty_inspector()
            return

        if node.kind is LibraryNodeKind.ARCHIVE and node.entry is not None:
            self._show_archive_inspector(node)
        else:
            self._show_folder_inspector(node)

    @staticmethod
    def _archive_snapshot(
        entry: PklzCatalogEntry, is_available: bool
    ) -> tuple[Path, str, int, int, int, bool]:
        return (
            entry.file_path,
            entry.sha256_hash or "",
            entry.track_count,
            entry.total_hashes,
            entry.file_size_bytes,
            is_available,
        )

    @staticmethod
    def _folder_snapshot(
        node: LibraryTreeNode,
    ) -> tuple[str, LibraryNodeKind, str, Path | None, bool, bool, int, int, int, int, int]:
        return (
            node.node_key,
            node.kind,
            node.name,
            node.path,
            node.is_builtin,
            node.is_available,
            node.db_count,
            node.track_count,
            node.total_hashes,
            node.file_size_bytes,
            node.offline_count,
        )

    def _sync_inspector_with_selection(self) -> None:
        """Synchronize the right-hand Inspector with the active tree selection after a live refresh."""
        items = self._tree_widget.selectedItems()
        if not items:
            if (
                self._inspector_stack.currentIndex() != _INSPECTOR_PAGE_EMPTY
                or self._selected_archive_entry is not None
                or self._selected_folder_node is not None
            ):
                self._show_empty_inspector()
            return

        node = items[0].data(0, _CATALOG_NODE_META_ROLE)
        if not isinstance(node, LibraryTreeNode):
            self._show_empty_inspector()
            return

        if node.kind is LibraryNodeKind.ARCHIVE and node.entry is not None:
            self._sync_archive_inspector_in_place(node)
            return

        if (
            self._inspector_stack.currentIndex() == _INSPECTOR_PAGE_FOLDER
            and self._selected_folder_node is not None
            and self._folder_snapshot(self._selected_folder_node)
            == self._folder_snapshot(node)
        ):
            return
        self._show_folder_inspector(node)

    def _sync_archive_inspector_in_place(self, node: LibraryTreeNode) -> None:
        """Update Archive Inspector in place when metadata or availability changes without wiping track filter."""
        assert node.entry is not None
        entry = node.entry
        file_path = entry.file_path
        is_available = self._availability_cache.get(file_path, True)
        new_snapshot = self._archive_snapshot(entry, is_available)
        prev_snapshot = self._selected_archive_snapshot

        if (
            self._inspector_stack.currentIndex() == _INSPECTOR_PAGE_ARCHIVE
            and prev_snapshot == new_snapshot
        ):
            return

        if (
            self._inspector_stack.currentIndex() != _INSPECTOR_PAGE_ARCHIVE
            or prev_snapshot is None
            or prev_snapshot[0] != new_snapshot[0]
        ):
            self._show_archive_inspector(node, skip_disk_check=True)
            return

        metadata_changed = prev_snapshot[:5] != new_snapshot[:5]
        sha_changed = prev_snapshot[1] != new_snapshot[1]
        became_online_without_tracks = (
            (not prev_snapshot[5])
            and is_available
            and self._track_model.rowCount() == 0
        )

        self._selected_archive_entry = entry
        self._selected_archive_snapshot = new_snapshot
        self._selected_folder_node = None

        self._details_title.setText(entry.file_name)
        self._details_title.setToolTip(entry.file_name)
        self._details_path_label.setText(str(file_path))
        full_sha = entry.sha256_hash or ""
        self._details_sha256_label.setText(_abbreviate_sha256(full_sha))
        self._details_sha256_label.setToolTip(full_sha)
        self._details_stats_label.setText(
            f"{entry.total_hashes:,} · {_format_size(entry.file_size_bytes)}"
        )
        self._offline_badge.setVisible(not is_available)
        if sha_changed:
            self._reset_sha_copy_button()
        self._btn_copy_sha256.setEnabled(bool(entry.sha256_hash))
        self._sync_inspector_action_states()

        if not (metadata_changed or became_online_without_tracks):
            return

        self._track_proxy.setFilterFixedString(self._track_filter_input.text().strip())
        cached_names = self._service.get_cached_database_track_names(
            file_path, allow_offline=True, skip_disk_check=True
        )
        if isinstance(cached_names, list):
            self._track_load_request_id += 1
            self._pending_track_request = None
            self._populate_track_list(cached_names)
            return

        if not is_available:
            self._track_load_request_id += 1
            self._pending_track_request = None
            self._tracks_count_label.setText(ui_strings.CATALOG_TRACKS_FILE_NOT_FOUND)
            self._track_model.clear()
            return

        if self._shutting_down:
            return

        self._track_load_request_id += 1
        request_id = self._track_load_request_id
        self._tracks_count_label.setText(ui_strings.CATALOG_LOADING_TRACKS)
        self._track_model.clear()

        if self._track_thread is not None:
            self._pending_track_request = (request_id, file_path)
        else:
            self._start_track_loader(request_id, file_path)

    def _show_empty_inspector(self) -> None:
        self._track_load_request_id += 1
        self._pending_track_request = None
        self._selected_archive_entry = None
        self._selected_archive_snapshot = None
        self._selected_folder_node = None
        self._offline_badge.setVisible(False)
        self._track_model.clear()
        self._inspector_stack.setCurrentIndex(_INSPECTOR_PAGE_EMPTY)

    def _show_archive_inspector(
        self,
        node: LibraryTreeNode,
        *,
        skip_disk_check: bool = False,
    ) -> None:
        assert node.entry is not None
        entry = node.entry
        file_path = entry.file_path
        is_available = self._availability_cache.get(file_path, True)

        self._selected_archive_entry = entry
        self._selected_archive_snapshot = self._archive_snapshot(entry, is_available)
        self._selected_folder_node = None
        self._inspector_stack.setCurrentIndex(_INSPECTOR_PAGE_ARCHIVE)

        self._details_title.setText(entry.file_name)
        self._details_title.setToolTip(entry.file_name)
        self._details_path_label.setText(str(file_path))
        full_sha = entry.sha256_hash or ""
        self._details_sha256_label.setText(_abbreviate_sha256(full_sha))
        self._details_sha256_label.setToolTip(full_sha)
        self._details_stats_label.setText(
            f"{entry.total_hashes:,} · {_format_size(entry.file_size_bytes)}"
        )
        self._offline_badge.setVisible(not is_available)
        self._reset_sha_copy_button()
        self._btn_copy_sha256.setEnabled(bool(entry.sha256_hash))

        self._sync_inspector_action_states()

        with QSignalBlocker(self._track_filter_input):
            self._track_filter_input.clear()
        self._track_proxy.setFilterFixedString("")

        if not is_available or skip_disk_check:
            cached_names = self._service.get_cached_database_track_names(
                file_path, allow_offline=True, skip_disk_check=True
            )
        else:
            cached_names = self._service.get_cached_database_track_names(
                file_path, allow_offline=True
            )

        if isinstance(cached_names, list):
            self._track_load_request_id += 1
            self._pending_track_request = None
            self._populate_track_list(cached_names)
            return

        if not is_available:
            self._track_load_request_id += 1
            self._pending_track_request = None
            self._tracks_count_label.setText(ui_strings.CATALOG_TRACKS_FILE_NOT_FOUND)
            self._track_model.clear()
            return

        if self._shutting_down:
            return

        self._track_load_request_id += 1
        request_id = self._track_load_request_id
        self._tracks_count_label.setText(ui_strings.CATALOG_LOADING_TRACKS)
        self._track_model.clear()

        if self._track_thread is not None:
            self._pending_track_request = (request_id, file_path)
        else:
            self._start_track_loader(request_id, file_path)

    def _show_folder_inspector(self, node: LibraryTreeNode) -> None:
        self._track_load_request_id += 1
        self._pending_track_request = None
        self._selected_archive_entry = None
        self._selected_archive_snapshot = None
        self._selected_folder_node = node
        self._inspector_stack.setCurrentIndex(_INSPECTOR_PAGE_FOLDER)

        self._folder_title_label.setText(node.name)
        is_standalone = node.kind is LibraryNodeKind.STANDALONE_ROOT or node.path is None
        self._folder_path_label.setVisible(not is_standalone)
        self._folder_path_label.setText("" if is_standalone else str(node.path))

        self._folder_metric_dbs.setText(f"{node.db_count:,}")
        self._folder_metric_tracks.setText(f"{node.track_count:,}")
        self._folder_metric_hashes.setText(f"{node.total_hashes:,}")
        self._folder_metric_size.setText(_format_size(node.file_size_bytes))
        self._folder_metric_offline.setText(f"{node.offline_count:,}")

        self._sync_inspector_action_states()

    def _sync_inspector_action_states(self) -> None:
        """Update visibility and enabled states of Archive & Folder Inspector buttons."""
        mutations_ok = self._mutation_controls_enabled and self._copy_thread is None

        if self._selected_archive_entry is not None:
            entry = self._selected_archive_entry
            is_avail = self._availability_cache.get(entry.file_path, True)
            self._inspector_reveal_btn.setEnabled(is_avail)
            self._inspector_copy_builtin_btn.setEnabled(
                mutations_ok and is_avail and self._can_copy_to_builtin(entry.file_path)
            )
            self._inspector_remove_btn.setEnabled(self._mutation_controls_enabled)

        if self._selected_folder_node is not None:
            node = self._selected_folder_node
            is_standalone = node.kind is LibraryNodeKind.STANDALONE_ROOT
            is_source_root = node.kind is LibraryNodeKind.SOURCE_ROOT
            is_external_root = is_source_root and not node.is_builtin

            self._folder_open_btn.setVisible(not is_standalone)
            self._folder_open_btn.setEnabled(
                not is_standalone and node.is_available and node.path is not None
            )
            self._folder_sync_btn.setVisible(is_source_root)
            self._folder_sync_btn.setEnabled(self._mutation_controls_enabled)
            self._folder_unlink_btn.setVisible(is_external_root)
            self._folder_unlink_btn.setEnabled(self._mutation_controls_enabled)

    def _populate_track_list(self, track_names: list[str]) -> None:
        self._track_model.set_tracks(track_names)
        self._update_track_filter_counter()

    @Slot(str)
    def _on_track_filter_changed(self, text: str) -> None:
        self._track_proxy.setFilterFixedString(text.strip())
        self._update_track_filter_counter()

    def _update_track_filter_counter(self) -> None:
        total = self._track_model.rowCount()
        visible = self._track_proxy.rowCount()
        if self._track_filter_input.text().strip():
            self._tracks_count_label.setText(
                ui_strings.CATALOG_TRACKS_FILTERED_COUNT_FMT.format(
                    visible=visible, total=total
                )
            )
        else:
            self._tracks_count_label.setText(
                ui_strings.CATALOG_TRACKS_COUNT_FMT.format(count=total)
            )

    @Slot()
    def _on_copy_sha256_clicked(self) -> None:
        if self._selected_archive_entry is None or not self._selected_archive_entry.sha256_hash:
            return
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self._selected_archive_entry.sha256_hash)
        self._btn_copy_sha256.setText(ui_strings.CATALOG_INSPECTOR_BTN_COPIED)
        self._sha_copy_timer.start()

    @Slot()
    def _reset_sha_copy_button(self) -> None:
        self._btn_copy_sha256.setText(ui_strings.CATALOG_INSPECTOR_BTN_COPY_SHA256)

    @Slot(QPoint)
    def _on_track_list_context_menu(self, pos: QPoint) -> None:
        index: QModelIndex = self._tracks_view.indexAt(pos)
        if not index.isValid():
            return
        track_name = self._track_proxy.data(index, Qt.ItemDataRole.DisplayRole)
        if not track_name:
            return
        menu = QMenu(self._tracks_view)
        copy_act = menu.addAction(ui_strings.CATALOG_INSPECTOR_CTX_COPY_TRACK)
        copy_act.triggered.connect(lambda: self._copy_track_name(str(track_name)))
        menu.exec(self._tracks_view.viewport().mapToGlobal(pos))

    @staticmethod
    def _copy_track_name(track_name: str) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(track_name)

    @Slot()
    def _on_inspector_reveal_archive(self) -> None:
        if self._selected_archive_entry is None:
            return
        if self._availability_cache.get(self._selected_archive_entry.file_path, True):
            self.reveal_entry_in_file_manager(self._selected_archive_entry.file_path)

    @Slot()
    def _on_inspector_copy_to_builtin(self) -> None:
        if self._selected_archive_entry is not None:
            self.start_copy_to_builtin(self._selected_archive_entry.file_path)

    @Slot()
    def _on_inspector_remove_archive(self) -> None:
        if self._selected_archive_entry is not None:
            self.remove_entry(self._selected_archive_entry.file_path)

    @Slot()
    def _on_folder_open_clicked(self) -> None:
        node = self._selected_folder_node
        if node is not None and node.is_available and node.path is not None:
            self._open_directory(node.path)

    @Slot()
    def _on_folder_unlink_clicked(self) -> None:
        node = self._selected_folder_node
        if (
            node is not None
            and node.kind is LibraryNodeKind.SOURCE_ROOT
            and not node.is_builtin
            and node.path is not None
        ):
            self.unlink_folder(node.path)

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
        self._track_model.clear()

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
        """Return True purely lexically when file_path lies outside the built-in library folder."""
        builtin_sources = [src for src in self._sources if src.is_builtin]
        if not builtin_sources:
            builtin_dir = self._settings_repo.load().paths.db_dir
            builtin_sources = [
                LibrarySourceRecord(
                    source_path=builtin_dir,
                    source_type=LibrarySourceType.FOLDER,
                    is_builtin=True,
                )
            ]
        return find_enclosing_source_path(file_path, builtin_sources) is None

    def _build_tree_context_menu(self, item: QTreeWidgetItem) -> QMenu | None:
        """Build a node-kind-aware context menu for an archive, folder, or source root."""
        node = item.data(0, _CATALOG_NODE_META_ROLE)
        if not isinstance(node, LibraryTreeNode):
            return None

        if node.kind is LibraryNodeKind.STANDALONE_ROOT:
            return None

        menu = QMenu(self)
        if node.kind is LibraryNodeKind.ARCHIVE and node.entry is not None:
            file_path = node.entry.file_path
            is_avail = self._availability_cache.get(file_path, True)

            remove_act = menu.addAction(ui_strings.CATALOG_CTX_REMOVE)
            remove_act.setEnabled(self._mutation_controls_enabled)
            remove_act.triggered.connect(lambda: self.remove_entry(file_path))

            copy_act = menu.addAction(ui_strings.CATALOG_CTX_COPY_BUILTIN)
            can_copy = (
                self._mutation_controls_enabled
                and self._can_copy_to_builtin(file_path)
                and is_avail
                and self._copy_thread is None
            )
            copy_act.setEnabled(can_copy)
            copy_act.triggered.connect(lambda: self.start_copy_to_builtin(file_path))

            menu.addSeparator()
            reveal_act = menu.addAction(ui_strings.CATALOG_CTX_REVEAL)
            reveal_act.setEnabled(is_avail)
            reveal_act.triggered.connect(lambda: self.reveal_entry_in_file_manager(file_path))
            return menu

        if node.path is not None:
            open_act = menu.addAction(ui_strings.CATALOG_INSPECTOR_BTN_OPEN)
            open_act.setEnabled(node.is_available)
            open_act.triggered.connect(lambda p=node.path: self._open_directory(p))

        if node.kind is LibraryNodeKind.SOURCE_ROOT:
            sync_act = menu.addAction(ui_strings.CATALOG_INSPECTOR_BTN_SYNC)
            sync_act.setEnabled(self._mutation_controls_enabled)
            sync_act.triggered.connect(self.start_sync_all)
            if not node.is_builtin and node.path is not None:
                menu.addSeparator()
                unlink_act = menu.addAction(ui_strings.CATALOG_INSPECTOR_BTN_UNLINK)
                unlink_act.setEnabled(self._mutation_controls_enabled)
                unlink_act.triggered.connect(lambda p=node.path: self.unlink_folder(p))

        return menu if not menu.isEmpty() else None

    @Slot(QPoint)
    def _on_tree_context_menu(self, pos: QPoint) -> None:
        item = self._tree_widget.itemAt(pos)
        if item is None:
            return
        menu = self._build_tree_context_menu(item)
        if menu is not None:
            menu.exec(self._tree_widget.viewport().mapToGlobal(pos))

    def reveal_entry_in_file_manager(self, file_path: Path) -> None:
        """Open the enclosing folder of a .pklz file in the OS file manager."""
        self._open_directory(file_path.parent)

    def _open_directory(self, folder: Path) -> None:
        """Open an existing folder in the OS file manager without mutating disk."""
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    @Slot()
    def remove_selected_entry(self) -> None:
        """Remove currently selected .pklz archive record from catalog (no-op on folders)."""
        items = self._tree_widget.selectedItems()
        if not items:
            return
        node = items[0].data(0, _CATALOG_NODE_META_ROLE)
        if (
            isinstance(node, LibraryTreeNode)
            and node.kind is LibraryNodeKind.ARCHIVE
            and node.entry is not None
        ):
            self.remove_entry(node.entry.file_path)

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
            self.log_requested.emit(
                f"Removed '{file_path.name}' from catalog (disk file preserved)."
            )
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

        if self._active_source_filter == folder_path:
            self._active_source_filter = None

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
        changed = any(
            self._availability_cache.get(path, True) != is_avail
            for path, is_avail in availability.items()
        )
        self._availability_cache.update(availability)
        offline_count = sum(
            1
            for entry in self._entries
            if not self._availability_cache.get(entry.file_path, True)
        )
        self._card_offline[1].setText(f"{offline_count:,}")
        if changed:
            self._apply_filter(self._search_input.text())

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
        self._mutation_controls_enabled = enabled
        self._sync_btn.setEnabled(enabled)
        self._add_files_btn.setEnabled(enabled)
        self._link_folder_btn.setEnabled(enabled)
        self._clean_missing_btn.setEnabled(enabled)
        self._sync_inspector_action_states()

    # --------------------------------------------------------------------------
    # Cooperative Cancellation & Bounded 3-Worker Shutdown
    # --------------------------------------------------------------------------

    def request_cancel(self) -> None:
        """Request cooperative cancellation of active sync, copy, and track workers."""
        self._shutting_down = True
        self._live_refresh_timer.stop()
        self._live_refresh_dirty = False
        self._sha_copy_timer.stop()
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
