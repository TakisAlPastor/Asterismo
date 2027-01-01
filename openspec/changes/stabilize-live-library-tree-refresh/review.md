# Goldfish Review

## Findings

### Blocker
- **`design.md:24, 40` vs `specs/realtime-catalog-streaming/spec.md:21`, `src/ui/components/library_tree_widget.py:162-183`, `src/ui/views/database_catalog_view.py:1370-1372`**: Clearing `_hovered_index` on `layoutAboutToBeChanged` while calling `setSortingEnabled(True)` and `sortItems(...)` every 175 ms drops the branch-gutter hover highlight for a stationary cursor while QSS `:hover` still highlights row cells.
- **`design.md:40, 71` vs `src/ui/views/database_catalog_view.py:874-885, 1239-1259`**: Calling `self._tree_widget.clear()` inside `set_view_mode()` runs before `_apply_filter()` captures `prev_selected_key`, dropping the selected archive and resetting the Inspector on `Tree | Flat` switches.

### Major
- **`design.md:34-38, 41, 48` vs `src/ui/views/scanner_view.py:1615-1639, 1669-1693`**: Top-down `create_item`/`update_item` runs before children are reconciled, whereas `ScannerView` previously derived folder `ItemIsUserCheckable` flags and amber foreground (columns `0` and `1`) from existing children and `_recompute_subtree_tristates` only updated `CheckState`.
- **`design.md:52-57` vs `src/ui/views/database_catalog_view.py:1404-1496`, `src/core/fingerprinter/catalog_service.py:657-685`**: Live Archive Inspector sync lacked `skip_disk_check=True` (causing main-thread disk I/O), did not clear the archive snapshot in `_show_empty_inspector()`/`_show_folder_inspector()` or check active Inspector page, and unnecessarily reloaded `_track_model` (resetting scroll) when only `is_available` flipped `True -> False`.
- **`design.md:37`**: Moving an existing folder via `take` + `insert` in Qt6 strips `isExpanded()` for all descendant folders and can drop `currentItem()`/selection if inside the moved subtree; single-item state save/restore is insufficient.
- **`design.md:40` vs `proposal.md:38`, `design.md:18`, `src/core/fingerprinter/library_tree.py:103-120`**: Importing private `_normalize_lexical` conflicts with the `src/core/` non-goal; Flat mode should flatten `build_library_tree(...)` archive leaves directly.

### Nit
- **`design.md:24` vs `src/ui/components/library_tree_widget.py:120-127`**: Connect `modelAboutToBeReset` in addition to `modelReset` so `_hovered_index` clears before Qt begins destroying child items.
- **`design.md:52` vs `src/ui/views/database_catalog_view.py:2019-2021`**: Remove redundant `_on_tree_selection_changed()` call in `_on_availability_probed()` since `_apply_filter()` already synchronizes the Inspector.
- **`src/ui/views/database_catalog_view.py:1374-1377`**: Guard `setCurrentItem(restored_item)` so it only runs when `restored_item` is not already current/selected, avoiding unnecessary `scrollToItem()` jumps every 175 ms.
- **`design.md:41, 68` vs `src/ui/views/scanner_view.py:1792-1803`**: Avoid forcibly re-expanding user-collapsed folders during steady-state live refreshes while `_db_filter_text` is active; only auto-expand newly created or newly matched folders.

## Decisions & Applied Updates

- **All 10 findings approved by user and applied to `design.md`**:
  - **Blocker 1 + Nit 7**: Added `modelAboutToBeReset` to `_clear_hovered_index()`, added `_sync_hovered_index_from_cursor()` on `layoutChanged`/`rowsRemoved` when `viewport().underMouse()` is `True`, and removed the redundant `sortItems()` after `setSortingEnabled(True)`.
  - **Blocker 2 + Nit 9**: Moved mode-switch `clear()` into `_apply_filter(..., force_clear=True)` after capturing `prev_selected_key`/`prev_scroll`, and guarded `setCurrentItem(restored_item)` to avoid spurious `scrollToItem()` calls.
  - **Major 1**: Derived `ScannerView` folder checkability and columns `0`/`1` foreground styling from `node.db_count`/`node.offline_count` and bottom-up tri-state recomputation, explicitly clearing `ForegroundRole` on both columns when online.
  - **Major 2 + Nit 8**: Required `skip_disk_check=True` on live archive track cache reads (with async worker fallback), cleared the archive snapshot on Empty/Folder Inspector transitions and verified `_INSPECTOR_PAGE_ARCHIVE` before skipping updates, skipped track reloads on `True -> False` availability transitions when tracks are already loaded, and removed the redundant `_on_tree_selection_changed()` call in `_on_availability_probed()`.
  - **Major 3**: Required recursive subtree expand-state and `currentItem()`/selection capture and restore whenever `preserve_order=True` moves an existing item.
  - **Major 4**: Committed Flat mode in `DatabaseCatalogView` to flattening archive leaf `LibraryTreeNode`s from `build_library_tree(...)` without touching `src/core/`.
  - **Nit 10**: Scoped active-filter auto-expansion during steady-state live refreshes in `ScannerView` to newly created or newly matched folders so user-collapsed branches stay collapsed.
