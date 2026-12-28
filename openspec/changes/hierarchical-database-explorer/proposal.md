# Proposal

## Why

The Target `.pklz` Databases tree in Multi-Engine Scanner groups archives flatly by `prefix_label`, hiding linked root folders (such as `DB/`), splitting nested directories (such as `DB/watzatsong/`) into artificial per-prefix groups, and forcing `expandAll()` on every refresh. Meanwhile, Database Catalog renders a flat table with lexicographical numeric sorting, wastes horizontal space on a stretched `SHA256` column, lacks track search inside the Track Inspector, and hides file actions in context menus.

## What Changes

- Introduce a shared, pure in-memory filesystem-mirrored library tree (`Linked Root -> Subfolders -> .pklz`, plus a `Standalone Files` bucket when standalone archives exist) derived from `library_sources` and `pklz_catalog` with natural ordering, deepest-source-wins deduplication, empty-root omission, and rolled-up folder metrics.
- Upgrade Multi-Engine Scanner's Target `.pklz` Databases pane with recursive tri-state checkboxes, offline exclusion, collapsed-by-default roots with expand-state memory, single-click SVG disclosure chevrons, seamless theme-consistent selection without OS highlight bleed, a live filter with scoped `All`/`None`, and node context actions (`Check only this folder`, `Reveal in File Manager`).
- Upgrade Database Catalog with a `Tree | Flat` toggle (defaulting to `Tree`), SVG disclosure chevrons and seamless tree selection, numeric/natural sorting, a `Flat` `Location` column, clickable wrapping `Library Sources` filter chips, and a dual right-hand Inspector (wrapped `Path` without clipping at `1120x740`, abbreviated `SHA-256` with full tooltip/copy, restrained destructive/ghost buttons, live clean-name track search, and folder summaries).

## Capabilities

### New Capabilities
- `hierarchical-database-explorer`: Shared filesystem-mirrored `.pklz` tree model, recursive tri-state Scanner selection with scoped filtering, and Database Catalog dual `Tree | Flat` navigation with archive/folder inspection.

### Modified Capabilities
- `workbench-ingestion-ux`: Update Database Catalog source chips to support clickable scope filtering with overflow wrapping, surface Inspector inline actions and metadata, and add Scanner database tree filtering and context actions.
- `realtime-catalog-streaming`: Extend live refresh state preservation to keep tree expand/collapse state, active Scanner database filter, and Database Catalog `Tree | Flat` and source-chip filter state intact.

## Non-Goals

- No SQLite schema migration (`library_sources` and `pklz_catalog` already store all required paths and metrics; `prefix_label` remains intact for backwards compatibility).
- No filesystem mutations (renaming, moving, or deleting `.pklz` files on disk).
- No changes to vendored `audfprint` internals or matching algorithms.

## Key Risks

- **Main-thread I/O regressions**: Calling `Path.resolve()` or `is_file()` while building or filtering trees can freeze the UI on offline/UNC paths; mitigated via pure lexical path normalization.
- **Tri-state checkbox edge cases**: Qt's `ItemIsAutoTristate` misbehaves with non-checkable offline children; mitigated with explicit recursive propagation.
- **Qt QSS `QTreeWidget::branch` pitfalls**: Styling `QTreeWidget::branch` in QSS suppresses native disclosure arrows and bleeds OS `QPalette.Highlight` under semi-transparent selection fills; mitigated via custom `LibraryTreeWidget.drawBranches()` with opaque selection tokens and SVG chevrons.
- **Existing UI test assumptions**: Several Scanner and Catalog unit tests traverse flat/2-level `QTreeWidget` items directly and must be updated alongside the new views.

## Impact

- New pure domain module: `src/core/fingerprinter/library_tree.py` (decoupled from PySide6).
- UI updates: `src/ui/views/scanner_view.py`, `src/ui/views/database_catalog_view.py`, `src/ui/theme.py`, `src/ui/icons.py`, `src/ui/strings.py`, and shared Qt tree/layout helpers.
- Tests: New TDD unit tests for `library_tree` and updated behavioral tests in `tests/unit/test_scanner_view.py` and `tests/unit/test_database_catalog_view.py`.
