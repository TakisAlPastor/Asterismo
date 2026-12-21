# Tasks

## 1. Constants, Strings, and Core Incremental Callbacks

- [x] 1.1 Add `CATALOG_LIVE_REFRESH_INTERVAL_MS = 175` to `src/core/config/constants.py` and centralized indexing/progress/status strings (`CATALOG_STATUS_READY`, `CATALOG_INDEXING_ITEM_FMT`, `CATALOG_PROGRESS_METRIC_FMT`, `CATALOG_CLEANED_MISSING_FMT`) to `src/ui/strings.py`, and verify with `pytest tests/unit/test_config_and_secrets.py`.
- [x] 1.2 Write failing unit tests in `tests/unit/test_catalog_service.py` for `on_entry_indexed` across `add_pklz_files`, `link_folder`, `sync_all_sources`, and `reconcile_directory` (firing after SQLite and source persistence for new/updated entries, skipping unchanged and corrupt files, halting on cancellation, and preserving default `None` behavior), then implement `_index_single_pklz(...) -> PklzCatalogEntry | None` and callback wiring in `src/core/fingerprinter/catalog_service.py` and verify `pytest tests/unit/test_catalog_service.py` passes.
- [x] 1.3 Write failing unit tests in `tests/unit/test_fingerprint_builder.py` and `tests/unit/test_harvester_service.py` for `build_batches(..., on_batch_built=...)` and `HarvesterCallbacks.on_catalog_entry_added` across multi-batch `run_local_disk_folder` and multi-task `run_queue` (skipping cleanly when `catalog_entry is None`), then implement in `src/core/fingerprinter/builder.py` and `src/core/harvester/service.py` and verify `pytest tests/unit/test_fingerprint_builder.py tests/unit/test_harvester_service.py` passes.

## 2. Background Worker Incremental Signal Bridges

- [ ] 2.1 Write failing tests in `tests/unit/test_catalog_worker.py` verifying `CatalogSyncWorker.entry_indexed` emits per newly indexed/updated `PklzCatalogEntry` across `ADD_FILES`, `LINK_FOLDER`, and `SYNC_ALL` while remaining silent on unchanged skips and `PROBE_AVAILABILITY`, then wire `entry_indexed = Signal(object)` in `src/ui/workers/catalog_worker.py` and verify `pytest tests/unit/test_catalog_worker.py` passes.
- [ ] 2.2 Write failing tests in `tests/unit/test_harvester_worker.py` verifying `HarvesterWorker.catalog_entry_added` forwards `HarvesterCallbacks.on_catalog_entry_added` in both `queue` and `disk` modes, then wire `catalog_entry_added = Signal(object)` in `src/ui/workers/harvester_worker.py` and verify `pytest tests/unit/test_harvester_worker.py` passes.

## 3. DatabaseCatalogView Live Coalescing and Status Strip

- [ ] 3.1 Write behavioral Qt tests in `tests/unit/test_database_catalog_view.py` covering fixed-window throttled live coalescing (burst of `entry_indexed` events updates rows/metrics mid-sync without starvation, immediate final flush cancels pending timer, offline-to-online availability cache update, selection/filter/scroll preservation, single-query summary calculation, and timer stop + signal disconnect in `shutdown_worker`), then implement coalescing `QTimer`, `catalog_entry_indexed`, `on_external_catalog_entry_indexed`, and single-query `refresh_catalog()` in `src/ui/views/database_catalog_view.py` and verify `pytest tests/unit/test_database_catalog_view.py` passes.
- [ ] 3.2 Write behavioral Qt tests in `tests/unit/test_database_catalog_view.py` verifying the collapsible status strip (`scan-status-bar`), borderless 4px `slim-progress` bar (`SLIM_PROGRESS_HEIGHT`), centralized indexing/copying copy and tabular metric label with full-text tooltip for long filenames, silence during `PROBE_AVAILABILITY`, and idle hiding on teardown, then implement the status strip and `slim-progress` wiring in `src/ui/views/database_catalog_view.py` and verify `pytest tests/unit/test_database_catalog_view.py` passes.

## 4. ScannerView Live Coalescing, Catalog Sync Progress, and Scan Precedence

- [ ] 4.1 Write behavioral Qt tests in `tests/unit/test_scanner_view.py` covering throttled live `.pklz` tree updates during `ADD_FILES`, `LINK_FOLDER`, and `SYNC_ALL` (auto-checking newly added/linked entries while preserving existing unchecked states and scroll offset, immediate flush on completion/teardown, and timer stop + signal disconnect in `shutdown_worker`), then implement coalescing `QTimer`, `catalog_entry_indexed`, `on_external_catalog_entry_indexed`, and `_pending_auto_check_paths` in `src/ui/views/scanner_view.py` and verify `pytest tests/unit/test_scanner_view.py` passes.
- [ ] 4.2 Write behavioral Qt tests in `tests/unit/test_scanner_view.py` covering `CatalogSyncWorker` progress/status rendering on `_scan_status_bar` and `_progress_bar` (mutation modes show strip/bar with bare filename and tabular counter and hide on teardown, `PROBE_AVAILABILITY` stays silent, active identification scans take precedence over concurrent catalog sync, and scan teardown preserves strip/bar if a catalog sync mutation is still active), then implement shared strip coordination in `src/ui/views/scanner_view.py` and verify `pytest tests/unit/test_scanner_view.py` passes.

## 5. HarvesterView Forwarding and MainWindow Cross-View Wiring

- [ ] 5.1 Write behavioral Qt tests in `tests/unit/test_window_lifecycle.py` and `tests/unit/test_view_worker_lifecycle.py` verifying `HarvesterView.catalog_entry_indexed` forwarding and clean `shutdown_worker()` signal disconnect, bidirectional throttled live propagation across `DatabaseCatalogView`, `ScannerView`, and `HarvesterView` (including `HarvesterView` -> `ScannerView` when `DatabaseCatalogView` is `None`), and zero recursive signal loops, then implement in `src/ui/views/harvester_view.py` and `src/ui/main_window.py` and verify `pytest tests/unit/test_window_lifecycle.py tests/unit/test_view_worker_lifecycle.py` passes.

## 6. Integration Verification and Visual Parity Check

- [ ] 6.1 Run the full test suite (`pytest`) and verify all unit and integration tests pass with zero regressions.
- [ ] 6.2 Manual verification: run Asterismo in both Dark and Light themes, link a multi-file `.pklz` folder in Database Catalog and Scanner, and compile a multi-batch audio folder in Media Harvester; confirm catalog rows, metric cards, and Scanner's `.pklz` tree populate smoothly in real time, long `.pklz` filenames truncate with tooltips without widening the window, and the borderless 4px progress bar renders crisply and hides when idle.

## Workflow follow-up

- Archive the change after implementation and review requirements are satisfied.
- Verify the archived specs and change status.
