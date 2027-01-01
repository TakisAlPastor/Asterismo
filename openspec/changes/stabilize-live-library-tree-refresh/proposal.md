# Proposal

## Why

Expanding or hovering over the database tree in Database Catalog or Multi-Engine Scanner while `.pklz` archives are being indexed live triggers an abrupt native `SIGSEGV` crash with no Python traceback. `LibraryTreeWidget` caches a raw `QModelIndex` for hover painting while coalesced 175 ms live refreshes call `clear()`, freeing C++ tree items and causing a use-after-free in `visualRect()` on mouse movement or leave events. In addition, destructive `clear()` rebuilds disrupt hover and double-click interactions during sustained indexing, and the Database Catalog Inspector does not refresh metrics live for a selected folder or updated archive.

## What Changes

- Harden `LibraryTreeWidget` hover tracking with lifecycle-safe persistent model references and model invalidation guards so any `clear()`, row removal, or sort layout change is memory-safe across Windows, Linux, and macOS.
- Replace destructive `clear()` rebuilds during same-mode refreshes in `DatabaseCatalogView` (`Tree` and `Flat` modes) and `ScannerView` with a shared keyed in-place tree reconciler that reuses existing tree items, preserves expand/collapse, hover, selection, scroll offset, and double-click continuity, and resets offline/online styling cleanly.
- Synchronize the Database Catalog right-hand Inspector live during coalesced refreshes: update rolled-up metrics and action button states for a selected folder/root/standalone node, and update metadata/availability/tracks for a selected archive only when its state changes without clearing the user's active track filter.

## Capabilities

### New Capabilities

### Modified Capabilities

- `hierarchical-database-explorer`: Add memory-safe hover and branch rendering guarantees across structural tree mutations, and require live Inspector synchronization for selected folders and updated archives without losing user track filters.
- `realtime-catalog-streaming`: Require non-destructive keyed in-place tree reconciliation during same-mode live refreshes across Database Catalog and Multi-Engine Scanner, preserving item identity, interactive expand/collapse, hover, double-click continuity, styling resets, and live Inspector updates.

## Non-Goals

- Changing the SQLite schema, migrations, or `CatalogService` / `CatalogSyncWorker` background indexing cadence.
- Replacing `QTreeWidget` with a custom `QAbstractItemModel` + `QTreeView` architecture.
- Modifying PyInstaller packaging or vendored `audfprint` internals.

## Key Risks

- **Stale styling or flags on reused items**: Reusing existing `QTreeWidgetItem` instances could leave amber offline foreground colors or disabled checkable flags behind when an archive transitions back online unless explicitly reset on update.
- **Scanner tri-state and filter drift**: In-place updates must preserve hidden user checks, auto-check newly linked archives, and recompute parent folder tri-states accurately under active filtering.
- **Inspector filter disruption**: Refreshing a selected archive unconditionally on every tick would wipe the user's active track filter; updates must gate on actual metadata or availability changes.

## Impact

- UI components and views: `src/ui/components/library_tree_widget.py`, new `src/ui/components/tree_reconciler.py`, `src/ui/views/database_catalog_view.py`, and `src/ui/views/scanner_view.py`.
- Unit and integration tests under `tests/unit/`.
- No changes to `src/core/`, SQLite schema, external dependencies, or PyInstaller specs.
