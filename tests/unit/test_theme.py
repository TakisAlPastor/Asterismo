"""Behavioral tests for Asterismo UI theme tokens, QSS rules, and SVG icons."""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication

from src.core.config.models import ThemeMode
from src.ui import icons
from src.ui.theme import build_stylesheet, get_palette


@pytest.mark.parametrize("mode", [ThemeMode.DARK, ThemeMode.LIGHT])
def test_stylesheet_includes_ingestion_dropzone_and_source_strip_rules(
    qapp: QApplication,
    mode: ThemeMode,
) -> None:
    """Light and Dark stylesheets define dropzone, dragActive, source-strip, and source-chip rules."""
    qss = build_stylesheet(mode)
    pal = get_palette(mode)

    assert 'class="dropzone"' in qss
    assert 'dragActive="true"' in qss
    assert 'class="source-strip"' in qss
    assert 'class="source-chip"' in qss
    assert pal.accent in qss
    assert pal.accent_subtle in qss


@pytest.mark.parametrize(
    "icon_name",
    [
        "file_plus",
        "folder_plus",
        "upload",
        "link",
        "external_link",
        "close",
    ],
)
def test_new_ingestion_svg_icons_render_non_null_pixmaps(
    qapp: QApplication,
    icon_name: str,
) -> None:
    """Each new ingestion vector icon renders a distinct non-null pixmap (not fallback brand)."""
    pixmap = icons.get_svg_pixmap(icon_name, "#3b82f6", 16)
    fallback = icons.get_svg_pixmap("brand", "#3b82f6", 16)
    assert not pixmap.isNull()
    assert pixmap.width() == 16
    assert pixmap.height() == 16
    assert pixmap.toImage() != fallback.toImage()
