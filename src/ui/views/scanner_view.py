"""Multi-Engine Scanner View for candidate selection, target database filtering, and local acoustic identification."""
from __future__ import annotations

import logging
from pathlib import Path
import time
from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QThread, Signal, Slot
from PySide6.QtGui import QColor, QKeyEvent
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.core.config.constants import (
    ENGINE_NAME_ACOUSTID,
    ENGINE_NAME_AUDIOTAG,
    ENGINE_NAME_AUDFPRINT,
    ENGINE_NAME_SHAZAM,
    LOCAL_MATCH_EARLY_STOP_THRESHOLD,
    LOCAL_MATCH_MIN_HASH_THRESHOLD,
    REPORT_FORMAT_CSV,
    REPORT_FORMAT_JSON,
    REPORT_FORMAT_MD,
)
from src.core.config.models import (
    MatchOptions,
    PklzCatalogEntry,
    ScanCandidateRecord,
    ScanCandidateStatus,
    ScanMatchRecord,
    ScanMode,
)
from src.core.config.secrets_store import SecretsStore
from src.core.database.candidate_repository import CandidateRepository
from src.core.database.catalog_repository import CatalogRepository
from src.core.database.settings_repository import SettingsRepository
from src.core.matcher.adapters.acoustid_adapter import AcoustIDAdapter
from src.core.matcher.adapters.audiotag_adapter import AudioTagAdapter
from src.core.matcher.adapters.base import RecognitionEngine
from src.core.matcher.adapters.shazam_adapter import ShazamAdapter
from src.core.matcher.candidate_reconciler import CandidateReconciler
from src.core.matcher.local_matcher import LocalMatcherService
from src.core.matcher.multi_matcher import MultiEngineMatcherService
from src.core.notifications import DiscordWebhookService, ReportExporterService
from src.core.process.binary_locator import BinaryLocator
from src.core.process.env_utils import extract_crossplatform_filename
from src.core.process.runner import SilentProcessRunner
from src.core.config.constants import WORKER_SHUTDOWN_TIMEOUT_MS
from src.ui.theme import (
    CARD_BORDER_RADIUS,
    FONT_SIZE_BODY,
    FONT_SIZE_HEADER,
    FONT_SIZE_SMALL,
    FONT_SIZE_SUBHEADER,
    FONT_SIZE_TITLE,
    LAYOUT_MARGIN_SMALL,
    LAYOUT_MARGIN_STD,
    LAYOUT_SPACING_SMALL,
    LAYOUT_SPACING_STD,
)
from src.ui import strings as ui_strings
from src.ui.workers.candidate_worker import CandidateReconcileWorker
from src.ui.workers.lifecycle import (
    finalize_finished_qthread,
    is_thread_running,
    shutdown_qthread,
)
from src.ui.workers.matcher_worker import LocalMatcherWorker, MatcherWorker

logger = logging.getLogger(__name__)


def _format_duration(seconds: float | None) -> str:
    """Format duration in seconds to MM:SS representation."""
    if seconds is None or seconds <= 0:
        return "--:--"
    m, s = divmod(int(round(seconds)), 60)
    return f"{m:02d}:{s:02d}"


