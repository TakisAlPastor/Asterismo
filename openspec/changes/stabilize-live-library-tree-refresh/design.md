# Design

## Context

See `proposal.md` for motivation and scope. `LibraryTreeWidget` (`src/ui/components/library_tree_widget.py`) is shared by both `DatabaseCatalogView` (`src/ui/views/database_catalog_view.py`) and `ScannerView` (`src/ui/views/scanner_view.py`). Both views receive incremental `CatalogSyncWorker.entry_indexed` signals on the Qt main thread, coalesce updates via a fixed-window 175 ms single-shot `QTimer`, and currently call `clear()` on their `QTreeWidget` on every refresh tick.

Meanwhile, `src/core/fingerprinter/library_tree.py` already constructs an immutable in-memory hierarchy of `LibraryTreeNode` instances with deterministic, lexically normalized, cross-platform `node_key` identifiers (`root:<norm>`, `dir:<norm>`, `archive:<norm>`, `standalone`) without performing filesystem I/O. Those stable keys provide everything needed to reconcile `QTreeWidgetItem` hierarchies in place on the UI layer without touching `src/core/`.

## Goals / Non-Goals

**Goals:**
- Eliminate the native `SIGSEGV` caused by storing a raw `QModelIndex` across structural mutations in `LibraryTreeWidget`.
- Reconcile `QTreeWidget` items in place by `node_key` during same-mode refreshes in both `DatabaseCatalogView` (`Tree` and `Flat`) and `ScannerView`, preserving item identity, hover, expand/collapse, selection, sorting, tri-state checkboxes, double-click continuity, and scroll position.
- Synchronize `DatabaseCatalogView`'s right-hand Inspector live on each coalesced refresh for selected folders/roots/standalone nodes and changed archives without wiping active track filters or performing main-thread disk I/O.

**Non-Goals:**
- Migrating `QTreeWidget` to a custom `QAbstractItemModel` + `QTreeView` architecture.
- Modifying `src/core/` domain logic, `CatalogService`, `CatalogSyncWorker`, or SQLite schema/migrations.
- Changing PyInstaller specs or adding third-party dependencies.

## Decisions

### 1. Lifecycle-safe hover tracking in `LibraryTreeWidget`
- **Choice**: Replace `self._hovered_index: QModelIndex` with `self._hovered_index: QPersistentModelIndex = QPersistentModelIndex()` in `src/ui/components/library_tree_widget.py`. Connect the internal `QTreeModel`'s `modelAboutToBeReset`, `modelReset`, `rowsAboutToBeRemoved`, and `layoutAboutToBeChanged` signals in `__init__` to a `_clear_hovered_index()` slot that resets `_hovered_index` to an empty `QPersistentModelIndex()` and calls `self.viewport().update()` (avoiding `visualRect()` on indices mid-removal or mid-reset). Additionally connect `layoutChanged` and `rowsRemoved` to a `_sync_hovered_index_from_cursor()` slot that re-queries `self.indexAt(self.viewport().mapFromGlobal(QCursor.pos()))` (normalized to column `0`) whenever `self.viewport().underMouse()` is `True`, so a stationary cursor retains branch-gutter hover parity with QSS `:hover` across sort and refresh ticks. Guard `_row_update_rect(index)` to return an empty `QRect()` when `not index.isValid()` or `visualRect(index).isEmpty()`. Convert via `QModelIndex(self._hovered_index)` only when `self._hovered_index.isValid()` in `mouseMoveEvent`, `leaveEvent`, and `drawBranches`.
- **Rationale**: In Qt, `QModelIndex` holds a raw `void* internalPointer()` to `QTreeWidgetItem*` and remains `isValid() == True` after `clear()`. `QPersistentModelIndex` is automatically invalidated by `QAbstractItemModelPrivate::invalidatePersistentIndexes()` inside `beginResetModel()` / `endRemoveRows()` even when `QSignalBlocker` is active on the `QTreeWidget`. Connecting `modelAboutToBeReset` clears `_hovered_index` before `QTreeModel::clear()` begins destroying items, while re-syncing on `layoutChanged` and `rowsRemoved` keeps the branch-gutter highlight aligned with QSS `:hover` when rows shift under a stationary pointer. Even with in-place reconciliation, full clears still occur legitimately on `Tree | Flat` mode switches and emptying the catalog, so the widget itself must be memory-safe against any structural mutation.
- **Alternatives considered**:
  - Storing a Python reference to `QTreeWidgetItem`: Still risks `RuntimeError: Internal C++ object already deleted` if not cleared on every mutation path.
  - Clearing `_hovered_index` on `layoutAboutToBeChanged` without re-syncing on `layoutChanged`: Drops branch-gutter hover on every periodic sort tick while QSS `:hover` still highlights row cells.
  - Removing branch hover painting: Regresses visual polish and existing hover behavior.

