"""Harvester View for URL queue management, crawling, downloading, and local .pklz compilation."""
from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path
from PySide6.QtCore import QPoint, QSignalBlocker, QSize, Qt, QThread, Signal, Slot
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.core.config.constants import MIN_POSITIVE_INT
from src.core.config.models import (
    AppSettings,
    BrowserCookieSource,
    HarvestTask,
    HarvestTaskStatus,
    ThemeMode,
)
from src.core.database.settings_repository import SettingsRepository
from src.core.harvester.service import HarvesterService, HarvestRunSummary
from src.ui import icons
from src.ui import strings as ui_strings
from src.ui.components import CollapsibleDrawer
from src.ui.theme import (
    CARD_BORDER_RADIUS,
    DRAWER_CHEVRON_ICON_SIZE,
    FONT_SIZE_BODY,
    FONT_SIZE_HEADER,
    FONT_SIZE_SMALL,
    FONT_SIZE_SUBHEADER,
    FONT_SIZE_TITLE,
    LAYOUT_MARGIN_STD,
    LAYOUT_SPACING_SMALL,
    LAYOUT_SPACING_STD,
    get_palette,
)
from src.core.config.constants import WORKER_SHUTDOWN_TIMEOUT_MS
from src.ui.workers.harvester_worker import HarvesterWorker
from src.ui.workers.lifecycle import (
    attach_worker_lifecycle,
    finalize_finished_qthread,
    is_thread_running,
    shutdown_qthread,
)

logger = logging.getLogger(__name__)

_MONO_FONT_FAMILIES: tuple[str, ...] = (
    "JetBrains Mono",
    "Cascadia Mono",
    "Consolas",
    "DejaVu Sans Mono",
    "monospace",
)
_STATUS_PILL_SPECS: dict[HarvestTaskStatus, tuple[str, str]] = {
    HarvestTaskStatus.COMPLETED: ("pill-ok", ui_strings.HARVESTER_STATUS_COMPLETED),
    HarvestTaskStatus.PARTIAL: ("pill-warn", ui_strings.HARVESTER_STATUS_PARTIAL),
    HarvestTaskStatus.FAILED: ("pill-error", ui_strings.HARVESTER_STATUS_FAILED),
    HarvestTaskStatus.RUNNING: ("pill-accent", ui_strings.HARVESTER_STATUS_RUNNING),
    HarvestTaskStatus.PENDING: ("pill-neutral", ui_strings.HARVESTER_STATUS_PENDING),
    HarvestTaskStatus.PAUSED: ("pill-neutral", ui_strings.HARVESTER_STATUS_PAUSED),
    HarvestTaskStatus.STOPPED: ("pill-neutral", ui_strings.HARVESTER_STATUS_STOPPED),
    HarvestTaskStatus.SKIPPED: ("pill-neutral", ui_strings.HARVESTER_STATUS_SKIPPED),
}
_RETRYABLE_TASK_STATUSES: frozenset[HarvestTaskStatus] = frozenset({
    HarvestTaskStatus.FAILED,
    HarvestTaskStatus.PARTIAL,
})


