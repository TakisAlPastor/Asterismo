# Design

## Context

`ScannerView._advanced_drawer` (`src/ui/views/scanner_view.py`) and `HarvesterView._options_drawer` (`src/ui/views/harvester_view.py`) are currently plain `QFrame(class="drawer")` widgets toggled instantaneously via `setVisible()`, with no directional icon cue on their topbar toggle buttons. In addition:

- `HarvesterView` does not store `self._theme` or implement `apply_theme(theme: ThemeMode)`, and `MainWindow.on_settings_saved()` (`src/ui/main_window.py`) does not propagate theme updates to `HarvesterView`.
- `HarvesterView` hardcodes `"Harvest Options"` (even though `HARVESTER_BTN_OPTIONS` already exists in `src/ui/strings.py`) along with its 5 internal drawer labels.
- `PySide6.QtWidgets` (PySide6 6.12.1) does not export Qt's C++ `QWIDGETSIZE_MAX` macro (`(1 << 24) - 1 = 16_777_215`).
- `src/core` must remain strictly decoupled from PySide6 and untouched by this change.

See `proposal.md` for motivation and `specs/animated-collapsible-drawers/spec.md` for behavioral requirements.

## Motion Thesis

Following Asterismo's Operate-mode desktop workbench direction (`DESIGN.md`):

- **Focal moment:** None. Progressive-disclosure drawers provide quiet spatial continuity, not authored spectacle.
- **Continuity:** Smooth vertical reveal and collapse directly beneath the `56px` topbar explains where secondary parameters live without teleporting the workspace tables or splitters.
- **Feedback:** Immediate leading chevron flip (`chevron_down` -> `chevron_up`, `text_secondary` -> `text_primary`) paired with the existing `QPushButton[class="ghost"]:checked` highlight acknowledges clicks synchronously before the height slide completes.
- **Budget:** A single `QPropertyAnimation` on `maximumHeight` with zero blur, drop-shadow, or `QGraphicsOpacityEffect` layers; exit (`140 ms`, `QEasingCurve.Type.InOutCubic`) is faster than entrance (`180 ms`, `QEasingCurve.Type.OutCubic`) with zero bounce or elastic overshoot.

## Goals / Non-Goals

**Goals:**
- Provide a reusable, composition-based `CollapsibleDrawer(QFrame)` component that works in any vertical layout without squishing or clipping child controls.
- Guarantee synchronous logical state (`is_expanded`), immediate state notifications (`expanded_changed`), mid-flight interruption safety, hidden collapsed resting state, and unconstrained height once expanded.
- Wire full Light/Dark theme propagation to both `ScannerView` and `HarvesterView` toggle chevrons.
- Provide a deterministic zero-duration instant path so headless Qt tests run without animation flakiness.

**Non-Goals:**
- Animating `LogConsole` inside `MainWindow`'s vertical `QSplitter`.
- Applying `QGraphicsOpacityEffect` (which introduces offscreen pixmap caching and High-DPI blur artifacts in Qt).
- Adding OS-level reduced-motion FFI probes or new `AppSettings` preferences.
- Localizing unrelated `HarvesterView` controls outside `_options_drawer`.

## Decisions

### 1. Composition with an Internal Content Container (`CollapsibleDrawer`)

`CollapsibleDrawer(QFrame)` sets `class="drawer"` (reusing `QFrame[class="drawer"]` flat `1px` bottom border styling in `src/ui/theme.py`), configures `QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)`, and owns an outer zero-margin `QVBoxLayout` (`alignment=Qt.AlignmentFlag.AlignTop`) holding a single internal `QWidget` (`_content`). Callers populate `_content` via `content_widget` / `set_content_layout(layout)`.

