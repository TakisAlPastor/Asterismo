# Tasks

## 1. Selection, Scroll, and Match Inspector Preservation

- [ ] 1.1 (TDD Red) Add deterministic regression tests in `tests/unit/test_scanner_view.py` at Seam 1 (`threading.Event`-gated `reconciler.verify_existing_candidates` + `wait_for_qthread_finished`, `_on_candidate_completed`, `refresh_candidates_from_db`, `apply_theme`, and text filtering) verifying that selected candidate rows (single and multi-row), Match Evidence Inspector contents, and vertical scroll offset survive startup verification, live refreshes, and theme switches, that filtering out or deleting the selected candidate clears `_matches_table`, and that filtering performs zero extra `get_matches_for_candidate()` calls; confirm the new tests fail before implementation via `QT_QPA_PLATFORM=offscreen uv run --frozen --no-sync pytest tests/unit/test_scanner_view.py`.
- [ ] 1.2 (TDD Green) Implement signal-blocked `_cand_table` rebuild (`with QSignalBlocker(self._cand_table):` only) with `sel_model is not None` guards, multi-row selection restoration, clamped vertical scroll restoration, and post-blocker Match Inspector reconciliation (`reload_matches=True` from `refresh_candidates_from_db()` and `apply_theme()`, `reload_matches=False` from text filtering) in `src/ui/views/scanner_view.py`; verify all Seam 1 tests and `test_scanner_view_displays_bare_filename_for_windows_authored_track_on_posix` pass via `QT_QPA_PLATFORM=offscreen uv run --frozen --no-sync pytest tests/unit/test_scanner_view.py`.

## 2. Candidate Checkbox State Memory and Visible-Row Scoping

- [ ] 2.1 (TDD Red) Add regression tests in `tests/unit/test_scanner_view.py` at Seam 2 verifying that unchecked non-`MISSING` candidates remain unchecked across database refreshes, text filter round-trips, theme switches, and temporary `MISSING` status round-trips (without overwriting stored preference when returning from `MISSING`), that newly ingested non-`MISSING` candidates default to checked, that deleted candidates are pruned from `_user_cand_check_states`, that `_select_all_candidates()` / `_select_unscanned_candidates()` sync visible rows while preserving hidden preferences, and that `get_selected_candidates()` remains scoped to visible checked rows; confirm the new tests fail before implementation via `QT_QPA_PLATFORM=offscreen uv run --frozen --no-sync pytest tests/unit/test_scanner_view.py`.
- [ ] 2.2 (TDD Green) Implement `_CAND_MISSING_ROLE`, `self._user_cand_check_states`, O(1) `_on_cand_table_item_changed()` and `_capture_cand_check_states()`, pre-replacement capture in `refresh_candidates_from_db()` (`capture_checks=False` on `_apply_candidate_filter()`), and post-rebuild deleted-ID pruning in `src/ui/views/scanner_view.py`; verify all Seam 2 tests pass via `QT_QPA_PLATFORM=offscreen uv run --frozen --no-sync pytest tests/unit/test_scanner_view.py`.

## 3. Regression & Full Suite Verification

- [ ] 3.1 Run the Scanner view test suite (`QT_QPA_PLATFORM=offscreen uv run --frozen --no-sync pytest tests/unit/test_scanner_view.py -v`) and verify repeated deterministic execution of `test_scanner_view_displays_bare_filename_for_windows_authored_track_on_posix` passes with zero flakes.
- [ ] 3.2 Run the full repository test suite (`QT_QPA_PLATFORM=offscreen uv run --frozen --no-sync pytest`) and verify all tests pass with zero regressions.

## Workflow follow-up

- Review and archive `stabilize-scanner-candidate-table-refresh` once implementation and test verification are complete.
