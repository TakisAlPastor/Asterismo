"""Multi-Engine Scanner View for explicit candidate queue, linked .pklz selection, and acoustic scanning."""
from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
import logging
from pathlib import Path
import time
from PySide6.QtCore import (
    QEvent,
    QItemSelectionModel,
    QObject,
    QPoint,
    QSignalBlocker,
    QSize,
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
    QKeyEvent,
    QKeySequence,
    QShortcut,
)
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.core.config.constants import (
    AUDIO_EXTENSIONS_SUPPORTED,
    CATALOG_LIVE_REFRESH_INTERVAL_MS,
    ENGINE_NAME_ACOUSTID,
    ENGINE_NAME_AUDIOTAG,
    ENGINE_NAME_AUDFPRINT,
    ENGINE_NAME_SHAZAM,
    LOCAL_MATCH_EARLY_STOP_THRESHOLD,
    LOCAL_MATCH_MIN_HASH_THRESHOLD,
    REPORT_FORMAT_CSV,
    REPORT_FORMAT_JSON,
    REPORT_FORMAT_MD,
    WORKER_SHUTDOWN_TIMEOUT_MS,
)
from src.core.config.models import (
    LibrarySourceRecord,
    LibrarySyncResult,
    MatchOptions,
    PklzCatalogEntry,
    ScanCandidateRecord,
    ScanCandidateStatus,
    ScanMatchRecord,
    ScanMode,
    ScanProgressUpdate,
    ThemeMode,
)
from src.core.config.secrets_store import SecretsStore
from src.core.database.candidate_repository import CandidateRepository
from src.core.database.catalog_repository import CatalogRepository
from src.core.database.settings_repository import SettingsRepository
from src.core.fingerprinter.catalog_service import CatalogService
from src.core.fingerprinter.library_tree import (
    LibraryNodeKind,
    LibraryTreeNode,
    build_library_tree,
)
from src.core.matcher.adapters.acoustid_adapter import AcoustIDAdapter
from src.core.matcher.adapters.audiotag_adapter import AudioTagAdapter
from src.core.matcher.adapters.base import RecognitionEngine
from src.core.matcher.adapters.shazam_adapter import ShazamAdapter
from src.core.matcher.candidate_reconciler import (
    CandidateIngestionResult,
    CandidateReconciler,
    CandidateVerificationResult,
)
from src.core.matcher.drop_classifier import classify_dropped_paths
from src.core.matcher.local_matcher import LocalMatcherService
from src.core.matcher.multi_matcher import MultiEngineMatcherService
from src.core.notifications import DiscordWebhookService, ReportExporterService
from src.core.process.binary_locator import BinaryLocator
from src.core.process.env_utils import extract_crossplatform_filename
from src.core.process.runner import SilentProcessRunner
from src.ui import icons
from src.ui import strings as ui_strings
from src.ui.components import CollapsibleDrawer, LibraryTreeWidget
from src.ui.components.tree_reconciler import reconcile_tree_nodes
from src.ui.theme import (
    DRAWER_CHEVRON_ICON_SIZE,
    LAYOUT_MARGIN_SMALL,
    LAYOUT_MARGIN_STD,
    LAYOUT_SPACING_SMALL,
    LAYOUT_SPACING_STD,
    SLIM_PROGRESS_HEIGHT,
    get_palette,
)
from src.ui.workers.candidate_worker import (
    CandidateIngestWorker,
    CandidateVerifyWorker,
)
from src.ui.workers.catalog_worker import CatalogSyncMode, CatalogSyncWorker
from src.ui.workers.lifecycle import (
    attach_worker_lifecycle,
    finalize_finished_qthread,
    is_thread_running,
    shutdown_qthread,
)
from src.ui.workers.matcher_worker import (
    MatcherWorker,
    format_scan_progress_status,
)

logger = logging.getLogger(__name__)

_CAND_MISSING_ROLE: int = int(Qt.ItemDataRole.UserRole) + 1
_DB_NODE_META_ROLE: int = int(Qt.ItemDataRole.UserRole) + 3
_DB_TREE_ICON_SIZE_PX: int = 14


def _format_duration(seconds: float | None) -> str:
    """Format duration in seconds to MM:SS representation."""
    if seconds is None or seconds <= 0:
        return "--:--"
    m, s = divmod(int(round(seconds)), 60)
    return f"{m:02d}:{s:02d}"


def _set_drag_active(widget: QWidget, active: bool) -> None:
    """Update dynamic QSS dragActive property and re-polish cleanly."""
    if widget.property("dragActive") == active:
        return
    widget.setProperty("dragActive", active)
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)


def _audio_file_filter() -> str:
    """Build native file dialog filter string from AUDIO_EXTENSIONS_SUPPORTED."""
    patterns = " ".join(f"*{ext}" for ext in sorted(AUDIO_EXTENSIONS_SUPPORTED))
    return f"Audio & Media Files ({patterns});;All Files (*)"


