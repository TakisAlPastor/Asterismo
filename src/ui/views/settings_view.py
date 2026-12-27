"""Settings view for configuring workspace paths, defaults, and API credentials."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
import hashlib
from pathlib import Path
from PySide6.QtCore import Qt, QThread, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QAction, QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)
import shiboken6

from src.core.config.constants import (
    DEFAULT_LONG_SCAN_SEMITONE_STEPS,
    DEFAULT_LONG_SCAN_SPEED_DRIFT_STEPS,
    MAX_DOWNLOAD_MAX_RETRIES,
    MAX_DOWNLOAD_REQUEST_DELAY_SECONDS,
    MAX_DOWNLOAD_SOCKET_TIMEOUT_SECONDS,
    MIN_DOWNLOAD_MAX_RETRIES,
    MIN_DOWNLOAD_REQUEST_DELAY_SECONDS,
    MIN_DOWNLOAD_SOCKET_TIMEOUT_SECONDS,
    MIN_POSITIVE_INT,
    REDACTED_SECRET_PLACEHOLDER,
    SETTINGS_SAVED_FEEDBACK_DURATION_MS,
    WORKER_SHUTDOWN_TIMEOUT_MS,
)
from src.core.config.models import (
    AppSettings,
    ScanMode,
    SecretCredentials,
    ThemeMode,
    WorkspacePaths,
)
from src.core.config.secrets_store import SecretsStore
from src.core.database.settings_repository import SettingsRepository
from src.core.notifications import DiscordWebhookService
from src.core.notifications.discord_webhook import redact_webhook_url
from src.core.process.dependency_doctor import DependencyDoctorService
from src.ui import strings as ui_strings
from src.ui.icons import get_icon
from src.ui.theme import (
    LAYOUT_MARGIN_STD,
    LAYOUT_SPACING_SMALL,
    LAYOUT_SPACING_STD,
    get_palette,
)
from src.ui.workers import WebhookTestWorker
from src.ui.workers.lifecycle import (
    attach_worker_lifecycle,
    finalize_finished_qthread,
    shutdown_qthread,
)

WEBHOOK_TOOLTIP_MAX_LENGTH: int = 240


def _hash_secret(value: str) -> str:
    """Return a SHA-256 hex digest of a trimmed secret so snapshots avoid retaining plaintext."""
    return hashlib.sha256(value.strip().encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class _SettingsFormSnapshot:
    """Normalized snapshot of editable SettingsView fields for dirty-state detection."""

    db_dir: str
    archive_dir: str
    output_dir: str
    logs_dir: str
    theme: str
    scan_mode: str
    max_concurrent_downloads: int
    download_socket_timeout_seconds: int
    download_max_retries: int
    download_request_delay_seconds: float
    download_force_ipv4: bool
    fp_worker_count: int
    long_scan_semitones: str
    long_scan_speed_drifts: str
    acoustid_hash: str
    audiotag_hash: str
    discord_webhook_hash: str


def _parse_float_sequence(text: str, default: tuple[float, ...]) -> tuple[float, ...]:
    """Parse comma-separated numeric string into a tuple of floats, falling back to default."""
    if not text.strip():
        return default
    results: list[float] = []
    for token in text.split(","):
        cleaned = token.strip()
        if cleaned:
            try:
                results.append(float(cleaned))
            except ValueError:
                pass
    return tuple(results) if results else default


class SettingsView(QWidget):
    """Configuration view bound to SQLite AppSettings and JSON SecretCredentials."""

    settings_saved = Signal(AppSettings)
    log_requested = Signal(str)

    def __init__(
        self,
        settings_repo: SettingsRepository,
        secrets_store: SecretsStore,
        base_dir: Path,
        doctor_service: DependencyDoctorService | None = None,
        webhook_service_factory: Callable[[str], DiscordWebhookService] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._settings_repo = settings_repo
        self._secrets_store = secrets_store
        self._base_dir = base_dir
        self._doctor_service = doctor_service
        self._webhook_service_factory = webhook_service_factory

        self._suppress_dirty_tracking: bool = False
        self._saved_snapshot: _SettingsFormSnapshot | None = None
        self._webhook_thread: QThread | None = None
        self._webhook_worker: WebhookTestWorker | None = None
        self._active_webhook_url: str = ""
        self._shutting_down: bool = False
        self._active_theme: ThemeMode = ThemeMode.DARK
        self._secret_visibility_controls: list[tuple[QLineEdit, QAction]] = []

        self._saved_feedback_timer = QTimer(self)
        self._saved_feedback_timer.setSingleShot(True)
        self._saved_feedback_timer.setInterval(SETTINGS_SAVED_FEEDBACK_DURATION_MS)
        self._saved_feedback_timer.timeout.connect(self._on_saved_feedback_timeout)

        self._init_ui()
        self._connect_dirty_tracking_signals()
        self.load_data()

    def _init_ui(self) -> None:
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # 1. Consistent 56px Top Action Bar
        topbar = QFrame(self)
        topbar.setProperty("class", "topbar")
        top_layout = QHBoxLayout(topbar)
        top_layout.setContentsMargins(LAYOUT_MARGIN_STD, 10, LAYOUT_MARGIN_STD, 10)
        top_layout.setSpacing(LAYOUT_SPACING_STD)

        title_label = QLabel(ui_strings.SETTINGS_TITLE, topbar)
        title_label.setProperty("class", "title")
        top_layout.addWidget(title_label)
        top_layout.addStretch(1)

        self._save_status_pill = QLabel("", topbar)
        self._save_status_pill.setProperty("class", "pill-neutral")
        self._save_status_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._save_status_pill.setVisible(False)
        top_layout.addWidget(
            self._save_status_pill, alignment=Qt.AlignmentFlag.AlignVCenter
        )

        self._reset_btn = QPushButton(ui_strings.SETTINGS_BTN_RESET, topbar)
        self._reset_btn.clicked.connect(self.reset_defaults)
        top_layout.addWidget(self._reset_btn)

        self._save_btn = QPushButton(ui_strings.SETTINGS_BTN_SAVE, topbar)
        self._save_btn.setProperty("class", "primary")
        self._save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._save_btn.clicked.connect(self.save_data)
        top_layout.addWidget(self._save_btn)

        main_layout.addWidget(topbar)

        # 2. Scrollable Readable Form (max-width 760px, clean hairline sections)
        scroll_area = QScrollArea(self)
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QFrame.Shape.NoFrame)

        outer = QWidget()
        outer_layout = QHBoxLayout(outer)
        outer_layout.setContentsMargins(24, 20, 24, 28)
        outer_layout.setSpacing(0)

        container = QWidget(outer)
        container.setMinimumWidth(680)
        container.setMaximumWidth(860)
        container_layout = QVBoxLayout(container)
        container_layout.setContentsMargins(0, 0, 0, 0)
        container_layout.setSpacing(20)

        # Section 1: Appearance & Scan Defaults
        opts_panel = QFrame(container)
        opts_panel.setProperty("class", "panel")
        opts_layout = QVBoxLayout(opts_panel)
        opts_layout.setContentsMargins(16, 14, 16, 16)
        opts_layout.setSpacing(12)

        opts_title = QLabel(ui_strings.SETTINGS_SECTION_GENERAL, opts_panel)
        opts_title.setProperty("class", "section-label")
        opts_layout.addWidget(opts_title)

        opts_grid = QGridLayout()
        opts_grid.setHorizontalSpacing(14)
        opts_grid.setVerticalSpacing(10)

        opts_grid.addWidget(QLabel(ui_strings.SETTINGS_LABEL_THEME, opts_panel), 0, 0)
        self._theme_combo = QComboBox(opts_panel)
        self._theme_combo.addItems(
            [ThemeMode.DARK.value, ThemeMode.LIGHT.value, ThemeMode.SYSTEM.value]
        )
        opts_grid.addWidget(self._theme_combo, 0, 1)

        opts_grid.addWidget(
            QLabel(ui_strings.SETTINGS_LABEL_SCAN_MODE, opts_panel), 0, 2
        )
        self._scan_combo = QComboBox(opts_panel)
        self._scan_combo.addItems(
            [ScanMode.QUICK.value, ScanMode.LONG.value, ScanMode.BOTH.value]
        )
        opts_grid.addWidget(self._scan_combo, 0, 3)

        opts_grid.addWidget(
            QLabel(ui_strings.SETTINGS_LABEL_FP_WORKERS, opts_panel), 1, 0
        )
        self._workers_spin = QSpinBox(opts_panel)
        self._workers_spin.setRange(MIN_POSITIVE_INT, 32)
        opts_grid.addWidget(self._workers_spin, 1, 1)

        opts_layout.addLayout(opts_grid)
        container_layout.addWidget(opts_panel)

        # Section 2: Download Resilience
        resilience_panel = QFrame(container)
        resilience_panel.setProperty("class", "panel")
        resilience_layout = QVBoxLayout(resilience_panel)
        resilience_layout.setContentsMargins(16, 14, 16, 16)
        resilience_layout.setSpacing(10)

        resilience_title = QLabel(
            ui_strings.SETTINGS_SECTION_DOWNLOAD_RESILIENCE, resilience_panel
        )
        resilience_title.setProperty("class", "section-label")
        resilience_layout.addWidget(resilience_title)

        resilience_desc = QLabel(
            ui_strings.SETTINGS_DOWNLOAD_RESILIENCE_DESC, resilience_panel
        )
        resilience_desc.setProperty("class", "muted")
        resilience_desc.setWordWrap(True)
        resilience_layout.addWidget(resilience_desc)

        resilience_grid = QGridLayout()
        resilience_grid.setHorizontalSpacing(14)
        resilience_grid.setVerticalSpacing(10)

        resilience_grid.addWidget(
            QLabel(ui_strings.SETTINGS_LABEL_MAX_DOWNLOADS, resilience_panel), 0, 0
        )
        self._downloads_spin = QSpinBox(resilience_panel)
        self._downloads_spin.setRange(MIN_POSITIVE_INT, 16)
        resilience_grid.addWidget(self._downloads_spin, 0, 1)

        resilience_grid.addWidget(
            QLabel(ui_strings.SETTINGS_LABEL_SOCKET_TIMEOUT, resilience_panel), 0, 2
        )
        self._socket_timeout_spin = QSpinBox(resilience_panel)
        self._socket_timeout_spin.setRange(
            MIN_DOWNLOAD_SOCKET_TIMEOUT_SECONDS,
            MAX_DOWNLOAD_SOCKET_TIMEOUT_SECONDS,
        )
        self._socket_timeout_spin.setSingleStep(5)
        resilience_grid.addWidget(self._socket_timeout_spin, 0, 3)

        resilience_grid.addWidget(
            QLabel(ui_strings.SETTINGS_LABEL_MAX_RETRIES, resilience_panel), 1, 0
        )
        self._max_retries_spin = QSpinBox(resilience_panel)
        self._max_retries_spin.setRange(
            MIN_DOWNLOAD_MAX_RETRIES,
            MAX_DOWNLOAD_MAX_RETRIES,
        )
        resilience_grid.addWidget(self._max_retries_spin, 1, 1)

        resilience_grid.addWidget(
            QLabel(ui_strings.SETTINGS_LABEL_REQUEST_DELAY, resilience_panel), 1, 2
        )
        self._request_delay_spin = QDoubleSpinBox(resilience_panel)
        self._request_delay_spin.setRange(
            MIN_DOWNLOAD_REQUEST_DELAY_SECONDS,
            MAX_DOWNLOAD_REQUEST_DELAY_SECONDS,
        )
        self._request_delay_spin.setDecimals(2)
        self._request_delay_spin.setSingleStep(0.1)
        resilience_grid.addWidget(self._request_delay_spin, 1, 3)

        self._force_ipv4_cb = QCheckBox(
            ui_strings.SETTINGS_LABEL_FORCE_IPV4, resilience_panel
        )
        self._force_ipv4_cb.setToolTip(ui_strings.SETTINGS_FORCE_IPV4_TOOLTIP)
        resilience_grid.addWidget(self._force_ipv4_cb, 2, 0, 1, 2)

        resilience_layout.addLayout(resilience_grid)
        container_layout.addWidget(resilience_panel)

        # Section 2: Workspace Directories
        paths_panel = QFrame(container)
        paths_panel.setProperty("class", "panel")
        paths_layout = QVBoxLayout(paths_panel)
        paths_layout.setContentsMargins(16, 14, 16, 16)
        paths_layout.setSpacing(12)

        paths_title = QLabel(ui_strings.SETTINGS_SECTION_PATHS, paths_panel)
        paths_title.setProperty("class", "section-label")
        paths_layout.addWidget(paths_title)

        paths_grid = QGridLayout()
        paths_grid.setHorizontalSpacing(10)
        paths_grid.setVerticalSpacing(8)

        self._db_dir_edit = self._create_path_row(
            ui_strings.SETTINGS_PATH_BUILTIN_DB, 0, paths_grid, paths_panel
        )
        self._archive_dir_edit = self._create_path_row(
            ui_strings.SETTINGS_PATH_ARCHIVE, 1, paths_grid, paths_panel
        )
        self._output_dir_edit = self._create_path_row(
            ui_strings.SETTINGS_PATH_OUTPUT, 2, paths_grid, paths_panel
        )
        self._logs_dir_edit = self._create_path_row(
            ui_strings.SETTINGS_PATH_LOGS, 3, paths_grid, paths_panel
        )

        paths_layout.addLayout(paths_grid)
        container_layout.addWidget(paths_panel)

        # Section 3: Long Scan Acoustic Variations
        long_scan_panel = QFrame(container)
        long_scan_panel.setProperty("class", "panel")
        long_scan_layout = QVBoxLayout(long_scan_panel)
        long_scan_layout.setContentsMargins(16, 14, 16, 16)
        long_scan_layout.setSpacing(10)

        long_scan_title = QLabel(ui_strings.SETTINGS_SECTION_LONG_SCAN, long_scan_panel)
        long_scan_title.setProperty("class", "section-label")
        long_scan_layout.addWidget(long_scan_title)

        long_scan_desc = QLabel(
            ui_strings.SETTINGS_LONG_SCAN_DESC,
            long_scan_panel,
        )
        long_scan_desc.setProperty("class", "muted")
        long_scan_desc.setWordWrap(True)
        long_scan_layout.addWidget(long_scan_desc)

        long_scan_grid = QGridLayout()
        long_scan_grid.setHorizontalSpacing(10)
        long_scan_grid.setVerticalSpacing(8)

        long_scan_grid.addWidget(
            QLabel(ui_strings.SETTINGS_LABEL_SEMITONES, long_scan_panel), 0, 0
        )
        self._semitones_edit = QLineEdit(long_scan_panel)
        self._semitones_edit.setPlaceholderText(ui_strings.SETTINGS_SEMITONES_PLACEHOLDER)
        self._semitones_edit.setToolTip(ui_strings.SETTINGS_SEMITONES_TOOLTIP)
        long_scan_grid.addWidget(self._semitones_edit, 0, 1)

        long_scan_grid.addWidget(
            QLabel(ui_strings.SETTINGS_LABEL_SPEED_DRIFTS, long_scan_panel), 1, 0
        )
        self._speed_drifts_edit = QLineEdit(long_scan_panel)
        self._speed_drifts_edit.setPlaceholderText(
            ui_strings.SETTINGS_SPEED_DRIFTS_PLACEHOLDER
        )
        self._speed_drifts_edit.setToolTip(ui_strings.SETTINGS_SPEED_DRIFTS_TOOLTIP)
        long_scan_grid.addWidget(self._speed_drifts_edit, 1, 1)

        long_scan_layout.addLayout(long_scan_grid)
        container_layout.addWidget(long_scan_panel)

        # Section 4: Cloud Recognition & Notifications
        secrets_panel = QFrame(container)
        secrets_panel.setProperty("class", "panel")
        secrets_layout = QVBoxLayout(secrets_panel)
        secrets_layout.setContentsMargins(16, 14, 16, 16)
        secrets_layout.setSpacing(10)

        secrets_title = QLabel(ui_strings.SETTINGS_SECTION_SECRETS, secrets_panel)
        secrets_title.setProperty("class", "section-label")
        secrets_layout.addWidget(secrets_title)

        self._secrets_grid = QGridLayout()
        self._secrets_grid.setHorizontalSpacing(10)
        self._secrets_grid.setVerticalSpacing(8)
        self._secrets_grid.setColumnStretch(2, 1)

        self._acoustid_edit, self._acoustid_status_pill = self._create_secret_row(
            ui_strings.SETTINGS_LABEL_ACOUSTID, 0, self._secrets_grid, secrets_panel
        )
        self._audiotag_edit, self._audiotag_status_pill = self._create_secret_row(
            ui_strings.SETTINGS_LABEL_AUDIOTAG, 1, self._secrets_grid, secrets_panel
        )

        self._test_webhook_btn = QPushButton(
            ui_strings.SETTINGS_BTN_TEST_WEBHOOK, secrets_panel
        )
        self._test_webhook_btn.clicked.connect(self.test_discord_webhook)

        self._discord_edit, self._discord_status_pill = self._create_secret_row(
            ui_strings.SETTINGS_LABEL_DISCORD_WEBHOOK,
            2,
            self._secrets_grid,
            secrets_panel,
            trailing_button=self._test_webhook_btn,
        )

        self._webhook_feedback_pill = QLabel("", secrets_panel)
        self._webhook_feedback_pill.setProperty("class", "pill-neutral")
        self._webhook_feedback_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._webhook_feedback_pill.setVisible(False)
        self._secrets_grid.addWidget(
            self._webhook_feedback_pill,
            3,
            2,
            alignment=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
        )

        secrets_layout.addLayout(self._secrets_grid)
        container_layout.addWidget(secrets_panel)

        # Section 5: External Binaries (Dependency Doctor)
        diag_panel = QFrame(container)
        diag_panel.setProperty("class", "panel")
        diag_layout = QHBoxLayout(diag_panel)
        diag_layout.setContentsMargins(16, 14, 16, 14)
        diag_layout.setSpacing(16)

        diag_text_col = QVBoxLayout()
        diag_text_col.setSpacing(4)
        diag_title = QLabel(ui_strings.SETTINGS_SECTION_DIAGNOSTICS, diag_panel)
        diag_title.setProperty("class", "section-label")
        diag_text_col.addWidget(diag_title)

        diag_desc = QLabel(ui_strings.SETTINGS_DIAG_DESCRIPTION, diag_panel)
        diag_desc.setProperty("class", "muted")
        diag_desc.setWordWrap(True)
        diag_text_col.addWidget(diag_desc)
        diag_layout.addLayout(diag_text_col, stretch=1)

        self._open_doctor_btn = QPushButton(
            ui_strings.SETTINGS_BTN_OPEN_DOCTOR, diag_panel
        )
        self._open_doctor_btn.clicked.connect(self.open_dependency_doctor)
        diag_layout.addWidget(self._open_doctor_btn)

        container_layout.addWidget(diag_panel)
        container_layout.addStretch(1)

        outer_layout.addWidget(container, stretch=1)
        outer_layout.addStretch(1)

        scroll_area.setWidget(outer)
        main_layout.addWidget(scroll_area, stretch=1)

    def _create_path_row(self, label_text: str, row: int, grid: QGridLayout, parent: QWidget) -> QLineEdit:
        grid.addWidget(QLabel(label_text, parent), row, 0)
        edit = QLineEdit(parent)
        grid.addWidget(edit, row, 1)

        browse_btn = QPushButton(ui_strings.SETTINGS_BTN_BROWSE, parent)
        browse_btn.clicked.connect(lambda: self._browse_folder(edit))
        grid.addWidget(browse_btn, row, 2)

        open_btn = QPushButton(ui_strings.SETTINGS_BTN_OPEN, parent)
        open_btn.setProperty("class", "ghost")
        open_btn.clicked.connect(lambda: self._open_folder(edit))
        grid.addWidget(open_btn, row, 3)
        return edit

    def _create_secret_row(
        self,
        label_text: str,
        row: int,
        grid: QGridLayout,
        parent: QWidget,
        trailing_button: QPushButton | None = None,
    ) -> tuple[QLineEdit, QLabel]:
        grid.addWidget(QLabel(label_text, parent), row, 0)

        status_pill = QLabel(ui_strings.SETTINGS_CREDENTIAL_NOT_SET, parent)
        status_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._set_pill_class(status_pill, "pill-neutral")
        grid.addWidget(status_pill, row, 1, alignment=Qt.AlignmentFlag.AlignVCenter)

        edit = QLineEdit(parent)
        edit.setEchoMode(QLineEdit.EchoMode.Password)

        pal = get_palette(self._active_theme)
        toggle_action = edit.addAction(
            get_icon("eye", pal.text_secondary, 15),
            QLineEdit.ActionPosition.TrailingPosition,
        )
        toggle_action.setToolTip(ui_strings.SETTINGS_BTN_SHOW)
        toggle_action.triggered.connect(
            lambda _checked=False, e=edit, a=toggle_action: self._toggle_echo(e, a)
        )
        self._secret_visibility_controls.append((edit, toggle_action))

        if trailing_button is not None:
            row_layout = QHBoxLayout()
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(LAYOUT_SPACING_SMALL)
            row_layout.addWidget(edit, stretch=1)
            row_layout.addWidget(trailing_button)
            grid.addLayout(row_layout, row, 2)
        else:
            grid.addWidget(edit, row, 2)

        return edit, status_pill

    def apply_theme(self, theme: ThemeMode) -> None:
        """Retint inline SVG visibility icons to match the active Light or Dark palette."""
        self._active_theme = theme
        pal = get_palette(theme)
        for edit, action in self._secret_visibility_controls:
            icon_name = (
                "eye" if edit.echoMode() == QLineEdit.EchoMode.Password else "eye_off"
            )
            action.setIcon(get_icon(icon_name, pal.text_secondary, 15))

    def _refresh_credential_pills(self, secrets: SecretCredentials) -> None:
        """Update persisted per-credential status pills without exposing secret values."""
        entries = (
            (self._acoustid_status_pill, secrets.acoustid_api_key),
            (self._audiotag_status_pill, secrets.audiotag_api_key),
            (self._discord_status_pill, secrets.discord_webhook_url),
        )
        for pill, raw_value in entries:
            is_configured = bool(raw_value and raw_value.strip())
            pill.setToolTip("")
            if is_configured:
                pill.setText(ui_strings.SETTINGS_CREDENTIAL_CONFIGURED)
                self._set_pill_class(pill, "pill-ok")
            else:
                pill.setText(ui_strings.SETTINGS_CREDENTIAL_NOT_SET)
                self._set_pill_class(pill, "pill-neutral")

    @staticmethod
    def _set_pill_class(label: QLabel, pill_class: str) -> None:
        """Update a QLabel's dynamic QSS pill class and force style repolish."""
        label.setStyleSheet("")
        label.setProperty("class", pill_class)
        label.style().unpolish(label)
        label.style().polish(label)
        label.updateGeometry()

    def _connect_dirty_tracking_signals(self) -> None:
        """Connect change signals from all editable form controls to dirty-state evaluation."""
        self._theme_combo.currentTextChanged.connect(self._on_form_field_changed)
        self._scan_combo.currentTextChanged.connect(self._on_form_field_changed)
        self._downloads_spin.valueChanged.connect(self._on_form_field_changed)
        self._socket_timeout_spin.valueChanged.connect(self._on_form_field_changed)
        self._max_retries_spin.valueChanged.connect(self._on_form_field_changed)
        self._request_delay_spin.valueChanged.connect(self._on_form_field_changed)
        self._force_ipv4_cb.toggled.connect(self._on_form_field_changed)
        self._workers_spin.valueChanged.connect(self._on_form_field_changed)
        for line_edit in (
            self._db_dir_edit,
            self._archive_dir_edit,
            self._output_dir_edit,
            self._logs_dir_edit,
            self._semitones_edit,
            self._speed_drifts_edit,
            self._acoustid_edit,
            self._audiotag_edit,
            self._discord_edit,
        ):
            line_edit.textChanged.connect(self._on_form_field_changed)
        self._discord_edit.textChanged.connect(self._on_discord_url_changed)

    def _capture_form_snapshot(self) -> _SettingsFormSnapshot:
        """Capture a normalized snapshot of all editable controls in the form."""
        return _SettingsFormSnapshot(
            db_dir=self._db_dir_edit.text().strip(),
            archive_dir=self._archive_dir_edit.text().strip(),
            output_dir=self._output_dir_edit.text().strip(),
            logs_dir=self._logs_dir_edit.text().strip(),
            theme=self._theme_combo.currentText(),
            scan_mode=self._scan_combo.currentText(),
            max_concurrent_downloads=self._downloads_spin.value(),
            download_socket_timeout_seconds=self._socket_timeout_spin.value(),
            download_max_retries=self._max_retries_spin.value(),
            download_request_delay_seconds=round(self._request_delay_spin.value(), 2),
            download_force_ipv4=self._force_ipv4_cb.isChecked(),
            fp_worker_count=self._workers_spin.value(),
            long_scan_semitones=self._semitones_edit.text().strip(),
            long_scan_speed_drifts=self._speed_drifts_edit.text().strip(),
            acoustid_hash=_hash_secret(self._acoustid_edit.text()),
            audiotag_hash=_hash_secret(self._audiotag_edit.text()),
            discord_webhook_hash=_hash_secret(self._discord_edit.text()),
        )

    @property
    def is_dirty(self) -> bool:
        """Return True when current normalized form values differ from the last saved snapshot."""
        if self._saved_snapshot is None:
            return False
        return self._capture_form_snapshot() != self._saved_snapshot

    def _update_dirty_state(self) -> None:
        """Synchronize the topbar status pill with the current dirty state."""
        self._saved_feedback_timer.stop()
        if self.is_dirty:
            self._save_status_pill.setText(ui_strings.SETTINGS_STATUS_UNSAVED)
            self._set_pill_class(self._save_status_pill, "pill-warn")
            self._save_status_pill.setVisible(True)
        else:
            self._save_status_pill.setVisible(False)

    @Slot()
    def _on_form_field_changed(self) -> None:
        """Handle edits to any form control unless programmatic population is suppressed."""
        if self._suppress_dirty_tracking:
            return
        self._update_dirty_state()

    @Slot()
    def _on_saved_feedback_timeout(self) -> None:
        """Auto-hide the temporary 'Settings saved' pill if the form is still clean."""
        if not self.is_dirty:
            self._save_status_pill.setVisible(False)

    @Slot()
    def _on_discord_url_changed(self) -> None:
        """Clear any stale webhook verification badge when the URL text changes."""
        self._webhook_feedback_pill.setVisible(False)
        self._webhook_feedback_pill.setToolTip("")

    @staticmethod
    def _sanitize_save_error(error_text: str, secrets: SecretCredentials) -> str:
        """Strip any raw webhook URL or API key tokens from persistence error diagnostics."""
        sanitized = redact_webhook_url(error_text, secrets.discord_webhook_url)
        for secret in (secrets.acoustid_api_key, secrets.audiotag_api_key):
            if secret:
                sanitized = sanitized.replace(secret, REDACTED_SECRET_PLACEHOLDER)
        return sanitized

    def _browse_folder(self, target_edit: QLineEdit) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self, ui_strings.SETTINGS_DIALOG_SELECT_DIR, target_edit.text()
        )
        if chosen:
            target_edit.setText(chosen)

    def _open_folder(self, target_edit: QLineEdit) -> None:
        raw_path = target_edit.text().strip()
        if not raw_path:
            return
        folder = Path(raw_path)
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _toggle_echo(self, edit: QLineEdit, action: QAction) -> None:
        pal = get_palette(self._active_theme)
        if edit.echoMode() == QLineEdit.EchoMode.Password:
            edit.setEchoMode(QLineEdit.EchoMode.Normal)
            action.setIcon(get_icon("eye_off", pal.text_secondary, 15))
            action.setToolTip(ui_strings.SETTINGS_BTN_HIDE)
        else:
            edit.setEchoMode(QLineEdit.EchoMode.Password)
            action.setIcon(get_icon("eye", pal.text_secondary, 15))
            action.setToolTip(ui_strings.SETTINGS_BTN_SHOW)

    @Slot()
    def test_discord_webhook(self) -> None:
        """Dispatch a non-blocking test notification to verify Discord webhook connectivity."""
        if self._shutting_down or self._webhook_thread is not None:
            return

        url = self._discord_edit.text().strip()
        if not url:
            self._webhook_feedback_pill.setText(ui_strings.SETTINGS_WEBHOOK_EMPTY_WARNING)
            self._set_pill_class(self._webhook_feedback_pill, "pill-warn")
            self._webhook_feedback_pill.setToolTip("")
            self._webhook_feedback_pill.setVisible(True)
            self.log_requested.emit(ui_strings.SETTINGS_LOG_WEBHOOK_EMPTY)
            return

        self._active_webhook_url = url
        self._test_webhook_btn.setEnabled(False)
        self._test_webhook_btn.setText(ui_strings.SETTINGS_BTN_TESTING_WEBHOOK)
        self._webhook_feedback_pill.setVisible(False)
        self._webhook_feedback_pill.setToolTip("")

        thread = QThread(self)
        worker = WebhookTestWorker(
            url,
            service_factory=self._webhook_service_factory,
        )
        self._webhook_thread = thread
        self._webhook_worker = worker

        attach_worker_lifecycle(
            thread,
            worker,
            start_slot=worker.run,
            on_teardown=self._on_webhook_test_teardown,
        )
        worker.test_completed.connect(self._on_webhook_test_completed)

        thread.start()

    @Slot(bool, str)
    def _on_webhook_test_completed(self, ok: bool, detail: str) -> None:
        """Render redacted inline feedback and log diagnostics when webhook verification finishes."""
        if self._shutting_down:
            return

        safe_detail = redact_webhook_url(detail, self._active_webhook_url)
        tooltip = (
            safe_detail
            if len(safe_detail) <= WEBHOOK_TOOLTIP_MAX_LENGTH
            else f"{safe_detail[: WEBHOOK_TOOLTIP_MAX_LENGTH - 3]}..."
        )
        if ok:
            self._webhook_feedback_pill.setText(ui_strings.SETTINGS_WEBHOOK_VERIFIED)
            self._set_pill_class(self._webhook_feedback_pill, "pill-ok")
            self._webhook_feedback_pill.setToolTip(tooltip)
            self._webhook_feedback_pill.setVisible(True)
            self.log_requested.emit(
                ui_strings.SETTINGS_LOG_WEBHOOK_SUCCESS_FMT.format(message=safe_detail)
            )
        else:
            self._webhook_feedback_pill.setText(ui_strings.SETTINGS_WEBHOOK_FAILED)
            self._set_pill_class(self._webhook_feedback_pill, "pill-error")
            self._webhook_feedback_pill.setToolTip(tooltip)
            self._webhook_feedback_pill.setVisible(True)
            self.log_requested.emit(
                ui_strings.SETTINGS_LOG_WEBHOOK_FAILED_FMT.format(message=safe_detail)
            )

    @Slot()
    def _on_webhook_test_teardown(self) -> None:
        """Finalize finished webhook QThread and restore the Test Webhook button."""
        sender = self.sender()
        if sender is not None and sender is not self._webhook_thread:
            if isinstance(sender, QThread):
                finalize_finished_qthread(sender)
            return

        thread = self._webhook_thread
        worker = self._webhook_worker
        self._webhook_thread = None
        self._webhook_worker = None
        finalize_finished_qthread(thread, worker=worker)
        del worker
        self._test_webhook_btn.setText(ui_strings.SETTINGS_BTN_TEST_WEBHOOK)
        self._test_webhook_btn.setEnabled(True)

    def request_cancel(self) -> None:
        """Stop save-feedback timer, block new tests, and cooperatively cancel active webhook test."""
        self._shutting_down = True
        self._saved_feedback_timer.stop()
        worker = self._webhook_worker
        if worker is not None:
            try:
                if shiboken6.isValid(worker):
                    worker.cancel()
            except RuntimeError:
                pass

    def shutdown_worker(self, timeout_ms: int = WORKER_SHUTDOWN_TIMEOUT_MS) -> bool:
        """Stop active WebhookTestWorker thread boundedly before window teardown."""
        self.request_cancel()
        thread = self._webhook_thread
        worker = self._webhook_worker

        disconnected = False

        def _disconnect() -> None:
            nonlocal disconnected
            if disconnected:
                return
            disconnected = True
            if worker is not None:
                try:
                    if shiboken6.isValid(worker):
                        worker.test_completed.disconnect(self._on_webhook_test_completed)
                except (RuntimeError, TypeError):
                    pass
            if thread is not None:
                try:
                    if shiboken6.isValid(thread):
                        thread.finished.disconnect(self._on_webhook_test_teardown)
                except (RuntimeError, TypeError):
                    pass

        _disconnect()
        stopped = shutdown_qthread(
            thread,
            worker,
            timeout_ms=timeout_ms,
            disconnect_signals=_disconnect,
        )
        self._webhook_worker = None
        self._webhook_thread = None
        return stopped

    @Slot()
    def load_data(self) -> None:
        """Load settings from SQLite and secrets from .secrets.json into UI fields."""
        settings = self._settings_repo.load()
        secrets = self._secrets_store.load()

        self._suppress_dirty_tracking = True
        try:
            self._db_dir_edit.setText(str(settings.paths.db_dir))
            self._output_dir_edit.setText(str(settings.paths.output_dir))
            self._logs_dir_edit.setText(str(settings.paths.logs_dir))
            self._archive_dir_edit.setText(str(settings.paths.archive_dir))

            self._theme_combo.setCurrentText(settings.theme.value)
            self._scan_combo.setCurrentText(settings.scan_mode.value)
            self._downloads_spin.setValue(settings.max_concurrent_downloads)
            self._socket_timeout_spin.setValue(settings.download_socket_timeout_seconds)
            self._max_retries_spin.setValue(settings.download_max_retries)
            self._request_delay_spin.setValue(settings.download_request_delay_seconds)
            self._force_ipv4_cb.setChecked(settings.download_force_ipv4)
            self._workers_spin.setValue(settings.fp_worker_count)

            self._semitones_edit.setText(
                ", ".join(str(s) for s in settings.long_scan_semitones)
            )
            self._speed_drifts_edit.setText(
                ", ".join(str(d) for d in settings.long_scan_speed_drifts)
            )

            self._acoustid_edit.setText(secrets.acoustid_api_key)
            self._audiotag_edit.setText(secrets.audiotag_api_key)
            self._discord_edit.setText(secrets.discord_webhook_url)
        finally:
            self._suppress_dirty_tracking = False

        self._saved_feedback_timer.stop()
        self._saved_snapshot = self._capture_form_snapshot()
        self.apply_theme(settings.theme)
        self._refresh_credential_pills(secrets)
        self._save_status_pill.setVisible(False)

    @Slot()
    def save_data(self) -> None:
        """Collect form values, validate, and persist to SQLite and .secrets.json."""
        current = self._settings_repo.load()
        paths = WorkspacePaths(
            db_dir=Path(self._db_dir_edit.text().strip()),
            output_dir=Path(self._output_dir_edit.text().strip()),
            logs_dir=Path(self._logs_dir_edit.text().strip()),
            bin_dir=current.paths.bin_dir,
            archive_dir=Path(self._archive_dir_edit.text().strip()),
        )

        semitones = _parse_float_sequence(
            self._semitones_edit.text(),
            DEFAULT_LONG_SCAN_SEMITONE_STEPS,
        )
        speed_drifts = _parse_float_sequence(
            self._speed_drifts_edit.text(),
            DEFAULT_LONG_SCAN_SPEED_DRIFT_STEPS,
        )

        settings = replace(
            current,
            paths=paths,
            theme=ThemeMode(self._theme_combo.currentText()),
            scan_mode=ScanMode(self._scan_combo.currentText()),
            max_concurrent_downloads=self._downloads_spin.value(),
            download_socket_timeout_seconds=self._socket_timeout_spin.value(),
            download_max_retries=self._max_retries_spin.value(),
            download_request_delay_seconds=round(self._request_delay_spin.value(), 2),
            download_force_ipv4=self._force_ipv4_cb.isChecked(),
            fp_worker_count=self._workers_spin.value(),
            long_scan_semitones=semitones,
            long_scan_speed_drifts=speed_drifts,
            allow_cloud_long_scan=current.allow_cloud_long_scan,
        )

        secrets = SecretCredentials(
            acoustid_api_key=self._acoustid_edit.text().strip(),
            audiotag_api_key=self._audiotag_edit.text().strip(),
            discord_webhook_url=self._discord_edit.text().strip(),
        )

        try:
            paths.ensure_directories()
            self._settings_repo.save(settings)
            self._secrets_store.save(secrets)
        except Exception as exc:
            self._saved_feedback_timer.stop()
            self._save_status_pill.setText(ui_strings.SETTINGS_STATUS_SAVE_FAILED)
            self._set_pill_class(self._save_status_pill, "pill-error")
            self._save_status_pill.setVisible(True)
            safe_error = self._sanitize_save_error(str(exc), secrets)
            self.log_requested.emit(
                ui_strings.SETTINGS_LOG_SAVE_FAILED_FMT.format(error=safe_error)
            )
            return

        self._saved_snapshot = self._capture_form_snapshot()
        self._refresh_credential_pills(secrets)
        self._save_status_pill.setText(ui_strings.SETTINGS_STATUS_SAVED)
        self._set_pill_class(self._save_status_pill, "pill-ok")
        self._save_status_pill.setVisible(True)
        self._saved_feedback_timer.start(SETTINGS_SAVED_FEEDBACK_DURATION_MS)

        self.log_requested.emit(ui_strings.SETTINGS_LOG_SAVED)
        self.settings_saved.emit(settings)

    @Slot()
    def reset_defaults(self) -> None:
        """Reset non-secret inputs to standard base_dir defaults."""
        defaults = AppSettings.default(self._base_dir)
        self._suppress_dirty_tracking = True
        try:
            self._db_dir_edit.setText(str(defaults.paths.db_dir))
            self._output_dir_edit.setText(str(defaults.paths.output_dir))
            self._logs_dir_edit.setText(str(defaults.paths.logs_dir))
            self._archive_dir_edit.setText(str(defaults.paths.archive_dir))

            self._theme_combo.setCurrentText(defaults.theme.value)
            self._scan_combo.setCurrentText(defaults.scan_mode.value)
            self._downloads_spin.setValue(defaults.max_concurrent_downloads)
            self._socket_timeout_spin.setValue(defaults.download_socket_timeout_seconds)
            self._max_retries_spin.setValue(defaults.download_max_retries)
            self._request_delay_spin.setValue(defaults.download_request_delay_seconds)
            self._force_ipv4_cb.setChecked(defaults.download_force_ipv4)
            self._workers_spin.setValue(defaults.fp_worker_count)

            self._semitones_edit.setText(
                ", ".join(str(s) for s in defaults.long_scan_semitones)
            )
            self._speed_drifts_edit.setText(
                ", ".join(str(d) for d in defaults.long_scan_speed_drifts)
            )
        finally:
            self._suppress_dirty_tracking = False

        self._update_dirty_state()

    @Slot()
    def open_dependency_doctor(self) -> None:
        """Open the modal DependencyDoctorDialog on demand."""
        if self._doctor_service is None:
            self.log_requested.emit(ui_strings.SETTINGS_LOG_DOCTOR_UNAVAILABLE)
            return

        from src.ui.views.dependency_doctor_view import DependencyDoctorDialog
        dialog = DependencyDoctorDialog(self._doctor_service, self)
        dialog.doctor_view.log_requested.connect(self.log_requested)
        dialog.exec()
