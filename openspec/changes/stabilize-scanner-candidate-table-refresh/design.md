# Design

## Context

See `proposal.md` for motivation and scope. On `main`, `ScannerView` in `src/ui/views/scanner_view.py` drives `_cand_table` through `_apply_candidate_filter()` (lines 1357-1415), which is invoked from:
- `ScannerView.__init__` via `refresh_candidates_from_db()` (line 253), followed immediately by background `start_candidate_verification()` when `self._candidates` is non-empty (lines 254-255).
- `apply_theme()` (line 850).
- Background worker completion slots `_on_ingestion_completed()` (line 1214), `_on_verification_completed()` (line 1227), `_on_candidate_completed()` (line 2644), and `_on_scan_completed()` (line 2648), all via `refresh_candidates_from_db()` (lines 1348-1354).
- Queue deletion slots `purge_missing_candidates()`, `clear_scanned_candidates()`, `clear_all_candidates()`, and `_delete_selected_candidates()` via `refresh_candidates_from_db()`.
- Live text filtering via `self._cand_filter_combo.textChanged` (line 365).

Currently `_apply_candidate_filter()` calls `self._cand_table.setRowCount(0)` (line 1361) without blocking signals, without saving/restoring selection or scroll position, and resets every non-`MISSING` checkbox unconditionally to `Checked` (lines 1378-1382).

## Goals / Non-Goals

**Goals:**
- Preserve selected candidate rows, Match Evidence Inspector consistency, vertical scroll offset, and user checkbox preferences across all candidate table refreshes, text filters, and theme updates on the Qt main thread.
- Maintain zero per-row `get_matches_for_candidate()` queries during candidate table loading and text filtering.
- Keep `get_selected_candidates()` scoped strictly to visible checked rows in `_cand_table`.

**Non-Goals:**
- No in-place `QTableWidget` diffing engine (rebuilding rows under `QSignalBlocker` with state restoration is simpler and sufficient for candidate table sizes).
- No SQLite schema changes or migrations.
- No changes to `CandidateVerifyWorker`, `CandidateIngestWorker`, `MatcherWorker`, `_db_tree`, or `DatabaseCatalogView`.

## Decisions

### 1. Signal-Blocked Rebuild with Selection, Scroll, and Match Inspector Reconciliation
Update `_apply_candidate_filter(self, filter_text: str = "", *, reload_matches: bool = False, capture_checks: bool = True) -> None`:
- **Pre-rebuild capture**:
  - When `capture_checks` is `True` (text-filter and theme calls), call `self._capture_cand_check_states()` to snapshot current visible checkbox states. When called from `refresh_candidates_from_db()`, `refresh_candidates_from_db()` captures check states *before* replacing `self._candidates` and passes `capture_checks=False` so deleted rows still in `_cand_table` cannot be re-inserted.
  - Bind `sel_model = self._cand_table.selectionModel()` and guard `if sel_model is not None:` to capture ordered selected candidate IDs (`prev_selected_ids: list[int]`) from `sel_model.selectedRows()` (reading `Qt.ItemDataRole.UserRole` from column 0, skipping `None`). Record `prev_primary_id = prev_selected_ids[0] if prev_selected_ids else None`. Also guard `if sel_model is not None:` in `_on_candidate_selected()`.
  - Capture `vbar = self._cand_table.verticalScrollBar()` and `prev_scroll = vbar.value() if vbar is not None else 0`.
