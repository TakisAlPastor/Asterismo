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

### Requirement: Candidate Table State Preservation Across Refreshes and Filters
The Scanner candidate queue SHALL preserve selected candidate rows, Match Evidence Inspector state, vertical scroll position, and per-candidate checkbox selections across asynchronous database refreshes, text filtering, and theme switches, without introducing per-row match queries and while keeping scan execution targets scoped to visible checked rows.

#### Scenario: Startup verification and live scan refreshes preserve selected candidate and match inspector
- **GIVEN** a Scanner view populated with existing candidates where the user selects a candidate row to inspect its matches on Windows, Linux, or macOS
- **WHEN** background startup existence verification, candidate ingestion, per-candidate scan completion, or full scan completion finishes and refreshes the candidate table from SQLite regardless of background thread completion timing
- **THEN** the previously selected candidate row SHALL remain selected without clearing the Match Evidence Inspector to zero rows, and the Match Evidence Inspector SHALL refresh once to reflect the latest stored matches for that candidate.

#### Scenario: Text filtering preserves selection without redundant match queries and clears inspector when selection is filtered out
- **GIVEN** a Scanner candidate table with multiple candidates and an active selection in the Match Evidence Inspector
- **WHEN** the user enters a text filter that keeps the selected candidate visible, or filters when no candidate is selected
- **THEN** the selected row SHALL remain selected and zero additional per-row SQLite match queries SHALL execute; when the filter hides the selected candidate or the selected candidate is deleted, the Match Evidence Inspector SHALL clear its rows and reset its section title.

#### Scenario: User checkbox states persist across refreshes, filtering, and theme switches while handling missing and deleted candidates
- **GIVEN** a Scanner candidate queue where the user has unchecked one or more non-missing candidates
- **WHEN** a database refresh, text filter round-trip, theme switch, or temporary transition to and from `MISSING` status occurs
- **THEN** unchecked non-missing candidates SHALL remain unchecked, `MISSING` candidates SHALL render unchecked without discarding prior user preference if the file later returns, newly ingested non-missing candidates SHALL default to checked, and deleted candidates SHALL be pruned from in-memory checkbox state.

#### Scenario: Scan target collection stays scoped to visible checked rows
- **GIVEN** a Scanner candidate queue with two checked candidates (`alpha.mp3` and `beta.mp3`) where the user enters a text filter showing only `alpha.mp3`
- **WHEN** the user starts a scan while the filter is active and later clears the filter
- **THEN** the scan SHALL target only the visible checked candidate (`alpha.mp3`), and clearing the filter SHALL restore `beta.mp3` with its preserved checked state.

#### Scenario: Scroll offset clamping, theme re-tinting, and empty queue transitions behave safely
- **GIVEN** a scrolled Scanner candidate table with a selected candidate displaying matches
- **WHEN** the user switches between Light and Dark themes, or removes candidates so the list shrinks or becomes empty
- **THEN** theme switches SHALL preserve selection, scroll offset, and checkbox states while re-tinting both the candidate table and Match Evidence Inspector; shrinking lists SHALL clamp the vertical scroll offset safely within bounds; and emptying the queue SHALL switch to the empty dropzone and clear the Match Evidence Inspector without error.