### 2. Shared keyed in-place tree reconciler (`src/ui/components/tree_reconciler.py`)
- **Choice**: Extract a small, pure-UI keyed reconciliation helper in `src/ui/components/tree_reconciler.py` that reconciles a `QTreeWidget` top-level list or a `QTreeWidgetItem`'s children against a desired sequence of `LibraryTreeNode`s keyed by `node.node_key` (read via the view's metadata role):
  1. Build a `dict[str, QTreeWidgetItem]` of current direct children by `node_key`.
  2. Remove direct children whose keys are absent from the desired set, iterating in reverse index order (`takeTopLevelItem` / `takeChild`) to avoid index shifts.
  3. Walk desired nodes in target order:
     - If `node_key` exists, reuse the exact `QTreeWidgetItem` instance and invoke a caller-supplied `update_item(item, node)` callback.
     - If `node_key` is new, invoke `create_item(node)`, insert at `target_index` (when preserving deterministic order, e.g. `ScannerView`) or append (when `DatabaseCatalogView` sorts afterward), and invoke an optional `on_item_created(item, node)` hook to apply initial expand state.
     - When deterministic order is requested (`preserve_order=True`, used by `ScannerView`), existing siblings that are already in relative order are never taken or re-inserted; only if an existing item's index disagrees with `target_index` is it moved via `take` + `insert`. Because detaching a `QTreeWidgetItem` in Qt6 strips `QTreeView` expand state for all nested descendants and can drop `currentItem()` / selection if inside the moved subtree, the move helper recursively snapshots and restores `isExpanded()` across every folder in the moved subtree as well as `currentItem()` and selected items.
  4. Recurse on `node.children` for non-archive nodes.
- **View integration details**:
  - `DatabaseCatalogView`:
    - Performs mode-switch `clear()` inside `_apply_filter(..., force_clear: bool = False)` *after* capturing `prev_selected_key` and `prev_scroll` (instead of clearing inside `set_view_mode()`), so toggling between 4-column `Tree` and 5-column `Flat` preserves the selected archive and Inspector state.
    - Uses `preserve_order=False` with `setSortingEnabled(False)` during reconciliation, then re-enables sorting once (avoiding a redundant `sortItems()` after `setSortingEnabled(True)`, which already triggers sorting on the active header column/order and would otherwise double-emit `layoutAboutToBeChanged`).
    - In `Flat` mode, flattens the archive leaf `LibraryTreeNode`s produced by `build_library_tree(...)` rather than manually synthesizing `archive:<entry.file_path>` keys or importing private `_normalize_lexical` from `src/core/`. This guarantees canonical cross-platform `node_key` parity between `Tree` and `Flat` modes without touching `src/core/` and eliminates per-entry `_can_copy_to_builtin()` / `settings_repo.load()` calls.
    - Calls `self._tree_widget.setCurrentItem(restored_item)` only when `restored_item` is not already the active current and selected item, preventing unnecessary `scrollToItem()` jumps on every 175 ms tick while still restoring selection after mode switches or archive reparenting.
  - `ScannerView`:
    - Uses `preserve_order=True` (no column sorting; `build_library_tree` already emits natural order).
    - Captures `_capture_db_check_states()` before reconciling, updates `_user_db_check_states` with `auto_check_paths`, and reconciles in place.
    - Because the reconciler invokes `create_item`/`update_item` top-down before recursing on children, `ScannerView` derives folder `ItemIsUserCheckable` flags and amber foreground (across **both** columns `0` and `1`) from `node.db_count`/`node.offline_count` and also keeps flags and foreground synchronized during the bottom-up tri-state pass (`_recompute_subtree_tristates`), so newly created folders never lose `ItemIsUserCheckable` and folders transitioning all-offline <-> online never retain stale flags or amber tint on column `1`.
    - When `_db_filter_text` is active during steady-state live refreshes, re-applies visibility filtering and tri-states without forcibly re-expanding folders the user manually collapsed while filtering (only auto-expanding newly created or newly visible/matched folders, and auto-expanding all matching branches when the filter query itself changes).
