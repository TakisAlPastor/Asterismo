# Proposal

## Why

Progressive-disclosure option drawers (`Advanced Options` in `ScannerView` and `Harvest Options` in `HarvesterView`) currently snap open and closed instantaneously via `setVisible()` with no directional icon cue, and `HarvesterView` lacks theme propagation from `MainWindow`. Adding restrained, fast Operate-mode transitions and theme-aware chevron indicators makes drawer state immediately legible while preserving Asterismo's flat desktop workbench aesthetic.

## What Changes

- Create a reusable `CollapsibleDrawer` widget in `src/ui/components/collapsible_drawer.py` (exported in `src/ui/components/__init__.py`) using `QPropertyAnimation` on `maximumHeight` with named Operate-mode motion constants (`180 ms` expand with `QEasingCurve.Type.OutCubic`, `140 ms` collapse with `QEasingCurve.Type.InOutCubic`), mid-flight interruption safety, hidden collapsed resting state (`setVisible(False)` to prevent double borders and exclude hidden controls from keyboard tab order), and release to a named `QWIDGETSIZE_MAX` (`16_777_215`) constant once expanded so resized content never clips.
- Expose synchronous logical `is_expanded` state, `expanded_changed(bool)` signal, `set_expanded(expanded, *, animate=True)` / `toggle(*, animate=True)`, and an `animations_enabled` zero-duration mode so behavioral Qt tests remain fast and deterministic.
- Replace the raw `setVisible()` drawer toggles in `ScannerView` (`_advanced_drawer`) and `HarvesterView` (`_options_drawer`) with `CollapsibleDrawer`, and centralize the `HarvesterView` toggle button (`HARVESTER_BTN_OPTIONS`) and its 5 internal drawer labels in `src/ui/strings.py`.
- Pair `Advanced Options` and `Harvest Options` toggle buttons with native leading `13px` `chevron_down` (`text_secondary`) / `chevron_up` (`text_primary`) SVG icons from `src/ui/icons.py`, add `HarvesterView.apply_theme(theme)`, and propagate theme switches from `MainWindow.on_settings_saved()` for Light and Dark parity.

## Capabilities

### New Capabilities
- `animated-collapsible-drawers`: Reusable, interruptible height-animated collapsible drawer component with directional chevron indicators, hidden-at-rest focus hygiene, and Light/Dark theme parity for progressive-disclosure option panels.

### Modified Capabilities
<!-- No existing capability requirements are changing. -->

## Impact

- UI components, theme & strings: `src/ui/components/collapsible_drawer.py`, `src/ui/components/__init__.py`, `src/ui/theme.py` (named motion/size constants, reusing `class="drawer"` borders), `src/ui/strings.py`.
- Views & shell: `src/ui/views/scanner_view.py`, `src/ui/views/harvester_view.py`, `src/ui/main_window.py`.
- Packaging & tests: `asterismo.spec` (`hidden_imports`), behavioral Qt tests (`tests/unit/test_collapsible_drawer.py`, `tests/unit/test_scanner_view.py`, `tests/unit/test_harvester_view.py`, `tests/unit/test_window_lifecycle.py`).

## Non-Goals

- Animating `LogConsole` inside `MainWindow`'s `QSplitter` (conflicts with user-dragged splitter geometry).
- Adding decorative page-load sequences, hover lifts, bounce/elastic motion curves, OS reduced-motion hooks, or new `AppSettings` toggles.
- Modifying any code under `src/core` or refactoring unrelated `HarvesterView` strings outside `_options_drawer`.

## Key Risks

- **Content clipping on High-DPI, dynamic status badges, or window resize:** Mitigate by measuring an internal content container independently of outer `maximumHeight` and releasing `maximumHeight` to `QWIDGETSIZE_MAX` (`16_777_215`) upon expand completion.
- **Rapid toggle double-clicks or teardown mid-animation:** Mitigate by stopping active animations, animating smoothly from the current height, updating logical state synchronously, and guarding completion callbacks.
- **Double 1px bottom border and invisible Tab stops when collapsed:** Mitigate by calling `setVisible(False)` at initial collapsed state and on collapse completion.
- **Flaky timer-driven UI tests:** Mitigate by exposing synchronous `is_expanded`, `animate=False`, and `animations_enabled=False`.
