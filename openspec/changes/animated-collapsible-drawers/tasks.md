# Tasks

## 1. Theme Constants, Centralized Strings, and Packaging Registration

- [ ] 1.1 Add `QWIDGETSIZE_MAX` (`16_777_215`), `DRAWER_EXPAND_DURATION_MS` (`180`), `DRAWER_COLLAPSE_DURATION_MS` (`140`), and `DRAWER_CHEVRON_ICON_SIZE` (`13`) to `src/ui/theme.py`, add the 5 Harvester drawer option label constants (`HARVESTER_OPT_COOKIES_LABEL`, `HARVESTER_OPT_KEEP_AUDIO`, `HARVESTER_OPT_SPLIT_LONG`, `HARVESTER_OPT_THRESHOLD_LABEL`, `HARVESTER_OPT_SEGMENT_LABEL`) to `src/ui/strings.py`, and add `"src.ui.components.collapsible_drawer"` to `hidden_imports` in `asterismo.spec`; verify with `pytest tests/unit/test_theme.py tests/unit/test_packaging_spec.py`.

## 2. Reusable CollapsibleDrawer Component

- [ ] 2.1 (TDD) Write failing behavioral Qt tests in `tests/unit/test_collapsible_drawer.py` covering collapsed initialization (`is_expanded` is `False`, hidden, `maximumHeight == 0`), instant zero-duration expand/collapse (`animations_enabled=False` and `animate=False`, `maximumHeight == QWIDGETSIZE_MAX` when expanded and hidden at `0` when collapsed), animated expand/collapse completion with short test durations, mid-flight interruption in both directions (`expand -> collapse` and `collapse -> expand`), idempotent `set_expanded()` without duplicate `expanded_changed` emissions, empty/zero-height content safety, and clean widget destruction mid-animation; verify the tests fail before implementation.
- [ ] 2.2 Implement `CollapsibleDrawer` in `src/ui/components/collapsible_drawer.py` (inner content container, `QPropertyAnimation` on `maximumHeight` with `OutCubic`/`InOutCubic` curves, synchronous `is_expanded` and `expanded_changed(bool)`, `QWIDGETSIZE_MAX` release on expand completion, and `setVisible(False)` on collapse completion) and export it in `src/ui/components/__init__.py`; verify `pytest tests/unit/test_collapsible_drawer.py` passes.

## 3. ScannerView, HarvesterView, and MainWindow Theme Integration

- [ ] 3.1 (TDD / Behavioral) Add failing behavioral Qt tests in `tests/unit/test_scanner_view.py` covering `Advanced Options` drawer collapsed startup, toggle button and `CollapsibleDrawer` synchronization (including programmatic toggle without signal loops), leading chevron icon swaps on expand/collapse, and theme re-tinting via `apply_theme(ThemeMode.LIGHT / DARK)`; then replace the raw `_advanced_drawer` `QFrame` in `src/ui/views/scanner_view.py` with `CollapsibleDrawer` and leading chevron synchronization, and verify `pytest tests/unit/test_scanner_view.py` passes.
- [ ] 3.2 (TDD / Behavioral) Add failing behavioral Qt tests in `tests/unit/test_harvester_view.py` covering `Harvest Options` drawer collapsed startup, toggle button and `CollapsibleDrawer` synchronization (including programmatic toggle), centralized toggle and drawer option labels, functional drawer option persistence (cookies, keep audio, split threshold/segment), leading chevron icon updates, and `HarvesterView.apply_theme(ThemeMode.LIGHT / DARK)`, plus a test in `tests/unit/test_window_lifecycle.py` verifying `MainWindow.on_settings_saved()` calls `HarvesterView.apply_theme(settings.theme)`; then refactor `src/ui/views/harvester_view.py` to use `CollapsibleDrawer`, centralized strings, leading chevron synchronization, and `apply_theme()`, wire `MainWindow.on_settings_saved()` in `src/ui/main_window.py`, and verify `pytest tests/unit/test_harvester_view.py tests/unit/test_window_lifecycle.py` passes.

## 4. Full Suite Regression and Light/Dark Visual Verification

- [ ] 4.1 Run the full test suite (`pytest`) and verify all unit and integration tests pass with zero regressions.
- [ ] 4.2 Manual visual verification (`/impeccable` Operate-mode Light & Dark parity): launch Asterismo at minimum window size (`1120x740`) in both Dark and Light themes, toggle `Advanced Options` in Multi-Engine Scanner and `Harvest Options` in Media Harvester (including rapid double-clicks mid-transition and window resizing while expanded), confirming smooth `180 ms` expand / `140 ms` collapse without clipping or double `1px` borders, crisp `13px` leading `chevron_down`/`chevron_up` re-tinting across live theme switches, keyboard `Tab` order skipping collapsed drawer controls, and untouched `LogConsole` splitter behavior.

## Workflow follow-up

- Archive the change after implementation and review requirements are satisfied.
- Verify archived specs and `openspec status`.
