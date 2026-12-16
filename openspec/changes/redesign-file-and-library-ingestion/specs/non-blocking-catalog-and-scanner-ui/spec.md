# Spec Delta

## MODIFIED Requirements

### Requirement: Single-Query Match Counts and Asynchronous Candidate Reconciliation
Scanner candidate rendering SHALL fetch all candidate match counts via a single SQLite `GROUP BY` query instead of per-row queries, SHALL decouple instant SQLite table refreshes from background `QThread` candidate ingestion (`Add Files`, `Add Folder`, drag-and-drop) and startup existence verification without depending on `input_dir`, and SHALL execute multi-source `.pklz` sync and copy-to-library operations off the Qt main thread with cooperative cancellation and bounded shutdown.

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
- **THEN** disk inspection, path availability probing, and file copying SHALL run off the Qt main thread (never calling blocking `is_file()` inside filter keystroke handlers), a shared non-blocking mutation gate across both views SHALL prevent concurrent overlapping catalog mutations without freezing the Qt main thread, progress and errors SHALL surface via centralized strings, and closing the window SHALL cooperatively cancel and boundedly shut down active workers.
