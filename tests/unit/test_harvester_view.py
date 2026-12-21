"""Behavioral Qt unit tests for HarvesterView options drawer, persistence, and theme parity."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import create_autospec, patch

from PySide6.QtWidgets import QApplication, QLabel

from src.core.config.models import (
    AppSettings,
    BrowserCookieSource,
    ThemeMode,
    WorkspacePaths,
)
from src.core.database.connection import DatabaseManager
from src.core.database.settings_repository import SettingsRepository
from src.core.harvester.service import HarvesterService
from src.ui import icons as ui_icons
from src.ui import strings as ui_strings
from src.ui.components import CollapsibleDrawer
from src.ui.theme import (
    DARK_PALETTE,
    DRAWER_CHEVRON_ICON_SIZE,
    LIGHT_PALETTE,
    QWIDGETSIZE_MAX,
)
from src.ui.views.harvester_view import HarvesterView


def _build_harvester_view(
    memory_db: DatabaseManager,
    tmp_path: Path,
    *,
    theme: ThemeMode = ThemeMode.DARK,
) -> tuple[HarvesterView, SettingsRepository]:
    """Construct a HarvesterView backed by a real in-memory SettingsRepository."""
    settings_repo = SettingsRepository(memory_db, base_dir=tmp_path)
    settings_repo.save(
        AppSettings(paths=WorkspacePaths.default(tmp_path), theme=theme)
    )
    harvester_service = create_autospec(HarvesterService, instance=True)
    harvester_service.list_queue.return_value = []

    view = HarvesterView(
        harvester_service=harvester_service,
        settings_repo=settings_repo,
    )
    return view, settings_repo


def test_harvester_view_options_drawer_sync_chevron_labels_and_theme_parity(
    qapp: QApplication, memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Harvest Options uses CollapsibleDrawer with centralized labels, synced toggle, and Light/Dark chevrons."""
    view, _settings_repo = _build_harvester_view(
        memory_db, tmp_path, theme=ThemeMode.DARK
    )
    try:
        assert isinstance(view._options_drawer, CollapsibleDrawer)
        view._options_drawer.animations_enabled = False

        # Centralized toggle button and drawer option labels
        assert view._options_toggle_btn.text() == ui_strings.HARVESTER_BTN_OPTIONS
        assert view._keep_cb.text() == ui_strings.HARVESTER_OPT_KEEP_AUDIO
        assert view._split_cb.text() == ui_strings.HARVESTER_OPT_SPLIT_LONG
        assert view._threshold_label.text() == ui_strings.HARVESTER_OPT_THRESHOLD_LABEL
        assert view._segment_label.text() == ui_strings.HARVESTER_OPT_SEGMENT_LABEL
        drawer_label_texts = {
            lbl.text() for lbl in view._options_drawer.findChildren(QLabel)
        }
        assert ui_strings.HARVESTER_OPT_COOKIES_LABEL in drawer_label_texts

        # Collapsed startup state
        assert view._options_drawer.is_expanded is False
        assert view._options_drawer.isHidden() is True
        assert view._options_toggle_btn.isChecked() is False
        assert not view._options_toggle_btn.icon().isNull()

        events: list[bool] = []
        view._options_drawer.expanded_changed.connect(events.append)

        # User click opens drawer -> chevron_up in DARK text_primary
        with patch(
            "src.ui.views.harvester_view.icons.get_icon", wraps=ui_icons.get_icon
        ) as spy_icon:
            view._options_toggle_btn.click()
            assert view._options_toggle_btn.isChecked() is True
            assert view._options_drawer.is_expanded is True
            assert view._options_drawer.isHidden() is False
            assert view._options_drawer.maximumHeight() == QWIDGETSIZE_MAX
            assert events == [True]
            spy_icon.assert_called_with(
                "chevron_up", DARK_PALETTE.text_primary, DRAWER_CHEVRON_ICON_SIZE
            )

        # Live Light theme switch while expanded
        with patch(
            "src.ui.views.harvester_view.icons.get_icon", wraps=ui_icons.get_icon
        ) as spy_icon:
            view.apply_theme(ThemeMode.LIGHT)
            spy_icon.assert_called_with(
                "chevron_up", LIGHT_PALETTE.text_primary, DRAWER_CHEVRON_ICON_SIZE
            )

        # Programmatic collapse syncs toggle button without signal loop
        with patch(
            "src.ui.views.harvester_view.icons.get_icon", wraps=ui_icons.get_icon
        ) as spy_icon:
            view._options_drawer.set_expanded(False, animate=False)
            assert view._options_drawer.is_expanded is False
            assert view._options_drawer.isHidden() is True
            assert view._options_toggle_btn.isChecked() is False
            assert events == [True, False]
            spy_icon.assert_called_with(
                "chevron_down", LIGHT_PALETTE.text_secondary, DRAWER_CHEVRON_ICON_SIZE
            )

        # Live Dark theme switch while collapsed
        with patch(
            "src.ui.views.harvester_view.icons.get_icon", wraps=ui_icons.get_icon
        ) as spy_icon:
            view.apply_theme(ThemeMode.DARK)
            spy_icon.assert_called_with(
                "chevron_down", DARK_PALETTE.text_secondary, DRAWER_CHEVRON_ICON_SIZE
            )

        # Programmatic expand syncs toggle button without duplicate signal
        view._options_drawer.set_expanded(True, animate=False)
        assert view._options_toggle_btn.isChecked() is True
        assert events == [True, False, True]
    finally:
        view.shutdown_worker(timeout_ms=2000)


def test_harvester_view_drawer_controls_persist_settings(
    qapp: QApplication, memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Drawer controls persist cookies, keep-audio, split toggle, threshold, and segment settings."""
    view, settings_repo = _build_harvester_view(memory_db, tmp_path)
    try:
        view._options_drawer.animations_enabled = False
        view._options_toggle_btn.click()

        view._cookie_combo.setCurrentText(BrowserCookieSource.FIREFOX.value)
        assert settings_repo.load().cookies_browser == BrowserCookieSource.FIREFOX

        new_keep = not view._keep_cb.isChecked()
        view._keep_cb.setChecked(new_keep)
        assert settings_repo.load().keep_downloaded_audio is new_keep

        view._split_cb.setChecked(True)
        assert settings_repo.load().split_long_audio is True
        assert view._threshold_spin.isEnabled() is True
        assert view._segment_spin.isEnabled() is True

        view._threshold_spin.setValue(900)
        view._segment_spin.setValue(300)
        loaded = settings_repo.load()
        assert loaded.split_threshold_seconds == 900
        assert loaded.split_segment_seconds == 300

        view._split_cb.setChecked(False)
        assert settings_repo.load().split_long_audio is False
        assert view._threshold_spin.isEnabled() is False
        assert view._segment_spin.isEnabled() is False
    finally:
        view.shutdown_worker(timeout_ms=2000)