- **Signal-blocked rebuild**:
  - Wrap `setRowCount(0)`, row insertion, item creation, selection restoration, and scrollbar restoration inside `with QSignalBlocker(self._cand_table):` only. Do **not** wrap `selectionModel()` in `QSignalBlocker`, so `QAbstractItemView`'s internal `selectionChanged` slot continues handling viewport selection repaints, focus, and accessibility sync while `ScannerView`'s `itemSelectionChanged` and `itemChanged` connections remain blocked.
  - Track `id_to_row: dict[int, int]` while inserting rows.
  - When `sel_model is not None`, restore selection for every `cid in prev_selected_ids` present in `id_to_row` using `QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows`, and set current index to the first restored row (`setCurrentCell(first_row, 0, QItemSelectionModel.SelectionFlag.NoUpdate)` after selecting rows) so keyboard navigation remains coherent.
  - Restore scroll: `if vbar is not None: vbar.setValue(min(prev_scroll, vbar.maximum()))`.
- **Post-blocker Match Inspector reconciliation**:
  - Compute `restored_primary_id` (first ID in `prev_selected_ids` that is in `id_to_row`, else `None`).
  - If `prev_primary_id is None`: do nothing (guarantees zero `get_matches_for_candidate()` calls when nothing was selected).
  - Else if `restored_primary_id is None` (previously selected candidate was removed or filtered out): call `self._on_candidate_selected()`, which sees `selectedRows()` empty, clears `_matches_table`, and resets `_matches_title`.
  - Else if `restored_primary_id != prev_primary_id` (multi-selection shrank and the primary selected candidate disappeared while another remained): call `self._on_candidate_selected()` to load matches for the new primary row.
  - Else (`restored_primary_id == prev_primary_id`): call `self._on_candidate_selected()` ONLY when `reload_matches=True` (passed by `refresh_candidates_from_db()` and `apply_theme()`). Pure text-filter edits (`_cand_filter_combo.textChanged`) keep `reload_matches=False` and perform zero SQLite match queries.

**Alternative considered**: Keyed in-place `QTableWidget` row reconciliation (similar to `_db_tree`). Rejected as unnecessary complexity (YAGNI): candidate tables have flat rows without expand/collapse trees, and rebuilding under `QSignalBlocker` with explicit selection/scroll/checkbox restoration eliminates all transient flicker and race failures cleanly.

### 2. In-Memory Candidate Checkbox State Tracking
Define `_CAND_MISSING_ROLE: int = int(Qt.ItemDataRole.UserRole) + 1` (mirroring `_DB_NODE_META_ROLE`) and add `self._user_cand_check_states: dict[int, bool] = {}` to `ScannerView.__init__`:
- Store `cb_item.setData(_CAND_MISSING_ROLE, cand.status == ScanCandidateStatus.MISSING)` on every column-0 `QTableWidgetItem` during row construction.
- Connect `self._cand_table.itemChanged` to `_on_cand_table_item_changed(self, item: QTableWidgetItem) -> None`:
  - Ignore columns other than `0`.
  - Read `cand_id = item.data(Qt.ItemDataRole.UserRole)` and `is_missing = bool(item.data(_CAND_MISSING_ROLE))`.
  - If `cand_id is None` or `is_missing`: return in O(1) without scanning `self._candidates` (avoiding O(N²) overhead during bulk selection and preserving stored user preference for temporarily missing files).
  - Otherwise store `self._user_cand_check_states[int(cand_id)] = (item.checkState() == Qt.CheckState.Checked)`.
- `_capture_cand_check_states()` iterates visible rows using the same O(1) `_CAND_MISSING_ROLE` check, recording only non-`MISSING` rows with a valid `cand_id`.
- In `refresh_candidates_from_db()`:
  1. Call `self._capture_cand_check_states()` *before* replacing `self._candidates` (matching `reload_databases()` at lines 1524-1525), so a previously `MISSING` row returning on disk is still tagged `is_missing=True` on its old table item and cannot overwrite `_user_cand_check_states[cid]` with `False`.
  2. Reload `self._candidates` and `self._match_counts` from SQLite and update `self._cand_stack`.
  3. Call `self._apply_candidate_filter(self._cand_filter_combo.text(), reload_matches=True, capture_checks=False)`.
  4. Prune stale keys from `self._user_cand_check_states` not in `{c.id for c in self._candidates if c.id is not None}` *after* the rebuild so deleted IDs cannot be re-inserted.
