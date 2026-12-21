# Tasks

## 1. Core Progress Domain Model & Weighted Tracker

- [ ] 1.1 [TDD] Write failing unit tests in `tests/unit/test_scan_progress.py` covering `ScanPhase`, `ScanProgressUpdate` percentage clamping, and `ScanProgressTracker` monotonicity, phase weighting (`Quick`, `Long`, `Both`, local-only, cloud-only, mixed), early-stop unit crediting, skipped-item crediting, and zero-work edge cases; add `ScanPhase` and `ScanProgressUpdate` to `src/core/config/models.py` and implement `ScanProgressTracker` in `src/core/matcher/progress.py`, then verify with `pytest tests/unit/test_scan_progress.py`.

## 2. Local and Multi-Engine Matcher Progress Callbacks

- [ ] 2.1 [TDD] Write failing unit tests in `tests/unit/test_local_matcher.py` verifying optional `on_item_extracted` in `extract_hashes_parallel` (single-item fast path and parallel orchestrator-thread serialization), `on_database_started`/`on_database_completed` in `match_batch_against_databases` (`O(D)` boundaries, missing/corrupt DB advancement, cancellation halt), `on_progress` in `match_single_candidate` (extraction + databases + early-stop), and `on_step_progress` in `batch_match` while preserving `None`-default backwards compatibility; implement callbacks in `src/core/matcher/local_matcher.py` and verify with `pytest tests/unit/test_local_matcher.py`.
- [ ] 2.2 [TDD] Write failing unit tests in `tests/unit/test_multi_matcher_cascade.py` and `tests/unit/test_multi_matcher_batch.py` verifying optional `on_step_progress` across `match_candidate` and `batch_match` for `Quick`, `Long`, and `Both` modes (local + cloud cascade, Long Scan synthesis/matching, early-stop crediting, quota-exhausted/failing cloud adapters, and backwards compatibility when callback is omitted); implement progress wiring in `src/core/matcher/multi_matcher.py` and verify with `pytest tests/unit/test_multi_matcher_cascade.py tests/unit/test_multi_matcher_batch.py`.

## 3. Centralized Strings, Slim Progress Theme Variant, and Worker Bridging

- [ ] 3.1 Add centralized scan phase, counter, percentage, and lifecycle status templates to `src/ui/strings.py` and add `SLIM_PROGRESS_HEIGHT = 4` plus borderless `QProgressBar[class="slim-progress"]` and `QFrame[class="scan-status-bar"]` QSS rules (Light and Dark palette parity, preserving global `QProgressBar`) in `src/ui/theme.py`; verify stylesheet generation in both themes with `pytest tests/unit/test_theme.py`.
- [ ] 3.2 [TDD] Write failing unit tests in `tests/unit/test_matcher_worker.py` verifying `format_scan_progress_status()`, `step_progress` signal emission, granular `progress_updated` and centralized `status_changed` forwarding across single/batch multi-engine and legacy local scans (updating `_fake_local_batch` mock compatibility to accept optional callback kwargs); implement `step_progress` and callback forwarding in `src/ui/workers/matcher_worker.py` and verify with `pytest tests/unit/test_matcher_worker.py`.

## 4. ScannerView Active-Scan Status Strip and Slim Progress Rail

- [ ] 4.1 Update `src/ui/views/scanner_view.py` to apply `class="slim-progress"` to `_progress_bar`, add the collapsible active-scan status strip (`_scan_status_bar` containing `_status_label` with `QSizePolicy.Ignored` + tooltip and right-aligned `MONO_FONT_STACK` `_progress_metric_label`), connect worker `step_progress` / `status_changed` / `progress_updated` (disconnecting cleanly in `shutdown_worker()`), and show/hide the strip and rail cleanly across start, cancel, completion, and teardown; add proportional behavioral Qt tests in `tests/unit/test_scanner_view.py` covering visibility lifecycle, monotonic updates, variation status updates, cancellation, and clean teardown, then verify with `pytest tests/unit/test_scanner_view.py`.

## 5. Full Regression & Manual Visual Verification

- [ ] 5.1 Run full test suite (`pytest`) and verify 100% pass with zero thread leaks, confirm zero modifications under `src/core/fingerprinter/audfprint`, and confirm all new UI copy lives in `src/ui/strings.py`.
- [ ] 5.2 Manually verify `ScannerView` in Light and Dark themes at minimum width (`1120x740`) and wide layout across single-track Quick Scan, multi-DB batch scan, Long Scan variations, and Cancel flow, confirming crisp 4px borderless fill, jitter-free tabular counters, graceful long-name truncation with tooltip, zero topbar button clipping, and uncluttered idle chrome.

## Workflow follow-up

- Archive the change via `/openspec-archive-change live-scan-progress-feedback` after implementation and review pass.
- Verify archived specs with `openspec validate --strict`.
