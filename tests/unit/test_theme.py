"""Unit tests for UI themes, palette definitions, and QSS stylesheet generator."""
from __future__ import annotations

from PySide6.QtWidgets import QApplication, QRadioButton

from src.core.config.models import ThemeMode
from src.ui.theme import (
    DARK_PALETTE,
    LIGHT_PALETTE,
    build_stylesheet,
    get_palette,
)


def test_theme_palettes() -> None:
    """Verify dark and light palettes expose required semantic tokens."""
    dark = get_palette(ThemeMode.DARK)
    assert dark == DARK_PALETTE
    assert dark.border_focus == "#38bdf8"
    assert dark.bg_main == "#0f172a"

    light = get_palette(ThemeMode.LIGHT)
    assert light == LIGHT_PALETTE
    assert light.border_focus == "#0284c7"
    assert light.bg_main == "#f8fafc"


def test_build_stylesheet_includes_radio_button_styles(qapp: QApplication) -> None:
    """Verify build_stylesheet generates QRadioButton rules with indicators and gradients."""
    dark_qss = build_stylesheet(ThemeMode.DARK)
    assert "QRadioButton" in dark_qss
    assert "QRadioButton::indicator:checked" in dark_qss
    assert "qradialgradient" in dark_qss
    assert DARK_PALETTE.border_focus in dark_qss

    light_qss = build_stylesheet(ThemeMode.LIGHT)
    assert "QRadioButton" in light_qss
    assert "QRadioButton::indicator:checked" in light_qss
    assert LIGHT_PALETTE.border_focus in light_qss

    # Verify stylesheet applies without parser errors
    rb = QRadioButton("Test Radio")
    rb.setChecked(True)
    rb.setStyleSheet(dark_qss)
    assert rb.isChecked() is True