- **Rationale:** Because `_content` never has `maximumHeight = 0`, measuring target height via `_content` (activating its layout and querying `heightForWidth(width)` when `hasHeightForWidth()` and `width > 0`, else `sizeHint().height()`) returns the exact natural height even before first show or while collapsed. Meanwhile, animating `maximumHeight` on the outer `CollapsibleDrawer` cleanly clips `_content` from the bottom edge without compressing checkboxes, combo boxes, or spin boxes mid-slide.
- **Alternatives considered:**
  - *Animating `maximumHeight` directly on a `QFrame` with children in its own layout:* Rejected because `self.sizeHint()` becomes unreliable while constrained to `0` and layout compression distorts child controls during the slide.
  - *Wrapping content in a `QScrollArea`:* Rejected due to unnecessary viewport/palette overhead for single- or two-row option bars.

### 2. Named UI Motion & Size Constants in `src/ui/theme.py`

Define named constants in `src/ui/theme.py`:
- `QWIDGETSIZE_MAX: int = 16_777_215` (`(1 << 24) - 1`, matching Qt's unconstrained widget size limit, since PySide6 6.12 does not expose `PySide6.QtWidgets.QWIDGETSIZE_MAX`)
- `DRAWER_EXPAND_DURATION_MS: int = 180`
- `DRAWER_COLLAPSE_DURATION_MS: int = 140`
- `DRAWER_CHEVRON_ICON_SIZE: int = 13`

- **Rationale:** Eliminates magic numbers while keeping `src/core` completely untouched.

### 3. Synchronous Logical State, Hidden Resting State, and Interruption Safety

`CollapsibleDrawer` exposes:
- `expanded_changed = Signal(bool)`
- `is_expanded -> bool` property (synchronous logical state)
- `animations_enabled` property (default `True`; `False` forces synchronous zero-duration transitions)
- `set_expanded(expanded: bool, *, animate: bool = True) -> None`
- `toggle(*, animate: bool = True) -> None`

State transition lifecycle:
1. **Initial state:** `_is_expanded = False`, `setMaximumHeight(0)`, `setVisible(False)`.
2. **Idempotency:** If `expanded == self._is_expanded`, return immediately without emitting `expanded_changed` or restarting the animation.
3. **Synchronous update:** Set `self._is_expanded = expanded` and emit `expanded_changed.emit(expanded)` immediately.
4. **Instant path** (`not animate or not self._animations_enabled or duration <= 0`): Stop any running animation; if expanding, set `maximumHeight` to `QWIDGETSIZE_MAX` and `setVisible(True)`; if collapsing, set `maximumHeight` to `0` and `setVisible(False)`.
5. **Animated expand:** Stop any running animation; capture `start_h = 0` if currently hidden else `self.height()`; call `setMaximumHeight(start_h)` and `setVisible(True)`; compute `target_h = max(0, self._compute_target_height())`; configure `QPropertyAnimation(self, b"maximumHeight", self)` with `DRAWER_EXPAND_DURATION_MS`, `QEasingCurve.Type.OutCubic`, `start_h -> target_h`, and start. On natural completion (guarded by `self._is_expanded`), release `setMaximumHeight(QWIDGETSIZE_MAX)`.
6. **Animated collapse:** Stop any running animation; capture `start_h = self.height()` if visible else `0`; configure `QPropertyAnimation` with `DRAWER_COLLAPSE_DURATION_MS`, `QEasingCurve.Type.InOutCubic`, `start_h -> 0`, and start. On natural completion (guarded by `not self._is_expanded`), enforce `setMaximumHeight(0)` and `setVisible(False)`.

- **Rationale:** Hiding the drawer when settled collapsed avoids a doubled `1px` bottom border directly under `topbar` and removes hidden controls from Qt's keyboard `Tab` focus chain. Stopping an in-flight animation and starting from `self.height()` prevents jumps or height lockups on rapid double-clicks.

### 4. Decoupled Toggle Synchronization, Leading Chevron, and Harvester Theme Propagation

`CollapsibleDrawer` remains decoupled from its trigger button so it can be reused regardless of where the toggle button lives in a view's layout.

- In `ScannerView` and `HarvesterView`:
  - Connect `toggle_btn.toggled` -> `drawer.set_expanded`.
  - Connect `drawer.expanded_changed` -> view sync helper that uses `QSignalBlocker(toggle_btn)` to sync `toggle_btn.setChecked(expanded)` (preventing feedback loops on programmatic toggles) and refreshes the leading `13px` icon via `icons.get_icon(...)`: `chevron_down` in `pal.text_secondary` when collapsed, `chevron_up` in `pal.text_primary` when expanded.
  - Refresh the chevron icon inside `apply_theme(theme: ThemeMode)`.
- In `HarvesterView`:
  - Initialize `self._theme` from `SettingsRepository.load()` (falling back to `ThemeMode.DARK`, matching `ScannerView`) and implement `apply_theme(self, theme: ThemeMode)`.
  - Call `self.apply_theme(self._theme)` at the end of `__init__`.
- In `MainWindow.on_settings_saved(settings)`:
  - Call `self._harvester_view.apply_theme(settings.theme)` when `self._harvester_view is not None`, matching `DatabaseCatalogView`, `ScannerView`, and `SettingsView`.

### 5. Centralized Strings for Touched Harvester Drawer Controls

- Replace the hardcoded `"Harvest Options"` on `HarvesterView._options_toggle_btn` with the existing `ui_strings.HARVESTER_BTN_OPTIONS`.
- Add 5 constants to `src/ui/strings.py` for the internal `_options_drawer` labels being re-parented into `CollapsibleDrawer`: `HARVESTER_OPT_COOKIES_LABEL`, `HARVESTER_OPT_KEEP_AUDIO`, `HARVESTER_OPT_SPLIT_LONG`, `HARVESTER_OPT_THRESHOLD_LABEL`, and `HARVESTER_OPT_SEGMENT_LABEL`.

### 6. Qt Threading, SQLite, and PyInstaller Packaging Impact

- **Qt Threading / Lifecycle:** `QPropertyAnimation` executes strictly on the Qt GUI main thread via Qt's internal animation timer. No `QThread` workers or subprocesses are introduced, and `MainWindow.closeEvent()` requires no additional worker-shutdown step. Parenting the `QPropertyAnimation` to `CollapsibleDrawer` ensures Qt stops and disposes of it cleanly during widget teardown without dangling callbacks or PySide6 GC `SIGABRT`.
- **SQLite Migrations:** None (no schema or persistence changes).
- **PyInstaller Packaging:** Export `CollapsibleDrawer` from `src/ui/components/__init__.py` and add `"src.ui.components.collapsible_drawer"` to `hidden_imports` in `asterismo.spec` alongside `"src.ui.components.log_console"`. No new third-party dependencies or external binaries are added (`PySide6.QtSvg` is already used by `src/ui/icons.py`).

## Risks / Trade-offs

- **[Stale `sizeHint()` before first show on initial expand]** -> Activate `_content.layout()` and compute height from `_content` (`heightForWidth` when applicable, else `sizeHint().height()`) after `setVisible(True)` so the first expansion never animates to `0px`.
- **[Rapid double-click mid-animation leaving `maximumHeight` stuck]** -> Stop any active animation before starting the reverse transition from `self.height()`, and gate `_on_animation_finished` on `self._is_expanded` so expand always releases to `QWIDGETSIZE_MAX` and collapse always hides at `0`.
- **[Theme switch leaving Harvester chevron stale]** -> Initialize `HarvesterView._theme` on startup, implement `HarvesterView.apply_theme()`, and wire it into `MainWindow.on_settings_saved()` with behavioral test coverage.
- **[Headless offscreen pytest timer flakiness]** -> Use `animations_enabled=False` / `animate=False` for synchronous behavioral tests and short test durations (e.g., `25-40 ms`) with bounded event-loop polling for dedicated animation and mid-flight interruption tests.
