"""Settings view for configuring workspace paths, defaults, and API credentials."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from PySide6.QtCore import Qt, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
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

from src.core.config.constants import (
    DEFAULT_LONG_SCAN_SEMITONE_STEPS,
    DEFAULT_LONG_SCAN_SPEED_DRIFT_STEPS,
    DEFAULT_MAX_CONCURRENT_DOWNLOADS,
    MIN_POSITIVE_INT,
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
from src.core.process.dependency_doctor import DependencyDoctorService
from src.ui import strings as ui_strings
from src.ui.theme import (

    CARD_BORDER_RADIUS,
    FONT_SIZE_BODY,
    FONT_SIZE_HEADER,
    FONT_SIZE_SMALL,
    FONT_SIZE_SUBHEADER,
    FONT_SIZE_TITLE,
    LAYOUT_MARGIN_STD,
    LAYOUT_SPACING_STD,
)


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
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._settings_repo = settings_repo
        self._secrets_store = secrets_store
        self._base_dir = base_dir
        self._doctor_service = doctor_service

        self._init_ui()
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

        opts_grid.addWidget(QLabel("Interface Theme", opts_panel), 0, 0)
        self._theme_combo = QComboBox(opts_panel)
        self._theme_combo.addItems(
            [ThemeMode.DARK.value, ThemeMode.LIGHT.value, ThemeMode.SYSTEM.value]
        )
        opts_grid.addWidget(self._theme_combo, 0, 1)

        opts_grid.addWidget(QLabel("Default Scan Mode", opts_panel), 0, 2)
        self._scan_combo = QComboBox(opts_panel)
        self._scan_combo.addItems(
            [ScanMode.QUICK.value, ScanMode.LONG.value, ScanMode.BOTH.value]
        )
        opts_grid.addWidget(self._scan_combo, 0, 3)

        opts_grid.addWidget(QLabel("Max Concurrent Downloads", opts_panel), 1, 0)
        self._downloads_spin = QSpinBox(opts_panel)
        self._downloads_spin.setRange(MIN_POSITIVE_INT, 16)
        opts_grid.addWidget(self._downloads_spin, 1, 1)

        opts_grid.addWidget(QLabel("Fingerprint Workers", opts_panel), 1, 2)
        self._workers_spin = QSpinBox(opts_panel)
        self._workers_spin.setRange(MIN_POSITIVE_INT, 32)
        opts_grid.addWidget(self._workers_spin, 1, 3)

        opts_layout.addLayout(opts_grid)
        container_layout.addWidget(opts_panel)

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

        long_scan_title = QLabel("Long Scan Acoustic Variations", long_scan_panel)
        long_scan_title.setProperty("class", "section-label")
        long_scan_layout.addWidget(long_scan_title)

        long_scan_desc = QLabel(
            "Configure pitch shifts (semitones) and coupled analog speed drift percentages applied during Long Scan.",
            long_scan_panel,
        )
        long_scan_desc.setProperty("class", "muted")
        long_scan_desc.setWordWrap(True)
        long_scan_layout.addWidget(long_scan_desc)

        long_scan_grid = QGridLayout()
        long_scan_grid.setHorizontalSpacing(10)
        long_scan_grid.setVerticalSpacing(8)

        long_scan_grid.addWidget(
            QLabel("Semitone Shifts", long_scan_panel), 0, 0
        )
        self._semitones_edit = QLineEdit(long_scan_panel)
        self._semitones_edit.setPlaceholderText("-2.0, -1.0, -0.5, 0.5, 1.0, 2.0")
        self._semitones_edit.setToolTip(
            "Semitone offsets for independent pitch shifts (rubberband/atempo)."
        )
        long_scan_grid.addWidget(self._semitones_edit, 0, 1)

        long_scan_grid.addWidget(QLabel("Speed Drift (%)", long_scan_panel), 1, 0)
        self._speed_drifts_edit = QLineEdit(long_scan_panel)
        self._speed_drifts_edit.setPlaceholderText("-4.0, -2.0, 2.0, 4.167")
        self._speed_drifts_edit.setToolTip(
            "Coupled speed drift percentages (asetrate/aresample, e.g. -4.0, -2.0, 2.0, 4.167)."
        )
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

        sec_grid = QGridLayout()
        sec_grid.setHorizontalSpacing(8)
        sec_grid.setVerticalSpacing(8)

        self._acoustid_edit = self._create_secret_row(
            "AcoustID API Key", 0, sec_grid, secrets_panel
        )
        self._audiotag_edit = self._create_secret_row(
            "AudioTag API Key", 1, sec_grid, secrets_panel
        )

        sec_grid.addWidget(QLabel("Discord Webhook URL", secrets_panel), 2, 0)
        self._discord_edit = QLineEdit(secrets_panel)
        self._discord_edit.setEchoMode(QLineEdit.EchoMode.Password)
        sec_grid.addWidget(self._discord_edit, 2, 1)

        toggle_discord_btn = QPushButton(ui_strings.SETTINGS_BTN_SHOW, secrets_panel)
        toggle_discord_btn.clicked.connect(
            lambda: self._toggle_echo(self._discord_edit, toggle_discord_btn)
        )
        sec_grid.addWidget(toggle_discord_btn, 2, 2)

        self._test_webhook_btn = QPushButton(
            ui_strings.SETTINGS_BTN_TEST_WEBHOOK, secrets_panel
        )
        self._test_webhook_btn.clicked.connect(self.test_discord_webhook)
        sec_grid.addWidget(self._test_webhook_btn, 2, 3)

        secrets_layout.addLayout(sec_grid)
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

    def _create_secret_row(self, label_text: str, row: int, grid: QGridLayout, parent: QWidget) -> QLineEdit:
        grid.addWidget(QLabel(label_text, parent), row, 0)
        edit = QLineEdit(parent)
        edit.setEchoMode(QLineEdit.EchoMode.Password)
        grid.addWidget(edit, row, 1)

        toggle_btn = QPushButton("Show", parent)
        toggle_btn.clicked.connect(lambda: self._toggle_echo(edit, toggle_btn))
        grid.addWidget(toggle_btn, row, 2)
        return edit

    def _browse_folder(self, target_edit: QLineEdit) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self, "Select Directory", target_edit.text())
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

    def _toggle_echo(self, edit: QLineEdit, button: QPushButton) -> None:
        if edit.echoMode() == QLineEdit.EchoMode.Password:
            edit.setEchoMode(QLineEdit.EchoMode.Normal)
            button.setText("Hide")
        else:
            edit.setEchoMode(QLineEdit.EchoMode.Password)
            button.setText("Show")

    @Slot()
    def test_discord_webhook(self) -> tuple[bool, str]:
        """Dispatch a test notification to verify Discord webhook connectivity."""
        url = self._discord_edit.text().strip()
        if not url:
            msg = "Discord Webhook URL is empty."
            self.log_requested.emit(f"[!] {msg}")
            return False, msg

        service = DiscordWebhookService(url)
        try:
            ok, msg = service.send_test_notification_sync()
            if ok:
                self.log_requested.emit(f"[+] Discord Webhook Test: {msg}")
            else:
                self.log_requested.emit(
                    f"[!] Discord Webhook Test Failed: {msg}")
            return ok, msg
        except Exception as exc:
            msg = str(exc)
            self.log_requested.emit(f"[!] Discord Webhook Test Error: {msg}")
            return False, msg

    @Slot()
    def load_data(self) -> None:
        """Load settings from SQLite and secrets from .secrets.json into UI fields."""
        settings = self._settings_repo.load()
        secrets = self._secrets_store.load()

        self._db_dir_edit.setText(str(settings.paths.db_dir))
        self._output_dir_edit.setText(str(settings.paths.output_dir))
        self._logs_dir_edit.setText(str(settings.paths.logs_dir))
        self._archive_dir_edit.setText(str(settings.paths.archive_dir))

        self._theme_combo.setCurrentText(settings.theme.value)
        self._scan_combo.setCurrentText(settings.scan_mode.value)
        self._downloads_spin.setValue(settings.max_concurrent_downloads)
        self._workers_spin.setValue(settings.fp_worker_count)

        self._semitones_edit.setText(
            ", ".join(str(s) for s in settings.long_scan_semitones))
        self._speed_drifts_edit.setText(
            ", ".join(str(d) for d in settings.long_scan_speed_drifts))

        self._acoustid_edit.setText(secrets.acoustid_api_key)
        self._audiotag_edit.setText(secrets.audiotag_api_key)
        self._discord_edit.setText(secrets.discord_webhook_url)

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

        # Persist and ensure directories
        paths.ensure_directories()
        self._settings_repo.save(settings)
        self._secrets_store.save(secrets)

        self.log_requested.emit(
            "Application settings and secret credentials saved successfully.")
        self.settings_saved.emit(settings)

    @Slot()
    def reset_defaults(self) -> None:
        """Reset inputs to standard base_dir defaults."""
        defaults = AppSettings.default(self._base_dir)
        self._db_dir_edit.setText(str(defaults.paths.db_dir))
        self._output_dir_edit.setText(str(defaults.paths.output_dir))
        self._logs_dir_edit.setText(str(defaults.paths.logs_dir))
        self._archive_dir_edit.setText(str(defaults.paths.archive_dir))

        self._theme_combo.setCurrentText(defaults.theme.value)
        self._scan_combo.setCurrentText(defaults.scan_mode.value)
        self._downloads_spin.setValue(defaults.max_concurrent_downloads)
        self._workers_spin.setValue(defaults.fp_worker_count)

        self._semitones_edit.setText(
            ", ".join(str(s) for s in defaults.long_scan_semitones))
        self._speed_drifts_edit.setText(
            ", ".join(str(d) for d in defaults.long_scan_speed_drifts))

    @Slot()
    def open_dependency_doctor(self) -> None:
        """Open the modal DependencyDoctorDialog on demand."""
        if self._doctor_service is None:
            self.log_requested.emit(
                "Dependency Doctor service is unavailable.")
            return

        from src.ui.views.dependency_doctor_view import DependencyDoctorDialog
        dialog = DependencyDoctorDialog(self._doctor_service, self)
        dialog.doctor_view.log_requested.connect(self.log_requested)
        dialog.exec()
