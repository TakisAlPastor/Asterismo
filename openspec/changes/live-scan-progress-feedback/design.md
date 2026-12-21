# Design

## Context

See `proposal.md` for motivation and scope, and `specs/` for normative behavior contracts.

Four concrete gaps cause the current stagnant scan UX:
1. `LocalMatcherService` (`match_single_candidate`, `extract_hashes_parallel`, `match_batch_against_databases`, `batch_match`) and `MultiEngineMatcherService` (`match_candidate`, `batch_match`) only surface candidate completion after outer-DB passes finish, leaving single-candidate and multi-DB batch scans at 0% until completion.
2. `MatcherWorker` emits `(0, total)` before running and `(total, total)` at the end on single-candidate or outer-DB batch runs, without intermediate stage or database progress events.
3. `ScannerView._status_label` was instantiated as a hidden child of `topbar` (`setVisible(False)`) without being added to `top_layout`, and at `WINDOW_MIN_WIDTH = 1120px` (900px content area beside the 220px sidebar) the 56px topbar action controls already consume nearly the entire horizontal budget.
4. `ScannerView._progress_bar.setFixedHeight(4)` conflicts with global `QProgressBar` QSS in `src/ui/theme.py` (`min-height: 16px`, `border: 1px solid`, `border-radius: 4px`), clipping the fill bar across Windows, Linux, and macOS DPI scales.

Architectural constraints: `src/core` remains strictly decoupled from PySide6 and user-facing copy, vendored `src/core/fingerprinter/audfprint` and `VariationSynthesizerService` remain untouched, all user-facing strings live in `src/ui/strings.py`, and UI follows Asterismo's Operate-mode Category Standard (`DESIGN.md`, Light and Dark parity).

## Goals / Non-Goals

**Goals:**
- Compute monotonic, integer-weighted step progress upfront across Quick, Long, and Both modes for both single-candidate and batch scans.
- Expose optional, `None`-default progress callbacks in `LocalMatcherService` and `MultiEngineMatcherService` without breaking existing callers or `O(D)` outer-DB loading.
- Keep `src/core` 100% pure Python (structured phase enums + data fields) while centralizing all formatted UI copy in `src/ui/strings.py`.
- Maintain strict Qt worker threading boundaries, serialized callback delivery, and clean signal disconnection on cancellation and window shutdown.
- Deliver a crisp, borderless 4px `class="slim-progress"` rail paired with a collapsible active-scan status strip that leaves idle chrome completely uncluttered and preserves `WINDOW_MIN_WIDTH = 1120px`.

**Non-Goals:**
- Reducing peak RAM usage during `.pklz` loading or scanning.
- Changing acoustic matching algorithms, scoring thresholds, or vendored `src/core/fingerprinter/audfprint` internals.
- Modifying `VariationSynthesizerService` or adding per-hash/per-track inner-loop callbacks.
- Retrofitting `DatabaseCatalogView` or `HarvesterView` progress bars in this change (both can opt into `class="slim-progress"` in a future UI polish pass).

## Decisions

### 1. Pure-Python Domain Progress Model & Weighted Monotonic Tracker
- **Decision**:
  - Add `ScanPhase(StrEnum)` (`EXTRACTING`, `MATCHING_DB`, `CLOUD_QUERY`, `SYNTHESIZING`, `LONG_MATCHING_DB`, `LONG_CLOUD_QUERY`) and frozen dataclass `ScanProgressUpdate(phase, completed_steps, total_steps, phase_current=0, phase_total=0, detail_label="", candidate_name="")` (with a clamped `0..100` `percent` property) to `src/core/config/models.py`.
  - Implement a pure-Python `ScanProgressTracker` in `src/core/matcher/progress.py` (zero PySide6 imports) to centralize upfront unit budgeting, strict monotonic advancement, and early-stop/skip crediting.
  - **Integer-weighted step accounting** for `C` candidates, `D` target databases (when local `audfprint` is enabled), `E_cloud` enabled & available cloud adapters, and `V` non-zero Long Scan variations (`not math.isclose(step, 0.0, abs_tol=1e-5)`):
    - Quick local hash extraction: `C` units (`1` per candidate).
    - Quick local outer-DB matching: `D * max(1, C)` units (`db_weight = max(1, C)` per database).
    - Quick cloud cascade: `C * E_cloud` units (`1` per candidate-adapter query).
    - Long local synthesis + PCM extraction (when Long Scan runs with local enabled): `C * V` units (`1` per candidate-variation).
    - Long local outer-DB matching: `D * max(1, C)` units (`db_weight = max(1, C)` per database).
    - Long cloud cascade (when Long Scan runs with `allow_cloud_long_scan=True` and `E_cloud > 0`): `C * V * E_cloud` units.
    - `total_steps = max(1, sum of active phase units)`.
  - Displayed counters (`phase_current`/`phase_total`, e.g., `DB 3/12`, `Track 4/20`, `Var 2/10`) always report true human item counts while `completed_steps / total_steps` drives the weighted percentage.
  - Early-stop, missing/corrupt DB skips, quota-exhausted cloud errors, and empty/shortfall variations credit their remaining budgeted units immediately via `credit_skipped(units)` so progress never moves backward and always lands at 100% on completion.
