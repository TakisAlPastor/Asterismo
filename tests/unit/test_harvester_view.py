"""Behavioral Qt unit tests for HarvesterView options drawer, persistence, and theme parity."""
from __future__ import annotations

from pathlib import Path
import threading
from unittest.mock import create_autospec, patch

from PySide6.QtWidgets import QApplication, QLabel

from src.core.config.models import (
    AppSettings,
    BrowserCookieSource,
    HarvestSourceType,
    HarvestTask,
    HarvestTaskStatus,
    ThemeMode,
    WorkspacePaths,
)
from src.core.database.connection import DatabaseManager
from src.core.database.settings_repository import SettingsRepository
from src.core.harvester.service import (
    HarvesterCallbacks,
    HarvesterService,
    HarvestRunSummary,
)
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
from tests.helpers.qt_helpers import wait_for_thread_completion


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


def _make_task(
    task_id: int,
    status: HarvestTaskStatus,
    *,
    completed: int = 0,
    total: int = 10,
    failed: int = 0,
) -> HarvestTask:
    return HarvestTask(
        id=task_id,
        raw_url=f"https://example.com/archive/{task_id}",
        normalized_url=f"https://example.com/archive/{task_id}",
        source_type=HarvestSourceType.WEB_DIRECTORY,
        prefix_label=f"prefix_{task_id}",
        status=status,
        total_items=total,
        completed_items=completed,
        failed_items=failed,
    )


