"""Unit tests for theme palettes and QSS stylesheet generation."""
from __future__ import annotations

import pytest

from src.core.config.models import ThemeMode
from src.ui.theme import (
    DARK_PALETTE,
    LIGHT_PALETTE,
    SLIM_PROGRESS_HEIGHT,
    build_stylesheet,
    get_palette,
)


def test_slim_progress_height_constant() -> None:
    """Slim progress height token is fixed at 4px."""
    assert SLIM_PROGRESS_HEIGHT == 4


@pytest.mark.parametrize(
    ("theme", "expected_palette"),
    [
        (ThemeMode.LIGHT, LIGHT_PALETTE),
        (ThemeMode.DARK, DARK_PALETTE),
    ],
)
def test_build_stylesheet_includes_slim_progress_and_scan_status_bar_parity(
    theme: ThemeMode,
    expected_palette,
) -> None:
    """Both Light and Dark themes define borderless 4px slim-progress and scan-status-bar rules."""
    assert get_palette(theme) == expected_palette
    qss = build_stylesheet(theme)

    assert 'QFrame[class="scan-status-bar"]' in qss
    assert f"background-color: {expected_palette.bg_surface};" in qss
    assert f"border-bottom: 1px solid {expected_palette.border_subtle};" in qss

    assert 'QProgressBar[class="slim-progress"]' in qss
    assert 'QProgressBar[class="slim-progress"]::chunk' in qss
    assert f"min-height: {SLIM_PROGRESS_HEIGHT}px;" in qss
    assert f"max-height: {SLIM_PROGRESS_HEIGHT}px;" in qss
    assert "border-radius: 0px;" in qss
    assert f"background-color: {expected_palette.bg_surface_alt};" in qss
    assert f"background-color: {expected_palette.accent};" in qss


@pytest.mark.parametrize("theme", [ThemeMode.LIGHT, ThemeMode.DARK])
def test_build_stylesheet_preserves_global_progress_bar_rules(theme: ThemeMode) -> None:
    """Global QProgressBar retains full height and border for non-slim views."""
    pal = get_palette(theme)
    qss = build_stylesheet(theme)

    assert "QProgressBar {" in qss
    assert f"border: 1px solid {pal.border};" in qss
    assert "min-height: 16px;" in qss
    assert "max-height: 18px;" in qss


@pytest.mark.parametrize("theme", [ThemeMode.LIGHT, ThemeMode.DARK])
def test_build_stylesheet_includes_disabled_double_spinbox_accent_drop_parity(
    theme: ThemeMode,
) -> None:
    """Both Light and Dark themes apply neutral Accent Drop disabled styling to QDoubleSpinBox."""
    pal = get_palette(theme)
    qss = build_stylesheet(theme)

    assert "QDoubleSpinBox:disabled" in qss
    assert "QCheckBox::indicator:disabled" in qss
    assert f"background-color: {pal.bg_surface_alt};" in qss
    assert f"color: {pal.text_muted};" in qss
