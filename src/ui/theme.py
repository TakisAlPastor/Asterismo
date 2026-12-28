"""UI theme tokens, neutral zinc palettes, and cohesive QSS stylesheet generator."""

from __future__ import annotations

from dataclasses import dataclass
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from src.core.config.models import ThemeMode


WINDOW_MIN_WIDTH: int = 1120
WINDOW_MIN_HEIGHT: int = 740
SIDEBAR_FIXED_WIDTH: int = 220
TOPBAR_HEIGHT: int = 56
STATUSBAR_HEIGHT: int = 32
SLIM_PROGRESS_HEIGHT: int = 4
LOG_CONSOLE_DEFAULT_HEIGHT: int = 200
LOG_CONSOLE_MIN_HEIGHT: int = 110
LOG_CONSOLE_MAX_BLOCKS: int = 2000

# Qt's C++ QWIDGETSIZE_MAX macro ((1 << 24) - 1) is not exported by PySide6 6.12.
QWIDGETSIZE_MAX: int = 16_777_215
DRAWER_EXPAND_DURATION_MS: int = 180
DRAWER_COLLAPSE_DURATION_MS: int = 140
DRAWER_CHEVRON_ICON_SIZE: int = 13

LAYOUT_MARGIN_SMALL: int = 8
LAYOUT_MARGIN_STD: int = 16
LAYOUT_MARGIN_LARGE: int = 20
LAYOUT_SPACING_SMALL: int = 6
LAYOUT_SPACING_STD: int = 12
CARD_BORDER_RADIUS: int = 8
BUTTON_BORDER_RADIUS: int = 6
INPUT_BORDER_RADIUS: int = 6
PILL_BORDER_RADIUS: int = 4
PILL_PADDING_V: int = 2
PILL_PADDING_H: int = 8
TREE_INDENTATION_PX: int = 18

FONT_SIZE_SMALL: int = 11
FONT_SIZE_BODY: int = 13
FONT_SIZE_SUBHEADER: int = 14
FONT_SIZE_HEADER: int = 16
FONT_SIZE_TITLE: int = 18

SETTINGS_FORM_MAX_WIDTH: int = 760

MONO_FONT_STACK: str = '"JetBrains Mono", "Cascadia Mono", "Consolas", "DejaVu Sans Mono", monospace'
UI_FONT_STACK: str = '"Inter", "Segoe UI", "Ubuntu", -apple-system, BlinkMacSystemFont, sans-serif'


@dataclass(frozen=True, slots=True)
class ColorPalette:
    """Semantic color tokens for Asterismo Light and Dark desktop surfaces."""

    bg_main: str
    bg_surface: str
    bg_surface_alt: str
    bg_selected: str
    bg_sidebar: str
    border: str
    border_subtle: str
    border_focus: str
    text_primary: str
    text_secondary: str
    text_muted: str
    accent: str
    accent_hover: str
    accent_pressed: str
    accent_subtle: str
    accent_text: str
    status_ok: str
    status_ok_bg: str
    status_ok_text: str
    status_missing: str
    status_missing_bg: str
    status_missing_text: str
    status_broken: str
    status_broken_bg: str
    status_broken_text: str
    danger_hover_bg: str
    danger_hover_border: str
    danger_pressed_bg: str


DARK_PALETTE = ColorPalette(
    bg_main="#18181b",
    bg_surface="#1f1f23",
    bg_surface_alt="#27272a",
    bg_selected="#232e45",
    bg_sidebar="#111113",
    border="#2e2e32",
    border_subtle="#242428",
    border_focus="#3b82f6",
    text_primary="#f4f4f5",
    text_secondary="#a1a1aa",
    text_muted="#8e8e98",
    accent="#3b82f6",
    accent_hover="#2563eb",
    accent_pressed="#1d4ed8",
    accent_subtle="rgba(59, 130, 246, 0.16)",
    accent_text="#ffffff",
    status_ok="#22c55e",
    status_ok_bg="rgba(34, 197, 94, 0.15)",
    status_ok_text="#4ade80",
    status_missing="#f59e0b",
    status_missing_bg="rgba(245, 158, 11, 0.16)",
    status_missing_text="#fbbf24",
    status_broken="#ef4444",
    status_broken_bg="rgba(239, 68, 68, 0.16)",
    status_broken_text="#f87171",
    danger_hover_bg="rgba(239, 68, 68, 0.14)",
    danger_hover_border="rgba(239, 68, 68, 0.45)",
    danger_pressed_bg="rgba(239, 68, 68, 0.24)",
)