- **Rationale**: Keeps both views DRY, preserves exact `QTreeWidgetItem` C++ identities across 175 ms ticks (eliminating hover flicker and interrupted double-clicks), and cleanly separates generic Qt tree diffing from view-specific column/checkbox/sorting rules.
- **Alternatives considered**:
  - Rewriting both views onto `QTreeView` + custom `QAbstractItemModel`: High rewrite cost and regression risk across drag-and-drop, tri-state checkboxes, and numeric sorting.
  - Duplicating diff loops directly inside `DatabaseCatalogView` and `ScannerView`: Doubles maintenance surface and risks subtle divergence in index-shifting or expand-state edge cases.

### 3. Explicit styling and flag reset on reused items
- **Choice**: Both views' `update_item` callbacks MUST explicitly clear custom `Qt.ItemDataRole.ForegroundRole` (`item.setData(col, Qt.ItemDataRole.ForegroundRole, None)`) on every styled column (`0` in `DatabaseCatalogView`; `0` and `1` in `ScannerView`) whenever an archive or folder is online/available, and explicitly set both online (`ItemIsUserCheckable | ItemIsEnabled`) and offline (`~ItemIsUserCheckable`, `Unchecked`, amber foreground) flags in `ScannerView`.
- **Rationale**: Under `clear()` + recreate, online items implicitly started with default palette foreground. Under in-place reuse, an item that was previously `[Offline]` retains its amber `QColor` brush unless explicitly cleared when it comes back online.

### 4. Live Inspector synchronization in `DatabaseCatalogView`
- **Choice**: Add `_sync_inspector_with_selection()` called at the end of `_apply_filter()` (and remove the now-redundant `self._on_tree_selection_changed()` call in `_on_availability_probed()` since `_apply_filter()` already runs when availability changes):
  - If no item is currently selected (e.g., selected node was removed, unlinked, or filtered out): call `_show_empty_inspector()`.
  - If the selected item represents a folder/root/standalone node: compare the fresh `LibraryTreeNode` against `self._selected_folder_node` (and confirm `self._inspector_stack.currentIndex() == _INSPECTOR_PAGE_FOLDER`); if any displayed metric, path, availability, or kind changed, update `self._selected_folder_node` and refresh the Folder Inspector labels and action button states in place.
  - If the selected item represents an archive node: track a lightweight snapshot tuple `(file_path, sha256_hash, track_count, total_hashes, file_size_bytes, is_available)` of the currently rendered archive, clearing that snapshot in `_show_empty_inspector()` and `_show_folder_inspector()`.
    - If `self._inspector_stack.currentIndex() == _INSPECTOR_PAGE_ARCHIVE` and the snapshot is unchanged: do nothing — leave `_track_filter_input`, track list scroll, and SHA-256 copy feedback completely untouched.
    - If metadata or availability changed (or the Archive page is not currently active): update header labels, abbreviated SHA-256, stats, offline badge, and action button states in place **without clearing `_track_filter_input`**.
    - Reload track names (re-applying the existing `_track_filter_input.text()` filter via `_track_proxy.setFilterFixedString(...)`) **only** when archive metadata (`file_path`, `sha256_hash`, `track_count`, `total_hashes`, `file_size_bytes`) changed, or when `is_available` transitioned `False -> True` and no tracks are currently loaded. When *only* `is_available` flips `True -> False` and tracks are already loaded, keep `_track_model` untouched to preserve track list scroll position.
    - When checking the track cache during live refresh updates, always pass `skip_disk_check=True` to `get_cached_database_track_names(...)` so no synchronous `resolve()`/`is_file()`/`stat()` calls occur on the Qt main thread, falling back to async `CatalogTrackLoaderWorker` on a cache miss when online.
