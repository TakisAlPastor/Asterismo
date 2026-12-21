# non-blocking-catalog-and-scanner-ui Specification

## Purpose

Ensures Database Catalog track inspection, Scanner candidate directory reconciliation, and Scanner match-count rendering never block the Qt main thread with synchronous `.pklz` unpickling, filesystem walks, or N+1 SQLite queries.

## Requirements

### Requirement: Cached and Asynchronous Catalog Track Introspection
Database Catalog track inspection SHALL serve cached track lists from SQLite in O(1) when fresh, and load uncached `.pklz` archives asynchronously on a background `QThread` with centralized loading text (`src/ui/strings.py`), latest-wins stale-selection discard, and SQLite cache backfill.

#### Scenario: Cached `.pklz` displays track list instantly without opening the archive
- **GIVEN** a reconciled `.pklz` entry whose track names are stored in SQLite `pklz_track_cache` and whose on-disk file size matches the indexed entry
- **WHEN** the user selects that row in `DatabaseCatalogView`
- **THEN** the track list drawer SHALL populate directly from SQLite without unpickling the `.pklz` archive on disk or blocking the Qt main thread.

#### Scenario: Uncached `.pklz` loads asynchronously off the Qt main thread and backfills cache
- **GIVEN** a `.pklz` catalog entry without a cached track list (for example after upgrading from schema V3)
- **WHEN** the user selects that row in `DatabaseCatalogView`
- **THEN** the view SHALL immediately display centralized loading text from `src/ui/strings.py`, load track names on a background `QThread` worker, populate the drawer upon completion, and persist the extracted track names to `pklz_track_cache`.

#### Scenario: Rapid selection changes queue only the latest request and discard stale results without orphaning threads
- **GIVEN** `DatabaseCatalogView` with an in-flight background track load for `db_a.pklz`
- **WHEN** the user rapidly selects `db_b.pklz` and then `db_c.pklz` before `db_a.pklz` finishes loading
- **THEN** no second concurrent `.pklz` loader thread SHALL be spawned, only the latest pending request (`db_c.pklz`) SHALL be retained and launched upon teardown of the active worker, and stale results for `db_a.pklz` SHALL be discarded via request-generation matching so no orphaned `QThread` or concurrent 400 MB RAM spike occurs.

#### Scenario: Missing or corrupt `.pklz` surfaces an error gracefully
- **GIVEN** a selected catalog entry whose `.pklz` file is missing or fails deserialization on Windows, Linux, or macOS
- **WHEN** track loading runs
- **THEN** the drawer SHALL display a localized error state from `src/ui/strings.py` without raising an unhandled exception or freezing the UI.

### Requirement: Single-Query Match Counts and Asynchronous Candidate Reconciliation
Scanner candidate rendering SHALL fetch all candidate match counts via a single SQLite `GROUP BY` query, decouple instant SQLite table refreshes from background `QThread` candidate ingestion (`Add Files`, `Add Folder`, drag-and-drop) and startup verification without `input_dir`, and run multi-source `.pklz` sync and copy-to-library off the UI thread with throttled live catalog streaming, visible progress, cooperative cancellation, and bounded shutdown.

#### Scenario: Candidate table filtering executes zero per-row SQLite match queries
- **GIVEN** a candidate table with hundreds of `scan_candidates` rows and associated `scan_matches` records
- **WHEN** `ScannerView` loads candidates or filters rows by text
- **THEN** match counts SHALL be retrieved in a single `GROUP BY candidate_id` query and reused in memory during filtering with zero per-row `get_matches_for_candidate()` calls.

#### Scenario: Per-candidate scan completion refreshes from SQLite without walking disk
- **GIVEN** an active multi-candidate scan in `ScannerView`
- **WHEN** a candidate finishes (`_on_candidate_completed`) or the scan finishes (`_on_scan_completed`)
- **THEN** the view SHALL refresh rows and match counts from SQLite only without invoking filesystem candidate discovery on the Qt main thread.

#### Scenario: Candidate directory reconciliation runs asynchronously on startup and Refresh Files
- **GIVEN** a `ScannerView` initializing with existing SQLite candidates or receiving files/folders via `+ Add Files`, `+ Add Folder`, or drag-and-drop on Windows, Linux, or macOS
- **WHEN** startup verification or explicit ingestion runs
- **THEN** existing SQLite candidates SHALL render immediately, existence verification and explicit path ingestion SHALL execute on dedicated background `QThread` workers using centralized status text from `src/ui/strings.py` without touching any `input_dir`, user drops arriving during startup verification SHALL queue rather than being discarded, and the table SHALL refresh from SQLite upon worker completion while all active workers remain cooperatively cancellable on window close.

#### Scenario: Multi-source catalog sync, availability probing, and copy-to-library run asynchronously without overlapping mutations
- **GIVEN** a `DatabaseCatalogView` or `ScannerView` initiating multi-source `.pklz` sync, `.pklz` linking, `Copy to Built-in Library`, or filtering catalog rows with offline/UNC paths
- **WHEN** the background worker or UI filter executes
- **THEN** disk inspection, path availability probing, and file copying SHALL run off the Qt main thread (never calling blocking `is_file()` inside filter keystroke handlers), a shared non-blocking mutation gate across both views SHALL prevent concurrent overlapping catalog mutations without freezing the Qt main thread, visible indexing progress and errors SHALL surface via centralized strings on the collapsible status strip and slim progress rail, and closing the window SHALL stop coalescing timers, disconnect incremental signals, and cooperatively cancel and boundedly shut down active workers.

#### Scenario: Incremental live catalog updates refresh UI smoothly via throttled coalescing without blocking the main thread
- **GIVEN** a `DatabaseCatalogView` or `ScannerView` receiving incremental catalog entry notifications during multi-file `.pklz` linking, folder linking, `Sync All`, or Media Harvester compilation on Windows, Linux, or macOS
- **WHEN** entries are persisted to SQLite in the background
- **THEN** live UI updates SHALL coalesce through a fixed-window single-shot timer (~175 ms) with an immediate final flush on completion, SHALL compute catalog summary counters from the single fetched catalog list without redundant full-table queries, SHALL preserve user selection, search filter, scroll position, and Scanner checkbox states, and SHALL never block the Qt main thread with disk I/O.