class ScannerView(QWidget):
    """View managing explicit candidate queue, linked target databases, and multi-engine scanning."""

    log_requested = Signal(str)
    catalog_updated = Signal()
    catalog_entry_indexed = Signal(object)  # PklzCatalogEntry

    def __init__(
        self,
        candidate_repo: CandidateRepository,
        catalog_repo: CatalogRepository,
        matcher_service: MultiEngineMatcherService | LocalMatcherService,
        reconciler: CandidateReconciler,
        settings_repo: SettingsRepository,
        secrets_store: SecretsStore | None = None,
        process_runner: SilentProcessRunner | None = None,
        binary_locator: BinaryLocator | None = None,
        catalog_service: CatalogService | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._candidate_repo = candidate_repo
        self._catalog_repo = catalog_repo
        self._catalog_service = catalog_service
        self._matcher_service = matcher_service
        self._reconciler = reconciler
        self._settings_repo = settings_repo
        self._secrets_store = secrets_store
        self._process_runner = process_runner
        self._binary_locator = binary_locator
        self._multi_matcher: MultiEngineMatcherService | None = (
            matcher_service
            if isinstance(matcher_service, MultiEngineMatcherService)
            else None
        )

        settings = self._settings_repo.load() if self._settings_repo else None
        self._theme: ThemeMode = settings.theme if settings else ThemeMode.DARK

        self._candidates: list[ScanCandidateRecord] = []
        self._match_counts: dict[int, int] = {}
        self._catalog_entries: list[PklzCatalogEntry] = []
        self._catalog_sources: list[LibrarySourceRecord] = []
        self._db_tree_roots: tuple[LibraryTreeNode, ...] = ()
        self._db_availability_cache: dict[Path, bool] = {}
        self._user_cand_check_states: dict[int, bool] = {}
        self._user_db_check_states: dict[Path, bool] = {}
        self._expanded_node_keys: set[str] = set()
        self._db_filter_text: str = ""

        # Worker slot 1: Scan matcher
        self._worker_thread: QThread | None = None
        self._worker: MatcherWorker | None = None

        # Worker slot 2: Candidate verify / ingest
        self._cand_thread: QThread | None = None
        self._cand_worker: CandidateVerifyWorker | CandidateIngestWorker | None = None
        self._pending_ingest_paths: list[Path] = []

        # Worker slot 3: Catalog sync / add / link / availability probe
        self._catalog_thread: QThread | None = None
        self._catalog_worker: CatalogSyncWorker | None = None
        self._active_catalog_sync_mode: CatalogSyncMode | None = None
        self._catalog_sync_status_snapshot: tuple[str, str, int] | None = None
        self._pending_catalog_ops: list[
            tuple[CatalogSyncMode, tuple[Path, ...], Path | None]
        ] = []
        self._pending_auto_check_paths: set[Path] = set()

        self._live_refresh_timer = QTimer(self)
        self._live_refresh_timer.setSingleShot(True)
        self._live_refresh_timer.setInterval(CATALOG_LIVE_REFRESH_INTERVAL_MS)
        self._live_refresh_timer.timeout.connect(self._flush_live_refresh)
        self._live_refresh_dirty: bool = False

        self._shutting_down: bool = False

        self.setAcceptDrops(True)
        self._init_ui()
        self._init_shortcuts()
        self.apply_theme(self._theme)

        if settings:
            self.set_scan_mode(settings.scan_mode)
            self._cb_allow_cloud_long_scan.setChecked(settings.allow_cloud_long_scan)

        self.reload_databases(probe_availability=True)
        self.refresh_candidates_from_db()
        if self._candidates:
            self.start_candidate_verification()
        self.refresh_credential_status()

    def showEvent(self, event: QEvent) -> None:
        """Refresh credential badges whenever the view becomes visible."""
        super().showEvent(event)
        self.refresh_credential_status()

    # --------------------------------------------------------------------------
    # UI Construction & Shortcuts
    # --------------------------------------------------------------------------

    def _init_shortcuts(self) -> None:
        """Register Scanner-scoped Ctrl+O and Ctrl+Shift+O ingestion shortcuts."""
        self._shortcut_add_files = QShortcut(QKeySequence("Ctrl+O"), self)
        self._shortcut_add_files.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._shortcut_add_files.activated.connect(self.on_add_audio_files)

        self._shortcut_add_folder = QShortcut(QKeySequence("Ctrl+Shift+O"), self)
        self._shortcut_add_folder.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._shortcut_add_folder.activated.connect(self.on_add_audio_folder)

    def _init_ui(self) -> None:
        """Construct clean Operate-mode desktop workbench layout for Multi-Engine Scanner."""
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # 1. Top Action Bar & Progressive-Disclosure Advanced Drawer
        self._init_header(root_layout)
        self._init_controls_card(root_layout)
        self._init_scan_status_strip(root_layout)

        # Slim borderless progress rail directly beneath the active-scan status strip
        self._progress_bar = QProgressBar(self)
        self._progress_bar.setProperty("class", "slim-progress")
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setVisible(False)
        self._progress_bar.setFixedHeight(SLIM_PROGRESS_HEIGHT)
        self._progress_bar.setTextVisible(False)
        root_layout.addWidget(self._progress_bar)

        # 2. Main Workspace Area (Horizontal Split: Candidate Queue | Evidence + Databases)
        workspace = QWidget(self)
        workspace_layout = QVBoxLayout(workspace)
        workspace_layout.setContentsMargins(
            LAYOUT_MARGIN_STD, LAYOUT_MARGIN_STD, LAYOUT_MARGIN_STD, LAYOUT_MARGIN_STD
        )
        workspace_layout.setSpacing(0)

        main_splitter = QSplitter(Qt.Orientation.Horizontal, workspace)
        main_splitter.setChildrenCollapsible(False)

        # Left Pane: Candidate Audio Queue
        left_widget = QWidget(main_splitter)
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, LAYOUT_MARGIN_SMALL, 0)
        left_layout.setSpacing(LAYOUT_SPACING_SMALL)

        cand_header_row = QHBoxLayout()
        cand_header_row.setSpacing(LAYOUT_SPACING_SMALL)
        cand_title = QLabel(ui_strings.SCANNER_SECTION_CANDIDATES, left_widget)
        cand_title.setProperty("class", "section-label")
        cand_header_row.addWidget(cand_title)
        cand_header_row.addStretch(1)

        self._btn_add_files = QPushButton(ui_strings.SCANNER_BTN_ADD_FILES, left_widget)
        self._btn_add_files.setProperty("class", "ghost")
        self._btn_add_files.setToolTip("Add audio files (Ctrl+O)")
        self._btn_add_files.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_add_files.clicked.connect(self.on_add_audio_files)
        cand_header_row.addWidget(self._btn_add_files)

        self._btn_add_folder = QPushButton(ui_strings.SCANNER_BTN_ADD_FOLDER, left_widget)
        self._btn_add_folder.setProperty("class", "ghost")
        self._btn_add_folder.setToolTip("Add audio folder (Ctrl+Shift+O)")
        self._btn_add_folder.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_add_folder.clicked.connect(self.on_add_audio_folder)
        cand_header_row.addWidget(self._btn_add_folder)

        self._btn_select_menu = QPushButton("Select", left_widget)
        self._btn_select_menu.setProperty("class", "ghost")
        select_menu = QMenu(self._btn_select_menu)
        act_sel_all = select_menu.addAction(ui_strings.SCANNER_BTN_SELECT_ALL)
        act_sel_unscanned = select_menu.addAction(ui_strings.SCANNER_BTN_SELECT_UNSCANNED)
        act_sel_all.triggered.connect(self._select_all_candidates)
        act_sel_unscanned.triggered.connect(self._select_unscanned_candidates)
        self._btn_select_menu.setMenu(select_menu)
        cand_header_row.addWidget(self._btn_select_menu)

        self._btn_clear_menu = QPushButton(ui_strings.SCANNER_BTN_CLEAR_MENU, left_widget)
        self._btn_clear_menu.setProperty("class", "ghost")
        clear_menu = QMenu(self._btn_clear_menu)
        act_rm_sel = clear_menu.addAction(ui_strings.SCANNER_ACTION_REMOVE_SELECTED)
        act_clr_scanned = clear_menu.addAction(ui_strings.SCANNER_ACTION_CLEAR_SCANNED)
        act_clr_missing = clear_menu.addAction(ui_strings.SCANNER_ACTION_CLEAR_MISSING)
        clear_menu.addSeparator()
        act_clr_all = clear_menu.addAction(ui_strings.SCANNER_ACTION_CLEAR_ALL)
        act_rm_sel.triggered.connect(self._delete_selected_candidates)
        act_clr_scanned.triggered.connect(self.clear_scanned_candidates)
        act_clr_missing.triggered.connect(self.purge_missing_candidates)
        act_clr_all.triggered.connect(self.clear_all_candidates)
        self._btn_clear_menu.setMenu(clear_menu)
        cand_header_row.addWidget(self._btn_clear_menu)

        left_layout.addLayout(cand_header_row)

        self._cand_filter_combo = QLineEdit(left_widget)
        self._cand_filter_combo.setPlaceholderText("Filter candidate tracks...")
        self._cand_filter_combo.setClearButtonEnabled(True)
        self._cand_filter_combo.textChanged.connect(self._apply_candidate_filter)
        left_layout.addWidget(self._cand_filter_combo)

        self._cand_stack = QStackedWidget(left_widget)
        self._cand_dropzone = self._build_candidate_empty_dropzone(left_widget)
        self._cand_stack.addWidget(self._cand_dropzone)

        self._cand_table = QTableWidget(0, 7, left_widget)
        self._cand_table.setHorizontalHeaderLabels(
            ["Target", "Status", "Filename", "Duration", "Quick", "Long", "Matches"]
        )
        self._cand_table.verticalHeader().setVisible(False)
        self._cand_table.verticalHeader().setDefaultSectionSize(32)
        self._cand_table.setShowGrid(False)
        self._cand_table.setAlternatingRowColors(True)
        self._cand_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._cand_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._cand_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._cand_table.customContextMenuRequested.connect(self._show_cand_context_menu)
        self._cand_table.installEventFilter(self)
        header = self._cand_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        self._cand_table.itemSelectionChanged.connect(self._on_candidate_selected)
        self._cand_table.itemChanged.connect(self._on_cand_table_item_changed)
        self._cand_stack.addWidget(self._cand_table)

        left_layout.addWidget(self._cand_stack, 1)
        main_splitter.addWidget(left_widget)

        # Right Pane: Vertical Split (Match Evidence Inspector + Target .pklz Databases)
        right_splitter = QSplitter(Qt.Orientation.Vertical, main_splitter)
        right_splitter.setChildrenCollapsible(False)

        # Top-Right: Match Evidence Inspector
        matches_widget = QWidget(right_splitter)
        matches_layout = QVBoxLayout(matches_widget)
        matches_layout.setContentsMargins(LAYOUT_MARGIN_SMALL, 0, 0, LAYOUT_MARGIN_SMALL)
        matches_layout.setSpacing(LAYOUT_SPACING_SMALL)

        self._matches_title = QLabel(ui_strings.SCANNER_SECTION_MATCHES, matches_widget)
        self._matches_title.setProperty("class", "section-label")
        matches_layout.addWidget(self._matches_title)

        self._matches_table = QTableWidget(0, 6, matches_widget)
        self._matches_table.setHorizontalHeaderLabels(
            ["Engine", "Title", "DB", "Details", "Offset", "Conf."]
        )
        self._matches_table.verticalHeader().setVisible(False)
        self._matches_table.verticalHeader().setDefaultSectionSize(30)
        self._matches_table.setShowGrid(False)
        self._matches_table.setAlternatingRowColors(True)
        self._matches_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._matches_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        m_header = self._matches_table.horizontalHeader()
        m_header.setMinimumSectionSize(52)
        m_header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        m_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        m_header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        m_header.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        m_header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        m_header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self._matches_table.setColumnWidth(2, 72)
        self._matches_table.setColumnWidth(3, 72)
        matches_layout.addWidget(self._matches_table, 1)
        right_splitter.addWidget(matches_widget)

        # Bottom-Right: Target .pklz Databases
        db_widget = QWidget(right_splitter)
        db_layout = QVBoxLayout(db_widget)
        db_layout.setContentsMargins(LAYOUT_MARGIN_SMALL, LAYOUT_MARGIN_SMALL, 0, 0)
        db_layout.setSpacing(LAYOUT_SPACING_SMALL)

        db_header_row = QHBoxLayout()
        db_header_row.setSpacing(4)
        right_title = QLabel(ui_strings.SCANNER_SECTION_DATABASES, db_widget)
        right_title.setProperty("class", "section-label")
        db_header_row.addWidget(right_title)
        db_header_row.addStretch(1)

        has_catalog = self._catalog_service is not None

        self._btn_add_dbs = QPushButton(ui_strings.SCANNER_BTN_DB_ADD, db_widget)
        self._btn_add_dbs.setProperty("class", "ghost")
        self._btn_add_dbs.setEnabled(has_catalog)
        db_add_menu = QMenu(self._btn_add_dbs)
        act_add_pklz = db_add_menu.addAction(ui_strings.SCANNER_ACTION_ADD_PKLZ)
        act_link_folder = db_add_menu.addAction(ui_strings.SCANNER_ACTION_LINK_FOLDER)
        act_add_pklz.triggered.connect(self.on_add_pklz_files)
        act_link_folder.triggered.connect(self.on_link_pklz_folder)
        self._btn_add_dbs.setMenu(db_add_menu)
        db_header_row.addWidget(self._btn_add_dbs)

        self._btn_select_all_dbs = QPushButton(ui_strings.SCANNER_BTN_DB_ALL, db_widget)
        self._btn_select_all_dbs.setProperty("class", "ghost")
        self._btn_select_all_dbs.clicked.connect(self._select_all_databases)
        db_header_row.addWidget(self._btn_select_all_dbs)

        self._btn_deselect_all_dbs = QPushButton(ui_strings.SCANNER_BTN_DB_NONE, db_widget)
        self._btn_deselect_all_dbs.setProperty("class", "ghost")
        self._btn_deselect_all_dbs.clicked.connect(self._deselect_all_databases)
        db_header_row.addWidget(self._btn_deselect_all_dbs)

        self._btn_sync_dbs = QPushButton(ui_strings.SCANNER_BTN_DB_SYNC, db_widget)
        self._btn_sync_dbs.setProperty("class", "ghost")
        self._btn_sync_dbs.setEnabled(has_catalog)
        self._btn_sync_dbs.clicked.connect(self.start_catalog_sync)
        db_header_row.addWidget(self._btn_sync_dbs)
        db_layout.addLayout(db_header_row)

        self._db_filter_input = QLineEdit(db_widget)
        self._db_filter_input.setPlaceholderText(ui_strings.SCANNER_DB_FILTER_PLACEHOLDER)
        self._db_filter_input.setClearButtonEnabled(True)
        self._db_filter_input.textChanged.connect(self._on_db_filter_changed)
        db_layout.addWidget(self._db_filter_input)

        self._db_stack = QStackedWidget(db_widget)
        self._db_dropzone = self._build_database_empty_dropzone(db_widget, has_catalog)
        self._db_stack.addWidget(self._db_dropzone)

        self._db_tree = LibraryTreeWidget(db_widget, theme=self._theme)
        self._db_tree.setHeaderLabels(
            [ui_strings.SCANNER_DB_COL_NAME, ui_strings.SCANNER_DB_COL_TRACKS]
        )
        self._db_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._db_tree.customContextMenuRequested.connect(self._on_db_tree_context_menu)
        self._db_tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self._db_tree.header().setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents
        )
        self._db_tree.itemChanged.connect(self._on_db_tree_item_changed)
        self._db_tree.itemExpanded.connect(self._on_db_tree_item_expanded)
        self._db_tree.itemCollapsed.connect(self._on_db_tree_item_collapsed)
        self._db_stack.addWidget(self._db_tree)
        db_layout.addWidget(self._db_stack, 1)

        self._selected_dbs_summary_label = QLabel(
            "Selected: 0 databases (0 tracks)", db_widget
        )
        self._selected_dbs_summary_label.setProperty("class", "mono")
        db_layout.addWidget(self._selected_dbs_summary_label)

        right_splitter.addWidget(db_widget)
        right_splitter.setSizes([360, 260])

        main_splitter.addWidget(right_splitter)
        main_splitter.setSizes([680, 420])
        workspace_layout.addWidget(main_splitter, 1)
        root_layout.addWidget(workspace, 1)

    def _build_candidate_empty_dropzone(self, parent: QWidget) -> QFrame:
        zone = QFrame(parent)
        zone.setProperty("class", "dropzone")
        zone.setProperty("dragActive", False)
        layout = QVBoxLayout(zone)
        layout.setContentsMargins(24, 32, 24, 32)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._cand_empty_icon = QLabel(zone)
        self._cand_empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._cand_empty_icon)

        title = QLabel(ui_strings.SCANNER_EMPTY_CANDIDATES_TITLE, zone)
        title.setProperty("class", "subheader")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)

        hint = QLabel(ui_strings.SCANNER_EMPTY_CANDIDATES_HINT, zone)
        hint.setProperty("class", "muted")
        hint.setWordWrap(True)
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setMaximumWidth(400)
        layout.addWidget(hint)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(LAYOUT_SPACING_SMALL)
        btn_row.setAlignment(Qt.AlignmentFlag.AlignCenter)

        add_files_btn = QPushButton(ui_strings.SCANNER_BTN_ADD_FILES_DIALOG, zone)
        add_files_btn.setProperty("class", "primary")
        add_files_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_files_btn.clicked.connect(self.on_add_audio_files)
        btn_row.addWidget(add_files_btn)

        add_folder_btn = QPushButton(ui_strings.SCANNER_BTN_ADD_FOLDER_DIALOG, zone)
        add_folder_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_folder_btn.clicked.connect(self.on_add_audio_folder)
        btn_row.addWidget(add_folder_btn)

        layout.addLayout(btn_row)
        return zone

    def _build_database_empty_dropzone(self, parent: QWidget, has_catalog: bool) -> QFrame:
        zone = QFrame(parent)
        zone.setProperty("class", "dropzone")
        zone.setProperty("dragActive", False)
        layout = QVBoxLayout(zone)
        layout.setContentsMargins(16, 18, 16, 18)
        layout.setSpacing(8)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        title = QLabel(ui_strings.SCANNER_EMPTY_DBS_TITLE, zone)
        title.setProperty("class", "subheader")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)

        hint = QLabel(ui_strings.SCANNER_EMPTY_DBS_HINT, zone)
        hint.setProperty("class", "muted")
        hint.setWordWrap(True)
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setMaximumWidth(320)
        layout.addWidget(hint)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(LAYOUT_SPACING_SMALL)
        btn_row.setAlignment(Qt.AlignmentFlag.AlignCenter)

        add_pklz_btn = QPushButton(ui_strings.CATALOG_BTN_ADD_PKLZ, zone)
        add_pklz_btn.setEnabled(has_catalog)
        add_pklz_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_pklz_btn.clicked.connect(self.on_add_pklz_files)
        btn_row.addWidget(add_pklz_btn)

        link_folder_btn = QPushButton(ui_strings.CATALOG_BTN_LINK_FOLDER, zone)
        link_folder_btn.setEnabled(has_catalog)
        link_folder_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        link_folder_btn.clicked.connect(self.on_link_pklz_folder)
        btn_row.addWidget(link_folder_btn)

        layout.addLayout(btn_row)
        return zone

    def _init_header(self, parent_layout: QVBoxLayout) -> None:
        """Build the 56px top action bar with segmented scan mode and primary CTA."""
        topbar = QFrame(self)
        topbar.setProperty("class", "topbar")
        top_layout = QHBoxLayout(topbar)
        top_layout.setContentsMargins(LAYOUT_MARGIN_STD, 10, LAYOUT_MARGIN_STD, 10)
        top_layout.setSpacing(LAYOUT_SPACING_STD)

        title = QLabel(ui_strings.SCANNER_TITLE, topbar)
        title.setProperty("class", "title")
        top_layout.addWidget(title)

        top_layout.addStretch(1)

        # Segmented Scan Mode Toggle (Quick / Long / Both)
        seg_frame = QFrame(topbar)
        seg_frame.setProperty("class", "segmented")
        seg_layout = QHBoxLayout(seg_frame)
        seg_layout.setContentsMargins(2, 2, 2, 2)
        seg_layout.setSpacing(2)

        self._scan_mode_group = QButtonGroup(self)
        self._radio_quick_scan = QPushButton(ui_strings.SCANNER_MODE_QUICK, seg_frame)
        self._radio_long_scan = QPushButton(ui_strings.SCANNER_MODE_LONG, seg_frame)
        self._radio_both_scan = QPushButton("Both", seg_frame)
        for btn_idx, btn in enumerate(
            (self._radio_quick_scan, self._radio_long_scan, self._radio_both_scan)
        ):
            btn.setCheckable(True)
            btn.setProperty("class", "seg-btn")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._scan_mode_group.addButton(btn, btn_idx)
            seg_layout.addWidget(btn)
        self._radio_quick_scan.setChecked(True)
        top_layout.addWidget(seg_frame)

        # Progressive-disclosure toggle for Advanced Options (Engines & Guardrails)
        self._btn_advanced_toggle = QPushButton(ui_strings.SCANNER_BTN_ADVANCED, topbar)
        self._btn_advanced_toggle.setProperty("class", "ghost")
        self._btn_advanced_toggle.setCheckable(True)
        self._btn_advanced_toggle.setChecked(False)
        self._btn_advanced_toggle.setIconSize(
            QSize(DRAWER_CHEVRON_ICON_SIZE, DRAWER_CHEVRON_ICON_SIZE)
        )
        self._btn_advanced_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        top_layout.addWidget(self._btn_advanced_toggle)

        # Export Report menu (opens native Save As dialog)
        self._btn_export_menu = QPushButton(ui_strings.SCANNER_BTN_EXPORT, topbar)
        export_menu = QMenu(self._btn_export_menu)
        action_csv = export_menu.addAction("Export as CSV (.csv)")
        action_json = export_menu.addAction("Export as JSON (.json)")
        action_md = export_menu.addAction("Export as Markdown (.md)")
        action_csv.triggered.connect(
            lambda: self._prompt_and_export_report(REPORT_FORMAT_CSV)
        )
        action_json.triggered.connect(
            lambda: self._prompt_and_export_report(REPORT_FORMAT_JSON)
        )
        action_md.triggered.connect(
            lambda: self._prompt_and_export_report(REPORT_FORMAT_MD)
        )
        self._btn_export_menu.setMenu(export_menu)
        top_layout.addWidget(self._btn_export_menu)

        # Execution controls
        self._btn_cancel_scan = QPushButton(ui_strings.SCANNER_BTN_CANCEL, topbar)
        self._btn_cancel_scan.setProperty("class", "danger")
        self._btn_cancel_scan.setEnabled(False)
        self._btn_cancel_scan.clicked.connect(self.cancel_scan)
        top_layout.addWidget(self._btn_cancel_scan)

        self._btn_start_scan = QPushButton(ui_strings.SCANNER_BTN_START, topbar)
        self._btn_start_scan.setObjectName("primary_button")
        self._btn_start_scan.setProperty("class", "primary")
        self._btn_start_scan.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_start_scan.clicked.connect(self.start_scan)
        top_layout.addWidget(self._btn_start_scan)

        parent_layout.addWidget(topbar)

    def _init_controls_card(self, parent_layout: QVBoxLayout) -> None:
        """Build the progressive-disclosure Advanced Options drawer (collapsed by default)."""
        self._advanced_drawer = CollapsibleDrawer(self)
        self._btn_advanced_toggle.toggled.connect(self._advanced_drawer.set_expanded)
        self._advanced_drawer.expanded_changed.connect(self._on_advanced_drawer_toggled)

        content = self._advanced_drawer.content_widget
        layout = QVBoxLayout()
        layout.setContentsMargins(LAYOUT_MARGIN_STD, 10, LAYOUT_MARGIN_STD, 10)
        layout.setSpacing(LAYOUT_SPACING_SMALL)

        # Row 1: Active Engines
        engines_row = QHBoxLayout()
        engines_row.setSpacing(LAYOUT_SPACING_STD)
        engines_label = QLabel(ui_strings.SCANNER_ADVANCED_ENGINES_LABEL, content)
        engines_label.setProperty("class", "section-label")
        engines_row.addWidget(engines_label)

        self._cb_engine_local = QCheckBox(ui_strings.SCANNER_CB_LOCAL, content)
        self._cb_engine_local.setChecked(True)
        engines_row.addWidget(self._cb_engine_local)

        self._cb_engine_shazam = QCheckBox(ui_strings.SCANNER_CB_SHAZAM, content)
        self._cb_engine_shazam.setChecked(True)
        engines_row.addWidget(self._cb_engine_shazam)

        self._cb_engine_acoustid = QCheckBox(ui_strings.SCANNER_CB_ACOUSTID, content)
        engines_row.addWidget(self._cb_engine_acoustid)
        self._badge_acoustid = QLabel(content)
        engines_row.addWidget(self._badge_acoustid)

        self._cb_engine_audiotag = QCheckBox(ui_strings.SCANNER_CB_AUDIOTAG, content)
        engines_row.addWidget(self._cb_engine_audiotag)
        self._badge_audiotag = QLabel(content)
        engines_row.addWidget(self._badge_audiotag)

        engines_row.addStretch(1)
        layout.addLayout(engines_row)

        # Row 2: Scan Guardrails
        guard_row = QHBoxLayout()
        guard_row.setSpacing(LAYOUT_SPACING_STD)
        guard_label = QLabel(ui_strings.SCANNER_ADVANCED_BEHAVIOR_LABEL, content)
        guard_label.setProperty("class", "section-label")
        guard_row.addWidget(guard_label)

        self._cb_early_stop = QCheckBox(ui_strings.SCANNER_CB_EARLY_STOP, content)
        self._cb_early_stop.setChecked(True)
        guard_row.addWidget(self._cb_early_stop)

        self._cb_allow_cloud_long_scan = QCheckBox(
            ui_strings.SCANNER_CB_ALLOW_CLOUD_LONG, content
        )
        self._cb_allow_cloud_long_scan.setChecked(False)
        self._cb_allow_cloud_long_scan.clicked.connect(self._on_cloud_long_scan_clicked)
        guard_row.addWidget(self._cb_allow_cloud_long_scan)

        guard_row.addStretch(1)
        layout.addLayout(guard_row)

        self._advanced_drawer.set_content_layout(layout)
        parent_layout.addWidget(self._advanced_drawer)

    @Slot(bool)
    def _on_advanced_drawer_toggled(self, expanded: bool) -> None:
        """Keep the Advanced Options toggle button and chevron synced with drawer state."""
        with QSignalBlocker(self._btn_advanced_toggle):
            self._btn_advanced_toggle.setChecked(expanded)
        self._sync_advanced_toggle_icon(expanded)

    def _sync_advanced_toggle_icon(self, expanded: bool) -> None:
        """Update the Advanced Options leading chevron icon and tint for the active theme."""
        pal = get_palette(self._theme)
        icon_name = "chevron_up" if expanded else "chevron_down"
        icon_color = pal.text_primary if expanded else pal.text_secondary
        self._btn_advanced_toggle.setIcon(
            icons.get_icon(icon_name, icon_color, DRAWER_CHEVRON_ICON_SIZE)
        )

    def _init_scan_status_strip(self, parent_layout: QVBoxLayout) -> None:
        """Build the collapsible active-scan status strip paired with the slim progress rail."""
        self._scan_status_bar = QFrame(self)
        self._scan_status_bar.setProperty("class", "scan-status-bar")
        self._scan_status_bar.setVisible(False)

        strip_layout = QHBoxLayout(self._scan_status_bar)
        strip_layout.setContentsMargins(LAYOUT_MARGIN_STD, 5, LAYOUT_MARGIN_STD, 5)
        strip_layout.setSpacing(LAYOUT_SPACING_STD)

        self._status_label = QLabel(ui_strings.SCANNER_STATUS_READY, self._scan_status_bar)
        self._status_label.setProperty("class", "muted")
        self._status_label.setMinimumWidth(0)
        self._status_label.setWordWrap(False)
        self._status_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        strip_layout.addWidget(self._status_label, 1)

        self._progress_metric_label = QLabel("", self._scan_status_bar)
        self._progress_metric_label.setProperty("class", "mono")
        self._progress_metric_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self._progress_metric_label.setSizePolicy(
            QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Preferred
        )
        strip_layout.addWidget(self._progress_metric_label, 0)

        parent_layout.addWidget(self._scan_status_bar)

    def _set_scan_status_text(self, text: str) -> None:
        """Update active-scan status label text and full-text tooltip together."""
        self._status_label.setText(text)
        self._status_label.setToolTip(text)

    def _has_active_catalog_sync_mutation(self) -> bool:
        """Return True when a catalog sync mutation (excluding availability probe) is active."""
        return (
            self._catalog_thread is not None
            and self._active_catalog_sync_mode is not None
            and self._active_catalog_sync_mode != CatalogSyncMode.PROBE_AVAILABILITY
        )

    @staticmethod
    def _initial_catalog_sync_status(
        mode: CatalogSyncMode, folder: Path | None
    ) -> str:
        """Return centralized initial status text for a catalog sync mutation mode."""
        if mode == CatalogSyncMode.ADD_FILES:
            return ui_strings.CATALOG_ADDING_FILES
        if mode == CatalogSyncMode.LINK_FOLDER:
            return ui_strings.CATALOG_LINKING_FOLDER_FMT.format(
                folder=folder.name if folder is not None else ""
            )
        return ui_strings.CATALOG_SYNCING_ALL

    def _apply_catalog_sync_snapshot(self) -> None:
        """Render cached catalog sync status onto the shared strip when no scan is running."""
        if self._shutting_down or self._worker_thread is not None:
            return
        snapshot = self._catalog_sync_status_snapshot
        if snapshot is None:
            return
        status_text, metric_text, value = snapshot
        self._set_scan_status_text(status_text)
        self._progress_metric_label.setText(metric_text)
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setValue(value)
        self._scan_status_bar.setVisible(True)
        self._progress_bar.setVisible(True)

    def _hide_scan_status_strip(self) -> None:
        """Collapse the shared status strip and slim progress rail when all work is idle."""
        self._scan_status_bar.setVisible(False)
        self._progress_bar.setVisible(False)
        self._progress_metric_label.clear()
        self._set_scan_status_text(ui_strings.SCANNER_STATUS_READY)

    def apply_theme(self, theme: ThemeMode) -> None:
        """Refresh icon tints and palette-driven colors on theme change."""
        self._theme = theme
        pal = get_palette(theme)
        self._btn_add_files.setIcon(icons.get_icon("file_plus", pal.text_primary, 13))
        self._btn_add_folder.setIcon(icons.get_icon("folder_plus", pal.text_primary, 13))
        self._cand_empty_icon.setPixmap(icons.get_svg_pixmap("upload", pal.text_muted, 28))
        self._sync_advanced_toggle_icon(self._advanced_drawer.is_expanded)
        self._db_tree.apply_theme(theme)
        self._apply_candidate_filter(self._cand_filter_combo.text(), reload_matches=True)
        self._render_database_tree()

    # --------------------------------------------------------------------------
    # Credentials & Engine Configuration
    # --------------------------------------------------------------------------

    @staticmethod
    def _set_pill_class(label: QLabel, pill_class: str) -> None:
        label.setStyleSheet("")
        label.setProperty("class", pill_class)
        label.style().unpolish(label)
        label.style().polish(label)

    def refresh_credential_status(self) -> None:
        """Inspect secrets and update engine checkboxes and status badges."""
        secrets = self._secrets_store.load() if self._secrets_store else None

        has_acoustid = bool(
            secrets and secrets.acoustid_api_key and secrets.acoustid_api_key.strip()
        )
        if has_acoustid:
            self._badge_acoustid.setText("Configured")
            self._set_pill_class(self._badge_acoustid, "pill-ok")
            if not self._cb_engine_acoustid.isEnabled():
                self._cb_engine_acoustid.setEnabled(True)
                self._cb_engine_acoustid.setChecked(True)
            self._cb_engine_acoustid.setToolTip("AcoustID fingerprint lookup enabled.")
        else:
            self._badge_acoustid.setText("Key Missing")
            self._set_pill_class(self._badge_acoustid, "pill-warn")
            self._cb_engine_acoustid.setEnabled(False)
            self._cb_engine_acoustid.setChecked(False)
            self._cb_engine_acoustid.setToolTip(
                "AcoustID API key not configured in Settings."
            )

        is_exhausted = False
        if self._multi_matcher:
            for adapter in self._multi_matcher.cloud_adapters:
                if getattr(adapter, "engine_name", None) == ENGINE_NAME_AUDIOTAG:
                    is_exhausted = bool(getattr(adapter, "is_quota_exhausted", False))
                    break

        has_audiotag = bool(
            secrets and secrets.audiotag_api_key and secrets.audiotag_api_key.strip()
        )
        if is_exhausted:
            self._badge_audiotag.setText("Quota Exhausted")
            self._set_pill_class(self._badge_audiotag, "pill-error")
            self._cb_engine_audiotag.setEnabled(False)
            self._cb_engine_audiotag.setChecked(False)
            self._cb_engine_audiotag.setToolTip("AudioTag API credit balance exhausted.")
        elif has_audiotag:
            self._badge_audiotag.setText("Configured")
            self._set_pill_class(self._badge_audiotag, "pill-ok")
            if not self._cb_engine_audiotag.isEnabled():
                self._cb_engine_audiotag.setEnabled(True)
                self._cb_engine_audiotag.setChecked(True)
            self._cb_engine_audiotag.setToolTip("AudioTag cloud recognition enabled.")
        else:
            self._badge_audiotag.setText("Key Missing")
            self._set_pill_class(self._badge_audiotag, "pill-warn")
            self._cb_engine_audiotag.setEnabled(False)
            self._cb_engine_audiotag.setChecked(False)
            self._cb_engine_audiotag.setToolTip(
                "AudioTag API key not configured in Settings."
            )

    def get_enabled_engines(self) -> tuple[str, ...]:
        """Return sequence of engine identifiers currently enabled in the UI."""
        engines: list[str] = []
        if self._cb_engine_local.isChecked():
            engines.append(ENGINE_NAME_AUDFPRINT)
        if self._cb_engine_shazam.isChecked():
            engines.append(ENGINE_NAME_SHAZAM)
        if self._cb_engine_acoustid.isChecked() and self._cb_engine_acoustid.isEnabled():
            engines.append(ENGINE_NAME_ACOUSTID)
        if self._cb_engine_audiotag.isChecked() and self._cb_engine_audiotag.isEnabled():
            engines.append(ENGINE_NAME_AUDIOTAG)
        return tuple(engines)

    def get_scan_mode(self) -> ScanMode:
        """Return the active scan mode selected in the UI."""
        if self._radio_long_scan.isChecked():
            return ScanMode.LONG
        if self._radio_both_scan.isChecked():
            return ScanMode.BOTH
        return ScanMode.QUICK

    def set_scan_mode(self, mode: ScanMode) -> None:
        """Set the active scan mode toggle button."""
        if mode == ScanMode.LONG:
            self._radio_long_scan.setChecked(True)
        elif mode == ScanMode.BOTH:
            self._radio_both_scan.setChecked(True)
        else:
            self._radio_quick_scan.setChecked(True)

    @Slot()
    def _on_cloud_long_scan_clicked(self) -> None:
        if self._cb_allow_cloud_long_scan.isChecked():
            if not self._confirm_cloud_long_scan():
                self._cb_allow_cloud_long_scan.setChecked(False)

    def _confirm_cloud_long_scan(self) -> bool:
        reply = QMessageBox.warning(
            self,
            "Enable Cloud Engines for Long Scan?",
            "Warning: Permuting pitch and tempo across external cloud APIs "
            "(Shazam, AcoustID, AudioTag) will execute multiple API requests per candidate track.\n\n"
            "This can rapidly consume AudioTag credit quotas and trigger Shazam/AcoustID rate limits.\n\n"
            "Are you sure you want to enable cloud recognition for Long Scan permutations?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def _get_active_matcher_service(
        self,
    ) -> MultiEngineMatcherService | LocalMatcherService:
        """Resolve or build MultiEngineMatcherService with the latest configured adapters."""
        if isinstance(self._matcher_service, MultiEngineMatcherService):
            return self._matcher_service

        locator = self._binary_locator
        if locator is None:
            cand_locator = getattr(self._matcher_service, "locator", None)
            if isinstance(cand_locator, BinaryLocator):
                locator = cand_locator
            else:
                settings = self._settings_repo.load() if self._settings_repo else None
                bin_dir = settings.paths.bin_dir if settings else None
                locator = BinaryLocator(bin_dir)

        runner = self._process_runner
        if runner is None:
            cand_runner = getattr(self._matcher_service, "runner", None)
            if isinstance(cand_runner, SilentProcessRunner):
                runner = cand_runner
            else:
                runner = SilentProcessRunner()

        secrets = self._secrets_store.load() if self._secrets_store else None
        cloud_adapters: list[RecognitionEngine] = [ShazamAdapter()]
        if secrets and secrets.acoustid_api_key and secrets.acoustid_api_key.strip():
            cloud_adapters.append(
                AcoustIDAdapter(
                    api_key=secrets.acoustid_api_key.strip(),
                    runner=runner,
                    locator=locator,
                )
            )
        if secrets and secrets.audiotag_api_key and secrets.audiotag_api_key.strip():
            cloud_adapters.append(
                AudioTagAdapter(
                    api_key=secrets.audiotag_api_key.strip(),
                    runner=runner,
                    locator=locator,
                )
            )

        local_matcher = (
            self._matcher_service
            if isinstance(self._matcher_service, LocalMatcherService)
            else None
        )
        self._multi_matcher = MultiEngineMatcherService(
            candidate_repo=self._candidate_repo,
            local_matcher=local_matcher,
            cloud_adapters=cloud_adapters,
            runner=runner,
            locator=locator,
        )
        return self._multi_matcher

    # --------------------------------------------------------------------------
    # Smart Drag & Drop
    # --------------------------------------------------------------------------

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self._set_all_drag_active(True)
            return
        event.ignore()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        self._set_all_drag_active(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        self._set_all_drag_active(False)
        urls = event.mimeData().urls()
        local_paths = [Path(u.toLocalFile()) for u in urls if u.isLocalFile()]
        if not local_paths:
            event.ignore()
            return
        event.acceptProposedAction()
        self.handle_dropped_paths(local_paths)

    def _set_all_drag_active(self, active: bool) -> None:
        _set_drag_active(self._cand_dropzone, active)
        _set_drag_active(self._cand_table, active)
        _set_drag_active(self._db_dropzone, active)
        _set_drag_active(self._db_tree, active)

    def handle_dropped_paths(self, paths: Sequence[Path]) -> None:
        """Route dropped files and folders cleanly via pure core drop classifier."""
        classified = classify_dropped_paths(paths)
        if classified.ignored_paths:
            self.log_requested.emit(
                ui_strings.SCANNER_DROP_UNSUPPORTED_FMT.format(
                    count=len(classified.ignored_paths)
                )
            )

        audio_targets: list[Path] = [
            *classified.audio_files,
            *classified.audio_folders,
        ]
        pklz_files: list[Path] = list(classified.pklz_files)
        pklz_folders: list[Path] = list(classified.pklz_folders)

        if classified.mixed_folders:
            choice = self._prompt_mixed_folder_action(classified.mixed_folders)
            if choice == "audio":
                audio_targets.extend(classified.mixed_folders)
            elif choice == "pklz":
                pklz_folders.extend(classified.mixed_folders)
            elif choice == "both":
                audio_targets.extend(classified.mixed_folders)
                pklz_folders.extend(classified.mixed_folders)

        if audio_targets:
            self.ingest_candidate_paths(audio_targets)

        if self._catalog_service is not None:
            if pklz_files:
                self._enqueue_or_start_catalog_sync(
                    CatalogSyncMode.ADD_FILES, paths=tuple(pklz_files)
                )
            for folder in pklz_folders:
                self._enqueue_or_start_catalog_sync(
                    CatalogSyncMode.LINK_FOLDER, folder=folder
                )

    def _prompt_mixed_folder_action(self, folders: Sequence[Path]) -> str:
        """Prompt user concisely when dropped folder(s) contain both audio and .pklz files."""
        box = QMessageBox(self)
        box.setWindowTitle(ui_strings.SCANNER_DIALOG_MIXED_DROP_TITLE)
        box.setText(ui_strings.SCANNER_DIALOG_MIXED_DROP_BODY)
        btn_audio = box.addButton(
            ui_strings.SCANNER_MIXED_DROP_ADD_AUDIO, QMessageBox.ButtonRole.AcceptRole
        )
        btn_pklz = box.addButton(
            ui_strings.SCANNER_MIXED_DROP_LINK_PKLZ, QMessageBox.ButtonRole.ActionRole
        )
        btn_both = box.addButton(
            ui_strings.SCANNER_MIXED_DROP_BOTH, QMessageBox.ButtonRole.ActionRole
        )
        box.addButton(
            ui_strings.SCANNER_MIXED_DROP_CANCEL, QMessageBox.ButtonRole.RejectRole
        )
        box.exec()
        clicked = box.clickedButton()
        if clicked == btn_audio:
            return "audio"
        if clicked == btn_pklz:
            return "pklz"
        if clicked == btn_both:
            return "both"
        return "cancel"

    # --------------------------------------------------------------------------
    # Candidate Ingestion, Verification & Cleanup
    # --------------------------------------------------------------------------

    @Slot()
    def on_add_audio_files(self) -> None:
        """Open native multi-file picker to add audio snippets to the Candidate Queue."""
        files, _ = QFileDialog.getOpenFileNames(
            self,
            ui_strings.SCANNER_DIALOG_ADD_FILES_TITLE,
            "",
            _audio_file_filter(),
        )
        if files:
            self.ingest_candidate_paths([Path(f) for f in files])

    @Slot()
    def on_add_audio_folder(self) -> None:
        """Open native folder picker to ingest supported audio files recursively."""
        folder = QFileDialog.getExistingDirectory(
            self, ui_strings.SCANNER_DIALOG_ADD_FOLDER_TITLE, ""
        )
        if folder:
            self.ingest_candidate_paths([Path(folder)])

    def ingest_candidate_paths(self, paths: Sequence[Path]) -> None:
        """Ingest explicit audio files/folders off-thread, queueing if verification is active."""
        normalized = [Path(p) for p in paths]
        if not normalized or self._shutting_down:
            return
        if self._cand_thread is not None:
            self._pending_ingest_paths.extend(normalized)
            return
        self._start_candidate_ingest_worker(normalized)

    def start_candidate_verification(self) -> None:
        """Verify existing SQLite candidates on disk off the Qt main thread."""
        if self._shutting_down or self._cand_thread is not None:
            return

        if self._worker_thread is None:
            self._status_label.setText(ui_strings.SCANNER_VERIFYING_CANDIDATES)

        self._cand_thread = QThread(self)
        self._cand_worker = CandidateVerifyWorker(reconciler=self._reconciler)
        attach_worker_lifecycle(
            self._cand_thread,
            self._cand_worker,
            start_slot=self._cand_worker.run,
            on_teardown=self._on_cand_worker_teardown,
        )
        self._cand_worker.status_changed.connect(self._on_cand_worker_status)
        self._cand_worker.verification_completed.connect(self._on_verification_completed)
        self._cand_worker.error_occurred.connect(self._on_cand_worker_error)

        self._cand_thread.start()

    def _start_candidate_ingest_worker(self, paths: Sequence[Path]) -> None:
        if self._shutting_down:
            return
        if self._worker_thread is None:
            self._status_label.setText(ui_strings.SCANNER_INGESTING_CANDIDATES)

        self._cand_thread = QThread(self)
        self._cand_worker = CandidateIngestWorker(
            reconciler=self._reconciler,
            paths=tuple(paths),
            probe_durations=False,
        )
        attach_worker_lifecycle(
            self._cand_thread,
            self._cand_worker,
            start_slot=self._cand_worker.run,
            on_teardown=self._on_cand_worker_teardown,
        )
        self._cand_worker.status_changed.connect(self._on_cand_worker_status)
        self._cand_worker.ingestion_completed.connect(self._on_ingestion_completed)
        self._cand_worker.error_occurred.connect(self._on_cand_worker_error)

        self._cand_thread.start()

    @Slot(str)
    def _on_cand_worker_status(self, message: str) -> None:
        if not self._shutting_down and self._worker_thread is None:
            self._status_label.setText(message)

    @Slot(object)
    def _on_ingestion_completed(self, result: CandidateIngestionResult) -> None:
        if self._shutting_down:
            return
        self.refresh_candidates_from_db()
        msg = ui_strings.SCANNER_CANDIDATES_ADDED_FMT.format(
            added=result.new_candidates + result.updated_candidates,
            total=result.total_candidates,
        )
        if self._worker_thread is None:
            self._status_label.setText(msg)
        self.log_requested.emit(f"[+] {msg}")

    @Slot(object)
    def _on_verification_completed(self, result: CandidateVerificationResult) -> None:
        if self._shutting_down:
            return
        self.refresh_candidates_from_db()
        if self._worker_thread is None:
            self._status_label.setText(
                ui_strings.SCANNER_CANDIDATES_VERIFIED_FMT.format(
                    total=result.total_candidates,
                    missing=result.missing_candidates,
                )
            )

    @Slot(str)
    def _on_cand_worker_error(self, err: str) -> None:
        if self._shutting_down:
            return
        msg = ui_strings.SCANNER_RECONCILE_ERROR_FMT.format(error=err)
        if self._worker_thread is None:
            self._status_label.setText(msg)
        self.log_requested.emit(f"[!] {msg}")

    @Slot()
    def _on_cand_worker_teardown(self) -> None:
        sender = self.sender()
        if sender is not None and sender is not self._cand_thread:
            if isinstance(sender, QThread):
                finalize_finished_qthread(sender)
            return

        thread = self._cand_thread
        worker = self._cand_worker
        self._cand_worker = None
        self._cand_thread = None
        finalize_finished_qthread(thread, worker=worker)
        del worker

        if not self._shutting_down and self._pending_ingest_paths:
            queued = list(self._pending_ingest_paths)
            self._pending_ingest_paths.clear()
            self._start_candidate_ingest_worker(queued)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Handle keyboard shortcuts such as Delete key on the candidate table."""
        if watched == self._cand_table and event.type() == QEvent.Type.KeyPress:
            if isinstance(event, QKeyEvent) and event.key() in (
                Qt.Key.Key_Delete,
                Qt.Key.Key_Backspace,
            ):
                self._delete_selected_candidates()
                return True
        return super().eventFilter(watched, event)

    @Slot(QPoint)
    def _show_cand_context_menu(self, pos: QPoint) -> None:
        selected_rows = sorted(
            set(idx.row() for idx in self._cand_table.selectedIndexes())
        )
        if not selected_rows:
            return

        menu = QMenu(self._cand_table)
        action_remove = menu.addAction(
            f"{ui_strings.SCANNER_ACTION_REMOVE_SELECTED} ({len(selected_rows)})"
        )
        action = menu.exec(self._cand_table.viewport().mapToGlobal(pos))
        if action == action_remove:
            self._delete_selected_candidates()

    @Slot()
    def purge_missing_candidates(self) -> None:
        """Delete all candidates marked as missing from the queue."""
        deleted = self._candidate_repo.delete_missing_candidates()
        if deleted > 0:
            self.log_requested.emit(f"[-] Cleared {deleted} missing candidate(s).")
        self.refresh_candidates_from_db()

    @Slot()
    def clear_scanned_candidates(self) -> None:
        """Delete all candidates already marked as scanned from the queue."""
        deleted = self._candidate_repo.delete_scanned_candidates()
        if deleted > 0:
            self.log_requested.emit(f"[-] Cleared {deleted} scanned candidate(s).")
        self.refresh_candidates_from_db()

    @Slot()
    def clear_all_candidates(self) -> None:
        """Confirm and clear all candidates from the queue (files on disk stay untouched)."""
        if not self._candidates:
            return
        reply = QMessageBox.question(
            self,
            ui_strings.SCANNER_CONFIRM_CLEAR_ALL_TITLE,
            ui_strings.SCANNER_CONFIRM_CLEAR_ALL_BODY,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        deleted = self._candidate_repo.delete_all_candidates()
        self.log_requested.emit(f"[-] Cleared {deleted} candidate(s) from queue.")
        self.refresh_candidates_from_db()

    @Slot()
    def _delete_selected_candidates(self) -> None:
        selected_rows = sorted(
            set(idx.row() for idx in self._cand_table.selectedIndexes())
        )
        if not selected_rows:
            return

        cand_ids: list[int] = []
        for row in selected_rows:
            cb_item = self._cand_table.item(row, 0)
            if cb_item is not None:
                cid = cb_item.data(Qt.ItemDataRole.UserRole)
                if cid is not None:
                    cand_ids.append(int(cid))

        if cand_ids:
            deleted = self._candidate_repo.delete_candidates(cand_ids)
            self.log_requested.emit(f"[-] Removed {deleted} candidate(s) from queue.")
            self.refresh_candidates_from_db()

    @Slot(QTableWidgetItem)
    def _on_cand_table_item_changed(self, item: QTableWidgetItem) -> None:
        """Record user checkbox changes for non-MISSING candidates in O(1)."""
        if item.column() != 0:
            return
        cand_id = item.data(Qt.ItemDataRole.UserRole)
        if cand_id is None or bool(item.data(_CAND_MISSING_ROLE)):
            return
        self._user_cand_check_states[int(cand_id)] = (
            item.checkState() == Qt.CheckState.Checked
        )

    def _capture_cand_check_states(self) -> None:
        """Snapshot visible non-MISSING candidate checkbox states before table rebuilds."""
        for row in range(self._cand_table.rowCount()):
            cb_item = self._cand_table.item(row, 0)
            if cb_item is None or bool(cb_item.data(_CAND_MISSING_ROLE)):
                continue
            cand_id = cb_item.data(Qt.ItemDataRole.UserRole)
            if cand_id is not None:
                self._user_cand_check_states[int(cand_id)] = (
                    cb_item.checkState() == Qt.CheckState.Checked
                )

    @Slot()
    def refresh_candidates_from_db(self) -> None:
        """Reload candidates and single-query match counts directly from SQLite."""
        self._capture_cand_check_states()
        self._candidates = self._candidate_repo.list_candidates()
        raw_counts = self._candidate_repo.get_match_counts_by_candidate()
        self._match_counts = dict(raw_counts) if isinstance(raw_counts, dict) else {}
        self._cand_stack.setCurrentIndex(1 if self._candidates else 0)
        self._apply_candidate_filter(
            self._cand_filter_combo.text(),
            reload_matches=True,
            capture_checks=False,
        )
        valid_ids = {int(c.id) for c in self._candidates if c.id is not None}
        for stale_id in list(self._user_cand_check_states):
            if stale_id not in valid_ids:
                del self._user_cand_check_states[stale_id]

    @Slot(str)
    def _apply_candidate_filter(
        self,
        filter_text: str = "",
        *,
        reload_matches: bool = False,
        capture_checks: bool = True,
    ) -> None:
        """Filter candidate table in memory while preserving selection, scroll, and check states."""
        if capture_checks:
            self._capture_cand_check_states()

        query = filter_text.strip().lower()
        pal = get_palette(self._theme)

        sel_model = self._cand_table.selectionModel()
        prev_selected_ids: list[int] = []
        if sel_model is not None:
            for index in sel_model.selectedRows():
                cb_item = self._cand_table.item(index.row(), 0)
                cid = cb_item.data(Qt.ItemDataRole.UserRole) if cb_item is not None else None
                if cid is not None:
                    prev_selected_ids.append(int(cid))
        prev_primary_id = prev_selected_ids[0] if prev_selected_ids else None

        vbar = self._cand_table.verticalScrollBar()
        prev_scroll = vbar.value() if vbar is not None else 0

        id_to_row: dict[int, int] = {}
        # Block only the table widget so itemSelectionChanged/itemChanged are suppressed
        # while QAbstractItemView's internal selectionModel signals still update viewport state.
        with QSignalBlocker(self._cand_table):
            self._cand_table.setRowCount(0)

            for cand in self._candidates:
                if (
                    query
                    and query not in cand.file_name.lower()
                    and query not in cand.relative_path.lower()
                ):
                    continue

                row = self._cand_table.rowCount()
                self._cand_table.insertRow(row)
                if cand.id is not None:
                    id_to_row[int(cand.id)] = row

                is_missing = cand.status == ScanCandidateStatus.MISSING
                cb_item = QTableWidgetItem()
                cb_item.setFlags(
                    Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled
                )
                cb_item.setData(Qt.ItemDataRole.UserRole, cand.id)
                cb_item.setData(_CAND_MISSING_ROLE, is_missing)
                if is_missing:
                    cb_item.setCheckState(Qt.CheckState.Unchecked)
                elif cand.id is not None:
                    checked = self._user_cand_check_states.setdefault(int(cand.id), True)
                    cb_item.setCheckState(
                        Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
                    )
                else:
                    cb_item.setCheckState(Qt.CheckState.Checked)
                self._cand_table.setItem(row, 0, cb_item)

                status_item = QTableWidgetItem(cand.status.value.upper())
                if cand.status == ScanCandidateStatus.SCANNED:
                    status_item.setForeground(QColor(pal.status_ok_text))
                elif cand.status == ScanCandidateStatus.MISSING:
                    status_item.setForeground(QColor(pal.status_broken_text))
                else:
                    status_item.setForeground(QColor(pal.status_missing_text))
                self._cand_table.setItem(row, 1, status_item)

                name_item = QTableWidgetItem(cand.file_name)
                name_item.setToolTip(str(cand.file_path))
                self._cand_table.setItem(row, 2, name_item)

                self._cand_table.setItem(
                    row, 3, QTableWidgetItem(_format_duration(cand.duration_seconds))
                )

                quick_text = cand.quick_scanned_at[:19] if cand.quick_scanned_at else "-"
                self._cand_table.setItem(row, 4, QTableWidgetItem(quick_text))

                long_text = cand.long_scanned_at[:19] if cand.long_scanned_at else "-"
                self._cand_table.setItem(row, 5, QTableWidgetItem(long_text))

                match_count = self._match_counts.get(cand.id, 0) if cand.id else 0
                match_item = QTableWidgetItem(str(match_count))
                if match_count > 0:
                    match_item.setForeground(QColor(pal.accent))
                    match_item.setToolTip(f"{match_count} match hits detected")
                self._cand_table.setItem(row, 6, match_item)

            restored_rows = [
                id_to_row[cid] for cid in prev_selected_ids if cid in id_to_row
            ]
            if sel_model is not None and restored_rows:
                select_flags = (
                    QItemSelectionModel.SelectionFlag.Select
                    | QItemSelectionModel.SelectionFlag.Rows
                )
                model = self._cand_table.model()
                for restored_row in restored_rows:
                    sel_model.select(model.index(restored_row, 0), select_flags)
                self._cand_table.setCurrentCell(
                    restored_rows[0], 0, QItemSelectionModel.SelectionFlag.NoUpdate
                )

            if vbar is not None:
                vbar.setValue(min(prev_scroll, vbar.maximum()))

        restored_primary_id = next(
            (cid for cid in prev_selected_ids if cid in id_to_row), None
        )
        if prev_primary_id is not None:
            if (
                restored_primary_id is None
                or restored_primary_id != prev_primary_id
                or reload_matches
            ):
                self._on_candidate_selected()

    # --------------------------------------------------------------------------
    # Target .pklz Database Tree & Async Library Linking
    # --------------------------------------------------------------------------

    def _load_catalog_sources(self) -> list[LibrarySourceRecord]:
        """Safely fetch registered library sources from catalog_repo (tolerant of stubs/mocks)."""
        list_sources = getattr(self._catalog_repo, "list_sources", None)
        if not callable(list_sources):
            return []
        raw = list_sources()
        if not isinstance(raw, (list, tuple)):
            return []
        return [src for src in raw if isinstance(src, LibrarySourceRecord)]

    @staticmethod
    def _iter_tree_items(item: QTreeWidgetItem) -> list[QTreeWidgetItem]:
        """Return item and all descendant QTreeWidgetItems in pre-order."""
        result = [item]
        for idx in range(item.childCount()):
            child = item.child(idx)
            if child is not None:
                result.extend(ScannerView._iter_tree_items(child))
        return result

    def _iter_all_db_tree_items(self) -> list[QTreeWidgetItem]:
        items: list[QTreeWidgetItem] = []
        for idx in range(self._db_tree.topLevelItemCount()):
            top = self._db_tree.topLevelItem(idx)
            if top is not None:
                items.extend(self._iter_tree_items(top))
        return items

    def _capture_db_check_states(self) -> None:
        """Record current visible online archive checkbox states without dropping hidden entries."""
        for item in self._iter_all_db_tree_items():
            node = item.data(0, _DB_NODE_META_ROLE)
            if (
                isinstance(node, LibraryTreeNode)
                and node.kind is LibraryNodeKind.ARCHIVE
                and node.entry is not None
                and node.is_available
            ):
                self._user_db_check_states[node.entry.file_path] = (
                    item.checkState(0) == Qt.CheckState.Checked
                )

    @Slot(QTreeWidgetItem)
    def _on_db_tree_item_expanded(self, item: QTreeWidgetItem) -> None:
        """Remember user expand state when no filter is active."""
        if self._db_filter_text:
            return
        node = item.data(0, _DB_NODE_META_ROLE)
        if isinstance(node, LibraryTreeNode) and node.kind is not LibraryNodeKind.ARCHIVE:
            self._expanded_node_keys.add(node.node_key)

    @Slot(QTreeWidgetItem)
    def _on_db_tree_item_collapsed(self, item: QTreeWidgetItem) -> None:
        """Remember user collapse state when no filter is active."""
        if self._db_filter_text:
            return
        node = item.data(0, _DB_NODE_META_ROLE)
        if isinstance(node, LibraryTreeNode) and node.kind is not LibraryNodeKind.ARCHIVE:
            self._expanded_node_keys.discard(node.node_key)

    def schedule_live_refresh(self) -> None:
        """Coalesce rapid incremental catalog updates via a fixed-window single-shot timer."""
        if self._shutting_down:
            return
        self._live_refresh_dirty = True
        if not self._live_refresh_timer.isActive():
            self._live_refresh_timer.start()

    @Slot()
    def _flush_live_refresh(self) -> None:
        """Execute a pending coalesced target-database tree refresh."""
        if self._shutting_down or not self._live_refresh_dirty:
            return
        self._live_refresh_dirty = False
        auto_check = (
            set(self._pending_auto_check_paths)
            if self._pending_auto_check_paths
            else None
        )
        self._pending_auto_check_paths.clear()
        self.reload_databases(auto_check_paths=auto_check)

    @Slot(object)
    def on_external_catalog_entry_indexed(self, entry: PklzCatalogEntry) -> None:
        """Receive an incremental catalog entry from a sibling view without re-emitting."""
        if self._shutting_down:
            return
        self._db_availability_cache[entry.file_path] = True
        self.schedule_live_refresh()

    @Slot()
    def reload_databases(
        self,
        auto_check_paths: set[Path] | None = None,
        probe_availability: bool = False,
    ) -> None:
        """Reload .pklz catalog entries while preserving user checkbox selections and expand state."""
        self._live_refresh_timer.stop()
        self._live_refresh_dirty = False
        merged_auto_check: set[Path] | None = None
        if auto_check_paths or self._pending_auto_check_paths:
            merged_auto_check = set(auto_check_paths or ()) | self._pending_auto_check_paths
            self._pending_auto_check_paths.clear()

        self._capture_db_check_states()
        self._catalog_entries = self._catalog_repo.list_entries()
        self._catalog_sources = self._load_catalog_sources()
        self._db_stack.setCurrentIndex(1 if self._catalog_entries else 0)
        self._render_database_tree(auto_check_paths=merged_auto_check)

        if (
            probe_availability
            and self._catalog_service is not None
            and self._catalog_entries
            and not self._shutting_down
        ):
            self._enqueue_or_start_catalog_sync(CatalogSyncMode.PROBE_AVAILABILITY)

    @staticmethod
    def _mono_metric_font() -> QFont:
        font = QFont()
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setFixedPitch(True)
        font.setPixelSize(12)
        return font

    def _icon_for_library_node(self, node: LibraryTreeNode):
        pal = get_palette(self._theme)
        if node.kind is LibraryNodeKind.ARCHIVE:
            color = pal.status_missing_text if not node.is_available else pal.text_secondary
            return icons.get_icon("database", color, _DB_TREE_ICON_SIZE_PX)
        if node.kind is LibraryNodeKind.SOURCE_ROOT:
            return icons.get_icon("folder_root", pal.text_secondary, _DB_TREE_ICON_SIZE_PX)
        if node.kind is LibraryNodeKind.STANDALONE_ROOT:
            return icons.get_icon("folder_standalone", pal.text_secondary, _DB_TREE_ICON_SIZE_PX)
        return icons.get_icon("folder", pal.text_secondary, _DB_TREE_ICON_SIZE_PX)

    def _apply_folder_availability_style(
        self,
        item: QTreeWidgetItem,
        *,
        online_count: int,
        offline_count: int,
    ) -> None:
        """Update folder checkability flags and columns 0/1 foreground styling."""
        # Explicitly avoid ItemIsAutoTristate: offline leaves are non-checkable and excluded.
        base_flags = item.flags() & ~Qt.ItemFlag.ItemIsAutoTristate
        if online_count <= 0:
            item.setFlags(base_flags & ~Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Unchecked)
            if offline_count > 0:
                pal = get_palette(self._theme)
                amber = QColor(pal.status_missing_text)
                item.setForeground(0, amber)
                item.setForeground(1, amber)
            else:
                item.setData(0, Qt.ItemDataRole.ForegroundRole, None)
                item.setData(1, Qt.ItemDataRole.ForegroundRole, None)
        else:
            item.setFlags(
                base_flags
                | Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsEnabled
            )
            item.setData(0, Qt.ItemDataRole.ForegroundRole, None)
            item.setData(1, Qt.ItemDataRole.ForegroundRole, None)

    def _update_db_tree_item(
        self,
        item: QTreeWidgetItem,
        node: LibraryTreeNode,
        *,
        mono_font: QFont,
    ) -> None:
        pal = get_palette(self._theme)
        if node.kind is LibraryNodeKind.ARCHIVE and node.entry is not None:
            entry = node.entry
            display_name = (
                node.name
                if node.is_available
                else f"{ui_strings.SCANNER_DB_OFFLINE_PREFIX} {node.name}"
            )
            item.setText(0, display_name)
            item.setText(1, f"{node.track_count:,}")
            item.setIcon(0, self._icon_for_library_node(node))
            item.setData(0, Qt.ItemDataRole.UserRole, str(entry.file_path))
            item.setData(0, _DB_NODE_META_ROLE, node)
            item.setTextAlignment(
                1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            item.setFont(1, mono_font)

            if not node.is_available:
                amber = QColor(pal.status_missing_text)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(0, Qt.CheckState.Unchecked)
                item.setForeground(0, amber)
                item.setForeground(1, amber)
                item.setToolTip(
                    0, f"{ui_strings.SCANNER_DB_OFFLINE_PREFIX} {entry.file_path}"
                )
            else:
                item.setFlags(
                    item.flags()
                    | Qt.ItemFlag.ItemIsUserCheckable
                    | Qt.ItemFlag.ItemIsEnabled
                )
                item.setData(0, Qt.ItemDataRole.ForegroundRole, None)
                item.setData(1, Qt.ItemDataRole.ForegroundRole, None)
                item.setToolTip(0, str(entry.file_path))
                checked = self._user_db_check_states.get(entry.file_path, True)
                item.setCheckState(
                    0,
                    Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked,
                )
            return

        folder_label = ui_strings.SCANNER_DB_FOLDER_COUNT_FMT.format(
            name=node.name, count=node.db_count
        )
        item.setText(0, folder_label)
        item.setText(1, f"{node.online_track_count:,}")
        item.setIcon(0, self._icon_for_library_node(node))
        item.setData(0, _DB_NODE_META_ROLE, node)
        item.setToolTip(0, str(node.path) if node.path is not None else node.name)
        item.setTextAlignment(
            1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        item.setFont(1, mono_font)
        self._apply_folder_availability_style(
            item,
            online_count=max(0, node.db_count - node.offline_count),
            offline_count=node.offline_count,
        )

    def _create_db_tree_item(
        self,
        node: LibraryTreeNode,
        *,
        mono_font: QFont,
    ) -> QTreeWidgetItem:
        item = QTreeWidgetItem(["", ""])
        self._update_db_tree_item(item, node, mono_font=mono_font)
        return item

    @staticmethod
    def _tristate_from_counts(online_total: int, online_checked: int) -> Qt.CheckState:
        if online_total == 0 or online_checked == 0:
            return Qt.CheckState.Unchecked
        if online_checked == online_total:
            return Qt.CheckState.Checked
        return Qt.CheckState.PartiallyChecked

    def _count_online_descendants(self, item: QTreeWidgetItem) -> tuple[int, int]:
        """Return (online_total, online_checked) across visible descendant archive leaves."""
        online_total = 0
        online_checked = 0
        for idx in range(item.childCount()):
            child = item.child(idx)
            if child is None or child.isHidden():
                continue
            node = child.data(0, _DB_NODE_META_ROLE)
            if isinstance(node, LibraryTreeNode) and node.kind is LibraryNodeKind.ARCHIVE:
                if node.is_available:
                    online_total += 1
                    if child.checkState(0) == Qt.CheckState.Checked:
                        online_checked += 1
            else:
                sub_total, sub_checked = self._count_online_descendants(child)
                online_total += sub_total
                online_checked += sub_checked
        return online_total, online_checked

    def _recompute_subtree_tristates(self, item: QTreeWidgetItem) -> tuple[int, int]:
        """Recompute tri-states, checkability flags, and offline foreground bottom-up."""
        node = item.data(0, _DB_NODE_META_ROLE)
        if isinstance(node, LibraryTreeNode) and node.kind is LibraryNodeKind.ARCHIVE:
            if not node.is_available or item.isHidden():
                return 0, 0
            return 1, (1 if item.checkState(0) == Qt.CheckState.Checked else 0)

        online_total = 0
        online_checked = 0
        for idx in range(item.childCount()):
            child = item.child(idx)
            if child is None or child.isHidden():
                continue
            sub_total, sub_checked = self._recompute_subtree_tristates(child)
            online_total += sub_total
            online_checked += sub_checked

        offline_count = node.offline_count if isinstance(node, LibraryTreeNode) else 0
        self._apply_folder_availability_style(
            item,
            online_count=online_total,
            offline_count=offline_count,
        )
        if online_total > 0:
            item.setCheckState(
                0, self._tristate_from_counts(online_total, online_checked)
            )
        return online_total, online_checked

    def _recompute_ancestors(self, parent: QTreeWidgetItem | None) -> None:
        current = parent
        while current is not None:
            online_total, online_checked = self._count_online_descendants(current)
            current.setCheckState(
                0, self._tristate_from_counts(online_total, online_checked)
            )
            current = current.parent()

    def _set_visible_online_descendants(
        self, item: QTreeWidgetItem, checked: bool
    ) -> None:
        """Recursively set all visible online archive leaves under item to checked/unchecked."""
        target_state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for idx in range(item.childCount()):
            child = item.child(idx)
            if child is None or child.isHidden():
                continue
            node = child.data(0, _DB_NODE_META_ROLE)
            if isinstance(node, LibraryTreeNode) and node.kind is LibraryNodeKind.ARCHIVE:
                if node.is_available and node.entry is not None:
                    child.setCheckState(0, target_state)
                    self._user_db_check_states[node.entry.file_path] = checked
            else:
                self._set_visible_online_descendants(child, checked)

    def _apply_expand_state_recursive(
        self,
        item: QTreeWidgetItem,
        *,
        filter_active: bool,
        expand_all_matches: bool = True,
        auto_expand_keys: set[str] | None = None,
    ) -> None:
        node = item.data(0, _DB_NODE_META_ROLE)
        if isinstance(node, LibraryTreeNode) and node.kind is not LibraryNodeKind.ARCHIVE:
            if filter_active:
                if not item.isHidden() and (
                    expand_all_matches
                    or (auto_expand_keys is not None and node.node_key in auto_expand_keys)
                ):
                    item.setExpanded(True)
            else:
                item.setExpanded(node.node_key in self._expanded_node_keys)
            for idx in range(item.childCount()):
                child = item.child(idx)
                if child is not None:
                    self._apply_expand_state_recursive(
                        child,
                        filter_active=filter_active,
                        expand_all_matches=expand_all_matches,
                        auto_expand_keys=auto_expand_keys,
                    )

    def _render_database_tree(
        self, auto_check_paths: set[Path] | None = None
    ) -> None:
        """Reconcile _db_tree in place from in-memory catalog entries, sources, and availability cache."""
        auto_check = auto_check_paths or set()
        for entry in self._catalog_entries:
            is_available = self._db_availability_cache.get(entry.file_path, True)
            if not is_available:
                continue
            if entry.file_path in auto_check:
                self._user_db_check_states[entry.file_path] = True
            else:
                self._user_db_check_states.setdefault(entry.file_path, True)

        self._db_tree_roots = build_library_tree(
            self._catalog_entries,
            self._catalog_sources,
            self._db_availability_cache,
            builtin_label=ui_strings.CATALOG_SOURCE_BUILTIN,
            standalone_label=ui_strings.CATALOG_SOURCE_STANDALONE,
        )

        vbar = self._db_tree.verticalScrollBar()
        prev_scroll = vbar.value() if vbar is not None else 0
        mono_font = self._mono_metric_font()
        filter_active = bool(self._db_filter_text)
        created_keys: set[str] = set()

        def _on_item_created(item: QTreeWidgetItem, node: LibraryTreeNode) -> None:
            if node.kind is not LibraryNodeKind.ARCHIVE:
                created_keys.add(node.node_key)
                if not filter_active:
                    item.setExpanded(node.node_key in self._expanded_node_keys)

        with QSignalBlocker(self._db_tree):
            reconcile_tree_nodes(
                self._db_tree,
                self._db_tree_roots,
                meta_role=_DB_NODE_META_ROLE,
                create_item=lambda node: self._create_db_tree_item(
                    node, mono_font=mono_font
                ),
                update_item=lambda item, node: self._update_db_tree_item(
                    item, node, mono_font=mono_font
                ),
                on_item_created=_on_item_created,
                preserve_order=True,
            )

            if filter_active:
                self._apply_db_tree_filter_locked(
                    expand_all_matches=False,
                    newly_created_keys=created_keys,
                )
            else:
                for idx in range(self._db_tree.topLevelItemCount()):
                    top = self._db_tree.topLevelItem(idx)
                    if top is not None:
                        self._recompute_subtree_tristates(top)

            if vbar is not None:
                vbar.setValue(min(prev_scroll, vbar.maximum()))

        self._update_selected_db_summary()

    @Slot(str)
    def _on_db_filter_changed(self, text: str) -> None:
        """Filter Target Databases tree in memory while preserving hidden checks and expand memory."""
        self._db_filter_text = text.strip().casefold()
        with QSignalBlocker(self._db_tree):
            self._apply_db_tree_filter_locked(expand_all_matches=True)

    def _apply_db_tree_filter_locked(
        self,
        *,
        expand_all_matches: bool = True,
        newly_created_keys: set[str] | None = None,
    ) -> None:
        """Apply current _db_filter_text across _db_tree (caller holds QSignalBlocker)."""
        query = self._db_filter_text
        filter_active = bool(query)
        created = newly_created_keys or set()
        previously_hidden_keys: set[str] = set()
        if filter_active and not expand_all_matches:
            for item in self._iter_all_db_tree_items():
                if item.isHidden():
                    node = item.data(0, _DB_NODE_META_ROLE)
                    if (
                        isinstance(node, LibraryTreeNode)
                        and node.kind is not LibraryNodeKind.ARCHIVE
                    ):
                        previously_hidden_keys.add(node.node_key)

        auto_expand_keys = created | previously_hidden_keys
        for idx in range(self._db_tree.topLevelItemCount()):
            root = self._db_tree.topLevelItem(idx)
            if root is None:
                continue
            self._filter_db_item_recursive(root, query=query, ancestor_matched=False)
            self._recompute_subtree_tristates(root)
            self._apply_expand_state_recursive(
                root,
                filter_active=filter_active,
                expand_all_matches=expand_all_matches,
                auto_expand_keys=auto_expand_keys,
            )

    def _filter_db_item_recursive(
        self,
        item: QTreeWidgetItem,
        *,
        query: str,
        ancestor_matched: bool,
    ) -> bool:
        """Show item if query is empty, ancestor matched, self matches, or any descendant matches."""
        if not query:
            item.setHidden(False)
            for idx in range(item.childCount()):
                child = item.child(idx)
                if child is not None:
                    self._filter_db_item_recursive(child, query="", ancestor_matched=False)
            return True

        node = item.data(0, _DB_NODE_META_ROLE)
        node_name = node.name.casefold() if isinstance(node, LibraryTreeNode) else item.text(0).casefold()
        self_matched = ancestor_matched or (query in node_name)

        if isinstance(node, LibraryTreeNode) and node.kind is LibraryNodeKind.ARCHIVE:
            item.setHidden(not self_matched)
            return self_matched

        any_child_visible = False
        for idx in range(item.childCount()):
            child = item.child(idx)
            if child is None:
                continue
            if self._filter_db_item_recursive(
                child, query=query, ancestor_matched=self_matched
            ):
                any_child_visible = True

        visible = self_matched or any_child_visible
        item.setHidden(not visible)
        return visible

    def _collect_node_online_paths(self, node: LibraryTreeNode) -> set[Path]:
        if node.kind is LibraryNodeKind.ARCHIVE:
            if node.is_available and node.entry is not None:
                return {node.entry.file_path}
            return set()
        paths: set[Path] = set()
        for child in node.children:
            paths.update(self._collect_node_online_paths(child))
        return paths

    def check_only_folder_node(self, node: LibraryTreeNode) -> None:
        """Check all online archives under node and uncheck all other archives across the tree."""
        if node.kind is LibraryNodeKind.ARCHIVE:
            return
        target_paths = self._collect_node_online_paths(node)
        for entry in self._catalog_entries:
            if self._db_availability_cache.get(entry.file_path, True):
                self._user_db_check_states[entry.file_path] = entry.file_path in target_paths

        with QSignalBlocker(self._db_tree):
            for item in self._iter_all_db_tree_items():
                item_node = item.data(0, _DB_NODE_META_ROLE)
                if (
                    isinstance(item_node, LibraryTreeNode)
                    and item_node.kind is LibraryNodeKind.ARCHIVE
                    and item_node.entry is not None
                    and item_node.is_available
                ):
                    checked = item_node.entry.file_path in target_paths
                    item.setCheckState(
                        0,
                        Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked,
                    )
            for idx in range(self._db_tree.topLevelItemCount()):
                root = self._db_tree.topLevelItem(idx)
                if root is not None:
                    self._recompute_subtree_tristates(root)

        self._update_selected_db_summary()

    def reveal_database_node(self, node: LibraryTreeNode) -> bool:
        """Open the target directory of an online filesystem-backed node without mutating disk."""
        if (
            not node.is_available
            or node.path is None
            or node.kind is LibraryNodeKind.STANDALONE_ROOT
        ):
            return False
        target_dir = (
            node.path.parent if node.kind is LibraryNodeKind.ARCHIVE else node.path
        )
        return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(str(target_dir))))

    def _build_db_context_menu(self, item: QTreeWidgetItem) -> QMenu | None:
        """Build a node-kind-aware context menu for a Target Databases tree item."""
        node = item.data(0, _DB_NODE_META_ROLE)
        if not isinstance(node, LibraryTreeNode):
            return None

        menu = QMenu(self._db_tree)
        if node.kind in (
            LibraryNodeKind.SOURCE_ROOT,
            LibraryNodeKind.DIRECTORY,
            LibraryNodeKind.STANDALONE_ROOT,
        ):
            check_only_act = menu.addAction(ui_strings.SCANNER_DB_CTX_CHECK_ONLY_FOLDER)
            has_online = node.db_count > node.offline_count
            check_only_act.setEnabled(has_online)
            check_only_act.triggered.connect(
                lambda: self.check_only_folder_node(node)
            )

        if node.kind is not LibraryNodeKind.STANDALONE_ROOT:
            reveal_act = menu.addAction(ui_strings.SCANNER_DB_CTX_REVEAL)
            reveal_act.setEnabled(node.is_available and node.path is not None)
            reveal_act.triggered.connect(lambda: self.reveal_database_node(node))

        return menu if not menu.isEmpty() else None

    @Slot(QPoint)
    def _on_db_tree_context_menu(self, pos: QPoint) -> None:
        item = self._db_tree.itemAt(pos)
        if item is None:
            return
        menu = self._build_db_context_menu(item)
        if menu is not None:
            menu.exec(self._db_tree.viewport().mapToGlobal(pos))

    @Slot()
    def on_add_pklz_files(self) -> None:
        if self._catalog_service is None:
            return
        files, _ = QFileDialog.getOpenFileNames(
            self,
            ui_strings.SCANNER_DIALOG_ADD_PKLZ_TITLE,
            "",
            "PKLZ Fingerprint Databases (*.pklz);;All Files (*)",
        )
        if files:
            self._enqueue_or_start_catalog_sync(
                CatalogSyncMode.ADD_FILES, paths=tuple(Path(f) for f in files)
            )

    @Slot()
    def on_link_pklz_folder(self) -> None:
        if self._catalog_service is None:
            return
        folder = QFileDialog.getExistingDirectory(
            self, ui_strings.SCANNER_DIALOG_LINK_FOLDER_TITLE, ""
        )
        if folder:
            self._enqueue_or_start_catalog_sync(
                CatalogSyncMode.LINK_FOLDER, folder=Path(folder)
            )

    @Slot()
    def start_catalog_sync(self) -> None:
        if self._catalog_service is None:
            return
        self._enqueue_or_start_catalog_sync(CatalogSyncMode.SYNC_ALL)

    def _enqueue_or_start_catalog_sync(
        self,
        mode: CatalogSyncMode,
        paths: tuple[Path, ...] = (),
        folder: Path | None = None,
    ) -> None:
        if self._shutting_down or self._catalog_service is None:
            return
        if self._catalog_thread is not None:
            if mode != CatalogSyncMode.PROBE_AVAILABILITY:
                self._pending_catalog_ops.append((mode, paths, folder))
            return
        self._start_catalog_sync_worker(mode, paths=paths, folder=folder)

    def _start_catalog_sync_worker(
        self,
        mode: CatalogSyncMode,
        paths: tuple[Path, ...] = (),
        folder: Path | None = None,
    ) -> None:
        if self._shutting_down or self._catalog_service is None:
            return

        settings = self._settings_repo.load() if self._settings_repo else None
        builtin_dir = settings.paths.db_dir if settings else None

        self._active_catalog_sync_mode = mode
        if mode != CatalogSyncMode.PROBE_AVAILABILITY:
            initial_text = self._initial_catalog_sync_status(mode, folder)
            self._catalog_sync_status_snapshot = (initial_text, "", 0)
            self._apply_catalog_sync_snapshot()
        else:
            self._catalog_sync_status_snapshot = None

        self._catalog_thread = QThread(self)
        self._catalog_worker = CatalogSyncWorker(
            catalog_service=self._catalog_service,
            mode=mode,
            builtin_db_dir=builtin_dir,
            paths=paths,
            folder=folder,
        )
        attach_worker_lifecycle(
            self._catalog_thread,
            self._catalog_worker,
            start_slot=self._catalog_worker.run,
            on_teardown=self._on_catalog_sync_teardown,
        )
        self._catalog_worker.status_changed.connect(self._on_catalog_sync_status)
        self._catalog_worker.progress_updated.connect(self._on_catalog_sync_progress)
        self._catalog_worker.entry_indexed.connect(self._on_catalog_entry_indexed)
        self._catalog_worker.sync_completed.connect(self._on_catalog_sync_completed)
        self._catalog_worker.availability_probed.connect(
            self._on_catalog_availability_probed
        )
        self._catalog_worker.error_occurred.connect(self._on_catalog_sync_error)

        self._catalog_thread.start()

    @Slot(str)
    def _on_catalog_sync_status(self, message: str) -> None:
        if self._shutting_down or self._active_catalog_sync_mode in (
            None,
            CatalogSyncMode.PROBE_AVAILABILITY,
        ):
            return
        prev = self._catalog_sync_status_snapshot
        metric_text = prev[1] if prev is not None else ""
        value = prev[2] if prev is not None else 0
        self._catalog_sync_status_snapshot = (message, metric_text, value)
        self._apply_catalog_sync_snapshot()

    @Slot(int, int, str)
    def _on_catalog_sync_progress(
        self, current: int, total: int, filename: str
    ) -> None:
        if self._shutting_down or self._active_catalog_sync_mode in (
            None,
            CatalogSyncMode.PROBE_AVAILABILITY,
        ):
            return
        if total > 0:
            pct = max(0, min(100, int((current / total) * 100)))
            bare_name = extract_crossplatform_filename(filename) or filename
            status_text = ui_strings.CATALOG_INDEXING_ITEM_FMT.format(
                filename=bare_name
            )
            metric_text = ui_strings.CATALOG_PROGRESS_METRIC_FMT.format(
                current=current, total=total, percent=pct
            )
            self._catalog_sync_status_snapshot = (status_text, metric_text, pct)
            self._apply_catalog_sync_snapshot()

    @Slot(object)
    def _on_catalog_entry_indexed(self, entry: PklzCatalogEntry) -> None:
        if self._shutting_down:
            return
        self._db_availability_cache[entry.file_path] = True
        if self._active_catalog_sync_mode in (
            CatalogSyncMode.ADD_FILES,
            CatalogSyncMode.LINK_FOLDER,
        ):
            self._pending_auto_check_paths.add(entry.file_path)
        self.schedule_live_refresh()
        self.catalog_entry_indexed.emit(entry)

    @Slot(object)
    def _on_catalog_availability_probed(self, availability: dict[Path, bool]) -> None:
        if self._shutting_down:
            return
        self._capture_db_check_states()
        self._db_availability_cache.update(availability)
        self._render_database_tree()

    @Slot(object)
    def _on_catalog_sync_completed(self, result: LibrarySyncResult) -> None:
        if self._shutting_down:
            return
        self._db_availability_cache.update(result.availability_map)
        added_set = (
            set(result.added_paths)
            if self._active_catalog_sync_mode
            in (CatalogSyncMode.ADD_FILES, CatalogSyncMode.LINK_FOLDER)
            else None
        )
        self.reload_databases(auto_check_paths=added_set)
        self.catalog_updated.emit()

    @Slot(str)
    def _on_catalog_sync_error(self, err: str) -> None:
        if not self._shutting_down:
            self.log_requested.emit(f"[X] Library Error: {err}")

    @Slot()
    def _on_catalog_sync_teardown(self) -> None:
        sender = self.sender()
        if sender is not None and sender is not self._catalog_thread:
            if isinstance(sender, QThread):
                finalize_finished_qthread(sender)
            return

        thread = self._catalog_thread
        worker = self._catalog_worker
        was_mutation = self._active_catalog_sync_mode not in (
            None,
            CatalogSyncMode.PROBE_AVAILABILITY,
        )
        self._catalog_worker = None
        self._catalog_thread = None
        self._active_catalog_sync_mode = None
        self._catalog_sync_status_snapshot = None
        finalize_finished_qthread(thread, worker=worker)
        del worker

        if not self._shutting_down and self._live_refresh_dirty:
            self._flush_live_refresh()
        self._pending_auto_check_paths.clear()

        if not self._shutting_down and self._pending_catalog_ops:
            next_mode, next_paths, next_folder = self._pending_catalog_ops.pop(0)
            self._start_catalog_sync_worker(
                next_mode, paths=next_paths, folder=next_folder
            )
            return

        if was_mutation and self._worker_thread is None:
            self._hide_scan_status_strip()

    @Slot(QTreeWidgetItem, int)
    def _on_db_tree_item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        if column != 0:
            return
        node = item.data(0, _DB_NODE_META_ROLE)
        if not isinstance(node, LibraryTreeNode):
            return

        with QSignalBlocker(self._db_tree):
            if node.kind is LibraryNodeKind.ARCHIVE:
                if not node.is_available or node.entry is None:
                    item.setCheckState(0, Qt.CheckState.Unchecked)
                    return
                self._user_db_check_states[node.entry.file_path] = (
                    item.checkState(0) == Qt.CheckState.Checked
                )
                self._recompute_ancestors(item.parent())
            else:
                target_checked = item.checkState(0) == Qt.CheckState.Checked
                self._set_visible_online_descendants(item, target_checked)
                self._recompute_subtree_tristates(item)
                self._recompute_ancestors(item.parent())

        self._update_selected_db_summary()

    def _select_all_databases(self) -> None:
        """Check all visible online databases (scoped to active filter if any)."""
        with QSignalBlocker(self._db_tree):
            for idx in range(self._db_tree.topLevelItemCount()):
                root = self._db_tree.topLevelItem(idx)
                if root is None or root.isHidden():
                    continue
                self._set_visible_online_descendants(root, True)
                self._recompute_subtree_tristates(root)
        self._update_selected_db_summary()

    def _deselect_all_databases(self) -> None:
        """Uncheck all visible online databases (scoped to active filter, preserving hidden checks)."""
        with QSignalBlocker(self._db_tree):
            for idx in range(self._db_tree.topLevelItemCount()):
                root = self._db_tree.topLevelItem(idx)
                if root is None or root.isHidden():
                    continue
                self._set_visible_online_descendants(root, False)
                self._recompute_subtree_tristates(root)
        self._update_selected_db_summary()

    def _update_selected_db_summary(self) -> None:
        selected_paths = set(self.get_selected_database_paths())
        selected_count = len(selected_paths)
        total_tracks = sum(
            e.track_count for e in self._catalog_entries if e.file_path in selected_paths
        )
        self._selected_dbs_summary_label.setText(
            f"Selected: {selected_count} databases ({total_tracks:,} tracks)"
        )

    def get_selected_database_paths(self) -> list[Path]:
        """Collect all checked online .pklz file paths (including those hidden by active filter)."""
        return [
            e.file_path
            for e in self._catalog_entries
            if self._db_availability_cache.get(e.file_path, True)
            and self._user_db_check_states.get(e.file_path, True)
        ]

    # --------------------------------------------------------------------------
    # Report Export (Modal Save As vs Non-Modal Programmatic API)
    # --------------------------------------------------------------------------

    def _prompt_and_export_report(
        self, format_type: str = REPORT_FORMAT_JSON
    ) -> Path | None:
        """Open native Save As dialog defaulting to output_dir, then export report."""
        settings = self._settings_repo.load() if self._settings_repo else None
        output_dir = settings.paths.output_dir if settings else Path("output")
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        ext_map = {
            REPORT_FORMAT_CSV: ("csv", "CSV Report (*.csv);;All Files (*)"),
            REPORT_FORMAT_JSON: ("json", "JSON Report (*.json);;All Files (*)"),
            REPORT_FORMAT_MD: ("md", "Markdown Report (*.md);;All Files (*)"),
        }
        ext, file_filter = ext_map.get(format_type, ("json", "All Files (*)"))
        suggested = str(output_dir / f"asterismo_report_{timestamp}.{ext}")

        chosen, _ = QFileDialog.getSaveFileName(
            self,
            ui_strings.SCANNER_DIALOG_EXPORT_TITLE,
            suggested,
            file_filter,
        )
        if not chosen:
            return None
        return self.export_report(format_type=format_type, target_path=Path(chosen))

    @Slot(str)
    def export_report(
        self,
        format_type: str = REPORT_FORMAT_JSON,
        target_path: Path | None = None,
    ) -> Path | None:
        """Export candidate match hits into a structured audit report (non-modal)."""
        settings = self._settings_repo.load() if self._settings_repo else None
        output_dir = settings.paths.output_dir if settings else Path("output")

        records: list[tuple[ScanCandidateRecord, ScanMatchRecord]] = []
        for cand in self._candidates:
            if cand.id:
                for match in self._candidate_repo.get_matches_for_candidate(cand.id):
                    records.append((cand, match))

        try:
            out_file = ReportExporterService.export_report(
                records=records,
                output_dir=output_dir,
                format_type=format_type,
                target_path=target_path,
            )
            msg = (
                f"[+] Exported {len(records)} match record(s) to "
                f"{out_file.name} ({format_type.upper()})"
            )
            self.log_requested.emit(msg)
            return out_file
        except Exception as exc:
            err = f"Failed to export report ({format_type}): {exc}"
            logger.exception(err)
            self.log_requested.emit(f"[!] {err}")
            return None

    # --------------------------------------------------------------------------
    # Candidate Selection & Match Inspector
    # --------------------------------------------------------------------------

    def _select_all_candidates(self) -> None:
        for row in range(self._cand_table.rowCount()):
            item = self._cand_table.item(row, 0)
            if item:
                item.setCheckState(Qt.CheckState.Checked)

    def _select_unscanned_candidates(self) -> None:
        for row in range(self._cand_table.rowCount()):
            status_item = self._cand_table.item(row, 1)
            cb_item = self._cand_table.item(row, 0)
            if status_item and cb_item:
                if status_item.text() == "PENDING":
                    cb_item.setCheckState(Qt.CheckState.Checked)
                else:
                    cb_item.setCheckState(Qt.CheckState.Unchecked)

    def get_selected_candidates(self) -> list[ScanCandidateRecord]:
        """Return list of candidate records checked in the table."""
        selected_ids: set[int] = set()
        for row in range(self._cand_table.rowCount()):
            cb_item = self._cand_table.item(row, 0)
            if cb_item and cb_item.checkState() == Qt.CheckState.Checked:
                cand_id = cb_item.data(Qt.ItemDataRole.UserRole)
                if cand_id:
                    selected_ids.add(int(cand_id))
        return [c for c in self._candidates if c.id in selected_ids]

    @Slot()
    def _on_candidate_selected(self) -> None:
        """Display match records for the currently selected candidate."""
        sel_model = self._cand_table.selectionModel()
        selected_rows = sel_model.selectedRows() if sel_model is not None else []
        if not selected_rows:
            self._matches_table.setRowCount(0)
            self._matches_title.setText(ui_strings.SCANNER_SECTION_MATCHES)
            return

        row = selected_rows[0].row()
        cb_item = self._cand_table.item(row, 0)
        cand_id = cb_item.data(Qt.ItemDataRole.UserRole) if cb_item else None
        if not cand_id:
            return

        cand = next((c for c in self._candidates if c.id == cand_id), None)
        if cand is None:
            return

        pal = get_palette(self._theme)
        matches = self._candidate_repo.get_matches_for_candidate(cand_id)
        self._matches_title.setText(
            f"Detected Hits for '{cand.file_name}' ({len(matches)} matches):"
        )
        self._matches_table.setRowCount(0)

        for m in matches:
            m_row = self._matches_table.rowCount()
            self._matches_table.insertRow(m_row)

            engine_str = (m.engine or ENGINE_NAME_AUDFPRINT).upper()
            engine_item = QTableWidgetItem(engine_str)
            if engine_str == "AUDFPRINT":
                engine_item.setForeground(QColor(pal.accent))
            elif engine_str == "SHAZAM":
                engine_item.setForeground(QColor(pal.status_ok_text))
            elif engine_str == "ACOUSTID":
                engine_item.setForeground(QColor(pal.status_missing_text))
            else:
                engine_item.setForeground(QColor(pal.text_primary))
            self._matches_table.setItem(m_row, 0, engine_item)

            clean_track = extract_crossplatform_filename(m.matched_track)
            track_item = QTableWidgetItem(clean_track)
            track_item.setToolTip(m.matched_track)
            self._matches_table.setItem(m_row, 1, track_item)

            self._matches_table.setItem(m_row, 2, QTableWidgetItem(m.matched_database))

            details_text = (
                f"{m.aligned_hashes} hashes"
                if m.engine == ENGINE_NAME_AUDFPRINT
                else (m.details_json or "-")
            )
            self._matches_table.setItem(m_row, 3, QTableWidgetItem(details_text))

            offset_text = (
                f"{m.offset_seconds:.2f}" if m.offset_seconds is not None else "-"
            )
            self._matches_table.setItem(m_row, 4, QTableWidgetItem(offset_text))

            self._matches_table.setItem(
                m_row, 5, QTableWidgetItem(f"{m.confidence:.1%}")
            )

    # --------------------------------------------------------------------------
    # Scan Orchestration & Bounded 3-Worker Shutdown
    # --------------------------------------------------------------------------

    @Slot()
    def start_scan(self) -> None:
        """Initiate background acoustic matching worker across configured engines."""
        if self._worker_thread is not None:
            return

        selected_candidates = self.get_selected_candidates()
        if not selected_candidates:
            self._status_label.setText("No candidates selected.")
            self.log_requested.emit(
                "[!] Scan aborted: No candidate audio tracks selected."
            )
            return

        enabled_engines = self.get_enabled_engines()
        if not enabled_engines:
            self._status_label.setText("No recognition engines selected.")
            self.log_requested.emit(
                "[!] Scan aborted: At least one recognition engine must be enabled."
            )
            return

        selected_dbs = self.get_selected_database_paths()
        if ENGINE_NAME_AUDFPRINT in enabled_engines and not selected_dbs:
            self._status_label.setText(
                "No target databases selected for Local matching."
            )
            self.log_requested.emit(
                "[!] Scan aborted: At least one target .pklz database must be selected when Local engine is enabled."
            )
            return

        if (
            self.get_scan_mode() == ScanMode.LONG
            and not self._cb_allow_cloud_long_scan.isChecked()
            and ENGINE_NAME_AUDFPRINT not in enabled_engines
        ):
            self._status_label.setText(
                "Long Scan omitted: Cloud permutations permission is not enabled."
            )
            self.log_requested.emit(
                "[!] Long Scan omitted: Cloud permutations permission is not enabled."
            )
            return

        scan_mode = self.get_scan_mode()
        settings = self._settings_repo.load() if self._settings_repo else None
        semitones = settings.long_scan_semitones if settings else None
        speed_drifts = settings.long_scan_speed_drifts if settings else None

        options = MatchOptions(
            target_databases=tuple(selected_dbs),
            stop_on_first_match=self._cb_early_stop.isChecked(),
            min_aligned_hashes=LOCAL_MATCH_MIN_HASH_THRESHOLD,
            early_stop_threshold=LOCAL_MATCH_EARLY_STOP_THRESHOLD,
            enabled_engines=enabled_engines,
            scan_mode=scan_mode,
            allow_cloud_long_scan=self._cb_allow_cloud_long_scan.isChecked(),
            semitone_steps=semitones or (-2.0, -1.0, -0.5, 0.5, 1.0, 2.0),
            speed_drift_steps=speed_drifts or (-4.0, -2.0, 2.0, 4.167),
        )

        self._btn_start_scan.setEnabled(False)
        self._btn_cancel_scan.setEnabled(True)
        self._set_scan_status_text(
            ui_strings.SCANNER_STATUS_STARTING_FMT.format(total=len(selected_candidates))
        )
        self._progress_metric_label.setText(
            ui_strings.SCANNER_PROGRESS_PCT_FMT.format(percent=0)
        )
        self._scan_status_bar.setVisible(True)
        self._progress_bar.setValue(0)
        self._progress_bar.setVisible(True)

        matcher_to_use = self._get_active_matcher_service()

        webhook_service = None
        if self._secrets_store:
            secrets = self._secrets_store.load()
            if (
                secrets
                and secrets.discord_webhook_url
                and secrets.discord_webhook_url.strip()
            ):
                webhook_service = DiscordWebhookService(
                    secrets.discord_webhook_url.strip()
                )

        self._worker_thread = QThread(self)
        self._worker = MatcherWorker(
            matcher_service=matcher_to_use,
            candidates=selected_candidates,
            target_databases=selected_dbs,
            options=options,
            webhook_service=webhook_service,
        )
        attach_worker_lifecycle(
            self._worker_thread,
            self._worker,
            start_slot=self._worker.run,
            on_teardown=self._on_worker_teardown,
        )
        self._worker.status_changed.connect(self._on_worker_status_changed)
        self._worker.step_progress.connect(self._on_step_progress)
        self._worker.progress_updated.connect(self._on_worker_progress)
        self._worker.variation_progress.connect(self._on_variation_progress)
        self._worker.log_emitted.connect(self.log_requested)
        self._worker.candidate_completed.connect(self._on_candidate_completed)
        self._worker.scan_completed.connect(self._on_scan_completed)

        self._worker_thread.start()

    @Slot()
    def cancel_scan(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            self._set_scan_status_text(ui_strings.SCANNER_STATUS_CANCELLING)

    def request_cancel(self) -> None:
        """Request cooperative cancellation of scan, candidate, and catalog workers."""
        self._shutting_down = True
        self._live_refresh_timer.stop()
        self._live_refresh_dirty = False
        self._pending_auto_check_paths.clear()
        self._pending_ingest_paths.clear()
        self._pending_catalog_ops.clear()
        if self._worker is not None and is_thread_running(self._worker_thread):
            self._worker.cancel()
        if self._cand_worker is not None and is_thread_running(self._cand_thread):
            self._cand_worker.cancel()
        if self._catalog_worker is not None and is_thread_running(self._catalog_thread):
            self._catalog_worker.cancel()

    def shutdown_worker(self, timeout_ms: int = WORKER_SHUTDOWN_TIMEOUT_MS) -> bool:
        """Stop all 3 Scanner worker threads within the shared timeout budget."""
        self.request_cancel()
        deadline = time.monotonic() + max(0, int(timeout_ms)) / 1000.0

        # 1. MatcherWorker
        thread = self._worker_thread
        worker = self._worker

        def _disconnect_scan() -> None:
            if worker is not None:
                for sig, slot in (
                    (worker.status_changed, self._on_worker_status_changed),
                    (worker.step_progress, self._on_step_progress),
                    (worker.progress_updated, self._on_worker_progress),
                    (worker.variation_progress, self._on_variation_progress),
                    (worker.log_emitted, self.log_requested),
                    (worker.candidate_completed, self._on_candidate_completed),
                    (worker.scan_completed, self._on_scan_completed),
                ):
                    try:
                        sig.disconnect(slot)
                    except RuntimeError:
                        pass
            if thread is not None:
                try:
                    thread.finished.disconnect(self._on_worker_teardown)
                except RuntimeError:
                    pass

        rem_ms = max(0, int((deadline - time.monotonic()) * 1000.0))
        stopped_scan = shutdown_qthread(
            thread,
            worker,
            timeout_ms=rem_ms,
            disconnect_signals=_disconnect_scan,
        )
        self._worker = None
        self._worker_thread = None
        self._scan_status_bar.setVisible(False)
        self._progress_bar.setVisible(False)
        self._progress_metric_label.clear()

        # 2. CandidateVerifyWorker / CandidateIngestWorker
        cand_thread = self._cand_thread
        cand_worker = self._cand_worker

        def _disconnect_cand() -> None:
            if cand_worker is not None:
                for sig_name, slot in (
                    ("status_changed", self._on_cand_worker_status),
                    ("ingestion_completed", self._on_ingestion_completed),
                    ("verification_completed", self._on_verification_completed),
                    ("error_occurred", self._on_cand_worker_error),
                ):
                    sig = getattr(cand_worker, sig_name, None)
                    if sig is not None:
                        try:
                            sig.disconnect(slot)
                        except RuntimeError:
                            pass
            if cand_thread is not None:
                try:
                    cand_thread.finished.disconnect(self._on_cand_worker_teardown)
                except RuntimeError:
                    pass

        rem_ms = max(0, int((deadline - time.monotonic()) * 1000.0))
        stopped_cand = shutdown_qthread(
            cand_thread,
            cand_worker,
            timeout_ms=rem_ms,
            disconnect_signals=_disconnect_cand,
        )
        self._cand_worker = None
        self._cand_thread = None

        # 3. CatalogSyncWorker
        cat_thread = self._catalog_thread
        cat_worker = self._catalog_worker

        def _disconnect_cat() -> None:
            if cat_worker is not None:
                for sig, slot in (
                    (cat_worker.status_changed, self._on_catalog_sync_status),
                    (cat_worker.progress_updated, self._on_catalog_sync_progress),
                    (cat_worker.entry_indexed, self._on_catalog_entry_indexed),
                    (cat_worker.sync_completed, self._on_catalog_sync_completed),
                    (cat_worker.availability_probed, self._on_catalog_availability_probed),
                    (cat_worker.error_occurred, self._on_catalog_sync_error),
                ):
                    try:
                        sig.disconnect(slot)
                    except RuntimeError:
                        pass
            if cat_thread is not None:
                try:
                    cat_thread.finished.disconnect(self._on_catalog_sync_teardown)
                except RuntimeError:
                    pass

        rem_ms = max(0, int((deadline - time.monotonic()) * 1000.0))
        stopped_cat = shutdown_qthread(
            cat_thread,
            cat_worker,
            timeout_ms=rem_ms,
            disconnect_signals=_disconnect_cat,
        )
        self._catalog_worker = None
        self._catalog_thread = None
        self._active_catalog_sync_mode = None
        self._catalog_sync_status_snapshot = None
        self._hide_scan_status_strip()

        return stopped_scan and stopped_cand and stopped_cat

    @Slot(str)
    def _on_worker_status_changed(self, text: str) -> None:
        self._set_scan_status_text(text)

    @Slot(object)
    def _on_step_progress(self, update: object) -> None:
        if not isinstance(update, ScanProgressUpdate):
            return
        status_text, metric_text = format_scan_progress_status(update)
        self._set_scan_status_text(status_text)
        self._progress_metric_label.setText(metric_text)
        self._progress_bar.setValue(max(self._progress_bar.value(), update.percent))

    @Slot(str, str)
    def _on_variation_progress(self, filename: str, variation_label: str) -> None:
        self._set_scan_status_text(
            ui_strings.SCANNER_STATUS_VARIATION_FMT.format(
                candidate=filename,
                variation=variation_label,
            )
        )

    @Slot(int, int, str)
    def _on_worker_progress(self, current: int, total: int, filename: str) -> None:
        if total > 0:
            pct = max(0, min(100, int((current / total) * 100)))
            self._progress_bar.setValue(max(self._progress_bar.value(), pct))
            if not self._progress_metric_label.text():
                self._progress_metric_label.setText(
                    ui_strings.SCANNER_PROGRESS_PCT_FMT.format(percent=pct)
                )

    @Slot(object)
    def _on_candidate_completed(self, result: object) -> None:
        self.refresh_candidates_from_db()

    @Slot(list)
    def _on_scan_completed(self, results: list) -> None:
        self.refresh_candidates_from_db()
        self._set_scan_status_text(
            ui_strings.SCANNER_STATUS_FINISHED_FMT.format(count=len(results))
        )

    @Slot()
    def _on_worker_teardown(self) -> None:
        sender = self.sender()
        if sender is not None and sender is not self._worker_thread:
            if isinstance(sender, QThread):
                finalize_finished_qthread(sender)
            return

        thread = self._worker_thread
        worker = self._worker
        self._worker = None
        self._worker_thread = None
        finalize_finished_qthread(thread, worker=worker)
        del worker
        self._btn_start_scan.setEnabled(True)
        self._btn_cancel_scan.setEnabled(False)
        if not self._shutting_down and self._has_active_catalog_sync_mutation():
            self._apply_catalog_sync_snapshot()
        else:
            self._hide_scan_status_strip()
        self.refresh_credential_status()
