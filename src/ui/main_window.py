"""Main application window for the Asterismo desktop workbench."""

from __future__ import annotations

from pathlib import Path
import time
from PySide6.QtCore import QSize, Qt, Slot
from PySide6.QtGui import QCloseEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QStatusBar,
    QVBoxLayout,
    QWidget,
)

from src.core.config.constants import (
    APP_NAME,
    APP_VERSION,
    BIN_NAME_FFMPEG,
    BIN_NAME_FFPROBE,
    WORKER_SHUTDOWN_TIMEOUT_MS,
)
from src.core.config.models import AppSettings, ThemeMode
from src.core.config.secrets_store import SecretsStore
from src.core.database.candidate_repository import CandidateRepository
from src.core.database.catalog_repository import CatalogRepository
from src.core.database.settings_repository import SettingsRepository
from src.core.fingerprinter.catalog_service import CatalogService
from src.core.harvester.service import HarvesterService
from src.core.matcher.candidate_reconciler import CandidateReconciler
from src.core.matcher.local_matcher import LocalMatcherService
from src.core.process.binary_locator import BinaryLocator
from src.core.process.dependency_doctor import DependencyDoctorService
from src.core.process.runner import SilentProcessRunner
from src.ui import strings as ui_strings
from src.ui.components.log_console import LogConsole
from src.ui.icons import get_icon, get_svg_pixmap
from src.ui.theme import (
    LOG_CONSOLE_DEFAULT_HEIGHT,
    LOG_CONSOLE_MIN_HEIGHT,
    SIDEBAR_FIXED_WIDTH,
    WINDOW_MIN_HEIGHT,
    WINDOW_MIN_WIDTH,
    build_stylesheet,
    get_palette,
)
from src.ui.views.database_catalog_view import DatabaseCatalogView
from src.ui.views.dependency_doctor_view import DependencyDoctorDialog
from src.ui.views.harvester_view import HarvesterView
from src.ui.views.scanner_view import ScannerView
from src.ui.views.settings_view import SettingsView

# Navigation row indices (Scanner is the default primary landing screen)
NAV_INDEX_SCANNER: int = 0
NAV_INDEX_HARVESTER: int = 1
NAV_INDEX_CATALOG: int = 2
NAV_INDEX_SETTINGS: int = 3

_NAV_SPEC: tuple[tuple[str, str], ...] = (
    (ui_strings.NAV_SCANNER, "scanner"),
    (ui_strings.NAV_HARVESTER, "harvester"),
    (ui_strings.NAV_CATALOG, "catalog"),
    (ui_strings.NAV_SETTINGS, "settings"),
)