class HarvesterView(QWidget):
    """View managing URL queue harvesting (US-2.1, US-2.3) and disk audio .pklz building (US-2.2)."""

    log_requested = Signal(str)
    catalog_updated = Signal()
    catalog_entry_indexed = Signal(object)  # PklzCatalogEntry

    def __init__(
        self,
        harvester_service: HarvesterService,
        settings_repo: SettingsRepository,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = harvester_service
        self._settings_repo = settings_repo
        self._worker_thread: QThread | None = None
        self._worker: HarvesterWorker | None = None
        self._tasks_by_id: dict[int, HarvestTask] = {}
        self._task_row_by_id: dict[int, int] = {}
        self._has_retryable_tasks: bool = False
        self._active_phase: str = "idle"
        self._discovering_task_id: int | None = None
        self._mono_font = QFont()
        self._mono_font.setFamilies(list(_MONO_FONT_FAMILIES))
        self._mono_font.setStyleHint(QFont.StyleHint.Monospace)
        self._mono_font.setPixelSize(12)

        settings = self._settings_repo.load() if self._settings_repo else None
        self._theme: ThemeMode = (
            settings.theme if isinstance(settings, AppSettings) else ThemeMode.DARK
        )

        self._init_ui()
        self.apply_theme(self._theme)
        self.refresh_queue_table()

    def _init_ui(self) -> None:
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        settings = self._settings_repo.load()

        # 1. Top Action Bar (consistent 56px workbench header)
        topbar = QFrame(self)
        topbar.setProperty("class", "topbar")
        top_layout = QHBoxLayout(topbar)
        top_layout.setContentsMargins(LAYOUT_MARGIN_STD, 10, LAYOUT_MARGIN_STD, 10)
        top_layout.setSpacing(LAYOUT_SPACING_STD)

        title_label = QLabel(ui_strings.HARVESTER_TITLE, topbar)
        title_label.setProperty("class", "title")
        top_layout.addWidget(title_label)
        top_layout.addStretch(1)

        self._options_toggle_btn = QPushButton(ui_strings.HARVESTER_BTN_OPTIONS, topbar)
        self._options_toggle_btn.setProperty("class", "ghost")
        self._options_toggle_btn.setCheckable(True)
        self._options_toggle_btn.setChecked(False)
        self._options_toggle_btn.setIconSize(
            QSize(DRAWER_CHEVRON_ICON_SIZE, DRAWER_CHEVRON_ICON_SIZE)
        )
        self._options_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        top_layout.addWidget(self._options_toggle_btn)

        self._pause_btn = QPushButton(ui_strings.HARVESTER_BTN_PAUSE, topbar)
        self._pause_btn.setEnabled(False)
        self._pause_btn.clicked.connect(self.on_toggle_pause)
        top_layout.addWidget(self._pause_btn)

        self._skip_btn = QPushButton(ui_strings.HARVESTER_BTN_SKIP_LINK, topbar)
        self._skip_btn.setEnabled(False)
        self._skip_btn.clicked.connect(self.on_skip_link)
        top_layout.addWidget(self._skip_btn)

        self._stop_btn = QPushButton(ui_strings.HARVESTER_BTN_STOP, topbar)
        self._stop_btn.setProperty("class", "danger")
        self._stop_btn.setEnabled(False)
        self._stop_btn.clicked.connect(self.on_stop)
        top_layout.addWidget(self._stop_btn)

        self._start_queue_btn = QPushButton(ui_strings.HARVESTER_BTN_START_QUEUE, topbar)
        self._start_queue_btn.setProperty("class", "primary")
        self._start_queue_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._start_queue_btn.clicked.connect(self.start_queue_harvest)
        top_layout.addWidget(self._start_queue_btn)

        main_layout.addWidget(topbar)

        # 2. Progressive-Disclosure Harvest Options Drawer (collapsed by default)
        self._options_drawer = CollapsibleDrawer(self)
        self._options_toggle_btn.toggled.connect(self._options_drawer.set_expanded)
        self._options_drawer.expanded_changed.connect(self._on_options_drawer_toggled)

        opts_content = self._options_drawer.content_widget
        opts_row = QHBoxLayout()
        opts_row.setContentsMargins(LAYOUT_MARGIN_STD, 10, LAYOUT_MARGIN_STD, 10)
        opts_row.setSpacing(LAYOUT_SPACING_STD)

        cookie_lbl = QLabel(ui_strings.HARVESTER_OPT_COOKIES_LABEL, opts_content)
        cookie_lbl.setProperty("class", "muted")
        opts_row.addWidget(cookie_lbl)
        self._cookie_combo = QComboBox(opts_content)
        self._cookie_combo.addItems([e.value for e in BrowserCookieSource])
        self._cookie_combo.setCurrentText(settings.cookies_browser.value)
        self._cookie_combo.currentTextChanged.connect(
            self.on_cookie_source_changed
        )
        opts_row.addWidget(self._cookie_combo)

        self._keep_cb = QCheckBox(ui_strings.HARVESTER_OPT_KEEP_AUDIO, opts_content)
        self._keep_cb.setChecked(settings.keep_downloaded_audio)
        self._keep_cb.toggled.connect(self.on_keep_audio_changed)
        opts_row.addWidget(self._keep_cb)

        self._split_cb = QCheckBox(ui_strings.HARVESTER_OPT_SPLIT_LONG, opts_content)
        self._split_cb.setChecked(settings.split_long_audio)
        self._split_cb.toggled.connect(self.on_split_option_changed)
        opts_row.addWidget(self._split_cb)

        self._threshold_label = QLabel(
            ui_strings.HARVESTER_OPT_THRESHOLD_LABEL, opts_content
        )
        self._threshold_label.setProperty("class", "muted")
        opts_row.addWidget(self._threshold_label)
        self._threshold_spin = QSpinBox(opts_content)
        self._threshold_spin.setRange(MIN_POSITIVE_INT, 86400)
        self._threshold_spin.setValue(settings.split_threshold_seconds)
        self._threshold_spin.setEnabled(settings.split_long_audio)
        self._threshold_spin.valueChanged.connect(self.on_threshold_changed)
        opts_row.addWidget(self._threshold_spin)

        self._segment_label = QLabel(
            ui_strings.HARVESTER_OPT_SEGMENT_LABEL, opts_content
        )
        self._segment_label.setProperty("class", "muted")
        opts_row.addWidget(self._segment_label)
        self._segment_spin = QSpinBox(opts_content)
        self._segment_spin.setRange(MIN_POSITIVE_INT, 86400)
        self._segment_spin.setValue(settings.split_segment_seconds)
        self._segment_spin.setEnabled(settings.split_long_audio)
        self._segment_spin.valueChanged.connect(self.on_segment_changed)
        opts_row.addWidget(self._segment_spin)
        opts_row.addStretch(1)

        self._options_drawer.set_content_layout(opts_row)
        main_layout.addWidget(self._options_drawer)

        # Slim progress rail + collapsible active-run status strip (idle-hidden)
        self._progress_bar = QProgressBar(self)
        self._progress_bar.setProperty("class", "slim-progress")
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setValue(0)
        self._progress_bar.setTextVisible(False)
        self._progress_bar.setVisible(False)
        main_layout.addWidget(self._progress_bar)

        self._init_harvest_status_strip(main_layout)

        # 3. Main Workspace Body
        workspace = QWidget(self)
        ws_layout = QVBoxLayout(workspace)
        ws_layout.setContentsMargins(
            LAYOUT_MARGIN_STD, LAYOUT_MARGIN_STD, LAYOUT_MARGIN_STD, LAYOUT_MARGIN_STD
        )
        ws_layout.setSpacing(LAYOUT_SPACING_STD)

        # Ingestion Row
        add_row = QHBoxLayout()
        add_row.setSpacing(LAYOUT_SPACING_SMALL)
        self._url_input = QLineEdit(workspace)
        self._url_input.setPlaceholderText(
            "Paste YouTube, Archive.org, @handle, or open web directory URL..."
        )
        self._url_input.setClearButtonEnabled(True)
        self._url_input.returnPressed.connect(self.on_add_links)
        add_row.addWidget(self._url_input, stretch=1)

        self._add_btn = QPushButton("Add to Queue", workspace)
        self._add_btn.setProperty("class", "primary")
        self._add_btn.clicked.connect(self.on_add_links)
        add_row.addWidget(self._add_btn)

        self._import_btn = QPushButton("Import .txt...", workspace)
        self._import_btn.clicked.connect(self.on_import_links)
        add_row.addWidget(self._import_btn)

        self._export_btn = QPushButton("Export .txt...", workspace)
        self._export_btn.clicked.connect(self.on_export_links)
        add_row.addWidget(self._export_btn)
        ws_layout.addLayout(add_row)

        # Queue Section Header + Table Actions
        queue_header = QHBoxLayout()
        queue_header.setSpacing(LAYOUT_SPACING_SMALL)
        queue_lbl = QLabel(ui_strings.HARVESTER_SECTION_QUEUE, workspace)
        queue_lbl.setProperty("class", "section-label")
        queue_header.addWidget(queue_lbl)
        queue_header.addStretch(1)

        self._retry_failed_btn = QPushButton(
            ui_strings.HARVESTER_BTN_RETRY_FAILED, workspace
        )
        self._retry_failed_btn.setProperty("class", "ghost")
        self._retry_failed_btn.setEnabled(False)
        self._retry_failed_btn.clicked.connect(self.start_retry_failed)
        queue_header.addWidget(self._retry_failed_btn)

        self._remove_btn = QPushButton(ui_strings.HARVESTER_BTN_REMOVE, workspace)
        self._remove_btn.setProperty("class", "ghost")
        self._remove_btn.clicked.connect(self.on_remove_selected)
        queue_header.addWidget(self._remove_btn)

        self._clear_done_btn = QPushButton(
            ui_strings.HARVESTER_BTN_CLEAR_COMPLETED, workspace
        )
        self._clear_done_btn.setProperty("class", "ghost")
        self._clear_done_btn.clicked.connect(self.on_clear_completed)
        queue_header.addWidget(self._clear_done_btn)
        ws_layout.addLayout(queue_header)

        # Queue Table (primary vertical real estate)
        self._queue_table = QTableWidget(workspace)
        self._queue_table.setColumnCount(7)
        self._queue_table.setHorizontalHeaderLabels([
            "ID",
            "URL / Source",
            "Type",
            "Prefix",
            "Status",
            "Progress",
            "Details",
        ])
        self._queue_table.verticalHeader().setVisible(False)
        self._queue_table.verticalHeader().setDefaultSectionSize(36)
        self._queue_table.setShowGrid(False)
        self._queue_table.setAlternatingRowColors(True)
        self._queue_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents
        )
        self._queue_table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch
        )
        self._queue_table.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.ResizeToContents
        )
        self._queue_table.horizontalHeader().setSectionResizeMode(
            3, QHeaderView.ResizeMode.ResizeToContents
        )
        self._queue_table.horizontalHeader().setSectionResizeMode(
            4, QHeaderView.ResizeMode.Fixed
        )
        self._queue_table.setColumnWidth(4, 124)
        self._queue_table.horizontalHeader().setSectionResizeMode(
            5, QHeaderView.ResizeMode.ResizeToContents
        )
        self._queue_table.horizontalHeader().setSectionResizeMode(
            6, QHeaderView.ResizeMode.Stretch
        )
        self._queue_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self._queue_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._queue_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._queue_table.customContextMenuRequested.connect(
            self._on_queue_context_menu
        )
        ws_layout.addWidget(self._queue_table, stretch=1)

        # 4. Compact Local Disk -> .pklz Compiler Strip
        disk_panel = QFrame(workspace)
        disk_panel.setProperty("class", "panel")
        disk_layout = QVBoxLayout(disk_panel)
        disk_layout.setContentsMargins(14, 12, 14, 12)
        disk_layout.setSpacing(LAYOUT_SPACING_SMALL)

        disk_title = QLabel("Compile Local Audio Folder to .pklz", disk_panel)
        disk_title.setProperty("class", "section-label")
        disk_layout.addWidget(disk_title)

        disk_row = QHBoxLayout()
        disk_row.setSpacing(LAYOUT_SPACING_SMALL)
        src_lbl = QLabel("Source Folder:", disk_panel)
        src_lbl.setProperty("class", "muted")
        disk_row.addWidget(src_lbl)

        self._disk_folder_edit = QLineEdit(disk_panel)
        self._disk_folder_edit.setPlaceholderText(
            ui_strings.HARVESTER_DISK_FOLDER_PLACEHOLDER
        )
        disk_row.addWidget(self._disk_folder_edit, stretch=2)

        self._disk_browse_btn = QPushButton("Browse...", disk_panel)
        self._disk_browse_btn.clicked.connect(self.on_browse_disk_folder)
        disk_row.addWidget(self._disk_browse_btn)

        prefix_lbl = QLabel("Prefix:", disk_panel)
        prefix_lbl.setProperty("class", "muted")
        disk_row.addWidget(prefix_lbl)

        self._disk_prefix_edit = QLineEdit(disk_panel)
        self._disk_prefix_edit.setPlaceholderText("e.g. @MyArchive or Album_Name")
        disk_row.addWidget(self._disk_prefix_edit, stretch=1)

        self._run_disk_btn = QPushButton("Build .pklz", disk_panel)
        self._run_disk_btn.clicked.connect(self.start_disk_build)
        disk_row.addWidget(self._run_disk_btn)

        disk_layout.addLayout(disk_row)
        ws_layout.addWidget(disk_panel)

        main_layout.addWidget(workspace, stretch=1)

    # --------------------------------------------------------------------------
    # UI Slots & Event Handlers
    # --------------------------------------------------------------------------

    @Slot()
    def on_add_links(self) -> None:
        """Add input links to the queue and refresh table."""
        text = self._url_input.text().strip()
        if not text:
            return

        added = self._service.add_links([text])
        if added:
            self._url_input.clear()
            self.refresh_queue_table()
            self.log_requested.emit(
                f"Added {len(added)} link(s) to harvester queue.")

    @Slot()
    def on_import_links(self) -> None:
        """Open file dialog to import links from a .txt file."""
        chosen, _ = QFileDialog.getOpenFileName(
            self, "Import Links from File", "", "Text Files (*.txt);;All Files (*)")
        if chosen:
            added = self._service.import_links_from_file(Path(chosen))
            self.refresh_queue_table()
            self.log_requested.emit(
                f"Imported {len(added)} link(s) from {chosen}.")

    @Slot()
    def on_export_links(self) -> None:
        """Export all URLs in the queue to a .txt file."""
        chosen, _ = QFileDialog.getSaveFileName(
            self, "Export Queue Links", "harvest_queue.txt", "Text Files (*.txt)")
        if chosen:
            exported_count = self._service.export_links_to_file(Path(chosen))
            self.log_requested.emit(
                f"Exported {exported_count} link(s) to {chosen}.")

    @Slot()
    def on_remove_selected(self) -> None:
        """Remove highlighted rows from the queue table and SQLite repository."""
        if self._is_worker_running():
            return
        selected_rows = sorted(
            set(idx.row() for idx in self._queue_table.selectedIndexes()), reverse=True)
        if not selected_rows:
            return

        for row in selected_rows:
            id_item = self._queue_table.item(row, 0)
            if id_item:
                task_id = int(id_item.text())
                self._service.remove_task(task_id)

        self.refresh_queue_table()
        self.log_requested.emit(
            f"Removed {len(selected_rows)} task(s) from queue.")

    @Slot()
    def on_clear_completed(self) -> None:
        """Purge completed and skipped tasks from the queue."""
        if self._is_worker_running():
            return
        removed = self._service.clear_completed_tasks()
        self.refresh_queue_table()
        self.log_requested.emit(f"Cleared {removed} completed task(s).")

    def on_reset_task_to_pending(self, task_id: int) -> None:
        """Reset a task to PENDING and clear its failed track counts."""
        if self._is_worker_running():
            return
        self._service.reset_task_to_pending(task_id)
        self.refresh_queue_table()
        self.log_requested.emit(
            ui_strings.HARVESTER_LOG_TASK_RESET_FMT.format(task_id=task_id)
        )

    def _remove_task_by_id(self, task_id: int) -> None:
        """Remove a single task from the queue and refresh the table."""
        if self._is_worker_running():
            return
        self._service.remove_task(task_id)
        self.refresh_queue_table()
        self.log_requested.emit(
            ui_strings.HARVESTER_LOG_TASK_REMOVED_FMT.format(task_id=task_id)
        )

    def _build_row_context_menu(self, row: int) -> QMenu | None:
        """Build the context menu for a queue table row with active-run locks."""
        id_item = self._queue_table.item(row, 0)
        if id_item is None:
            return None
        try:
            task_id = int(id_item.text())
        except ValueError:
            return None
        task = self._tasks_by_id.get(task_id)
        if task is None:
            return None

        running = self._is_worker_running()
        menu = QMenu(self)

        retry_action = menu.addAction(ui_strings.HARVESTER_CTX_RETRY_FAILED)
        retry_action.setEnabled(
            (not running) and (task.status in _RETRYABLE_TASK_STATUSES)
        )
        retry_action.triggered.connect(
            lambda _checked=False, tid=task_id: self.start_retry_task(tid)
        )

        reset_action = menu.addAction(ui_strings.HARVESTER_CTX_RESET_PENDING)
        reset_action.setEnabled(not running)
        reset_action.triggered.connect(
            lambda _checked=False, tid=task_id: self.on_reset_task_to_pending(tid)
        )

        menu.addSeparator()

        remove_action = menu.addAction(ui_strings.HARVESTER_CTX_REMOVE)
        remove_action.setEnabled(not running)
        remove_action.triggered.connect(
            lambda _checked=False, tid=task_id: self._remove_task_by_id(tid)
        )
        return menu

    @Slot(QPoint)
    def _on_queue_context_menu(self, pos: QPoint) -> None:
        """Display the row context menu at the requested viewport position."""
        row = self._queue_table.rowAt(pos.y())
        if row < 0:
            return
        menu = self._build_row_context_menu(row)
        if menu is not None:
            menu.exec(self._queue_table.viewport().mapToGlobal(pos))

    @Slot(str)
    def on_cookie_source_changed(self, cookie_text: str) -> None:
        """Persist updated browser cookie source selection."""
        try:
            source = BrowserCookieSource(cookie_text)
            current = self._settings_repo.load()
            updated = replace(current, cookies_browser=source)
            self._settings_repo.save(updated)
            self.log_requested.emit(
                f"Updated browser cookies source to '{source.value}'.")
        except Exception as exc:
            logger.warning("Failed updating cookie source: %s", exc)

    @Slot(bool)
    def on_split_option_changed(self, enabled: bool) -> None:
        """Persist long-audio splitting checkbox preference and toggle threshold inputs."""
        self._threshold_spin.setEnabled(enabled)
        self._segment_spin.setEnabled(enabled)
        current = self._settings_repo.load()
        updated = replace(current, split_long_audio=enabled)
        self._settings_repo.save(updated)

    @Slot(int)
    def on_threshold_changed(self, value: int) -> None:
        """Persist split threshold seconds ensuring segment size does not exceed threshold."""
        if self._segment_spin.value() > value:
            self._segment_spin.setValue(value)
        current = self._settings_repo.load()
        if value < current.split_segment_seconds:
            updated = replace(
                current,
                split_threshold_seconds=value,
                split_segment_seconds=value,
            )
        else:
            updated = replace(current, split_threshold_seconds=value)
        self._settings_repo.save(updated)

    @Slot(int)
    def on_segment_changed(self, value: int) -> None:
        """Persist split segment seconds ensuring threshold is at least segment size."""
        if self._threshold_spin.value() < value:
            self._threshold_spin.setValue(value)
        current = self._settings_repo.load()
        if value > current.split_threshold_seconds:
            updated = replace(
                current,
                split_threshold_seconds=value,
                split_segment_seconds=value,
            )
        else:
            updated = replace(current, split_segment_seconds=value)
        self._settings_repo.save(updated)

    @Slot(bool)
    def on_keep_audio_changed(self, enabled: bool) -> None:
        """Persist keep downloaded audio preference."""
        current = self._settings_repo.load()
        updated = replace(current, keep_downloaded_audio=enabled)
        self._settings_repo.save(updated)

    @Slot()
    def on_browse_disk_folder(self) -> None:
        """Select a local directory of audio files for building .pklz databases."""
        chosen = QFileDialog.getExistingDirectory(
            self, "Select Audio Folder", self._disk_folder_edit.text())
        if chosen:
            self._disk_folder_edit.setText(chosen)
            if not self._disk_prefix_edit.text().strip():
                self._disk_prefix_edit.setText(Path(chosen).name)

    # --------------------------------------------------------------------------
    # Pipeline Execution Triggers & Worker Thread Management
    # --------------------------------------------------------------------------

    def _is_worker_running(self) -> bool:
        """Check if a background worker thread is currently active."""
        return is_thread_running(self._worker_thread)

    def request_cancel(self) -> None:
        """Request cooperative cancellation of any active harvester pipeline."""
        if self._is_worker_running():
            self._service.stop()

    def shutdown_worker(self, timeout_ms: int = WORKER_SHUTDOWN_TIMEOUT_MS) -> bool:
        """Stop active HarvesterWorker thread boundedly before window teardown."""
        self.request_cancel()
        thread = self._worker_thread
        worker = self._worker

        disconnected = False

        def _disconnect() -> None:
            nonlocal disconnected
            if disconnected:
                return
            disconnected = True
            if worker is not None:
                pairs: list[tuple[object, object]] = [
                    (worker.log_emitted, self.log_requested),
                    (worker.status_changed, self._on_worker_status_changed),
                    (worker.progress_updated, self.on_worker_progress),
                    (worker.phase_changed, self.on_worker_phase_changed),
                    (worker.catalog_entry_added, self.catalog_entry_indexed),
                ]
                mode = getattr(worker, "_mode", None)
                if mode == "disk":
                    pairs.extend(
                        (
                            (worker.disk_completed, self.on_disk_finished),
                            (worker.error_occurred, self._on_disk_error),
                        )
                    )
                else:
                    pairs.extend(
                        (
                            (worker.task_updated, self.on_worker_task_updated),
                            (worker.task_progress_updated, self.on_worker_task_progress),
                            (worker.backoff_triggered, self.on_worker_backoff),
                            (worker.retry_banner_changed, self.on_worker_retry_banner),
                            (worker.queue_completed, self.on_queue_finished),
                            (worker.error_occurred, self._on_queue_error),
                        )
                    )
                for sig, slot in pairs:
                    try:
                        sig.disconnect(slot)  # type: ignore[attr-defined]
                    except RuntimeError:
                        pass
            if thread is not None:
                try:
                    thread.finished.disconnect(self._on_worker_teardown)
                except RuntimeError:
                    pass

        _disconnect()
        stopped = shutdown_qthread(
            thread,
            worker,
            timeout_ms=timeout_ms,
            disconnect_signals=_disconnect,
        )
        self._worker = None
        self._worker_thread = None
        self._hide_harvest_status_strip()
        return stopped

    @Slot(str)
    def _on_queue_error(self, err: str) -> None:
        """Emit formatted queue error message to log console."""
        self._hide_harvest_status_strip()
        self.log_requested.emit(f"[X] Harvester Error: {err}")

    @Slot(str)
    def _on_disk_error(self, err: str) -> None:
        """Emit formatted disk build error message to log console."""
        self._hide_harvest_status_strip()
        self.log_requested.emit(f"[X] Disk Build Error: {err}")

    @Slot()
    def _on_worker_teardown(self) -> None:
        """Reset worker and thread references once execution terminates."""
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
        self._hide_harvest_status_strip()
        self._set_controls_running(False)

    def _launch_queue_worker(
        self,
        *,
        retry_failed_only: bool = False,
        task_ids: tuple[int, ...] | None = None,
        log_message: str,
    ) -> None:
        """Start a background HarvesterWorker for normal or targeted queue runs."""
        if self._worker_thread is not None:
            return

        self._set_controls_running(True)
        self._backoff_banner.setText("")
        self._backoff_banner.setVisible(False)
        self._show_harvest_status_strip(
            ui_strings.HARVESTER_STATUS_STARTING_QUEUE,
            indeterminate=True,
        )
        self.log_requested.emit(log_message)

        self._worker_thread = QThread(self)
        self._worker = HarvesterWorker(
            self._service,
            mode="queue",
            retry_failed_only=retry_failed_only,
            task_ids=task_ids,
        )
        attach_worker_lifecycle(
            self._worker_thread,
            self._worker,
            start_slot=self._worker.run,
            on_teardown=self._on_worker_teardown,
        )
        self._worker.log_emitted.connect(self.log_requested)
        self._worker.status_changed.connect(self._on_worker_status_changed)
        self._worker.progress_updated.connect(self.on_worker_progress)
        self._worker.phase_changed.connect(self.on_worker_phase_changed)
        self._worker.task_updated.connect(self.on_worker_task_updated)
        self._worker.task_progress_updated.connect(self.on_worker_task_progress)
        self._worker.backoff_triggered.connect(self.on_worker_backoff)
        self._worker.retry_banner_changed.connect(self.on_worker_retry_banner)
        self._worker.catalog_entry_added.connect(self.catalog_entry_indexed)
        self._worker.queue_completed.connect(self.on_queue_finished)
        self._worker.error_occurred.connect(self._on_queue_error)

        self._worker_thread.start()

    @Slot()
    def start_queue_harvest(self) -> None:
        """Launch the background HarvesterWorker to process the URL queue."""
        self._launch_queue_worker(
            log_message="Initiating Harvester queue execution...",
        )

    @Slot()
    def start_retry_failed(self) -> None:
        """Launch a targeted background run scoped strictly to FAILED and PARTIAL tasks."""
        if not self._has_retryable_tasks:
            return
        self._launch_queue_worker(
            retry_failed_only=True,
            log_message=ui_strings.HARVESTER_LOG_RETRY_FAILED_START,
        )

    def start_retry_task(self, task_id: int) -> None:
        """Launch a targeted retry run for a single FAILED or PARTIAL task."""
        task = self._tasks_by_id.get(task_id)
        if task is None or task.status not in _RETRYABLE_TASK_STATUSES:
            return
        self._launch_queue_worker(
            retry_failed_only=True,
            task_ids=(task_id,),
            log_message=ui_strings.HARVESTER_LOG_RETRY_TASK_FMT.format(task_id=task_id),
        )

    @Slot()
    def start_disk_build(self) -> None:
        """Launch background HarvesterWorker to process local disk folder into .pklz."""
        if self._worker_thread is not None:
            return

        folder_str = self._disk_folder_edit.text().strip()
        if not folder_str or not Path(folder_str).is_dir():
            self.log_requested.emit(f"[X] Invalid folder path: {folder_str}")
            return

        folder = Path(folder_str)
        prefix = self._disk_prefix_edit.text().strip() or folder.name

        self._set_controls_running(True)
        self._backoff_banner.setText("")
        self._backoff_banner.setVisible(False)
        self._show_harvest_status_strip(
            ui_strings.HARVESTER_STATUS_STARTING_DISK_FMT.format(prefix=prefix),
            indeterminate=True,
        )
        self.log_requested.emit(
            f"Initiating local audio compilation from '{folder}'...")

        self._worker_thread = QThread(self)
        self._worker = HarvesterWorker(
            self._service,
            mode="disk",
            disk_folder=folder,
            disk_prefix=prefix,
        )
        attach_worker_lifecycle(
            self._worker_thread,
            self._worker,
            start_slot=self._worker.run,
            on_teardown=self._on_worker_teardown,
        )
        self._worker.log_emitted.connect(self.log_requested)
        self._worker.status_changed.connect(self._on_worker_status_changed)
        self._worker.progress_updated.connect(self.on_worker_progress)
        self._worker.phase_changed.connect(self.on_worker_phase_changed)
        self._worker.catalog_entry_added.connect(self.catalog_entry_indexed)
        self._worker.disk_completed.connect(self.on_disk_finished)
        self._worker.error_occurred.connect(self._on_disk_error)

        self._worker_thread.start()

    @Slot()
    def on_toggle_pause(self) -> None:
        """Toggle pipeline pause/resume state."""
        if self._service.is_paused:
            self._service.resume()
            self._pause_btn.setText(ui_strings.HARVESTER_BTN_PAUSE)
            self.log_requested.emit("Harvester resumed.")
        else:
            self._service.pause()
            self._pause_btn.setText(ui_strings.HARVESTER_BTN_RESUME)
            self.log_requested.emit("Harvester paused.")

    @Slot()
    def on_skip_link(self) -> None:
        """Skip currently active task and advance to next."""
        self._service.skip_current()
        self.log_requested.emit("Requested skip of current link.")

    @Slot()
    def on_stop(self) -> None:
        """Stop the harvester pipeline immediately."""
        self._service.stop()
        self.log_requested.emit("Requested harvester pipeline stop.")

    # --------------------------------------------------------------------------
    # Status Strip Helpers & Worker Signal Handlers
    # --------------------------------------------------------------------------

    def _init_harvest_status_strip(self, parent_layout: QVBoxLayout) -> None:
        """Build the collapsible active-run status strip paired with the slim progress rail."""
        self._harvest_status_bar = QFrame(self)
        self._harvest_status_bar.setProperty("class", "scan-status-bar")
        self._harvest_status_bar.setVisible(False)

        strip_layout = QHBoxLayout(self._harvest_status_bar)
        strip_layout.setContentsMargins(LAYOUT_MARGIN_STD, 5, LAYOUT_MARGIN_STD, 5)
        strip_layout.setSpacing(LAYOUT_SPACING_STD)

        self._status_label = QLabel(
            ui_strings.SHELL_STATUS_READY, self._harvest_status_bar
        )
        self._status_label.setProperty("class", "muted")
        self._status_label.setMinimumWidth(0)
        self._status_label.setWordWrap(False)
        self._status_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        strip_layout.addWidget(self._status_label, 1)

        self._backoff_banner = QLabel("", self._harvest_status_bar)
        self._backoff_banner.setProperty("class", "pill-warn")
        self._backoff_banner.setVisible(False)
        self._backoff_banner.setSizePolicy(
            QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred
        )
        strip_layout.addWidget(self._backoff_banner, 0)

        self._progress_metric_label = QLabel("", self._harvest_status_bar)
        self._progress_metric_label.setProperty("class", "mono")
        self._progress_metric_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self._progress_metric_label.setSizePolicy(
            QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Preferred
        )
        strip_layout.addWidget(self._progress_metric_label, 0)

        parent_layout.addWidget(self._harvest_status_bar)

    def _set_harvest_status_text(self, text: str) -> None:
        """Update active-run status label text and full-text tooltip together."""
        self._status_label.setText(text)
        self._status_label.setToolTip(text)

    def _show_harvest_status_strip(
        self,
        status_text: str,
        *,
        indeterminate: bool = False,
        metric_text: str = "",
    ) -> None:
        """Show the slim progress rail and active-run status strip with current phase text."""
        self._set_harvest_status_text(status_text)
        self._progress_metric_label.setText(metric_text)
        if indeterminate:
            self._progress_bar.setRange(0, 0)
        else:
            self._progress_bar.setRange(0, 100)
        self._progress_bar.setVisible(True)
        self._harvest_status_bar.setVisible(True)

    def _hide_harvest_status_strip(self) -> None:
        """Collapse the status strip, backoff badge, and slim progress rail when idle."""
        self._active_phase = "idle"
        self._discovering_task_id = None
        self._harvest_status_bar.setVisible(False)
        self._progress_bar.setVisible(False)
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setValue(0)
        self._backoff_banner.setText("")
        self._backoff_banner.setVisible(False)
        self._progress_metric_label.clear()
        self._set_harvest_status_text(ui_strings.SHELL_STATUS_READY)

    @Slot(str)
    def _on_worker_status_changed(self, text: str) -> None:
        """Update status text and tooltip without clobbering an active formatted discovery label."""
        if self._active_phase == "discovering":
            return
        self._set_harvest_status_text(text)
        if self._is_worker_running():
            self._harvest_status_bar.setVisible(True)

    @Slot(int, str, str, int, int)
    def on_worker_phase_changed(
        self,
        task_id: int,
        phase: str,
        detail: str,
        task_index: int,
        total_tasks: int,
    ) -> None:
        """Transition progress rail, status strip, and active queue row across pipeline phases."""
        prev_discovering_id = self._discovering_task_id
        self._active_phase = phase

        if phase == "idle":
            self._hide_harvest_status_strip()
            if prev_discovering_id is not None:
                self.refresh_queue_table()
            return

        if phase == "discovering":
            self._discovering_task_id = task_id if task_id > 0 else None
            status_text = (
                ui_strings.HARVESTER_PHASE_DISCOVERING_FMT.format(detail=detail)
                if detail
                else ui_strings.HARVESTER_PHASE_DISCOVERING_GENERIC
            )
            metric_text = ui_strings.HARVESTER_METRIC_DISCOVERING_FMT.format(
                current=max(1, task_index),
                total=max(1, total_tasks),
            )
            self._show_harvest_status_strip(
                status_text, indeterminate=True, metric_text=metric_text
            )
            self.refresh_queue_table()
            return

        self._discovering_task_id = None
        if phase == "downloading":
            status_text = ui_strings.HARVESTER_PHASE_DOWNLOADING_FMT.format(
                detail=detail
            )
        elif phase == "splitting":
            status_text = ui_strings.HARVESTER_PHASE_SPLITTING_FMT.format(
                detail=detail
            )
        elif phase == "building":
            status_text = ui_strings.HARVESTER_PHASE_BUILDING_FMT.format(
                detail=detail
            )
        else:
            status_text = detail or ui_strings.SHELL_STATUS_READY

        self._show_harvest_status_strip(
            status_text, indeterminate=False, metric_text=""
        )
        self._progress_bar.setValue(0)
        if prev_discovering_id is not None:
            self.refresh_queue_table()

    @Slot(int, int, str)
    def on_worker_progress(self, current: int, total: int, phase: str) -> None:
        """Update progress bar, elided status text, and tabular monospace metric."""
        if self._active_phase == "discovering":
            self._progress_bar.setRange(0, 0)
            if phase:
                self._set_harvest_status_text(phase)
            self._progress_metric_label.setText(
                ui_strings.HARVESTER_METRIC_CRAWL_FMT.format(files=current)
            )
            self._progress_bar.setVisible(True)
            self._harvest_status_bar.setVisible(True)
            return

        pct = int(100.0 * current / max(1, total)) if total > 0 else 0
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setValue(pct)
        self._set_harvest_status_text(phase)
        self._progress_metric_label.setText(
            ui_strings.HARVESTER_METRIC_PROGRESS_FMT.format(
                current=current, total=total, percent=pct
            )
        )
        self._progress_bar.setVisible(True)
        self._harvest_status_bar.setVisible(True)

    @Slot(int)
    def on_worker_task_updated(self, task_id: int) -> None:
        """Refresh table rows when a task status or metadata changes."""
        self.refresh_queue_table()

    @Slot(int, int, int, int)
    def on_worker_task_progress(
        self, task_id: int, completed: int, total: int, failed: int
    ) -> None:
        """Update a single queue row's Progress cell in-place without rebuilding the table."""
        row = self._task_row_by_id.get(task_id)
        if row is None or row >= self._queue_table.rowCount():
            return
        progress_str = self._format_task_progress(completed, total, failed)
        item = self._queue_table.item(row, 5)
        if item is None:
            item = QTableWidgetItem(progress_str)
            item.setFont(self._mono_font)
            item.setTextAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            self._queue_table.setItem(row, 5, item)
        else:
            item.setText(progress_str)

        existing = self._tasks_by_id.get(task_id)
        if existing is not None:
            self._tasks_by_id[task_id] = replace(
                existing,
                completed_items=completed,
                total_items=total,
                failed_items=failed,
            )

    @Slot(float, str)
    def on_worker_backoff(self, seconds: float, reason: str) -> None:
        """Display backoff alert banner and ensure the status strip is visible."""
        self._backoff_banner.setText(
            ui_strings.HARVESTER_BACKOFF_BANNER_FMT.format(
                seconds=seconds, reason=reason
            )
        )
        self._backoff_banner.setVisible(True)
        self._harvest_status_bar.setVisible(True)

    @Slot(str, bool)
    def on_worker_retry_banner(self, message: str, visible: bool) -> None:
        """Show or hide the inline deferred-retry/backoff banner."""
        if visible and message:
            self._backoff_banner.setText(message)
            self._backoff_banner.setVisible(True)
            self._harvest_status_bar.setVisible(True)
        else:
            self._backoff_banner.setText("")
            self._backoff_banner.setVisible(False)

    @Slot(object)
    def on_queue_finished(self, summary: HarvestRunSummary) -> None:
        """Handle queue pipeline completion."""
        self._hide_harvest_status_strip()
        self.refresh_queue_table()
        self.catalog_updated.emit()

    @Slot(list)
    def on_disk_finished(self, results: list) -> None:
        """Handle disk folder .pklz build completion."""
        self._hide_harvest_status_strip()
        self.catalog_updated.emit()

    # --------------------------------------------------------------------------
    # Table & Control Helpers
    # --------------------------------------------------------------------------

    @staticmethod
    def _format_task_progress(completed: int, total: int, failed: int) -> str:
        """Format tabular task progress text, appending failure totals when non-zero."""
        if failed > 0:
            return ui_strings.HARVESTER_PROGRESS_FAILED_FMT.format(
                completed=completed,
                total=total,
                failed=failed,
            )
        return ui_strings.HARVESTER_PROGRESS_FMT.format(
            completed=completed,
            total=total,
        )

    def _create_status_pill_widget(
        self,
        status: HarvestTaskStatus,
        *,
        is_discovering: bool = False,
    ) -> QWidget:
        """Create a centered semantic status pill widget for a queue table cell."""
        if is_discovering and status == HarvestTaskStatus.RUNNING:
            pill_class, label_text = (
                "pill-accent",
                ui_strings.HARVESTER_STATUS_DISCOVERING,
            )
        else:
            pill_class, label_text = _STATUS_PILL_SPECS.get(
                status, ("pill-neutral", status.value.upper())
            )
        container = QWidget(self._queue_table)
        container.setAutoFillBackground(False)
        container.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        layout = QHBoxLayout(container)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(0)
        pill = QLabel(label_text, container)
        pill.setProperty("class", pill_class)
        pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(pill, alignment=Qt.AlignmentFlag.AlignCenter)
        return container

    def refresh_queue_table(self) -> None:
        """Reload all tasks from SQLite into the QTableWidget."""
        tasks = self._service.list_queue()
        self._tasks_by_id = {
            task.id: task for task in tasks if task.id is not None
        }
        self._task_row_by_id = {}
        self._has_retryable_tasks = any(
            task.status in _RETRYABLE_TASK_STATUSES for task in tasks
        )
        self._queue_table.setRowCount(len(tasks))

        for row, task in enumerate(tasks):
            if task.id is not None:
                self._task_row_by_id[task.id] = row
            is_discovering_row = (
                task.id is not None
                and task.id == self._discovering_task_id
                and task.status == HarvestTaskStatus.RUNNING
            )

            id_item = QTableWidgetItem(str(task.id))
            id_item.setFont(self._mono_font)
            id_item.setTextAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            self._queue_table.setItem(row, 0, id_item)
            self._queue_table.setItem(
                row, 1, QTableWidgetItem(task.normalized_url)
            )
            self._queue_table.setItem(
                row, 2, QTableWidgetItem(task.source_type.value)
            )
            self._queue_table.setItem(
                row, 3, QTableWidgetItem(task.prefix_label)
            )

            old_pill = self._queue_table.cellWidget(row, 4)
            if old_pill is not None:
                old_pill.hide()
                self._queue_table.removeCellWidget(row, 4)
                old_pill.setParent(None)
                old_pill.deleteLater()
            self._queue_table.setCellWidget(
                row,
                4,
                self._create_status_pill_widget(
                    task.status, is_discovering=is_discovering_row
                ),
            )

            if is_discovering_row:
                progress_str = ui_strings.HARVESTER_DISCOVERY_PROGRESS_PLACEHOLDER
                details = ui_strings.HARVESTER_DISCOVERY_DETAILS
            else:
                progress_str = self._format_task_progress(
                    task.completed_items, task.total_items, task.failed_items
                )
                details = task.error_message or task.title

            progress_item = QTableWidgetItem(progress_str)
            progress_item.setFont(self._mono_font)
            progress_item.setTextAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            self._queue_table.setItem(row, 5, progress_item)
            self._queue_table.setItem(row, 6, QTableWidgetItem(details))

        self._retry_failed_btn.setEnabled(
            (not self._is_worker_running()) and self._has_retryable_tasks
        )

    def _set_controls_running(self, running: bool) -> None:
        """Update button enabled states during background execution."""
        self._start_queue_btn.setEnabled(not running)
        self._run_disk_btn.setEnabled(not running)
        self._pause_btn.setEnabled(running)
        self._skip_btn.setEnabled(running)
        self._stop_btn.setEnabled(running)
        self._pause_btn.setText(ui_strings.HARVESTER_BTN_PAUSE)
        self._remove_btn.setEnabled(not running)
        self._clear_done_btn.setEnabled(not running)
        self._retry_failed_btn.setEnabled(
            (not running) and self._has_retryable_tasks
        )

    @Slot(bool)
    def _on_options_drawer_toggled(self, expanded: bool) -> None:
        """Keep the Harvest Options toggle button and chevron synced with drawer state."""
        with QSignalBlocker(self._options_toggle_btn):
            self._options_toggle_btn.setChecked(expanded)
        self._sync_options_toggle_icon(expanded)

    def _sync_options_toggle_icon(self, expanded: bool) -> None:
        """Update the Harvest Options leading chevron icon and tint for the active theme."""
        pal = get_palette(self._theme)
        icon_name = "chevron_up" if expanded else "chevron_down"
        icon_color = pal.text_primary if expanded else pal.text_secondary
        self._options_toggle_btn.setIcon(
            icons.get_icon(icon_name, icon_color, DRAWER_CHEVRON_ICON_SIZE)
        )

    def apply_theme(self, theme: ThemeMode) -> None:
        """Refresh icon tints and palette-driven controls on theme change."""
        self._theme = theme
        self._sync_options_toggle_icon(self._options_drawer.is_expanded)
