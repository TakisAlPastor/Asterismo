# Proposal

## Why

Linux CI fails intermittently on `tests/unit/test_scanner_view.py::test_scanner_view_displays_bare_filename_for_windows_authored_track_on_posix` (`assert 0 == 1` on `_matches_table.rowCount()`) because `ScannerView.__init__` launches background `CandidateVerifyWorker`; when `verification_completed` arrives during `qapp.processEvents()`, `refresh_candidates_from_db()` rebuilds `_cand_table` via `setRowCount(0)`, destroying row selection and clearing `_matches_table`. In production, the same destructive rebuild wipes the user's selected row, Match Evidence Inspector, scroll position, and manually unchecked candidate checkboxes on startup verification, per-candidate scan completion, ingestion completion, theme changes, and text filtering.

## What Changes

- Preserve candidate table row selection (including multi-row selection by candidate ID) and vertical scroll position across database refreshes, text filtering, and theme switches without emitting transient selection-clear flickers or introducing N+1 SQLite match queries.
- Synchronize the Match Evidence Inspector cleanly: perform zero match queries when no candidate is selected or during a text filter where the selected candidate stays visible; refresh once on database refresh or theme switch while the selected candidate remains visible; clear the inspector only when the selected candidate is removed or filtered out.
- Persist user candidate checkbox states in memory across refreshes, text filters, and theme changes, pruning deleted IDs, keeping `MISSING` candidates unchecked without discarding prior user preference upon restoration, and keeping scan target selection (`get_selected_candidates()`) scoped to visible checked rows.
- Add deterministic TDD regression tests covering startup-verification race resilience, live refresh/filter/theme state preservation, and visible-row scan scoping.

## Capabilities

### New Capabilities

_(None)_

### Modified Capabilities

- `non-blocking-catalog-and-scanner-ui`: Add candidate table state-preservation requirements (selection, Match Evidence Inspector synchronization, scroll offset, and checkbox state memory with visible-row scan scoping) across asynchronous refreshes, text filtering, and theme switches.

## Non-Goals

- Changing `get_selected_candidates()` to include candidates hidden by an active text filter (scan targets remain scoped to visible checked rows).
- Refactoring the Target Databases tree (`_db_tree`) or `DatabaseCatalogView`.
- Modifying SQLite schema, `CandidateReconciler`, `CandidateVerifyWorker`, or vendored `audfprint` internals.

## Key Risks

- **Accidental N+1 or spurious SQLite match queries during filtering**: Mitigated by blocking table signals during rebuilds and invoking `_on_candidate_selected()` only when a previously selected candidate requires refresh or clearing.
- **Checkbox state drift**: Mitigated by recording user changes on visible non-`MISSING` rows, capturing state before rebuilds, and pruning deleted candidate IDs on database refresh.

## Impact

- `src/ui/views/scanner_view.py`: Candidate table refresh/filter rebuild, selection/scroll restoration, Match Evidence Inspector sync, and in-memory checkbox state tracking.
- `tests/unit/test_scanner_view.py`: Deterministic regression tests for startup verification race resilience and candidate table state preservation.