class ScannerView(QWidget):
    """View managing candidate audio selection, target database filtering, and multi-engine identification scans (US-3.2, US-4.2)."""

    log_requested = Signal(str)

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
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._candidate_repo = candidate_repo
        self._catalog_repo = catalog_repo
        self._matcher_service = matcher_service
        self._reconciler = reconciler
        self._settings_repo = settings_repo
        self._secrets_store = secrets_store
        self._process_runner = process_runner
        self._binary_locator = binary_locator
        self._multi_matcher: MultiEngineMatcherService | None = (
            matcher_service if isinstance(
                matcher_service, MultiEngineMatcherService) else None
        )

        self._candidates: list[ScanCandidateRecord] = []
        self._match_counts: dict[int, int] = {}
        self._catalog_entries: list[PklzCatalogEntry] = []
        self._worker_thread: QThread | None = None
        self._worker: MatcherWorker | None = None
        self._reconcile_thread: QThread | None = None
        self._reconcile_worker: CandidateReconcileWorker | None = None
        self._shutting_down: bool = False

        self._init_ui()
        settings = self._settings_repo.load() if self._settings_repo else None
        if settings:
            self.set_scan_mode(settings.scan_mode)
            self._cb_allow_cloud_long_scan.setChecked(settings.allow_cloud_long_scan)
        self.reload_databases()
        self.refresh_candidates_from_db()
        self.start_candidate_reconciliation()
        self.refresh_credential_status()

    def showEvent(self, event: QEvent) -> None:
        """Refresh credential badges whenever the view becomes visible."""
        super().showEvent(event)
        self.refresh_credential_status()

    def _init_ui(self) -> None:
        """Construct clean desktop workbench layout for Multi-Engine Scanner."""
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # 1. Top Action Bar & Progressive-Disclosure Advanced Drawer
        self._init_header(root_layout)
        self._init_controls_card(root_layout)

        # Slim non-intrusive progress bar directly beneath topbar/drawer
        self._progress_bar = QProgressBar(self)
        self._progress_bar.setVisible(False)
        self._progress_bar.setFixedHeight(4)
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

        self._btn_select_all_cand = QPushButton(ui_strings.SCANNER_BTN_SELECT_ALL, left_widget)
        self._btn_select_all_cand.setProperty("class", "ghost")
        self._btn_select_all_cand.clicked.connect(self._select_all_candidates)
        cand_header_row.addWidget(self._btn_select_all_cand)

        self._btn_select_unscanned = QPushButton(
            ui_strings.SCANNER_BTN_SELECT_UNSCANNED, left_widget
        )
        self._btn_select_unscanned.setProperty("class", "ghost")
        self._btn_select_unscanned.clicked.connect(self._select_unscanned_candidates)
        cand_header_row.addWidget(self._btn_select_unscanned)

        self._btn_refresh_cand = QPushButton(
            ui_strings.SCANNER_BTN_REFRESH_FILES, left_widget
        )
        self._btn_refresh_cand.setProperty("class", "ghost")
        self._btn_refresh_cand.clicked.connect(self.start_candidate_reconciliation)
        cand_header_row.addWidget(self._btn_refresh_cand)

        self._btn_purge_missing = QPushButton(
            ui_strings.SCANNER_BTN_PURGE_MISSING, left_widget
        )
        self._btn_purge_missing.setProperty("class", "ghost")
        self._btn_purge_missing.clicked.connect(self.purge_missing_candidates)
        cand_header_row.addWidget(self._btn_purge_missing)
        left_layout.addLayout(cand_header_row)

        self._cand_filter_combo = QLineEdit(left_widget)
        self._cand_filter_combo.setPlaceholderText("Filter candidate tracks...")
        self._cand_filter_combo.setClearButtonEnabled(True)
        self._cand_filter_combo.textChanged.connect(self._apply_candidate_filter)
        left_layout.addWidget(self._cand_filter_combo)

        self._cand_table = QTableWidget(0, 7, left_widget)
        self._cand_table.setHorizontalHeaderLabels(
            ["Target", "Status", "Filename", "Duration", "Quick", "Long", "Matches"]
        )
        self._cand_table.verticalHeader().setVisible(False)
        self._cand_table.verticalHeader().setDefaultSectionSize(32)
        self._cand_table.setShowGrid(False)
        self._cand_table.setAlternatingRowColors(True)
        self._cand_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self._cand_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self._cand_table.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu
        )
        self._cand_table.customContextMenuRequested.connect(
            self._show_cand_context_menu
        )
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
        left_layout.addWidget(self._cand_table, 1)

        main_splitter.addWidget(left_widget)

        # Right Pane: Vertical Split (Match Evidence Inspector + Target .pklz Databases)
        right_splitter = QSplitter(Qt.Orientation.Vertical, main_splitter)
        right_splitter.setChildrenCollapsible(False)

        # Top-Right: Match Evidence Inspector
        matches_widget = QWidget(right_splitter)
        matches_layout = QVBoxLayout(matches_widget)
        matches_layout.setContentsMargins(LAYOUT_MARGIN_SMALL, 0, 0, LAYOUT_MARGIN_SMALL)
        matches_layout.setSpacing(LAYOUT_SPACING_SMALL)

        self._matches_title = QLabel(
            ui_strings.SCANNER_SECTION_MATCHES, matches_widget
        )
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
        self._matches_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self._matches_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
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

        self._btn_select_all_dbs = QPushButton(ui_strings.SCANNER_BTN_DB_ALL, db_widget)
        self._btn_select_all_dbs.setProperty("class", "ghost")
        self._btn_select_all_dbs.clicked.connect(self._select_all_databases)
        db_header_row.addWidget(self._btn_select_all_dbs)

        self._btn_deselect_all_dbs = QPushButton(
            ui_strings.SCANNER_BTN_DB_NONE, db_widget
        )
        self._btn_deselect_all_dbs.setProperty("class", "ghost")
        self._btn_deselect_all_dbs.clicked.connect(self._deselect_all_databases)
        db_header_row.addWidget(self._btn_deselect_all_dbs)

        self._btn_refresh_dbs = QPushButton(ui_strings.SCANNER_BTN_DB_REFRESH, db_widget)
        self._btn_refresh_dbs.setProperty("class", "ghost")
        self._btn_refresh_dbs.clicked.connect(self.reload_databases)
        db_header_row.addWidget(self._btn_refresh_dbs)
        db_layout.addLayout(db_header_row)

        self._db_tree = QTreeWidget(db_widget)
        self._db_tree.setHeaderLabels(["Database / Collection", "Tracks"])
        self._db_tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self._db_tree.header().setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents
        )
        self._db_tree.itemChanged.connect(self._on_db_tree_item_changed)
        db_layout.addWidget(self._db_tree, 1)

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

    def _init_header(self, parent_layout: QVBoxLayout) -> None:
        """Build the 56px top action bar with segmented scan mode and primary CTA."""
        topbar = QFrame(self)
        topbar.setProperty("class", "topbar")
        top_layout = QHBoxLayout(topbar)
        top_layout.setContentsMargins(LAYOUT_MARGIN_STD, 10, LAYOUT_MARGIN_STD, 10)
        top_layout.setSpacing(LAYOUT_SPACING_STD)

        # Title + live status subtitle
        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(1)

        title = QLabel(ui_strings.SCANNER_TITLE, topbar)
        title.setProperty("class", "title")
        title_col.addWidget(title)

        self._status_label = QLabel("Scanner ready", topbar)
        self._status_label.setProperty("class", "muted")
        title_col.addWidget(self._status_label)
        top_layout.addLayout(title_col)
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
        self._btn_advanced_toggle = QPushButton(
            ui_strings.SCANNER_BTN_ADVANCED, topbar
        )
        self._btn_advanced_toggle.setProperty("class", "ghost")
        self._btn_advanced_toggle.setCheckable(True)
        self._btn_advanced_toggle.setChecked(False)
        self._btn_advanced_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        top_layout.addWidget(self._btn_advanced_toggle)

        # Export Report menu
        self._btn_export_menu = QPushButton(ui_strings.SCANNER_BTN_EXPORT, topbar)
        export_menu = QMenu(self._btn_export_menu)
        action_csv = export_menu.addAction("Export as CSV (.csv)")
        action_json = export_menu.addAction("Export as JSON (.json)")
        action_md = export_menu.addAction("Export as Markdown (.md)")
        action_csv.triggered.connect(lambda: self.export_report(REPORT_FORMAT_CSV))
        action_json.triggered.connect(lambda: self.export_report(REPORT_FORMAT_JSON))
        action_md.triggered.connect(lambda: self.export_report(REPORT_FORMAT_MD))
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
        self._advanced_drawer = QFrame(self)
        self._advanced_drawer.setProperty("class", "drawer")
        self._advanced_drawer.setVisible(False)
        self._btn_advanced_toggle.toggled.connect(self._advanced_drawer.setVisible)

        layout = QVBoxLayout(self._advanced_drawer)
        layout.setContentsMargins(LAYOUT_MARGIN_STD, 10, LAYOUT_MARGIN_STD, 10)
        layout.setSpacing(LAYOUT_SPACING_SMALL)

        # Row 1: Active Engines
        engines_row = QHBoxLayout()
        engines_row.setSpacing(LAYOUT_SPACING_STD)
        engines_label = QLabel(
            ui_strings.SCANNER_ADVANCED_ENGINES_LABEL, self._advanced_drawer
        )
        engines_label.setProperty("class", "section-label")
        engines_row.addWidget(engines_label)

        self._cb_engine_local = QCheckBox(
            ui_strings.SCANNER_CB_LOCAL, self._advanced_drawer
        )
        self._cb_engine_local.setChecked(True)
        engines_row.addWidget(self._cb_engine_local)

        self._cb_engine_shazam = QCheckBox(
            ui_strings.SCANNER_CB_SHAZAM, self._advanced_drawer
        )
        self._cb_engine_shazam.setChecked(True)
        engines_row.addWidget(self._cb_engine_shazam)

        self._cb_engine_acoustid = QCheckBox(
            ui_strings.SCANNER_CB_ACOUSTID, self._advanced_drawer
        )
        engines_row.addWidget(self._cb_engine_acoustid)
        self._badge_acoustid = QLabel(self._advanced_drawer)
        engines_row.addWidget(self._badge_acoustid)

        self._cb_engine_audiotag = QCheckBox(
            ui_strings.SCANNER_CB_AUDIOTAG, self._advanced_drawer
        )
        engines_row.addWidget(self._cb_engine_audiotag)
        self._badge_audiotag = QLabel(self._advanced_drawer)
        engines_row.addWidget(self._badge_audiotag)

        engines_row.addStretch(1)
        layout.addLayout(engines_row)

        # Row 2: Scan Guardrails
        guard_row = QHBoxLayout()
        guard_row.setSpacing(LAYOUT_SPACING_STD)
        guard_label = QLabel(
            ui_strings.SCANNER_ADVANCED_BEHAVIOR_LABEL, self._advanced_drawer
        )
        guard_label.setProperty("class", "section-label")
        guard_row.addWidget(guard_label)

        self._cb_early_stop = QCheckBox(
            ui_strings.SCANNER_CB_EARLY_STOP, self._advanced_drawer
        )
        self._cb_early_stop.setChecked(True)
        guard_row.addWidget(self._cb_early_stop)

        self._cb_allow_cloud_long_scan = QCheckBox(
            ui_strings.SCANNER_CB_ALLOW_CLOUD_LONG, self._advanced_drawer
        )
        self._cb_allow_cloud_long_scan.setChecked(False)
        self._cb_allow_cloud_long_scan.clicked.connect(
            self._on_cloud_long_scan_clicked
        )
        guard_row.addWidget(self._cb_allow_cloud_long_scan)

        guard_row.addStretch(1)
        layout.addLayout(guard_row)

        parent_layout.addWidget(self._advanced_drawer)

    @staticmethod
    def _set_pill_class(label: QLabel, pill_class: str) -> None:
        label.setStyleSheet("")
        label.setProperty("class", pill_class)
        label.style().unpolish(label)
        label.style().polish(label)

    def refresh_credential_status(self) -> None:
        """Inspect secrets and update engine checkboxes and status badges."""
        secrets = self._secrets_store.load() if self._secrets_store else None

        # AcoustID
        has_acoustid = bool(
            secrets and secrets.acoustid_api_key and secrets.acoustid_api_key.strip())
        if has_acoustid:
            self._badge_acoustid.setText("Configured")
            self._set_pill_class(self._badge_acoustid, "pill-ok")
            if not self._cb_engine_acoustid.isEnabled():
                self._cb_engine_acoustid.setEnabled(True)
                self._cb_engine_acoustid.setChecked(True)
            self._cb_engine_acoustid.setToolTip(
                "AcoustID fingerprint lookup enabled.")
        else:
            self._badge_acoustid.setText("Key Missing")
            self._set_pill_class(self._badge_acoustid, "pill-warn")
            self._cb_engine_acoustid.setEnabled(False)
            self._cb_engine_acoustid.setChecked(False)
            self._cb_engine_acoustid.setToolTip(
                "AcoustID API key not configured in Settings.")

        # AudioTag
        is_exhausted = False
        if self._multi_matcher:
            for adapter in self._multi_matcher.cloud_adapters:
                if getattr(adapter, "engine_name", None) == ENGINE_NAME_AUDIOTAG:
                    is_exhausted = bool(getattr(adapter, "is_quota_exhausted", False))
                    break

        has_audiotag = bool(
            secrets and secrets.audiotag_api_key and secrets.audiotag_api_key.strip())
        if is_exhausted:
            self._badge_audiotag.setText("Quota Exhausted")
            self._set_pill_class(self._badge_audiotag, "pill-error")
            self._cb_engine_audiotag.setEnabled(False)
            self._cb_engine_audiotag.setChecked(False)
            self._cb_engine_audiotag.setToolTip(
                "AudioTag API credit balance exhausted.")
        elif has_audiotag:
            self._badge_audiotag.setText("Configured")
            self._set_pill_class(self._badge_audiotag, "pill-ok")
            if not self._cb_engine_audiotag.isEnabled():
                self._cb_engine_audiotag.setEnabled(True)
                self._cb_engine_audiotag.setChecked(True)
            self._cb_engine_audiotag.setToolTip(
                "AudioTag cloud recognition enabled.")
        else:
            self._badge_audiotag.setText("Key Missing")
            self._set_pill_class(self._badge_audiotag, "pill-warn")
            self._cb_engine_audiotag.setEnabled(False)
            self._cb_engine_audiotag.setChecked(False)
            self._cb_engine_audiotag.setToolTip(
                "AudioTag API key not configured in Settings.")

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
        """Set the active scan mode radio button."""
        if mode == ScanMode.LONG:
            self._radio_long_scan.setChecked(True)
        elif mode == ScanMode.BOTH:
            self._radio_both_scan.setChecked(True)
        else:
            self._radio_quick_scan.setChecked(True)

    @Slot()
    def _on_cloud_long_scan_clicked(self) -> None:
        """Handle user toggling of cloud engines in Long Scan mode with confirmation warning."""
        if self._cb_allow_cloud_long_scan.isChecked():
            confirmed = self._confirm_cloud_long_scan()
            if not confirmed:
                self._cb_allow_cloud_long_scan.setChecked(False)

    def _confirm_cloud_long_scan(self) -> bool:
        """Display a confirmation warning dialog about cloud rate limits and quota costs."""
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

    def _get_active_matcher_service(self) -> MultiEngineMatcherService | LocalMatcherService:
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

    # ------------------- Data Loading & Population -------------------

    @Slot()
    def reload_databases(self) -> None:
        """Query SQLite pklz_catalog and populate the lightweight database selection tree."""
        self._catalog_entries = self._catalog_repo.list_entries()
        self._db_tree.blockSignals(True)
        self._db_tree.clear()

        groups: dict[str, list[PklzCatalogEntry]] = {}
        for entry in self._catalog_entries:
            groups.setdefault(entry.prefix_label, []).append(entry)

        for prefix, entries in sorted(groups.items()):
            valid_tracks = sum(
                e.track_count for e in entries if e.file_path.is_file())
            parent_item = QTreeWidgetItem([prefix, f"{valid_tracks:,} tracks"])
            parent_item.setFlags(parent_item.flags(
            ) | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsAutoTristate)
            parent_item.setCheckState(0, Qt.CheckState.Checked)

            has_valid_child = False
            for e in entries:
                file_exists = e.file_path.is_file()
                display_name = e.file_name if file_exists else f"[Missing] {e.file_name}"
                child = QTreeWidgetItem([display_name, f"{e.track_count:,}"])
                child.setFlags(child.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                if file_exists:
                    child.setCheckState(0, Qt.CheckState.Checked)
                    has_valid_child = True
                else:
                    child.setCheckState(0, Qt.CheckState.Unchecked)
                    child.setForeground(0, Qt.GlobalColor.red)
                    child.setToolTip(
                        0, f"File missing from disk: {e.file_path}")
                child.setData(0, Qt.ItemDataRole.UserRole, str(e.file_path))
                parent_item.addChild(child)

            if not has_valid_child:
                parent_item.setCheckState(0, Qt.CheckState.Unchecked)

            self._db_tree.addTopLevelItem(parent_item)

        self._db_tree.expandAll()
        self._db_tree.blockSignals(False)
        self._update_selected_db_summary()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Handle keyboard shortcuts such as Delete key on the candidate table."""
        if watched == self._cand_table and event.type() == QEvent.Type.KeyPress:
            if isinstance(event, QKeyEvent) and event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
                self._delete_selected_candidates()
                return True
        return super().eventFilter(watched, event)

    @Slot(QPoint)
    def _show_cand_context_menu(self, pos: QPoint) -> None:
        """Display context menu to remove selected candidates."""
        selected_rows = sorted(set(idx.row()
                               for idx in self._cand_table.selectedIndexes()))
        if not selected_rows:
            return

        menu = QMenu(self._cand_table)
        action_remove = menu.addAction(
            f"Remove Candidate(s) ({len(selected_rows)})")
        action = menu.exec(self._cand_table.viewport().mapToGlobal(pos))
        if action == action_remove:
            self._delete_selected_candidates()

    @Slot()
    def purge_missing_candidates(self) -> None:
        """Delete all candidates marked as missing from the repository."""
        deleted = self._candidate_repo.delete_missing_candidates()
        if deleted > 0:
            self.log_requested.emit(
                f"[-] Purged {deleted} missing candidate(s) from database.")
        self.refresh_candidates_from_db()

    @Slot()
    def _delete_selected_candidates(self) -> None:
        """Delete selected candidate rows from persistent storage."""
        selected_rows = sorted(set(idx.row()
                               for idx in self._cand_table.selectedIndexes()))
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
            self.log_requested.emit(
                f"[-] Removed {deleted} candidate(s) from database.")
            self.refresh_candidates_from_db()

    @Slot()
    def refresh_candidates_from_db(self) -> None:
        """Reload candidates and single-query match counts directly from SQLite."""
        self._candidates = self._candidate_repo.list_candidates()
        raw_counts = self._candidate_repo.get_match_counts_by_candidate()
        self._match_counts = dict(raw_counts) if isinstance(raw_counts, dict) else {}
        self._apply_candidate_filter(self._cand_filter_combo.text())

    @Slot()
    def start_candidate_reconciliation(self) -> None:
        """Reconcile input_dir on a background QThread without blocking the Qt main thread."""
        if self._shutting_down or is_thread_running(self._reconcile_thread):
            return

        settings = self._settings_repo.load() if self._settings_repo else None
        if settings is None:
            return
        input_dir = settings.paths.input_dir
        if not input_dir.is_dir():
            return

        if not is_thread_running(self._worker_thread):
            self._status_label.setText(ui_strings.SCANNER_RECONCILING_CANDIDATES)

        self._reconcile_thread = QThread(self)
        self._reconcile_worker = CandidateReconcileWorker(
            reconciler=self._reconciler,
            input_dir=input_dir,
            probe_durations=False,
        )
        self._reconcile_worker.moveToThread(self._reconcile_thread)

        self._reconcile_thread.started.connect(self._reconcile_worker.run)
        self._reconcile_worker.status_changed.connect(self._on_reconcile_status)
        self._reconcile_worker.reconciliation_completed.connect(
            self._on_reconcile_completed
        )
        self._reconcile_worker.error_occurred.connect(self._on_reconcile_error)
        self._reconcile_worker.finished.connect(self._reconcile_thread.quit)
        self._reconcile_worker.finished.connect(self._reconcile_worker.deleteLater)
        self._reconcile_thread.finished.connect(self._on_reconcile_teardown)

        self._reconcile_thread.start()

    @Slot(str)
    def _on_reconcile_status(self, message: str) -> None:
        if not self._shutting_down and not is_thread_running(self._worker_thread):
            self._status_label.setText(message)

    @Slot(object)
    def _on_reconcile_completed(self, result: object) -> None:
        if self._shutting_down:
            return
        self.refresh_candidates_from_db()
        if not is_thread_running(self._worker_thread) and result is not None:
            total = getattr(result, "total_candidates", len(self._candidates))
            self._status_label.setText(
                ui_strings.SCANNER_RECONCILE_COMPLETE_FMT.format(total=total)
            )

    @Slot(str)
    def _on_reconcile_error(self, err: str) -> None:
        if self._shutting_down:
            return
        msg = ui_strings.SCANNER_RECONCILE_ERROR_FMT.format(error=err)
        if not is_thread_running(self._worker_thread):
            self._status_label.setText(msg)
        self.log_requested.emit(f"[!] {msg}")

    @Slot()
    def _on_reconcile_teardown(self) -> None:
        thread = self._reconcile_thread
        worker = self._reconcile_worker
        self._reconcile_worker = None
        self._reconcile_thread = None
        finalize_finished_qthread(thread, worker=worker)
        del worker

    @Slot()
    def reload_candidates(self) -> None:
        """Refresh candidate table from SQLite immediately and trigger async disk reconciliation."""
        self.refresh_candidates_from_db()
        self.start_candidate_reconciliation()

    @Slot(str)
    def export_report(self, format_type: str = REPORT_FORMAT_JSON) -> Path | None:
        """Export candidate match hits into a structured audit report."""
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
            )
            msg = f"[+] Exported {len(records)} match record(s) to {out_file.name} ({format_type.upper()})"
            self.log_requested.emit(msg)
            return out_file
        except Exception as exc:
            err = f"Failed to export report ({format_type}): {exc}"
            logger.exception(err)
            self.log_requested.emit(f"[!] {err}")
            return None

    @Slot(str)
    def _apply_candidate_filter(self, filter_text: str = "") -> None:
        """Filter candidate table in memory."""
        query = filter_text.strip().lower()
        self._cand_table.setRowCount(0)

        for cand in self._candidates:
            if query and query not in cand.file_name.lower() and query not in cand.relative_path.lower():
                continue

            row = self._cand_table.rowCount()
            self._cand_table.insertRow(row)

            # Checkbox item
            cb_item = QTableWidgetItem()
            cb_item.setFlags(Qt.ItemFlag.ItemIsUserCheckable |
                             Qt.ItemFlag.ItemIsEnabled)
            cb_item.setCheckState(Qt.CheckState.Checked if cand.status !=
                                  ScanCandidateStatus.MISSING else Qt.CheckState.Unchecked)
            cb_item.setData(Qt.ItemDataRole.UserRole, cand.id)
            self._cand_table.setItem(row, 0, cb_item)

            # Status badge
            status_item = QTableWidgetItem(cand.status.value.upper())
            if cand.status == ScanCandidateStatus.SCANNED:
                status_item.setForeground(QColor("#16a34a"))
            elif cand.status == ScanCandidateStatus.MISSING:
                status_item.setForeground(QColor("#dc2626"))
            else:
                status_item.setForeground(QColor("#d97706"))
            self._cand_table.setItem(row, 1, status_item)

            # File Name & Path
            name_item = QTableWidgetItem(cand.file_name)
            name_item.setToolTip(cand.relative_path)
            self._cand_table.setItem(row, 2, name_item)

            # Duration
            self._cand_table.setItem(row, 3, QTableWidgetItem(
                _format_duration(cand.duration_seconds)))

            # Quick Scanned
            quick_text = cand.quick_scanned_at[:19] if cand.quick_scanned_at else "-"
            self._cand_table.setItem(row, 4, QTableWidgetItem(quick_text))

            # Long Scanned
            long_text = cand.long_scanned_at[:19] if cand.long_scanned_at else "-"
            self._cand_table.setItem(row, 5, QTableWidgetItem(long_text))

            # Matches Count (preloaded in memory via single GROUP BY query)
            match_count = self._match_counts.get(cand.id, 0) if cand.id else 0
            match_item = QTableWidgetItem(str(match_count))
            if match_count > 0:
                match_item.setForeground(Qt.GlobalColor.cyan)
                match_item.setToolTip(f"{match_count} match hits detected")
            self._cand_table.setItem(row, 6, match_item)

    # ------------------- Database Selector Helpers -------------------

    @Slot(QTreeWidgetItem, int)
    def _on_db_tree_item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        self._update_selected_db_summary()

    def _select_all_databases(self) -> None:
        self._db_tree.blockSignals(True)
        for i in range(self._db_tree.topLevelItemCount()):
            parent = self._db_tree.topLevelItem(i)
            parent.setCheckState(0, Qt.CheckState.Checked)
            for j in range(parent.childCount()):
                parent.child(j).setCheckState(0, Qt.CheckState.Checked)
        self._db_tree.blockSignals(False)
        self._update_selected_db_summary()

    def _deselect_all_databases(self) -> None:
        self._db_tree.blockSignals(True)
        for i in range(self._db_tree.topLevelItemCount()):
            parent = self._db_tree.topLevelItem(i)
            parent.setCheckState(0, Qt.CheckState.Unchecked)
            for j in range(parent.childCount()):
                parent.child(j).setCheckState(0, Qt.CheckState.Unchecked)
        self._db_tree.blockSignals(False)
        self._update_selected_db_summary()

    def _update_selected_db_summary(self) -> None:
        selected_paths = self.get_selected_database_paths()
        selected_count = len(selected_paths)
        total_tracks = sum(
            e.track_count for e in self._catalog_entries if e.file_path in selected_paths
        )
        self._selected_dbs_summary_label.setText(
            f"Selected: {selected_count} databases ({total_tracks:,} tracks)"
        )

    def get_selected_database_paths(self) -> list[Path]:
        """Collect all file paths checked in the target database tree."""
        paths: list[Path] = []
        for i in range(self._db_tree.topLevelItemCount()):
            parent = self._db_tree.topLevelItem(i)
            for j in range(parent.childCount()):
                child = parent.child(j)
                if child.checkState(0) == Qt.CheckState.Checked:
                    raw = child.data(0, Qt.ItemDataRole.UserRole)
                    if raw:
                        paths.append(Path(raw))
        return paths

    # ------------------- Candidate Selection Helpers -------------------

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
        """Display match records for the currently selected candidate in the lower table."""
        selected_rows = self._cand_table.selectionModel().selectedRows()
        if not selected_rows:
            self._matches_table.setRowCount(0)
            self._matches_title.setText(
                "Detected Hits (Select a candidate to view matches):")
            return

        row = selected_rows[0].row()
        cb_item = self._cand_table.item(row, 0)
        cand_id = cb_item.data(Qt.ItemDataRole.UserRole) if cb_item else None
        if not cand_id:
            return

        cand = next((c for c in self._candidates if c.id == cand_id), None)
        if cand is None:
            return

        matches = self._candidate_repo.get_matches_for_candidate(cand_id)
        self._matches_title.setText(
            f"Detected Hits for '{cand.file_name}' ({len(matches)} matches):")
        self._matches_table.setRowCount(0)

        for m in matches:
            m_row = self._matches_table.rowCount()
            self._matches_table.insertRow(m_row)

            # 0: Engine
            engine_str = (m.engine or ENGINE_NAME_AUDFPRINT).upper()
            engine_item = QTableWidgetItem(engine_str)
            if engine_str == "AUDFPRINT":
                engine_item.setForeground(Qt.GlobalColor.cyan)
            elif engine_str == "SHAZAM":
                engine_item.setForeground(Qt.GlobalColor.magenta)
            elif engine_str == "ACOUSTID":
                engine_item.setForeground(Qt.GlobalColor.yellow)
            else:
                engine_item.setForeground(Qt.GlobalColor.green)
            self._matches_table.setItem(m_row, 0, engine_item)

            # 1: Matched Title
            clean_track = extract_crossplatform_filename(m.matched_track)
            track_item = QTableWidgetItem(clean_track)
            track_item.setToolTip(m.matched_track)
            self._matches_table.setItem(m_row, 1, track_item)

            # 2: Source Database
            self._matches_table.setItem(
                m_row, 2, QTableWidgetItem(m.matched_database))

            # 3: Aligned / Details
            if m.engine == ENGINE_NAME_AUDFPRINT:
                details_text = f"{m.aligned_hashes} hashes"
            else:
                details_text = m.details_json or "-"
            self._matches_table.setItem(
                m_row, 3, QTableWidgetItem(details_text))

            # 4: Offset (s)
            offset_text = f"{m.offset_seconds:.2f}" if m.offset_seconds is not None else "-"
            self._matches_table.setItem(
                m_row, 4, QTableWidgetItem(offset_text))

            # 5: Confidence
            self._matches_table.setItem(
                m_row, 5, QTableWidgetItem(f"{m.confidence:.1%}"))

    # ------------------- Scan Orchestration Lifecycle -------------------

    @Slot()
    def start_scan(self) -> None:
        """Initiate background acoustic matching worker across configured engines."""
        if is_thread_running(self._worker_thread):
            return

        selected_candidates = self.get_selected_candidates()
        if not selected_candidates:
            self._status_label.setText("No candidates selected.")
            self.log_requested.emit(
                "[!] Scan aborted: No candidate audio tracks selected.")
            return

        enabled_engines = self.get_enabled_engines()
        if not enabled_engines:
            self._status_label.setText("No recognition engines selected.")
            self.log_requested.emit(
                "[!] Scan aborted: At least one recognition engine must be enabled.")
            return

        selected_dbs = self.get_selected_database_paths()
        if ENGINE_NAME_AUDFPRINT in enabled_engines and not selected_dbs:
            self._status_label.setText(
                "No target databases selected for Local matching.")
            self.log_requested.emit(
                "[!] Scan aborted: At least one target .pklz database must be selected when Local engine is enabled.")
            return

        if (
            self.get_scan_mode() == ScanMode.LONG
            and not self._cb_allow_cloud_long_scan.isChecked()
            and ENGINE_NAME_AUDFPRINT not in enabled_engines
        ):
            self._status_label.setText("Long Scan omitted: Cloud permutations permission is not enabled.")
            self.log_requested.emit(
                "[!] Long Scan omitted: Cloud permutations permission is not enabled.")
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
        self._progress_bar.setVisible(True)
        self._progress_bar.setValue(0)

        matcher_to_use = self._get_active_matcher_service()

        webhook_service = None
        if self._secrets_store:
            secrets = self._secrets_store.load()
            if secrets and secrets.discord_webhook_url and secrets.discord_webhook_url.strip():
                webhook_service = DiscordWebhookService(secrets.discord_webhook_url.strip())

        self._worker_thread = QThread(self)
        self._worker = MatcherWorker(
            matcher_service=matcher_to_use,
            candidates=selected_candidates,
            target_databases=selected_dbs,
            options=options,
            webhook_service=webhook_service,
        )
        self._worker.moveToThread(self._worker_thread)

        self._worker_thread.started.connect(self._worker.run)
        self._worker.status_changed.connect(self._status_label.setText)
        self._worker.progress_updated.connect(self._on_worker_progress)
        self._worker.variation_progress.connect(self._on_variation_progress)
        self._worker.log_emitted.connect(self.log_requested)
        self._worker.candidate_completed.connect(self._on_candidate_completed)
        self._worker.scan_completed.connect(self._on_scan_completed)
        self._worker.finished.connect(self._worker_thread.quit)
        self._worker.finished.connect(self._worker.deleteLater)
        self._worker_thread.finished.connect(self._on_worker_teardown)

        self._worker_thread.start()

    @Slot()
    def cancel_scan(self) -> None:
        """Request graceful abort of active scan worker."""
        if self._worker is not None:
            self._worker.cancel()
            self._status_label.setText("Cancelling scan...")

    def request_cancel(self) -> None:
        """Request cooperative cancellation of active scan and candidate reconciliation workers."""
        self._shutting_down = True
        if self._worker is not None and is_thread_running(self._worker_thread):
            self._worker.cancel()
        if self._reconcile_worker is not None and is_thread_running(self._reconcile_thread):
            self._reconcile_worker.cancel()

    def shutdown_worker(self, timeout_ms: int = WORKER_SHUTDOWN_TIMEOUT_MS) -> bool:
        """Stop active MatcherWorker and CandidateReconcileWorker threads within shared budget."""
        self.request_cancel()
        deadline = time.monotonic() + max(0, int(timeout_ms)) / 1000.0

        thread = self._worker_thread
        worker = self._worker

        def _disconnect_scan() -> None:
            if worker is not None:
                for sig, slot in (
                    (worker.status_changed, self._status_label.setText),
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

        rec_thread = self._reconcile_thread
        rec_worker = self._reconcile_worker

        def _disconnect_reconcile() -> None:
            if rec_worker is not None:
                for sig, slot in (
                    (rec_worker.status_changed, self._on_reconcile_status),
                    (rec_worker.reconciliation_completed, self._on_reconcile_completed),
                    (rec_worker.error_occurred, self._on_reconcile_error),
                ):
                    try:
                        sig.disconnect(slot)
                    except RuntimeError:
                        pass
            if rec_thread is not None:
                try:
                    rec_thread.finished.disconnect(self._on_reconcile_teardown)
                except RuntimeError:
                    pass

        rem_ms = max(0, int((deadline - time.monotonic()) * 1000.0))
        stopped_reconcile = shutdown_qthread(
            rec_thread,
            rec_worker,
            timeout_ms=rem_ms,
            disconnect_signals=_disconnect_reconcile,
        )
        self._reconcile_worker = None
        self._reconcile_thread = None
        return stopped_scan and stopped_reconcile

    @Slot(str, str)
    def _on_variation_progress(self, filename: str, variation_label: str) -> None:
        """Update status label during long scan acoustic permutations."""
        self._status_label.setText(f"Scanning '{filename}' [{variation_label}]...")

    @Slot(int, int, str)
    def _on_worker_progress(self, current: int, total: int, filename: str) -> None:
        if total > 0:
            pct = int((current / total) * 100)
            self._progress_bar.setValue(pct)

    @Slot(object)
    def _on_candidate_completed(self, result: object) -> None:
        """Update candidate table row state from SQLite without walking disk."""
        self.refresh_candidates_from_db()

    @Slot(list)
    def _on_scan_completed(self, results: list) -> None:
        """Process scan completion event from SQLite without walking disk."""
        self.refresh_candidates_from_db()
        self._status_label.setText(
            f"Scan finished. Processed {len(results)} tracks.")

    @Slot()
    def _on_worker_teardown(self) -> None:
        """Restore button states when worker terminates."""
        thread = self._worker_thread
        worker = self._worker
        self._worker = None
        self._worker_thread = None
        finalize_finished_qthread(thread, worker=worker)
        del worker
        self._btn_start_scan.setEnabled(True)
        self._btn_cancel_scan.setEnabled(False)
        self._progress_bar.setVisible(False)
        self.refresh_credential_status()
