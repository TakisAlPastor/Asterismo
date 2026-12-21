# Proposal

## Why

When linking `.pklz` files or external folders, running `Sync All`, or compiling `.pklz` batches in Media Harvester, each database persists to SQLite incrementally, yet `DatabaseCatalogView` and `ScannerView` only refresh after the entire background job finishes. Moreover, `DatabaseCatalogView._status_label` is detached from any layout and permanently hidden (with a non-`slim-progress` 4px bar and hardcoded progress text), while `ScannerView`'s `CatalogSyncWorker` never connects `progress_updated` or reveals the view's collapsible status strip and slim progress rail—leading users to think linking failed until switching tabs triggers `MainWindow._on_navigation_changed()`.

## What Changes

- Add optional, backwards-compatible incremental callbacks (defaulting to `None`) in `CatalogService` (`add_pklz_files`, `link_folder`, `sync_all_sources`, `reconcile_directory`) invoked only when a `.pklz` entry is newly indexed or updated (never on unchanged skips or failed files), plus `on_batch_built` in `FingerprintBuilderService.build_batches` bridged through `HarvesterCallbacks.on_catalog_entry_added` in `HarvesterService` (`run_queue` and `run_local_disk_folder`).
- Emit incremental catalog entry signals from `CatalogSyncWorker` and `HarvesterWorker` to `DatabaseCatalogView`, `ScannerView`, `HarvesterView`, and `MainWindow` (wiring `HarvesterView` to `ScannerView` independently of `DatabaseCatalogView`, with zero feedback loops).
- Coalesce live UI refreshes in `DatabaseCatalogView` and `ScannerView` with a fixed-window single-shot `QTimer` (`CATALOG_LIVE_REFRESH_INTERVAL_MS`, ~175 ms) plus immediate final flush on completion/teardown, preserving selection, search filter, scroll position, and Scanner checkbox states while eliminating redundant `list_entries()` queries in `DatabaseCatalogView.refresh_catalog()`.
- Surface active indexing/copying status in `DatabaseCatalogView` via a collapsible status strip (`class="scan-status-bar"`) and borderless 4px `slim-progress` rail, and connect `ScannerView`'s `CatalogSyncWorker` (mutation modes only, excluding `PROBE_AVAILABILITY`) to its shared status strip and slim progress rail—with identification scans taking precedence—using centralized strings in `src/ui/strings.py`.

## Capabilities

### New Capabilities
- `realtime-catalog-streaming`: Incremental live updates of `.pklz` catalog entries, metrics, Scanner database trees, and indexing status during catalog sync/linking and Harvester batch compilation with throttled UI coalescing.

### Modified Capabilities
- `non-blocking-catalog-and-scanner-ui`: Extend asynchronous multi-source catalog sync and Harvester flows to stream live catalog updates and visible indexing progress without UI-thread stalls or losing user state.
- `linked-pklz-library`: Emit optional per-entry indexing callbacks during multi-source sync, file linking, and folder linking only for newly indexed or updated entries while preserving offline-safe semantics.
- `live-scan-progress-reporting`: Coordinate `ScannerView`'s collapsible status strip and borderless slim progress rail between identification scans and active catalog sync mutations, keeping scans prioritized and hiding only when both are idle.

## Impact

- Core: `src/core/config/constants.py`, `src/core/fingerprinter/catalog_service.py`, `src/core/fingerprinter/builder.py`, `src/core/harvester/service.py`
- Workers & UI: `src/ui/workers/catalog_worker.py`, `src/ui/workers/harvester_worker.py`, `src/ui/views/database_catalog_view.py`, `src/ui/views/scanner_view.py`, `src/ui/views/harvester_view.py`, `src/ui/main_window.py`, `src/ui/strings.py`
- Tests: unit tests for incremental service/worker callbacks and behavioral Qt tests for throttled live refreshes and status strip coordination.

## Non-Goals

- RAM optimization during `.pklz` inspection or compilation.
- Background OS filesystem watchers (`QFileSystemWatcher`) for external disk changes outside explicit sync/link/harvest operations.
- Modifying `.pklz` file format or vendored `src/core/fingerprinter/audfprint` internals.

## Key Risks

- **UI churn on large unchanged libraries:** Mitigate by firing callbacks only for newly indexed/updated entries and coalescing refreshes via fixed-window `QTimer`.
- **Disrupting user selections or active scans:** Mitigate by preserving row selection, search filter, scroll position, and checkbox states, and giving identification scans precedence on Scanner's status strip.
- **SQLite contention:** Mitigate with short WAL reads and single-query catalog summary computation.