- **Rationale**: Weighting each outer-DB pass by `max(1, C)` keeps bar progression proportional across both single-track (`C=1, D=10` → 9% extraction, 91% DB matching) and large batches (`C=100, D=2` → 33% extraction, 67% DB matching instead of jumping to 98% before `.pklz` loading starts). Pure integer units avoid floating-point drift and are straightforward to unit-test with TDD.
- **Alternatives considered**:
  - *Unweighted `C + D` unit counting*: Rejected because large batches against a few heavy `.pklz` archives jump to ~98% during extraction and stall for the remainder of the scan.
  - *Emitting pre-formatted English strings from `src/core`*: Rejected because it couples `src/core` to UI copy and breaks i18n centralization.

### 2. Backwards-Compatible Progress Callbacks in `LocalMatcherService` & `MultiEngineMatcherService`
- **Decision**:
  - `LocalMatcherService.extract_hashes_parallel(..., on_item_extracted: Callable[[int, int, Path], None] | None = None)`: invokes `on_item_extracted(completed, total, path)` on the calling orchestrator thread as futures complete (and after the `len == 1` fast path), never from `ThreadPoolExecutor` worker threads.
  - `LocalMatcherService.match_batch_against_databases(..., on_database_started: Callable[[int, int, Path], None] | None = None, on_database_completed: Callable[[int, int, Path], None] | None = None)`: fires strictly at `O(D)` outer-DB boundaries (`1..D`). Invokes `on_database_completed` even when a `.pklz` is missing or corrupt/skipped so progress advances cleanly; never invokes after `LocalMatcherCancelledError`.
  - `LocalMatcherService.match_single_candidate(..., on_progress: Callable[[ScanProgressUpdate], None] | None = None)`: emits `EXTRACTING` start/completion and per-DB `MATCHING_DB` start/completion (`1 + D` units), advancing to `total_steps` on early-stop.
  - `LocalMatcherService.batch_match(..., on_step_progress: Callable[[ScanProgressUpdate], None] | None = None)`: uses `ScanProgressTracker` across `extract_hashes_parallel` and `match_batch_against_databases`, crediting remaining DB weight if all candidates early-stop.
  - `MultiEngineMatcherService.match_candidate(..., on_step_progress: Callable[[ScanProgressUpdate], None] | None = None)` and `batch_match(..., on_step_progress: Callable[[ScanProgressUpdate], None] | None = None)`: drive a unified `ScanProgressTracker` across Quick Local (bridging `match_single_candidate`'s `on_progress` delta into the tracker for single-candidate runs, and wiring `extract_hashes_parallel` + `match_batch_against_databases` for batch runs), Quick Cloud (`_run_cloud_cascade` emits `CLOUD_QUERY` before `await adapter.identify(...)` and advances on return/error), Long Synthesis/PCM extraction (emits `SYNTHESIZING` before `synthesize_variations_pcm_parallel` and advances per variation during `extract_hashes_from_pcm`), Long Local DB matching (`LONG_MATCHING_DB`), and permitted Long Cloud (`LONG_CLOUD_QUERY`).
  - All new callback parameters default to `None` so existing callers remain 100% compatible.
- **Rationale**: Keeps `O(D)` database loading and cooperative cancellation semantics completely intact while giving single-track and batch scans live stage visibility.
- **Alternatives considered**:
  - *Adding callbacks inside `VariationSynthesizerService` or vendored `audfprint`*: Rejected to avoid unnecessary scope expansion and to honor the rule against modifying vendored `audfprint` internals.

### 3. Qt Worker & Threading Boundaries (`MatcherWorker`)
- **Decision**:
  - Add `step_progress = Signal(object)` (carrying `ScanProgressUpdate`) to `MatcherWorker` while retaining existing `progress_updated(int, int, str)`, `status_changed(str)`, `variation_progress(str, str)`, `candidate_completed(object)`, and `scan_completed(list)` signals.
  - Add pure helper `format_scan_progress_status(update: ScanProgressUpdate) -> tuple[str, str]` returning `(status_text, metric_text)` built exclusively from `src/ui/strings.py` templates (displaying bare filenames via `extract_crossplatform_filename` / `Path.name`, never full filesystem paths).
  - When `on_step_progress(update)` executes on the worker `QThread`: emit `step_progress`, `progress_updated(update.completed_steps, update.total_steps, label)`, and `status_changed(status_text)`.
  - Because `extract_hashes_parallel` collects completed futures on the orchestrator thread, all `on_step_progress` invocations are serialized on the worker `QThread` and safely marshaled to the Qt GUI thread via `QueuedConnection`.
  - Update `ScannerView.shutdown_worker()`'s `_disconnect_scan()` to disconnect `worker.step_progress` alongside existing signals.
  - Preserve `"Scan cancelled."` in `ui_strings.SCANNER_STATUS_CANCELLED` and preserve `variation_label` in `_on_variation_progress` so existing behavioral tests remain valid.
- **Rationale**: Maintains strict thread safety and backwards compatibility with existing signal subscribers while giving `ScannerView` structured data to separate human phase copy from tabular monospace counters.
- **Alternatives considered**:
  - *Overloading `progress_updated(int, int, str)` with packed delimiter strings*: Rejected as brittle and hostile to localization and testing.

### 4. Operate-Mode UI Design Contract (`/impeccable` & `DESIGN.md`)
- **Decision**:
  - **Borderless Slim Progress Variant (`src/ui/theme.py`)**: Add `SLIM_PROGRESS_HEIGHT: int = 4` and QSS rules for `QProgressBar[class="slim-progress"]` and `QProgressBar[class="slim-progress"]::chunk` (`border: none`, `border-radius: 0px`, `margin: 0px`, `padding: 0px`, `min-height: 4px`, `max-height: 4px`, `background-color: {pal.bg_surface_alt}`, chunk `background-color: {pal.accent}`). Global `QProgressBar` stays untouched so `DependencyDoctorView`'s full-height bar with percentage overlay keeps working identically.
  - **Collapsible Active-Scan Status Strip (`src/ui/views/scanner_view.py`)**: Add a compact flat `QFrame[class="scan-status-bar"]` (`bg_surface`, hairline `border_subtle` bottom/top separation, zero drop shadows or nested cards) positioned directly above the 4px `slim-progress` rail (beneath the 56px topbar and collapsible Advanced Options drawer):
    - Hidden when idle (`setVisible(False)`) and hidden again in `_on_worker_teardown()` (on completion, cancellation, or error) so idle chrome stays completely uncluttered.
    - Left (`stretch=1`): insert existing `self._status_label` properly into the strip's `QHBoxLayout` with `QSizePolicy.Policy.Ignored` horizontally, `setMinimumWidth(0)`, `setWordWrap(False)`, and full-text tooltip so long filenames never expand the window past `WINDOW_MIN_WIDTH = 1120px` or clip topbar controls.
    - Right (intrinsic width): `self._progress_metric_label` styled with `class="mono"` (`MONO_FONT_STACK`) for jitter-free tabular counters and percentages (e.g., `DB 3/12 · 42%`, `2/5 · 18%`, `Var 4/10 · 65%`, `42%`).
  - **Centralized Strings (`src/ui/strings.py`)**: Add `SCANNER_STATUS_*` and `SCANNER_PROGRESS_*` format constants for all scan phases, counters, percentages, starting, cancelling, cancelled, and completion states.
- **Rationale**: Follows `DESIGN.md` rules (Flat Separation, Quarantined Semantics, Accent Drop, `MONO_FONT_STACK` for tabular metrics, Light/Dark parity) and physically pairs status text with the 4px progress rail (Gestalt proximity) without crowding the 56px topbar at minimum window width.
- **Alternatives considered**:
  - *Placing status inline inside the 56px topbar row*: Rejected because existing topbar controls already occupy ~900px at `WINDOW_MIN_WIDTH = 1120px`, leaving virtually no space for readable phase/filename text.
  - *Showing scan progress only in `MainWindow`'s bottom `QStatusBar`*: Rejected because it separates status text from the Scanner topbar and progress rail, weakening scanability in Operate mode.

### 5. SQLite Schema Migrations & PyInstaller Packaging Impact
- **SQLite schema migrations**: None. No tables, columns, or indexes are modified; full backwards compatibility with V5 `asterismo_state.db` is preserved, and rollback requires only reverting code.
- **PyInstaller packaging impact**: Zero new third-party dependencies, hidden imports, or native binaries. Borderless `slim-progress` QSS removes subpixel border clipping across Windows 125%/150% DPI, Linux HiDPI (AppImage), and macOS Retina frozen builds.

## Risks / Trade-offs

- **[Callback overhead in tight matching loops]** → Fire callbacks strictly at per-file extraction and outer-DB `O(D)` boundaries, never per-hash or per-track inside `match_hashes`.
- **[Existing unit test mocks with narrow explicit signatures (e.g., `_fake_local_batch` in `tests/unit/test_matcher_worker.py` lacking `**kwargs`)]** → Update narrow test mocks when wiring `on_step_progress` in `MatcherWorker`, while keeping all service callbacks optional (`None` default) for external callers.
- **[Progress monotonicity across early-stop, missing/corrupt DBs, and multi-phase `Both` scans]** → Centralize step accounting in `ScanProgressTracker` with upfront integer weights and explicit `credit_skipped()` accounting whenever work is bypassed.
- **[Long filenames or database names causing horizontal overflow at 1120px minimum width]** → Isolate active-scan copy into the collapsible status strip using `QSizePolicy.Policy.Ignored`, `minimumWidth(0)`, bare filenames, and full-text tooltips.