class MainWindow(QMainWindow):
    """PySide6 application shell composing navigation rail, view stack, and collapsible log console."""

    def __init__(
        self,
        base_dir: Path,
        settings_repo: SettingsRepository,
        secrets_store: SecretsStore,
        doctor_service: DependencyDoctorService,
        process_runner: SilentProcessRunner,
        harvester_service: HarvesterService | None = None,
        catalog_service: CatalogService | None = None,
        scanner_view: ScannerView | None = None,
        candidate_repo: CandidateRepository | None = None,
        catalog_repo: CatalogRepository | None = None,
        matcher_service: LocalMatcherService | None = None,
        candidate_reconciler: CandidateReconciler | None = None,
        binary_locator: BinaryLocator | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._base_dir = base_dir
        self._settings_repo = settings_repo
        self._secrets_store = secrets_store
        self._doctor_service = doctor_service
        self._process_runner = process_runner
        self._binary_locator = (
            binary_locator
            if binary_locator is not None
            else getattr(doctor_service, "binary_locator", None)
        )
        self._harvester_service = harvester_service
        self._catalog_service = catalog_service
        self._scanner_view = scanner_view
        self._candidate_repo = candidate_repo
        self._catalog_repo = catalog_repo
        self._matcher_service = matcher_service
        self._candidate_reconciler = candidate_reconciler
        self._active_theme = self._resolve_initial_theme()
        self._log_drawer_open: bool = False

        self._init_window()
        self._init_layout()
        self._init_signals()
        self._init_shortcuts()
        self._apply_icon_palette(self._active_theme)
        self.refresh_missing_binary_banner()

    def _resolve_initial_theme(self) -> ThemeMode:
        try:
            settings = self._settings_repo.load()
            if isinstance(settings, AppSettings):
                return settings.theme
        except Exception:
            pass
        return ThemeMode.DARK

    def _init_window(self) -> None:
        self.setWindowTitle(f"{APP_NAME} v{APP_VERSION}")
        self.setMinimumSize(WINDOW_MIN_WIDTH, WINDOW_MIN_HEIGHT)

    def _init_layout(self) -> None:
        central_widget = QWidget(self)
        self.setCentralWidget(central_widget)

        root_layout = QHBoxLayout(central_widget)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # 1. Left Navigation Rail
        rail = QFrame(self)
        rail.setObjectName("sidebarContainer")
        rail.setFixedWidth(SIDEBAR_FIXED_WIDTH)
        rail_layout = QVBoxLayout(rail)
        rail_layout.setContentsMargins(0, 0, 0, 12)
        rail_layout.setSpacing(8)

        # Brand header
        brand_row = QWidget(rail)
        brand_layout = QHBoxLayout(brand_row)
        brand_layout.setContentsMargins(16, 16, 16, 12)
        brand_layout.setSpacing(10)

        self._brand_icon_lbl = QLabel(brand_row)
        self._brand_icon_lbl.setFixedSize(20, 20)
        brand_layout.addWidget(self._brand_icon_lbl)

        brand_title = QLabel(APP_NAME, brand_row)
        brand_title.setObjectName("brandTitle")
        brand_layout.addWidget(brand_title)
        brand_layout.addStretch()

        brand_ver = QLabel(f"v{APP_VERSION}", brand_row)
        brand_ver.setObjectName("brandVersion")
        brand_layout.addWidget(brand_ver)
        rail_layout.addWidget(brand_row)

        # Navigation list
        self._sidebar = QListWidget(rail)
        self._sidebar.setObjectName("sidebar")
        self._sidebar.setIconSize(QSize(16, 16))
        self._sidebar.setSpacing(2)
        self._sidebar.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        for label, _icon_name in _NAV_SPEC:
            item = QListWidgetItem(label)
            self._sidebar.addItem(item)

        rail_layout.addWidget(self._sidebar, stretch=1)

        # Rail footer: Dependency Doctor status button
        footer_wrap = QWidget(rail)
        footer_layout = QVBoxLayout(footer_wrap)
        footer_layout.setContentsMargins(10, 0, 10, 0)
        footer_layout.setSpacing(0)

        self._rail_doctor_btn = QPushButton(ui_strings.SHELL_DOCTOR_OK, footer_wrap)
        self._rail_doctor_btn.setObjectName("railDoctorButton")
        self._rail_doctor_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._rail_doctor_btn.clicked.connect(self.open_dependency_doctor)
        footer_layout.addWidget(self._rail_doctor_btn)

        rail_layout.addWidget(footer_wrap)
        root_layout.addWidget(rail)

        # 2. Main Content Area (Optional Startup Banner + Vertical Splitter)
        content_container = QWidget(self)
        content_layout = QVBoxLayout(content_container)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)

        self._missing_binary_banner = self._create_missing_binary_banner(content_container)
        self._missing_binary_banner.setVisible(False)
        content_layout.addWidget(self._missing_binary_banner)

        self._content_splitter = QSplitter(Qt.Orientation.Vertical, content_container)
        self._content_splitter.setChildrenCollapsible(False)

        # Stacked Views Container (Order matches _NAV_SPEC)
        self._view_stack = QStackedWidget(self._content_splitter)

        # Index 0: Multi-Engine Scanner (Default Home)
        if self._scanner_view is not None:
            self._scanner_placeholder = None
            self._view_stack.addWidget(self._scanner_view)
        elif (
            self._candidate_repo is not None
            and self._catalog_repo is not None
            and self._matcher_service is not None
            and self._candidate_reconciler is not None
        ):
            self._scanner_view = ScannerView(
                candidate_repo=self._candidate_repo,
                catalog_repo=self._catalog_repo,
                matcher_service=self._matcher_service,
                reconciler=self._candidate_reconciler,
                settings_repo=self._settings_repo,
                secrets_store=self._secrets_store,
                process_runner=self._process_runner,
                binary_locator=self._binary_locator,
                catalog_service=self._catalog_service,
                parent=self._view_stack,
            )
            self._scanner_placeholder = None
            self._view_stack.addWidget(self._scanner_view)
        else:
            self._scanner_view = None
            self._scanner_placeholder = self._create_placeholder(
                ui_strings.NAV_SCANNER,
                ui_strings.SCANNER_EMPTY_CANDIDATES,
            )
            self._view_stack.addWidget(self._scanner_placeholder)

        # Index 1: Media Harvester
        if self._harvester_service is not None:
            self._harvester_view = HarvesterView(
                harvester_service=self._harvester_service,
                settings_repo=self._settings_repo,
                parent=self._view_stack,
            )
            self._harvester_placeholder = None
            self._view_stack.addWidget(self._harvester_view)
        else:
            self._harvester_view = None
            self._harvester_placeholder = self._create_placeholder(
                ui_strings.NAV_HARVESTER,
                ui_strings.HARVESTER_SUBTITLE,
            )
            self._view_stack.addWidget(self._harvester_placeholder)

        # Index 2: Database Catalog
        if self._catalog_service is not None:
            self._catalog_view = DatabaseCatalogView(
                catalog_service=self._catalog_service,
                settings_repo=self._settings_repo,
                parent=self._view_stack,
            )
            self._catalog_placeholder = None
            self._view_stack.addWidget(self._catalog_view)
        else:
            self._catalog_view = None
            self._catalog_placeholder = self._create_placeholder(
                ui_strings.NAV_CATALOG,
                ui_strings.CATALOG_EMPTY_TRACKS,
            )
            self._view_stack.addWidget(self._catalog_placeholder)

        # Index 3: Settings
        self._settings_view = SettingsView(
            settings_repo=self._settings_repo,
            secrets_store=self._secrets_store,
            base_dir=self._base_dir,
            doctor_service=self._doctor_service,
            parent=self._view_stack,
        )
        self._view_stack.addWidget(self._settings_view)

        self._content_splitter.addWidget(self._view_stack)

        # Collapsible Log Console (starts hidden by default)
        self._log_console = LogConsole(self._content_splitter)
        self._log_console.setMinimumHeight(LOG_CONSOLE_MIN_HEIGHT)
        self._log_console.setVisible(False)
        self._content_splitter.addWidget(self._log_console)
        self._content_splitter.setStretchFactor(0, 1)
        self._content_splitter.setStretchFactor(1, 0)

        content_layout.addWidget(self._content_splitter, stretch=1)
        root_layout.addWidget(content_container, stretch=1)

        # Status Bar with collapsible Log Console toggle
        self._status_bar = QStatusBar(self)
        self._status_bar.setSizeGripEnabled(False)
        self.setStatusBar(self._status_bar)
        self._status_bar.showMessage(ui_strings.SHELL_STATUS_READY)

        self._log_toggle_btn = QPushButton(
            ui_strings.SHELL_LOGS_TOGGLE_SHOW_FMT.format(count=0), self._status_bar
        )
        self._log_toggle_btn.setProperty("class", "ghost")
        self._log_toggle_btn.setCheckable(True)
        self._log_toggle_btn.setChecked(False)
        self._log_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._log_toggle_btn.clicked.connect(self.toggle_log_console)
        self._status_bar.addPermanentWidget(self._log_toggle_btn)

    def _create_placeholder(self, title: str, description: str) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        card = QFrame()
        card.setProperty("class", "panel")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(24, 24, 24, 24)
        card_layout.setSpacing(8)
        card_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        title_lbl = QLabel(title, card)
        title_lbl.setProperty("class", "header")
        card_layout.addWidget(title_lbl)

        desc_lbl = QLabel(description, card)
        desc_lbl.setProperty("class", "muted")
        desc_lbl.setWordWrap(True)
        card_layout.addWidget(desc_lbl)

        layout.addWidget(card)
        return widget

    def _create_missing_binary_banner(self, parent: QWidget) -> QFrame:
        """Create the non-blocking dismissible startup notice banner for missing binaries."""
        banner = QFrame(parent)
        banner.setObjectName("missingBinaryBanner")
        banner_layout = QHBoxLayout(banner)
        banner_layout.setContentsMargins(16, 8, 16, 8)
        banner_layout.setSpacing(10)

        self._missing_binary_icon = QLabel(banner)
        self._missing_binary_icon.setFixedSize(16, 16)
        banner_layout.addWidget(self._missing_binary_icon)

        self._missing_binary_label = QLabel("", banner)
        self._missing_binary_label.setObjectName("missingBinaryLabel")
        self._missing_binary_label.setWordWrap(True)
        banner_layout.addWidget(self._missing_binary_label, stretch=1)

        self._open_doctor_banner_btn = QPushButton(
            ui_strings.STARTUP_BANNER_BTN_SETUP, banner
        )
        self._open_doctor_banner_btn.setProperty("class", "primary")
        self._open_doctor_banner_btn.clicked.connect(self.open_dependency_doctor)
        banner_layout.addWidget(self._open_doctor_banner_btn)

        self._dismiss_banner_btn = QPushButton(
            ui_strings.STARTUP_BANNER_BTN_DISMISS, banner
        )
        self._dismiss_banner_btn.setProperty("class", "ghost")
        self._dismiss_banner_btn.clicked.connect(
            lambda: self._missing_binary_banner.setVisible(False)
        )
        banner_layout.addWidget(self._dismiss_banner_btn)

        return banner

    def _apply_icon_palette(self, theme: ThemeMode) -> None:
        """Tint navigation and chrome SVG icons to match the active Light or Dark palette."""
        pal = get_palette(theme)
        self._brand_icon_lbl.setPixmap(get_svg_pixmap("brand", pal.accent, 20))
        for idx, (_label, icon_name) in enumerate(_NAV_SPEC):
            item = self._sidebar.item(idx)
            if item is not None:
                item.setIcon(get_icon(icon_name, pal.text_secondary, 16))
        self._missing_binary_icon.setPixmap(
            get_svg_pixmap("alert", pal.status_missing_text, 16)
        )
        self._log_toggle_btn.setIcon(get_icon("terminal", pal.text_secondary, 14))
        self._update_rail_doctor_button()

    def _update_rail_doctor_button(self, missing_count: int = 0) -> None:
        pal = get_palette(self._active_theme)
        if missing_count > 0:
            self._rail_doctor_btn.setText(
                ui_strings.SHELL_DOCTOR_MISSING_FMT.format(count=missing_count)
            )
            self._rail_doctor_btn.setIcon(get_icon("alert", pal.status_missing, 15))
        else:
            self._rail_doctor_btn.setText(ui_strings.SHELL_DOCTOR_OK)
            self._rail_doctor_btn.setIcon(get_icon("doctor", pal.status_ok, 15))

    def refresh_missing_binary_banner(self) -> None:
        """Check local bin_dir and system PATH for ffmpeg/ffprobe without spawning subprocesses."""
        locator = self._binary_locator
        if locator is None:
            self._missing_binary_banner.setVisible(False)
            self._update_rail_doctor_button(0)
            return

        missing: list[str] = []
        if locator.locate(BIN_NAME_FFMPEG) is None:
            missing.append(BIN_NAME_FFMPEG)
        if locator.locate(BIN_NAME_FFPROBE) is None:
            missing.append(BIN_NAME_FFPROBE)

        self._update_rail_doctor_button(len(missing))
        if missing:
            self._missing_binary_label.setText(
                ui_strings.STARTUP_BANNER_MESSAGE_FMT.format(missing=", ".join(missing))
            )
            self._missing_binary_banner.setVisible(True)
        else:
            self._missing_binary_banner.setVisible(False)

    @Slot()
    def toggle_log_console(self) -> None:
        """Expand or collapse the bottom LogConsole drawer."""
        self.set_log_console_visible(not self._log_drawer_open)

    def set_log_console_visible(self, visible: bool) -> None:
        """Explicitly set LogConsole drawer visibility and sync status bar button."""
        self._log_drawer_open = visible
        self._log_console.setVisible(visible)
        self._log_toggle_btn.setChecked(visible)
        if visible:
            total = max(self._content_splitter.height(), WINDOW_MIN_HEIGHT)
            self._content_splitter.setSizes(
                [max(total - LOG_CONSOLE_DEFAULT_HEIGHT, 240), LOG_CONSOLE_DEFAULT_HEIGHT]
            )
        self._update_log_toggle_label(self._log_console.line_count)

    @Slot(int)
    def _update_log_toggle_label(self, count: int) -> None:
        fmt = (
            ui_strings.SHELL_LOGS_TOGGLE_HIDE_FMT
            if self._log_drawer_open
            else ui_strings.SHELL_LOGS_TOGGLE_SHOW_FMT
        )
        self._log_toggle_btn.setText(fmt.format(count=count))

    @Slot()
    def open_dependency_doctor(self) -> None:
        """Open DependencyDoctorDialog and refresh the startup banner on close."""
        dialog = DependencyDoctorDialog(
            doctor_service=self._doctor_service, parent=self
        )
        dialog.doctor_view.log_requested.connect(self._log_console.append_log)
        dialog.doctor_view.start_diagnostics()
        dialog.exec()
        self.refresh_missing_binary_banner()

    def _init_signals(self) -> None:
        self._sidebar.currentRowChanged.connect(self._on_navigation_changed)
        self._settings_view.settings_saved.connect(self.on_settings_saved)
        self._settings_view.log_requested.connect(self._log_console.append_log)
        self._log_console.line_count_changed.connect(self._update_log_toggle_label)
        self._log_console.hide_requested.connect(lambda: self.set_log_console_visible(False))

        if self._catalog_view is not None:
            self._catalog_view.log_requested.connect(self._log_console.append_log)
            if self._scanner_view is not None:
                self._catalog_view.catalog_updated.connect(
                    self._scanner_view.reload_databases
                )
                self._scanner_view.catalog_updated.connect(
                    self._catalog_view.refresh_catalog
                )
                self._catalog_view.catalog_entry_indexed.connect(
                    self._scanner_view.on_external_catalog_entry_indexed
                )
                self._scanner_view.catalog_entry_indexed.connect(
                    self._catalog_view.on_external_catalog_entry_indexed
                )
            if self._harvester_view is not None:
                self._harvester_view.catalog_updated.connect(
                    self._catalog_view.refresh_catalog
                )
                self._harvester_view.catalog_entry_indexed.connect(
                    self._catalog_view.on_external_catalog_entry_indexed
                )

        if self._scanner_view is not None:
            self._scanner_view.log_requested.connect(self._log_console.append_log)
            if self._harvester_view is not None:
                self._harvester_view.catalog_updated.connect(
                    self._scanner_view.reload_databases
                )
                self._harvester_view.catalog_entry_indexed.connect(
                    self._scanner_view.on_external_catalog_entry_indexed
                )

        if self._harvester_view is not None:
            self._harvester_view.log_requested.connect(self._log_console.append_log)

        # Default landing screen: Multi-Engine Scanner (index 0) when available,
        # else Harvester (index 1), else Settings (index 3)
        if self._scanner_view is not None:
            initial_index = NAV_INDEX_SCANNER
        elif self._harvester_view is not None:
            initial_index = NAV_INDEX_HARVESTER
        else:
            initial_index = NAV_INDEX_SETTINGS

        self._sidebar.setCurrentRow(initial_index)
        self._view_stack.setCurrentIndex(initial_index)

        self._log_console.append_log(
            ui_strings.SHELL_LOG_INITIALIZED_FMT.format(app_name=APP_NAME)
        )

    def _init_shortcuts(self) -> None:
        """Register keyboard shortcuts for fast navigation and log drawer toggle."""
        for idx, seq in enumerate(("Ctrl+1", "Ctrl+2", "Ctrl+3", "Ctrl+4")):
            shortcut = QShortcut(QKeySequence(seq), self)
            shortcut.activated.connect(lambda i=idx: self._sidebar.setCurrentRow(i))

        log_shortcut = QShortcut(QKeySequence("Ctrl+J"), self)
        log_shortcut.activated.connect(self.toggle_log_console)

    @Slot(int)
    def _on_navigation_changed(self, index: int) -> None:
        """Handle view stack switching and refresh active views when needed."""
        self._view_stack.setCurrentIndex(index)
        if index == NAV_INDEX_SCANNER and self._scanner_view is not None:
            self._scanner_view.reload_databases()
        elif index == NAV_INDEX_CATALOG and self._catalog_view is not None:
            self._catalog_view.refresh_catalog()

    @Slot(AppSettings)
    def on_settings_saved(self, settings: AppSettings) -> None:
        """Apply theme updates and runtime settings dynamically when settings are saved."""
        self._active_theme = settings.theme
        app = QApplication.instance()
        if app:
            app.setStyleSheet(build_stylesheet(settings.theme))
        self._apply_icon_palette(settings.theme)

        if self._binary_locator is not None:
            self._binary_locator.bin_dir = settings.paths.bin_dir
        if (
            self._doctor_service
            and self._doctor_service.binary_locator
            and self._doctor_service.binary_locator is not self._binary_locator
        ):
            self._doctor_service.binary_locator.bin_dir = settings.paths.bin_dir
        if self._catalog_service is not None:
            self._catalog_service.ensure_builtin_source(settings.paths.db_dir)
        if self._catalog_view is not None:
            self._catalog_view.apply_theme(settings.theme)
            self._catalog_view.refresh_catalog()
        if self._scanner_view is not None:
            self._scanner_view.apply_theme(settings.theme)
            self._scanner_view.reload_databases()
            self._scanner_view.refresh_credential_status()
        if self._harvester_view is not None:
            self._harvester_view.apply_theme(settings.theme)
        self._settings_view.apply_theme(settings.theme)
        self.refresh_missing_binary_banner()
        self._status_bar.showMessage(ui_strings.SHELL_STATUS_SETTINGS_SAVED, 3000)

    def closeEvent(self, event: QCloseEvent) -> None:
        """Ensure all child processes and worker threads are safely stopped before window closure."""
        self._log_console.append_log(ui_strings.SHELL_LOG_CLOSING)
        deadline = time.monotonic() + (WORKER_SHUTDOWN_TIMEOUT_MS / 1000.0)

        views = [
            view
            for view in (
                self._harvester_view,
                self._catalog_view,
                self._scanner_view,
                self._settings_view,
            )
            if view is not None
        ]

        # 1. Request cooperative cancellation on all active views first
        for view in views:
            request_cancel = getattr(view, "request_cancel", None)
            if callable(request_cancel):
                request_cancel()

        # 2. Terminate active subprocesses on app runner and distinct doctor runner
        self._process_runner.terminate_all()
        doctor_runner = getattr(self._doctor_service, "process_runner", None)
        if doctor_runner is not None and doctor_runner is not self._process_runner:
            doctor_runner.terminate_all()

        # 3. Wait boundedly on each view's background QThread within shared deadline
        for view in views:
            shutdown_worker = getattr(view, "shutdown_worker", None)
            if callable(shutdown_worker):
                remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
                shutdown_worker(remaining_ms)

        event.accept()

    @property
    def log_console(self) -> LogConsole:
        return self._log_console

    @property
    def scanner_view(self) -> ScannerView | None:
        return self._scanner_view

    @property
    def catalog_view(self) -> DatabaseCatalogView | None:
        return self._catalog_view

    @property
    def harvester_view(self) -> HarvesterView | None:
        return self._harvester_view

    @property
    def settings_view(self) -> SettingsView:
        return self._settings_view

    @property
    def view_stack(self) -> QStackedWidget:
        return self._view_stack