LIGHT_PALETTE = ColorPalette(
    bg_main="#f4f4f5",
    bg_surface="#ffffff",
    bg_surface_alt="#eaeaf0",
    bg_selected="#e8f0fe",
    bg_sidebar="#fafafa",
    border="#e4e4e7",
    border_subtle="#ececf0",
    border_focus="#2563eb",
    text_primary="#18181b",
    text_secondary="#52525b",
    text_muted="#63636e",
    accent="#2563eb",
    accent_hover="#1d4ed8",
    accent_pressed="#1e40af",
    accent_subtle="rgba(37, 99, 235, 0.10)",
    accent_text="#ffffff",
    status_ok="#16a34a",
    status_ok_bg="#dcfce7",
    status_ok_text="#15803d",
    status_missing="#d97706",
    status_missing_bg="#fef3c7",
    status_missing_text="#b45309",
    status_broken="#dc2626",
    status_broken_bg="#fee2e2",
    status_broken_text="#b91c1c",
    danger_hover_bg="#fef2f2",
    danger_hover_border="#fca5a5",
    danger_pressed_bg="#fee2e2",
)


def get_palette(theme: ThemeMode) -> ColorPalette:
    """Retrieve color palette based on selected theme mode."""
    if theme == ThemeMode.LIGHT:
        return LIGHT_PALETTE
    if theme == ThemeMode.DARK:
        return DARK_PALETTE

    app = QApplication.instance()
    if app:
        scheme = app.styleHints().colorScheme()
        if scheme == Qt.ColorScheme.Light:
            return LIGHT_PALETTE

    return DARK_PALETTE


