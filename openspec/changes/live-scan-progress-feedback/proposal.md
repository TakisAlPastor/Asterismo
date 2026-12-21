# Proposal

## Why

During acoustic identification scans, users see the Scanner progress bar remain stuck at 0% until the entire run finishes (flashing 100% right before hiding), while `ScannerView._status_label` is permanently hidden (`setVisible(False)`) and `QProgressBar.setFixedHeight(4)` conflicts with global `QProgressBar` QSS (`min-height: 16px` and `1px` borders) in `src/ui/theme.py`. As a result, users believe scanning has stalled or is not running at all, especially on single-track scans or multi-database Long Scans.

## What Changes

- Add optional, backwards-compatible progress callbacks (defaulting to `None`) in `LocalMatcherService` (`match_single_candidate`, `extract_hashes_parallel`, `match_batch_against_databases`) and `MultiEngineMatcherService` (`match_candidate`, `batch_match`) so hash extraction, outer-DB `.pklz` iteration (`1..D`), cloud engine calls, and Long Scan synthesis/matching emit granular step progress without breaking `O(D)` database loading or decoupling `src/core` from PySide6.
- Forward granular step progress and active phase labels through `MatcherWorker` to `ScannerView` for both single-candidate and batch scans across Quick, Long, and Both modes.
- Introduce a borderless `class="slim-progress"` QSS variant (`4px` height, Light and Dark palette parity) in `src/ui/theme.py` so slim progress bars render consistently across Windows, Linux, and macOS DPI scales.
- Surface concise active-scan status text (phase, current database or variation, and tabular counter/percentage) in `ScannerView`'s topbar using centralized copy from `src/ui/strings.py`, keeping idle chrome uncluttered.

## Capabilities

### New Capabilities
- `live-scan-progress-reporting`: Granular step-by-step progress calculation, borderless slim progress bar rendering, and visible topbar phase status during single and batch identification scans.

### Modified Capabilities
- `high-throughput-local-scanning`: Preserve single-pass outer-DB `O(D)` loading and cooperative cancellation while emitting per-stage and per-database progress updates.

## Impact

- Core matching: `src/core/matcher/local_matcher.py`, `src/core/matcher/multi_matcher.py`
- Worker & UI: `src/ui/workers/matcher_worker.py`, `src/ui/views/scanner_view.py`, `src/ui/theme.py`, `src/ui/strings.py`
- Tests: unit tests for matcher progress callbacks and behavioral worker/view progress tests.

## Non-Goals

- Reducing peak RAM usage during scanning (deferred to a separate optimization change).
- Changing acoustic matching algorithms, scoring thresholds, or vendored `src/core/fingerprinter/audfprint` internals.
- Streaming newly indexed `.pklz` catalog entries in real time (covered by `realtime-pklz-catalog-updates`).

## Key Risks

- **Callback overhead in tight loops:** Mitigate by reporting at stage and per-database boundaries rather than per-hash or per-track inside `match_hashes`.
- **Caller backwards compatibility:** Mitigate by making all new callback parameters optional with default `None`.
- **Progress monotonicity across phases and early-stop:** Mitigate by weighting/counting total work units upfront and advancing cleanly when candidates early-stop.