def test_harvester_view_renders_semantic_status_pills_and_tabular_failed_progress(
    qapp: QApplication, memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Queue table displays semantic status pills and monospace progress with failed counts."""
    tasks = [
        _make_task(1, HarvestTaskStatus.COMPLETED, completed=10, total=10, failed=0),
        _make_task(2, HarvestTaskStatus.PARTIAL, completed=8, total=10, failed=2),
        _make_task(3, HarvestTaskStatus.FAILED, completed=0, total=5, failed=5),
        _make_task(4, HarvestTaskStatus.RUNNING, completed=3, total=10, failed=0),
        _make_task(5, HarvestTaskStatus.PENDING, completed=0, total=0, failed=0),
        _make_task(6, HarvestTaskStatus.STOPPED, completed=4, total=10, failed=0),
        _make_task(7, HarvestTaskStatus.SKIPPED, completed=0, total=10, failed=0),
    ]
    view, _repo = _build_harvester_view(memory_db, tmp_path)
    try:
        view._service.list_queue.return_value = tasks
        view.refresh_queue_table()

        expected_pills = [
            ("pill-ok", ui_strings.HARVESTER_STATUS_COMPLETED),
            ("pill-warn", ui_strings.HARVESTER_STATUS_PARTIAL),
            ("pill-error", ui_strings.HARVESTER_STATUS_FAILED),
            ("pill-accent", ui_strings.HARVESTER_STATUS_RUNNING),
            ("pill-neutral", ui_strings.HARVESTER_STATUS_PENDING),
            ("pill-neutral", ui_strings.HARVESTER_STATUS_STOPPED),
            ("pill-neutral", ui_strings.HARVESTER_STATUS_SKIPPED),
        ]
        for row, (expected_class, expected_text) in enumerate(expected_pills):
            cell_widget = view._queue_table.cellWidget(row, 4)
            assert cell_widget is not None
            pill = cell_widget.findChild(QLabel)
            assert pill is not None
            assert pill.property("class") == expected_class
            assert pill.text() == expected_text

        assert view._queue_table.item(0, 5).text() == "10/10"
        assert view._queue_table.item(1, 5).text() == "8/10 · 2 failed"
        assert view._queue_table.item(2, 5).text() == "0/5 · 5 failed"
        assert view._retry_failed_btn.isEnabled() is True
    finally:
        view.shutdown_worker(timeout_ms=2000)


def test_harvester_view_retry_failed_dispatch_and_active_run_mutation_locks(
    qapp: QApplication, memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Retry Failed dispatches retry_failed_only=True and active runs lock queue mutation controls."""
    started = threading.Event()
    release = threading.Event()
    captured_kwargs: dict[str, object] = {}

    def _gated_run(**kwargs: object) -> HarvestRunSummary:
        captured_kwargs.update(kwargs)
        callbacks = kwargs.get("callbacks")
        if isinstance(callbacks, HarvesterCallbacks) and callbacks.on_retry_banner:
            callbacks.on_retry_banner("Retrying 2 timed-out track(s)...", True)
        started.set()
        release.wait(timeout=2.0)
        if isinstance(callbacks, HarvesterCallbacks) and callbacks.on_retry_banner:
            callbacks.on_retry_banner("", False)
        return HarvestRunSummary(
            tasks_completed=1,
            tasks_skipped=0,
            tasks_failed=0,
            tasks_partial=0,
            pklz_files_created=(),
            was_stopped=False,
        )

    view, _repo = _build_harvester_view(memory_db, tmp_path)
    try:
        # No failed/partial tasks -> Retry Failed disabled
        view._service.list_queue.return_value = [
            _make_task(1, HarvestTaskStatus.PENDING)
        ]
        view.refresh_queue_table()
        assert view._retry_failed_btn.isEnabled() is False

        # Add a PARTIAL task -> Retry Failed enabled
        view._service.list_queue.return_value = [
            _make_task(1, HarvestTaskStatus.PENDING),
            _make_task(2, HarvestTaskStatus.PARTIAL, completed=8, total=10, failed=2),
        ]
        view._service.run_queue.side_effect = _gated_run
        view.refresh_queue_table()
        assert view._retry_failed_btn.isEnabled() is True

        view._retry_failed_btn.click()
        assert started.wait(timeout=2.0)
        qapp.processEvents()

        # Active-run locks on mutation controls and row context menu
        assert view._retry_failed_btn.isEnabled() is False
        assert view._remove_btn.isEnabled() is False
        assert view._clear_done_btn.isEnabled() is False
        assert not view._backoff_banner.isHidden()
        assert "Retrying 2 timed-out track(s)..." in view._backoff_banner.text()

        active_menu = view._build_row_context_menu(1)
        assert active_menu is not None
        active_actions = {act.text(): act.isEnabled() for act in active_menu.actions() if not act.isSeparator()}
        assert active_actions == {
            ui_strings.HARVESTER_CTX_RETRY_FAILED: False,
            ui_strings.HARVESTER_CTX_RESET_PENDING: False,
            ui_strings.HARVESTER_CTX_REMOVE: False,
        }

        release.set()
        wait_for_thread_completion(view)
        qapp.processEvents()

        assert captured_kwargs.get("retry_failed_only") is True
        assert "task_ids" not in captured_kwargs
        assert view._remove_btn.isEnabled() is True
        assert view._clear_done_btn.isEnabled() is True
        assert view._backoff_banner.isHidden() is True
    finally:
        release.set()
        view.shutdown_worker(timeout_ms=2000)


def test_harvester_view_row_context_menu_actions_and_shutdown_disconnects_retry_banner(
    qapp: QApplication, memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Row context menu supports Retry Failed Tracks, Reset to Pending, Remove, and shutdown disconnects retry_banner."""
    tasks = [
        _make_task(10, HarvestTaskStatus.PENDING),
        _make_task(20, HarvestTaskStatus.FAILED, completed=0, total=4, failed=4),
    ]
    view, _repo = _build_harvester_view(memory_db, tmp_path)
    try:
        view._service.list_queue.return_value = tasks
        view.refresh_queue_table()

        # PENDING row: Retry Failed Tracks disabled, Reset and Remove enabled
        pending_menu = view._build_row_context_menu(0)
        assert pending_menu is not None
        pending_actions = {
            act.text(): act for act in pending_menu.actions() if not act.isSeparator()
        }
        assert pending_actions[ui_strings.HARVESTER_CTX_RETRY_FAILED].isEnabled() is False
        assert pending_actions[ui_strings.HARVESTER_CTX_RESET_PENDING].isEnabled() is True
        assert pending_actions[ui_strings.HARVESTER_CTX_REMOVE].isEnabled() is True

        # Trigger Reset to Pending and Remove via context menu
        pending_actions[ui_strings.HARVESTER_CTX_RESET_PENDING].trigger()
        view._service.reset_task_to_pending.assert_called_once_with(10)

        pending_actions[ui_strings.HARVESTER_CTX_REMOVE].trigger()
        view._service.remove_task.assert_called_once_with(10)

        # FAILED row: Retry Failed Tracks enabled and dispatches targeted task_ids=(20,)
        started = threading.Event()
        release = threading.Event()
        captured_kwargs: dict[str, object] = {}

        def _gated_single(**kwargs: object) -> HarvestRunSummary:
            captured_kwargs.update(kwargs)
            started.set()
            release.wait(timeout=2.0)
            # Emit retry banner after shutdown_worker disconnects signals
            cb = kwargs.get("callbacks")
            if isinstance(cb, HarvesterCallbacks) and cb.on_retry_banner is not None:
                cb.on_retry_banner("Late banner should be ignored", True)
            return HarvestRunSummary(
                tasks_completed=0,
                tasks_skipped=0,
                tasks_failed=1,
                tasks_partial=0,
                pklz_files_created=(),
                was_stopped=True,
            )

        view._service.run_queue.side_effect = _gated_single
        failed_menu = view._build_row_context_menu(1)
        assert failed_menu is not None
        failed_actions = {
            act.text(): act for act in failed_menu.actions() if not act.isSeparator()
        }
        assert failed_actions[ui_strings.HARVESTER_CTX_RETRY_FAILED].isEnabled() is True
        failed_actions[ui_strings.HARVESTER_CTX_RETRY_FAILED].trigger()

        assert started.wait(timeout=2.0)
        thread = view._worker_thread
        assert thread is not None
        original_wait = thread.wait

        def _release_on_wait(timeout_ms: int = -1) -> bool:
            release.set()
            return original_wait(timeout_ms)

        with patch.object(thread, "wait", side_effect=_release_on_wait):
            assert view.shutdown_worker(timeout_ms=2000) is True

        qapp.sendPostedEvents()
        qapp.processEvents()

        assert captured_kwargs.get("retry_failed_only") is True
        assert captured_kwargs.get("task_ids") == (20,)
        assert view._backoff_banner.isHidden() is True
        assert view._backoff_banner.text() == ""
    finally:
        view.shutdown_worker(timeout_ms=2000)


def test_harvester_view_idle_hidden_strip_discovery_indeterminate_and_inplace_progress(
    qapp: QApplication, memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify idle-hidden rail/strip, indeterminate discovery (including crawl), tooltip, and in-place row updates."""
    view, _repo = _build_harvester_view(memory_db, tmp_path)
    try:
        # Idle startup hides rail, status strip, and backoff badge
        assert view._progress_bar.isHidden() is True
        assert view._harvest_status_bar.isHidden() is True
        assert view._backoff_banner.isHidden() is True

        running_task = _make_task(7, HarvestTaskStatus.RUNNING, completed=0, total=0, failed=0)
        view._service.list_queue.return_value = [running_task]
        view.refresh_queue_table()

        # Enter discovery phase
        view.on_worker_phase_changed(7, "discovering", "@manuelortunder", 1, 2)
        assert view._progress_bar.isHidden() is False
        assert view._harvest_status_bar.isHidden() is False
        assert view._progress_bar.minimum() == 0
        assert view._progress_bar.maximum() == 0
        expected_disc_text = ui_strings.HARVESTER_PHASE_DISCOVERING_FMT.format(
            detail="@manuelortunder"
        )
        assert view._status_label.text() == expected_disc_text
        assert view._status_label.toolTip() == expected_disc_text
        assert view._progress_metric_label.text() == ui_strings.HARVESTER_METRIC_DISCOVERING_FMT.format(
            current=1, total=2
        )

        # Raw status_changed must not clobber active discovery text
        view._on_worker_status_changed("Processing task 1/2: @manuelortunder")
        assert view._status_label.text() == expected_disc_text

        # Active queue row shows pill-accent DISCOVERING and "..." progress
        cell_widget = view._queue_table.cellWidget(0, 4)
        assert cell_widget is not None
        pill = cell_widget.findChild(QLabel)
        assert pill is not None
        assert pill.property("class") == "pill-accent"
        assert pill.text() == ui_strings.HARVESTER_STATUS_DISCOVERING
        assert view._queue_table.item(0, 5).text() == ui_strings.HARVESTER_DISCOVERY_PROGRESS_PLACEHOLDER
        assert view._queue_table.item(0, 6).text() == ui_strings.HARVESTER_DISCOVERY_DETAILS

        # WEB_DIRECTORY crawling during discovery keeps rail indeterminate and updates crawl metric
        view.on_worker_progress(14, 14, "Crawling: 3 folders")
        assert view._progress_bar.minimum() == 0
        assert view._progress_bar.maximum() == 0
        assert view._progress_metric_label.text() == ui_strings.HARVESTER_METRIC_CRAWL_FMT.format(
            files=14
        )

        # Transition to downloading switches to determinate rail and RUNNING pill
        view.on_worker_phase_changed(7, "downloading", "manuelortunder", 1, 2)
        assert view._progress_bar.minimum() == 0
        assert view._progress_bar.maximum() == 100
        cell_widget_running = view._queue_table.cellWidget(0, 4)
        assert cell_widget_running is not None
        pill_running = cell_widget_running.findChild(QLabel)
        assert pill_running is not None
        assert pill_running.property("class") == "pill-accent"
        assert pill_running.text() == ui_strings.HARVESTER_STATUS_RUNNING

        # In-place row progress update preserves cellWidget identity without table rebuild
        view.on_worker_task_progress(7, 4, 10, 1)
        assert view._queue_table.cellWidget(0, 4) is cell_widget_running
        assert view._queue_table.item(0, 5).text() == "4/10 · 1 failed"

        # Determinate worker progress updates bar, tooltip, and mono metric
        view.on_worker_progress(4, 10, "Downloaded: Track 4")
        assert view._progress_bar.value() == 40
        assert view._status_label.text() == "Downloaded: Track 4"
        assert view._status_label.toolTip() == "Downloaded: Track 4"
        assert view._progress_metric_label.text() == "4/10 · 40%"

        # Returning to idle hides rail and strip; standalone retry_banner unhides strip
        view.on_worker_phase_changed(0, "idle", "", 0, 2)
        assert view._progress_bar.isHidden() is True
        assert view._harvest_status_bar.isHidden() is True

        view.on_worker_retry_banner("Retrying 1 timed-out track...", True)
        assert view._harvest_status_bar.isHidden() is False
        assert view._backoff_banner.isHidden() is False
        assert view._backoff_banner.text() == "Retrying 1 timed-out track..."
    finally:
        view.shutdown_worker(timeout_ms=2000)


def test_harvester_view_disk_build_shows_strip_and_shutdown_disconnects_phase_signals(
    qapp: QApplication, memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """start_disk_build shows status strip/rail, hides on finish, and shutdown disconnects phase/progress signals."""
    started = threading.Event()
    release = threading.Event()
    audio_dir = tmp_path / "disk_src"
    audio_dir.mkdir()

    def _gated_disk_build(**kwargs: object) -> list[object]:
        cb = kwargs.get("callbacks")
        if isinstance(cb, HarvesterCallbacks) and cb.on_phase_changed is not None:
            cb.on_phase_changed(0, "splitting", "disk_src", 1, 1)
        started.set()
        release.wait(timeout=2.0)
        if isinstance(cb, HarvesterCallbacks) and cb.on_phase_changed is not None:
            cb.on_phase_changed(0, "building", "late_after_shutdown", 1, 1)
        return []

    view, _repo = _build_harvester_view(memory_db, tmp_path)
    try:
        view._service.run_local_disk_folder.side_effect = _gated_disk_build
        view._disk_folder_edit.setText(str(audio_dir))
        view._disk_prefix_edit.setText("disk_src")

        view.start_disk_build()
        assert started.wait(timeout=2.0)
        qapp.processEvents()

        assert view._progress_bar.isHidden() is False
        assert view._harvest_status_bar.isHidden() is False

        thread = view._worker_thread
        assert thread is not None
        original_wait = thread.wait

        def _release_on_wait(timeout_ms: int = -1) -> bool:
            release.set()
            return original_wait(timeout_ms)

        with patch.object(thread, "wait", side_effect=_release_on_wait):
            assert view.shutdown_worker(timeout_ms=2000) is True

        qapp.sendPostedEvents()
        qapp.processEvents()

        # Late phase_changed signal after shutdown must not unhide strip or mutate label
        assert view._progress_bar.isHidden() is True
        assert view._harvest_status_bar.isHidden() is True
        assert "late_after_shutdown" not in view._status_label.text()
    finally:
        release.set()
        view.shutdown_worker(timeout_ms=2000)