def build_stylesheet(theme: ThemeMode) -> str:
    """Generate cohesive QSS stylesheet matching the active palette."""
    pal = get_palette(theme)
    return f"""
    QMainWindow, QDialog {{
        background-color: {pal.bg_main};
        color: {pal.text_primary};
        font-family: {UI_FONT_STACK};
        font-size: {FONT_SIZE_BODY}px;
    }}

    QWidget {{
        color: {pal.text_primary};
        font-family: {UI_FONT_STACK};
        font-size: {FONT_SIZE_BODY}px;
    }}

    QScrollArea, QScrollArea > QWidget > QWidget {{
        background-color: transparent;
        border: none;
    }}

    /* Left Navigation Rail */
    QFrame#sidebarContainer {{
        background-color: {pal.bg_sidebar};
        border: none;
        border-right: 1px solid {pal.border};
    }}

    QLabel#brandTitle {{
        font-size: 15px;
        font-weight: 700;
        color: {pal.text_primary};
        background-color: transparent;
    }}

    QLabel#brandVersion {{
        font-size: {FONT_SIZE_SMALL}px;
        color: {pal.text_muted};
        font-family: {MONO_FONT_STACK};
        background-color: transparent;
    }}

    QListWidget#sidebar {{
        background-color: transparent;
        border: none;
        outline: none;
        padding: 4px 8px;
    }}

    QListWidget#sidebar::item {{
        padding: 9px 12px;
        margin: 2px 0;
        border-radius: {BUTTON_BORDER_RADIUS}px;
        color: {pal.text_secondary};
        font-weight: 500;
    }}

    QListWidget#sidebar::item:hover {{
        background-color: {pal.bg_surface_alt};
        color: {pal.text_primary};
    }}

    QListWidget#sidebar::item:selected {{
        background-color: {pal.accent_subtle};
        color: {pal.text_primary};
        font-weight: 600;
    }}

    QPushButton#railDoctorButton {{
        background-color: {pal.bg_surface};
        border: 1px solid {pal.border};
        border-radius: {BUTTON_BORDER_RADIUS}px;
        padding: 8px 10px;
        text-align: left;
        font-size: 12px;
        font-weight: 500;
        color: {pal.text_secondary};
    }}

    QPushButton#railDoctorButton:hover {{
        background-color: {pal.bg_surface_alt};
        color: {pal.text_primary};
        border-color: {pal.border_focus};
    }}

    /* Top Action Bar */
    QFrame[class="topbar"] {{
        background-color: {pal.bg_surface};
        border: none;
        border-bottom: 1px solid {pal.border};
    }}

    QFrame[class="toolbar"] {{
        background-color: {pal.bg_main};
        border: none;
        border-bottom: 1px solid {pal.border};
    }}

    QFrame[class="drawer"] {{
        background-color: {pal.bg_surface};
        border: none;
        border-bottom: 1px solid {pal.border};
    }}

    QFrame[class="scan-status-bar"] {{
        background-color: {pal.bg_surface};
        border: none;
        border-bottom: 1px solid {pal.border_subtle};
    }}

    /* Surfaces & Panels (flat, hairline bordered, no nested cards) */
    QFrame[class="card"], QFrame[class="panel"] {{
        background-color: {pal.bg_surface};
        border: 1px solid {pal.border};
        border-radius: {CARD_BORDER_RADIUS}px;
    }}

    QFrame[class="metric-strip"] {{
        background-color: {pal.bg_surface};
        border: 1px solid {pal.border};
        border-radius: {CARD_BORDER_RADIUS}px;
    }}

    /* Ingestion Dropzones & Drag-Active Feedback */
    QFrame[class="dropzone"] {{
        background-color: {pal.bg_main};
        border: 1px dashed {pal.border};
        border-radius: {CARD_BORDER_RADIUS}px;
    }}

    QFrame[class="dropzone"][dragActive="true"] {{
        background-color: {pal.accent_subtle};
        border: 1px dashed {pal.accent};
    }}

    QTableWidget[dragActive="true"], QTreeWidget[dragActive="true"] {{
        border: 1px solid {pal.accent};
    }}

    /* Inline Library Source Strip & Chips */
    QFrame[class="source-strip"] {{
        background-color: {pal.bg_surface};
        border: 1px solid {pal.border};
        border-radius: {CARD_BORDER_RADIUS}px;
    }}

    QFrame[class="source-chip"] {{
        background-color: {pal.bg_surface_alt};
        border: 1px solid {pal.border};
        border-radius: {BUTTON_BORDER_RADIUS}px;
    }}

    QFrame[class="source-chip-builtin"] {{
        background-color: {pal.bg_surface_alt};
        border: 1px solid {pal.border};
        border-radius: {BUTTON_BORDER_RADIUS}px;
    }}

    QFrame[class="source-chip"][active="true"],
    QFrame[class="source-chip-builtin"][active="true"] {{
        background-color: {pal.accent_subtle};
        border: 1px solid {pal.border_focus};
    }}

    QPushButton[class="chip-label-btn"] {{
        background-color: transparent;
        border: none;
        border-radius: 4px;
        padding: 2px 4px;
        min-height: 16px;
        font-size: 12px;
        font-weight: 500;
        color: {pal.text_primary};
        text-align: left;
    }}

    QPushButton[class="chip-label-btn"]:hover {{
        background-color: {pal.border};
        color: {pal.text_primary};
    }}

    QPushButton[class="chip-label-btn"]:disabled {{
        background-color: transparent;
        color: {pal.text_muted};
    }}

    QPushButton[class="chip-btn"] {{
        background-color: transparent;
        border: none;
        border-radius: 4px;
        padding: 2px 4px;
        min-height: 16px;
        color: {pal.text_secondary};
    }}

    QPushButton[class="chip-btn"]:hover {{
        background-color: {pal.border};
        color: {pal.text_primary};
    }}

    QPushButton[class="chip-btn"]:disabled {{
        background-color: transparent;
        color: {pal.text_muted};
    }}

    QFrame[class="section-divider"] {{
        background-color: {pal.border};
        max-height: 1px;
        min-height: 1px;
    }}

    /* Startup Missing-Binary Banner */
    QFrame#missingBinaryBanner {{
        background-color: {pal.status_missing_bg};
        border: none;
        border-bottom: 1px solid {pal.status_missing};
    }}

    QLabel#missingBinaryLabel {{
        color: {pal.status_missing_text};
        font-weight: 600;
        background-color: transparent;
    }}

    /* Typography Hierarchy */
    QLabel {{
        background-color: transparent;
    }}

    QLabel[class="title"] {{
        font-size: {FONT_SIZE_TITLE}px;
        font-weight: 700;
        color: {pal.text_primary};
    }}

    QLabel[class="header"] {{
        font-size: {FONT_SIZE_HEADER}px;
        font-weight: 600;
        color: {pal.text_primary};
    }}

    QLabel[class="subheader"] {{
        font-size: {FONT_SIZE_SUBHEADER}px;
        font-weight: 600;
        color: {pal.text_primary};
    }}

    QLabel[class="section-label"] {{
        font-size: {FONT_SIZE_SMALL}px;
        font-weight: 600;
        color: {pal.text_secondary};
        text-transform: uppercase;
        letter-spacing: 0.5px;
    }}

    QLabel[class="muted"] {{
        font-size: 12px;
        color: {pal.text_secondary};
    }}

    QLabel[class="mono"] {{
        font-family: {MONO_FONT_STACK};
        font-size: 12px;
        color: {pal.text_secondary};
    }}

    QLabel[class="metric-value"] {{
        font-family: {MONO_FONT_STACK};
        font-size: 18px;
        font-weight: 700;
        color: {pal.text_primary};
    }}

    QLabel[class="metric-label"] {{
        font-size: {FONT_SIZE_SMALL}px;
        font-weight: 500;
        color: {pal.text_secondary};
    }}

    QLabel[class="meta-key"] {{
        font-size: {FONT_SIZE_SMALL}px;
        font-weight: 600;
        color: {pal.text_muted};
        text-transform: uppercase;
        letter-spacing: 0.4px;
    }}

    QLabel[class="meta-value"] {{
        font-family: {MONO_FONT_STACK};
        font-size: 12px;
        color: {pal.text_primary};
    }}

    QTextEdit[class="meta-path"] {{
        background-color: transparent;
        border: none;
        padding: 0px;
        font-family: {MONO_FONT_STACK};
        font-size: 12px;
        color: {pal.text_primary};
        selection-background-color: {pal.accent};
        selection-color: {pal.accent_text};
    }}

    QLabel[class="inspector-metric-value"] {{
        font-family: {MONO_FONT_STACK};
        font-size: 15px;
        font-weight: 700;
        color: {pal.text_primary};
    }}

    /* Semantic Status Pills */
    QLabel[class="pill-ok"] {{
        background-color: {pal.status_ok_bg};
        color: {pal.status_ok_text};
        border-radius: {PILL_BORDER_RADIUS}px;
        padding: {PILL_PADDING_V}px {PILL_PADDING_H}px;
        font-size: {FONT_SIZE_SMALL}px;
        font-weight: 600;
    }}

    QLabel[class="pill-warn"] {{
        background-color: {pal.status_missing_bg};
        color: {pal.status_missing_text};
        border-radius: {PILL_BORDER_RADIUS}px;
        padding: {PILL_PADDING_V}px {PILL_PADDING_H}px;
        font-size: {FONT_SIZE_SMALL}px;
        font-weight: 600;
    }}

    QLabel[class="pill-error"] {{
        background-color: {pal.status_broken_bg};
        color: {pal.status_broken_text};
        border-radius: {PILL_BORDER_RADIUS}px;
        padding: {PILL_PADDING_V}px {PILL_PADDING_H}px;
        font-size: {FONT_SIZE_SMALL}px;
        font-weight: 600;
    }}

    QLabel[class="pill-neutral"] {{
        background-color: {pal.bg_surface_alt};
        color: {pal.text_secondary};
        border-radius: {PILL_BORDER_RADIUS}px;
        padding: {PILL_PADDING_V}px {PILL_PADDING_H}px;
        font-size: {FONT_SIZE_SMALL}px;
        font-weight: 600;
    }}

    QLabel[class="pill-accent"] {{
        background-color: {pal.accent_subtle};
        color: {pal.border_focus};
        border-radius: {PILL_BORDER_RADIUS}px;
        padding: {PILL_PADDING_V}px {PILL_PADDING_H}px;
        font-size: {FONT_SIZE_SMALL}px;
        font-weight: 600;
    }}

    /* Buttons */
    QPushButton {{
        background-color: {pal.bg_surface};
        color: {pal.text_primary};
        border: 1px solid {pal.border};
        border-radius: {BUTTON_BORDER_RADIUS}px;
        padding: 6px 12px;
        font-weight: 500;
        min-height: 20px;
    }}

    QPushButton:hover {{
        background-color: {pal.bg_surface_alt};
        border-color: {pal.text_muted};
    }}

    QPushButton:pressed {{
        background-color: {pal.border};
    }}

    QPushButton:focus {{
        border-color: {pal.border_focus};
    }}

    QPushButton:disabled {{
        background-color: {pal.bg_surface_alt};
        color: {pal.text_muted};
        border-color: {pal.border_subtle};
    }}

    QPushButton[class="primary"] {{
        background-color: {pal.accent};
        color: {pal.accent_text};
        border: 1px solid {pal.accent};
        font-weight: 600;
    }}

    QPushButton[class="primary"]:hover {{
        background-color: {pal.accent_hover};
        border-color: {pal.accent_hover};
    }}

    QPushButton[class="primary"]:pressed {{
        background-color: {pal.accent_pressed};
        border-color: {pal.accent_pressed};
    }}

    QPushButton[class="primary"]:disabled {{
        background-color: {pal.bg_surface_alt};
        color: {pal.text_muted};
        border-color: {pal.border_subtle};
    }}

    QPushButton[class="danger"] {{
        background-color: {pal.bg_surface};
        color: {pal.status_broken_text};
        border: 1px solid {pal.border};
        font-weight: 600;
    }}

    QPushButton[class="danger"]:hover {{
        background-color: {pal.danger_hover_bg};
        border-color: {pal.danger_hover_border};
        color: {pal.status_broken_text};
    }}

    QPushButton[class="danger"]:pressed {{
        background-color: {pal.danger_pressed_bg};
        border-color: {pal.danger_hover_border};
        color: {pal.status_broken_text};
    }}

    QPushButton[class="danger"]:disabled {{
        background-color: {pal.bg_surface_alt};
        color: {pal.text_muted};
        border-color: {pal.border_subtle};
    }}

    QPushButton[class="ghost"] {{
        background-color: transparent;
        border: 1px solid {pal.border};
        color: {pal.text_primary};
        padding: 4px 10px;
        font-size: 12px;
        font-weight: 500;
    }}

    QPushButton[class="ghost"]:hover {{
        background-color: {pal.bg_surface_alt};
        border-color: {pal.text_muted};
        color: {pal.text_primary};
    }}

    QPushButton[class="ghost"]:pressed {{
        background-color: {pal.border};
    }}

    QPushButton[class="ghost"]:checked {{
        background-color: {pal.accent_subtle};
        color: {pal.text_primary};
        border-color: {pal.border_focus};
    }}

    QPushButton[class="ghost"]:disabled {{
        background-color: {pal.bg_surface_alt};
        color: {pal.text_muted};
        border-color: {pal.border_subtle};
    }}

    QPushButton[class="ghost-danger"] {{
        background-color: transparent;
        border: 1px solid {pal.border};
        color: {pal.status_broken_text};
        padding: 4px 10px;
        font-size: 12px;
        font-weight: 500;
    }}

    QPushButton[class="ghost-danger"]:hover {{
        background-color: {pal.danger_hover_bg};
        border-color: {pal.danger_hover_border};
        color: {pal.status_broken_text};
    }}

    QPushButton[class="ghost-danger"]:pressed {{
        background-color: {pal.danger_pressed_bg};
        border-color: {pal.danger_hover_border};
        color: {pal.status_broken_text};
    }}

    QPushButton[class="ghost-danger"]:disabled {{
        background-color: {pal.bg_surface_alt};
        color: {pal.text_muted};
        border-color: {pal.border_subtle};
    }}

    /* Segmented Toggle */
    QFrame[class="segmented"] {{
        background-color: {pal.bg_main};
        border: 1px solid {pal.border};
        border-radius: {BUTTON_BORDER_RADIUS}px;
        padding: 2px;
    }}

    QPushButton[class="seg-btn"] {{
        background-color: transparent;
        border: none;
        border-radius: 4px;
        padding: 4px 12px;
        font-size: 12px;
        font-weight: 500;
        color: {pal.text_secondary};
    }}

    QPushButton[class="seg-btn"]:hover {{
        color: {pal.text_primary};
    }}

    QPushButton[class="seg-btn"]:checked {{
        background-color: {pal.bg_surface};
        color: {pal.text_primary};
        border: 1px solid {pal.border};
        font-weight: 600;
    }}

    /* Inputs & Form Controls */
    QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
        background-color: {pal.bg_main};
        color: {pal.text_primary};
        border: 1px solid {pal.border};
        border-radius: {INPUT_BORDER_RADIUS}px;
        padding: 6px 10px;
        min-height: 20px;
        selection-background-color: {pal.accent};
        selection-color: {pal.accent_text};
    }}

    QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
        border-color: {pal.border_focus};
    }}

    QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{
        background-color: {pal.bg_surface_alt};
        color: {pal.text_muted};
        border-color: {pal.border_subtle};
    }}

    QComboBox::drop-down {{
        border: none;
        width: 24px;
    }}

    QComboBox QAbstractItemView {{
        background-color: {pal.bg_surface};
        color: {pal.text_primary};
        border: 1px solid {pal.border};
        selection-background-color: {pal.accent_subtle};
        selection-color: {pal.text_primary};
        outline: none;
    }}

    QCheckBox {{
        spacing: 7px;
        color: {pal.text_primary};
        background-color: transparent;
    }}

    QCheckBox::indicator {{
        width: 16px;
        height: 16px;
        border-radius: 4px;
        border: 1px solid {pal.border};
        background-color: {pal.bg_main};
    }}

    QCheckBox::indicator:hover {{
        border-color: {pal.border_focus};
    }}

    QCheckBox::indicator:checked {{
        background-color: {pal.accent};
        border-color: {pal.accent};
    }}

    QCheckBox:disabled {{
        color: {pal.text_muted};
    }}

    QCheckBox::indicator:disabled, QCheckBox::indicator:checked:disabled {{
        background-color: {pal.bg_surface_alt};
        border-color: {pal.border_subtle};
    }}

    /* Tables, Trees & Lists */
    QTableWidget, QTreeWidget, QListWidget, QListView {{
        background-color: {pal.bg_surface};
        alternate-background-color: {pal.bg_main};
        color: {pal.text_primary};
        border: 1px solid {pal.border};
        border-radius: {CARD_BORDER_RADIUS}px;
        gridline-color: {pal.border_subtle};
        selection-background-color: {pal.bg_selected};
        selection-color: {pal.text_primary};
        outline: none;
    }}

    QTableWidget::item, QTreeWidget::item, QListWidget::item, QListView::item {{
        padding: 5px 8px;
        border-bottom: 1px solid {pal.border_subtle};
    }}

    QTreeWidget::item:hover, QListWidget::item:hover, QListView::item:hover {{
        background-color: {pal.bg_surface_alt};
    }}

    QTableWidget::item:selected,
    QTreeWidget::item:selected,
    QListWidget::item:selected,
    QListView::item:selected {{
        background-color: {pal.bg_selected};
        color: {pal.text_primary};
    }}

    QHeaderView::section {{
        background-color: {pal.bg_main};
        color: {pal.text_secondary};
        border: none;
        border-bottom: 1px solid {pal.border};
        border-right: 1px solid {pal.border_subtle};
        padding: 7px 10px;
        font-size: {FONT_SIZE_SMALL}px;
        font-weight: 600;
        text-transform: uppercase;
    }}

    /* Progress Bar */
    QProgressBar {{
        background-color: {pal.bg_surface_alt};
        border: 1px solid {pal.border};
        border-radius: 4px;
        text-align: center;
        color: {pal.text_primary};
        font-size: {FONT_SIZE_SMALL}px;
        font-family: {MONO_FONT_STACK};
        min-height: 16px;
        max-height: 18px;
    }}

    QProgressBar::chunk {{
        background-color: {pal.accent};
        border-radius: 3px;
    }}

    QProgressBar[class="slim-progress"] {{
        background-color: {pal.bg_surface_alt};
        border: none;
        border-radius: 0px;
        margin: 0px;
        padding: 0px;
        min-height: {SLIM_PROGRESS_HEIGHT}px;
        max-height: {SLIM_PROGRESS_HEIGHT}px;
    }}

    QProgressBar[class="slim-progress"]::chunk {{
        background-color: {pal.accent};
        border: none;
        border-radius: 0px;
        margin: 0px;
    }}

    /* Log Console */
    QFrame#logConsoleFrame {{
        background-color: {pal.bg_sidebar};
        border: none;
        border-top: 1px solid {pal.border};
    }}

    QPlainTextEdit#log_console {{
        background-color: {pal.bg_sidebar};
        color: {pal.text_secondary};
        border: 1px solid {pal.border_subtle};
        border-radius: {INPUT_BORDER_RADIUS}px;
        font-family: {MONO_FONT_STACK};
        font-size: 12px;
        padding: 6px 8px;
        selection-background-color: {pal.accent};
        selection-color: {pal.accent_text};
    }}

    QLabel#log_title {{
        font-weight: 600;
        font-size: 12px;
        color: {pal.text_secondary};
    }}

    /* Status Bar & Splitters */
    QStatusBar {{
        background-color: {pal.bg_sidebar};
        color: {pal.text_secondary};
        border-top: 1px solid {pal.border};
        font-size: 12px;
        min-height: {STATUSBAR_HEIGHT}px;
    }}

    QStatusBar::item {{
        border: none;
    }}

    QSplitter::handle {{
        background-color: {pal.border_subtle};
    }}

    QSplitter::handle:horizontal {{
        width: 2px;
    }}

    QSplitter::handle:vertical {{
        height: 2px;
    }}

    QSplitter::handle:hover {{
        background-color: {pal.border_focus};
    }}

    /* Menus & Tooltips */
    QMenu {{
        background-color: {pal.bg_surface};
        color: {pal.text_primary};
        border: 1px solid {pal.border};
        border-radius: {BUTTON_BORDER_RADIUS}px;
        padding: 4px;
    }}

    QMenu::item {{
        padding: 6px 16px;
        border-radius: 4px;
    }}

    QMenu::item:selected {{
        background-color: {pal.accent_subtle};
        color: {pal.text_primary};
    }}

    QToolTip {{
        background-color: {pal.bg_surface};
        color: {pal.text_primary};
        border: 1px solid {pal.border};
        border-radius: 4px;
        padding: 5px 8px;
        font-size: 12px;
    }}

    /* Scrollbars */
    QScrollBar:vertical {{
        background: transparent;
        width: 10px;
        margin: 2px;
    }}

    QScrollBar::handle:vertical {{
        background: {pal.border};
        border-radius: 4px;
        min-height: 28px;
    }}

    QScrollBar::handle:vertical:hover {{
        background: {pal.text_muted};
    }}

    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
        background: none;
        height: 0;
    }}

    QScrollBar:horizontal {{
        background: transparent;
        height: 10px;
        margin: 2px;
    }}

    QScrollBar::handle:horizontal {{
        background: {pal.border};
        border-radius: 4px;
        min-width: 28px;
    }}

    QScrollBar::handle:horizontal:hover {{
        background: {pal.text_muted};
    }}

    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
    QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
        background: none;
        width: 0;
    }}
    """
