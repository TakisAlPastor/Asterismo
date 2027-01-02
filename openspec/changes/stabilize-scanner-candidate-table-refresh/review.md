# Goldfish Review

## Findings

### Blocker
- **`design.md:31, 53-55, 60` vs `src/ui/views/scanner_view.py:1348-1354` & `specs/non-blocking-catalog-and-scanner-ui/spec.md:21`**: Calling `_capture_cand_check_states()` inside `_apply_candidate_filter()` after `refresh_candidates_from_db()` replaces `self._candidates` breaks both `MISSING` restoration (old `Unchecked` cell looked up against new non-`MISSING` record overwrites `_user_cand_check_states[cid] = False`) and deleted-ID pruning (deleted rows still in `_cand_table` get re-inserted after pruning).

### Major
- **`design.md:35, 78` vs `src/ui/views/scanner_view.py:393`**: Wrapping `self._cand_table.selectionModel()` in `QSignalBlocker` suppresses `QAbstractItemView`'s internal `selectionChanged` slot (viewport repaint, focus, accessibility); `QSignalBlocker(self._cand_table)` alone blocks `itemSelectionChanged` and `itemChanged`.
- **`design.md:32, 37, 78` vs `src/ui/views/scanner_view.py:2295`**: `selectionModel()` was dereferenced without a `None` guard in capture, restoration, and `_on_candidate_selected()`.

### Nit
- **`design.md:53, 61` vs `src/ui/views/scanner_view.py:2265-2279`**: Linear scan of `self._candidates` inside `_on_cand_table_item_changed()` makes bulk selection O(N²).
- **`design.md:10` vs `src/ui/views/scanner_view.py:365`**: `_cand_filter_combo.textChanged` connection is on line 365, not 366.

## Decisions & Applied Updates

- **Applied (Blocker #1 + Nit #4)**: Added `_CAND_MISSING_ROLE = int(Qt.ItemDataRole.UserRole) + 1` on column-0 items, made `_on_cand_table_item_changed()` and `_capture_cand_check_states()` O(1) using `_CAND_MISSING_ROLE`, moved DB-refresh check-state capture in `refresh_candidates_from_db()` before replacing `self._candidates` (`capture_checks=False` on `_apply_candidate_filter`), and moved deleted-ID pruning after `_apply_candidate_filter()`.
- **Applied (Major #2)**: Restricted `QSignalBlocker` strictly to `self._cand_table` (removed `selectionModel()` blocking).
- **Applied (Major #3)**: Added `sel_model = self._cand_table.selectionModel()` `None` guards for selection capture, restoration, and `_on_candidate_selected()`.
- **Applied (Nit #5)**: Corrected line citation in `design.md` from line 366 to line 365.