- During row construction in `_apply_candidate_filter()`:
  - Always set `_CAND_MISSING_ROLE` to `cand.status == ScanCandidateStatus.MISSING`.
  - If `cand.status == ScanCandidateStatus.MISSING`: render `Qt.CheckState.Unchecked` without mutating `_user_cand_check_states`.
  - Else if `cand.id is not None`: `checked = self._user_cand_check_states.setdefault(cand.id, True)` and render `Checked` / `Unchecked` accordingly.
  - Else (`cand.id is None`): default to `Checked`.
- Bulk helpers `_select_all_candidates()` and `_select_unscanned_candidates()` (lines 2265-2279) continue mutating visible rows via `setCheckState`, which triggers O(1) `_on_cand_table_item_changed` and keeps `_user_cand_check_states` synchronized for visible non-`MISSING` rows while preserving hidden rows' stored preferences.
- `get_selected_candidates()` (lines 2281-2290) remains unchanged: it collects checked candidate IDs from visible rows in `_cand_table`.

**Alternative considered**: Returning hidden checked candidates from `get_selected_candidates()` (matching `get_selected_database_paths()`). Rejected per user requirement: filtering the candidate queue and clicking Start Scan must scan only the visible checked candidates.

### 3. Qt Worker / Threading Boundaries and PyInstaller Impact
- `CandidateVerifyWorker`, `CandidateIngestWorker`, and `MatcherWorker` run on background `QThread`s and deliver completion signals via Qt queued connections onto the main UI thread (`_on_verification_completed`, `_on_ingestion_completed`, `_on_candidate_completed`, `_on_scan_completed`).
- All reads/writes to `_cand_table`, `_matches_table`, `_user_cand_check_states`, and the scrollbar occur exclusively on the Qt main thread. No locks or cross-thread widget operations are introduced.
- No new packages, resources, or hidden imports are added; PyInstaller packaging across Windows, Linux, and macOS is unaffected.

### 4. TDD Verification Seams
Implementation will proceed in vertical TDD slices (red -> green) at behavioral UI seams:
- **Seam 1 (Startup verification & live refresh)**: `ScannerView` with `threading.Event`-gated `reconciler.verify_existing_candidates` + `wait_for_qthread_finished`, plus `refresh_candidates_from_db()` / `_on_candidate_completed()` / `apply_theme()`, asserting `_cand_table` selection, `_matches_table` rows/text/tooltips, scrollbar clamping, and `get_matches_for_candidate` call count.
- **Seam 2 (Text filtering, checkbox memory, and visible-row scan scoping)**: `_cand_filter_combo.setText(...)`, `_cand_table.item(row, 0).setCheckState(...)`, `_select_unscanned_candidates()`, `get_selected_candidates()`, `MISSING` status round-trips, and candidate deletion pruning.

## Risks / Trade-offs

- **[Risk] `selectionModel()` could be `None` in headless or partially torn-down widgets** → Guard `sel_model = self._cand_table.selectionModel(); if sel_model is not None:` in selection capture, restoration, and `_on_candidate_selected()`. Keep `QSignalBlocker` strictly on `self._cand_table` (not `selectionModel()`) so `QAbstractItemView` repaints and focus stay intact while `itemSelectionChanged` and `itemChanged` are suppressed during rebuild.
- **[Risk] Existing `_select_all_candidates()` checks `MISSING` rows if visible** → Because `_on_cand_table_item_changed` ignores `MISSING` candidates, `_user_cand_check_states` is not polluted; if a user clicks Select All, `_select_all_candidates` behavior stays backwards-compatible unless explicitly changed.
- **[Risk] `apply_theme()` runs before initial candidates load in `__init__`** → At line 246 `self._candidates` is empty and no row is selected, so `_apply_candidate_filter(..., reload_matches=True)` is a safe no-op with zero SQLite queries.