- **Rationale**: Folder metrics update smoothly in real time during folder linking/indexing, while Archive Inspector users can filter and scroll tracks undisturbed with zero UI-thread disk I/O during background indexing.

### 5. Qt Threading, Signal, SQLite, and Packaging Boundaries
- **Qt Worker / Threading Boundaries**: All `LibraryTreeWidget`, `tree_reconciler`, and Inspector operations execute strictly on the Qt main thread inside coalesced `_flush_live_refresh`, `refresh_catalog`, `reload_databases`, and `_on_availability_probed` slots. Background `CatalogSyncWorker`, `CatalogCopyWorker`, and `CatalogTrackLoaderWorker` threads remain unchanged and continue communicating exclusively via queued Qt signals. `QSignalBlocker(tree)` continues to block widget-level signals (`itemChanged`, `itemSelectionChanged`, `itemExpanded`) during reconciliation without interfering with `QPersistentModelIndex` invalidation or `QTreeModel` signals.
- **SQLite Schema & Migrations**: No schema or repository changes; no migration or rollback steps required.
- **PyInstaller Packaging Impact**: `src/ui/components/tree_reconciler.py` uses only standard library and `PySide6.QtCore` / `PySide6.QtWidgets` already bundled by `asterismo.spec`; no spec or hidden-import changes required.

## Risks / Trade-offs

- **[Stale Foreground or Flags on Reused Items]** → Explicitly reset `ForegroundRole` to `None` across all styled columns (`0` in Catalog; `0` and `1` in Scanner) and derive/re-apply folder flags from node counts and bottom-up tri-state passes; verify with offline-to-online and online-to-offline unit tests.
- **[Hover Gutter Desync Across Periodic Sort Ticks]** → Clear `_hovered_index` on `modelAboutToBeReset`/`modelReset`/`rowsAboutToBeRemoved`/`layoutAboutToBeChanged`, re-sync from cursor on `layoutChanged`/`rowsRemoved` when `viewport().underMouse()` is `True`, and avoid redundant `sortItems()` after `setSortingEnabled(True)`.
- **[Expand State Fighting User Clicks During Live Refresh]** → Apply `_expanded_node_keys` defaults only when creating new folder items or on filter query transitions; recursively snapshot/restore subtree expand and selection state if `preserve_order=True` ever moves a folder; do not forcibly re-expand user-collapsed folders during steady-state filtered live refreshes.
- **[Scanner Tri-State Drift Under Active Filter + Auto-Check]** → Capture visible online check states before reconciling, merge `auto_check_paths` into `_user_db_check_states`, reconcile tree items in place, and then re-apply filter visibility and bottom-up tri-state recomputation before updating the armed summary.
- **[Archive Inspector Track Filter/Scroll Reset or UI-Thread Disk I/O]** → Gate Archive Inspector updates on page + snapshot comparison, clear snapshot when leaving Archive page, preserve `_track_filter_input.text()` across updates, skip track reload on `True -> False` availability flip when tracks are already loaded, and pass `skip_disk_check=True` on live cache reads.
- **[Mode Switch Selection Loss in Database Catalog]** → Perform `force_clear=True` inside `_apply_filter()` *after* capturing `prev_selected_key` and `prev_scroll`, with canonical flattened `build_library_tree` keys in `Flat` mode so archive selection survives `Tree | Flat` toggles.
