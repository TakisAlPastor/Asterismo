# Design

## Context

See `proposal.md` for motivation and scope. After `live-scan-progress-reporting` (PR #11), `ScannerView` already renders a collapsible status strip (`QFrame[class="scan-status-bar"]`) paired with a borderless 4px progress rail (`QProgressBar[class="slim-progress"]`, `SLIM_PROGRESS_HEIGHT = 4`) styled across Light and Dark themes in `src/ui/theme.py`. Meanwhile:

- `CatalogService._index_single_pklz()` upserts each `.pklz` entry and its `pklz_track_cache` rows into SQLite immediately per file, returning only a `bool` (`True` if indexed/updated, `False` if skipped unchanged).
- `FingerprintBuilderService.build_batches()` calls `register_in_catalog()` after each compiled batch, yet `HarvesterService` only returns `batch_results` after all batches/tasks finish, and `HarvesterView` only emits `catalog_updated` at run completion.
- `DatabaseCatalogView` keeps `_status_label` detached from any layout and permanently hidden, uses a raw 4px `QProgressBar` without `class="slim-progress"`, formats hardcoded progress copy, and executes two identical `SELECT * FROM pklz_catalog` queries on every `refresh_catalog()` (`list_catalog()` + `get_catalog_summary()`).
- `ScannerView` never connects `CatalogSyncWorker.progress_updated`, routes `CatalogSyncWorker.status_changed` to `_on_cand_worker_status` while `_scan_status_bar` stays hidden, and `MainWindow._init_signals()` nests `HarvesterView -> ScannerView` wiring inside `if self._catalog_view is not None:`.
- SQLite is already at schema V5 under `WAL` journal mode with `busy_timeout = 5000` ms and thread-local connections (`src/core/database/connection.py`).

## Goals / Non-Goals

**Goals:**
- Stream newly indexed, updated, and compiled `.pklz` entries from `src/core` through background workers to `DatabaseCatalogView` and `ScannerView` with bounded UI refresh frequency and zero main-thread disk I/O.
- Keep `src/core` strictly decoupled from PySide6 using plain optional Python callbacks defaulting to `None`.
- Reuse the collapsible `scan-status-bar` + borderless `slim-progress` pattern across both `DatabaseCatalogView` and `ScannerView` with deterministic strip ownership when an identification scan and catalog sync overlap.
- Guarantee clean timer and signal teardown on cancellation and window close.

**Non-Goals:**
- Changing the SQLite schema, `.pklz` binary format, or vendored `src/core/fingerprinter/audfprint` internals.
- Adding filesystem watchers (`QFileSystemWatcher`) for unprompted disk changes.
- Optimizing `.pklz` deserialization or compilation RAM usage.

## Decisions

### 1. Pure Python Per-Entry Callbacks in `src/core`
- **Choice**: Change internal `CatalogService._index_single_pklz(...)` to return `PklzCatalogEntry | None` (`None` when skipped unchanged) and add `on_entry_indexed: Callable[[PklzCatalogEntry], None] | None = None` to `add_pklz_files`, `link_folder`, `sync_all_sources`, and `reconcile_directory`. In `add_pklz_files`, invoke `on_entry_indexed(entry)` strictly *after* `upsert_source(...)` so both `pklz_catalog` and `library_sources` are persisted before any UI refresh queries SQLite.
- Add `on_batch_built: Callable[[FingerprintBatchResult], None] | None = None` to `FingerprintBuilderService.build_batches(...)`, invoked right after `register_in_catalog(...)` and constructing `FingerprintBatchResult`.
- Add `on_catalog_entry_added: Callable[[PklzCatalogEntry], None] | None = None` to `HarvesterCallbacks` and wire it in both `HarvesterService.run_queue()` and `HarvesterService.run_local_disk_folder()` to forward `batch_result.catalog_entry` whenever `batch_result.catalog_entry is not None`.
- **Alternatives considered**: Introducing an event bus or Qt signals in `src/core` was rejected because `src/core` must remain strictly decoupled from PySide6.

### 2. Fixed-Window Single-Shot `QTimer` Coalescing + Single-Query Reload
- **Choice**: Define `CATALOG_LIVE_REFRESH_INTERVAL_MS: int = 175` in `src/core/config/constants.py`. In both `DatabaseCatalogView` and `ScannerView`, maintain a single-shot `QTimer` (`_live_refresh_timer`) and dirty flag (`_live_refresh_dirty`). Calling `schedule_live_refresh()` sets `_live_refresh_dirty = True` and starts the timer *only if not already active* (fixed-window throttle, not reset-on-event debounce), capping refreshes at ~5–6/sec while guaranteeing continuous live updates during sustained multi-minute syncs without starvation.
- At the start of `DatabaseCatalogView.refresh_catalog()` and `ScannerView.reload_databases()`, stop `_live_refresh_timer` and clear `_live_refresh_dirty` so authoritative completion refreshes (`sync_completed`, `copy_completed`, `catalog_updated`, tab switches) flush immediately and never trigger a trailing duplicate reload.
- In `DatabaseCatalogView.refresh_catalog()`, compute total databases, tracks, hashes, and size directly from `self._entries` rather than calling `self._service.get_catalog_summary()`, halving SQLite queries per refresh while preserving `CatalogService.get_catalog_summary()` for external/test callers.
- Preserve UX state during rebuilds: temporarily disable `QTreeWidget` sorting during `DatabaseCatalogView._apply_filter()` and save/restore vertical scroll position alongside selected path and search filter; in `ScannerView._render_database_tree()`, preserve `_user_db_check_states` and vertical scroll position, while tracking `_pending_auto_check_paths: set[Path]` during active `ADD_FILES` / `LINK_FOLDER` syncs so newly added or re-added entries auto-check while `SYNC_ALL` leaves previously unchecked entries unchecked.
- **Alternatives considered**:
  - *Debounce (reset timer on each event)*: rejected because sustained indexing faster than 175 ms/file would starve live updates until the entire job completes.
  - *Incremental single-row `QTreeWidgetItem` insertion without SQLite reload*: rejected because sorting, prefix grouping, source chips, offline badges, and cross-view mutations make partial DOM patching fragile, whereas a single WAL SQLite read every 175 ms completes in ~1 ms.

### 3. Dedicated Incremental Cross-View Signal (`catalog_entry_indexed`)
- **Choice**: Add `entry_indexed = Signal(object)` (`PklzCatalogEntry`) on `CatalogSyncWorker` and `catalog_entry_added = Signal(object)` (`PklzCatalogEntry`) on `HarvesterWorker`. Expose `catalog_entry_indexed = Signal(object)` on `DatabaseCatalogView`, `ScannerView`, and `HarvesterView` while keeping `catalog_updated = Signal()` unchanged for final authoritative mutations.
- In `MainWindow._init_signals()`, wire each view's `catalog_entry_indexed` to sibling views' `on_external_catalog_entry_indexed(entry)` slots. Those slots update the local availability cache (`entry.file_path -> True`) and call `schedule_live_refresh()`, and *never* re-emit `catalog_entry_indexed`, preventing recursive signal loops.
- Decouple `HarvesterView` -> `ScannerView` connections (`catalog_updated` and `catalog_entry_indexed`) from `if self._catalog_view is not None:` so Scanner still receives live Harvester updates even when `DatabaseCatalogView` is not instantiated.
- **Alternatives considered**: Reusing `catalog_updated` for incremental ticks was rejected because existing tests and completion flows expect `catalog_updated` to trigger an immediate authoritative reload (and emit once per completed operation).

### 4. Collapsible Status Strip, Borderless `slim-progress`, and Scanner Precedence
- **Choice**: Add a collapsible `self._status_bar` (`QFrame[class="scan-status-bar"]`) containing `self._status_label` (`QSizePolicy.Policy.Ignored` horizontal policy + full-text tooltip) and `self._progress_metric_label` (`class="mono"`) directly above `self._progress_bar` (`setProperty("class", "slim-progress")`, `SLIM_PROGRESS_HEIGHT`) in `DatabaseCatalogView`, hidden when idle or during `PROBE_AVAILABILITY`.
- In `ScannerView`, connect `CatalogSyncWorker.progress_updated` and a dedicated `_on_catalog_sync_status` slot to `_scan_status_bar` and `_progress_bar` for mutation modes (`SYNC_ALL`, `ADD_FILES`, `LINK_FOLDER`), tracking `self._active_catalog_sync_mode` and caching the latest catalog status/metric/value tuple.
- **Precedence rule in `ScannerView`**: While `is_thread_running(self._worker_thread)` is `True`, identification scans own `_scan_status_bar` and `_progress_bar`; catalog sync updates are cached without overwriting visible scan progress. When scan teardown completes while a catalog sync mutation is still active, keep `_scan_status_bar` and `_progress_bar` visible and restore the cached catalog sync snapshot; when catalog sync tears down with no scan running, hide both widgets.
- Centralize all indexing/copying/progress strings in `src/ui/strings.py` (removing hardcoded strings in `DatabaseCatalogView._init_header`, `_on_sync_progress`, and `clean_missing_entries`).

### 5. Qt Worker / Threading Boundaries & Lifecycle Safety
- Worker threads invoke `on_entry_indexed` / `on_catalog_entry_added` synchronously on their background `QThread`; Qt delivers emitted signals to UI slots via `Qt.ConnectionType.AutoConnection` (queued across thread boundaries onto the Qt main event loop).
- `DatabaseCatalogView.request_cancel()` / `shutdown_worker()` and `ScannerView.request_cancel()` / `shutdown_worker()` MUST stop `_live_refresh_timer`, clear `_live_refresh_dirty` and `_pending_auto_check_paths`, and disconnect all new signals (`entry_indexed`, `progress_updated`, `_on_catalog_sync_status`); `HarvesterView.shutdown_worker()` MUST disconnect `catalog_entry_added`.
- Mid-flight cancellation teardown (when `not self._shutting_down`) flushes any pending `_live_refresh_dirty` refresh so entries already persisted before cancellation remain visible.

### 6. SQLite Schema Migrations & PyInstaller Packaging
- **SQLite**: No schema migration is required; the database remains on schema V5 (`library_sources`). Under existing `WAL` mode + `busy_timeout = 5000` ms + thread-local connections, short main-thread `SELECT` reads execute concurrently with background worker writes without blocking. Rollback is not applicable because no DDL changes are introduced.
- **PyInstaller**: Zero new third-party packages, hidden imports, or external binary dependencies; frozen Windows/Linux/macOS builds require no `.spec` changes.

## Risks / Trade-offs

- **UI churn on large unchanged libraries** → Callbacks fire only when `_index_single_pklz()` inserts or updates a row (unchanged size-matched skips emit zero callbacks), and `QTimer` coalescing caps UI refreshes to at most ~1 per 175 ms.
- **Disrupting user interaction during live reloads** → Save/restore selected path, search filter, scroll offset, and Scanner checkbox states (`_user_db_check_states`), and disable `QTreeWidget` sorting during rebuilds.
- **Concurrent identification scan vs catalog sync status contention in Scanner** → Explicit ownership precedence keeps identification scans in control while active, caches catalog sync progress in memory, and restores or hides the strip cleanly on teardown.
- **Stale timer firing during window close** → Stop `_live_refresh_timer` in both `request_cancel()` and `shutdown_worker()` and guard `_flush_live_refresh()` with `if self._shutting_down: return`.
