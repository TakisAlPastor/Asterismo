# realtime-catalog-streaming Specification

## Purpose

Streams newly indexed, updated, or compiled `.pklz` catalog entries live into the Database Catalog and Multi-Engine Scanner interfaces with throttled UI coalescing, cross-view propagation, and visible indexing progress.

## Requirements

### Requirement: Incremental Per-Entry Catalog Streaming Callbacks
Catalog indexing and batch fingerprint compilation MUST support optional callbacks (defaulting to disabled) invoked immediately after each newly indexed, updated, or compiled `.pklz` entry is persisted to SQLite and its source metadata is recorded.

#### Scenario: Newly indexed or updated archives invoke callback after persistence
- **GIVEN** standalone `.pklz` files or an external folder containing new or resized `.pklz` archives on Windows, Linux, or macOS
- **WHEN** file linking, folder linking, multi-source synchronization, or directory reconciliation runs with an incremental callback configured
- **THEN** the callback SHALL fire once per newly indexed or updated `.pklz` entry only after both its catalog record and any standalone source record are persisted in SQLite.

#### Scenario: Unchanged skips and corrupt archives do not invoke the callback
- **GIVEN** a library containing unchanged already-indexed `.pklz` files alongside a corrupt or unreadable `.pklz` file
- **WHEN** file linking, folder linking, or multi-source synchronization runs with an incremental callback configured
- **THEN** unchanged entries SHALL be skipped without firing the callback, corrupt or unreadable files SHALL be isolated into the failure summary without firing the callback, and valid new or updated entries SHALL still stream normally.

#### Scenario: Harvester multi-batch and multi-task compilation streams each compiled database
- **GIVEN** a Media Harvester queue run with multiple tasks or a local disk compilation producing multiple `.pklz` batches
- **WHEN** each `.pklz` batch finishes compiling and is registered in the SQLite catalog
- **THEN** the incremental callback SHALL fire immediately with the persisted catalog entry for that batch before subsequent batches or queue tasks finish, and SHALL be skipped cleanly when no catalog entry was persisted.

#### Scenario: Cooperative cancellation stops further callbacks while preserving persisted entries
- **GIVEN** an in-progress multi-file linking, sync, or compilation job that has already persisted a subset of `.pklz` entries
- **WHEN** cooperative cancellation is triggered mid-operation on Windows, Linux, or macOS
- **THEN** already-persisted entries SHALL remain intact in SQLite, no further incremental callbacks SHALL fire after cancellation, and the job SHALL terminate cleanly with cancellation status.

### Requirement: Throttled Live UI Coalescing with Final Flush and State Preservation
Catalog and Scanner views MUST coalesce incremental catalog updates through a fixed-window single-shot timer (~150–200 ms) so rapid bursts refresh smoothly without starving during sustained indexing, reconcile existing tree items in place by stable node key during same-mode refreshes to preserve item identity and pointer interactions, flush immediately on completion or cancellation teardown, and preserve user interaction state.

#### Scenario: Rapid indexing burst coalesces without debounce starvation
- **GIVEN** a Database Catalog or Scanner view receiving dozens of incremental catalog entry notifications in rapid succession during a sustained sync
- **WHEN** entries arrive faster than the coalescing interval (~175 ms)
- **THEN** the view SHALL coalesce notifications into bounded periodic refreshes rather than refreshing once per file or resetting the timer indefinitely until job completion.

#### Scenario: Completion or mid-flight cancellation flushes immediately and cancels pending timers
- **GIVEN** a view with a pending coalescing refresh timer during an active catalog sync, link, or harvest
- **WHEN** the operation completes or tears down after mid-flight cancellation
- **THEN** any pending coalescing timer SHALL be stopped immediately and an authoritative refresh SHALL run once so no stale rows remain and no trailing duplicate reload fires afterward.

#### Scenario: Live refreshes preserve user selection, filters, scroll position, and checkbox states
- **GIVEN** an active live refresh in Database Catalog (with an active search filter, active source-chip filter, chosen `Tree` or `Flat` view mode, active column sort, expanded/collapsed branches, selected row, and scroll offset) and in Scanner (with an active database filter, expanded/collapsed branches, some existing databases unchecked by the user, and a scroll offset) on Windows, Linux, or macOS
- **WHEN** newly indexed `.pklz` entries stream in during file linking, folder linking, or Sync All while the user hovers, clicks disclosure chevrons, or double-clicks branches to expand them
- **THEN** Database Catalog and Scanner SHALL reconcile existing tree items in place by stable node key without clearing and recreating unchanged branches, preserving existing item identity, hover stability, interactive expand/collapse continuity, double-click responsiveness, active selection, column sort order, and vertical scroll position while updating metric cards from a single catalog query, updating the Database Catalog Inspector live for the active selection, and auto-checking newly added or linked databases in Scanner without re-checking previously unchecked databases during Sync All.

#### Scenario: Re-indexed offline archive updates availability immediately without blocking UI
- **GIVEN** a catalog entry previously marked offline in view availability cache (rendered with an `[Offline]` indicator, amber foreground styling, and disabled checkability in Scanner) whose `.pklz` file is now reachable on disk
- **WHEN** an incremental catalog entry notification or availability probe marks that path online (or an online path transitions to offline)
- **THEN** the view SHALL immediately update its in-memory availability cache without synchronous filesystem probing on the UI thread, SHALL update the reused tree item in place to clear stale amber foreground styling and restore checkability in Scanner (or apply offline indicator, amber styling, and unchecked lock when going offline), and SHALL recompute ancestor folder rolled-up counts and tri-state checkboxes accurately.

#### Scenario: Removals, unlinks, and Tree-to-Flat mode switches prune obsolete nodes cleanly
- **GIVEN** Database Catalog or Scanner populated with linked folder roots, nested subfolders, and `.pklz` archives
- **WHEN** entries are removed, an external folder is unlinked, a search/database filter excludes branches, or Database Catalog switches between `Tree` and `Flat` modes
- **THEN** obsolete archive and empty folder nodes SHALL be pruned cleanly from the tree without leaving orphan roots or stale hover references, active filtering in Scanner SHALL preserve hidden user check states and restore pre-filter expand/collapse state when cleared, and switching between `Tree` and `Flat` modes in Database Catalog SHALL reset columns cleanly and render the target mode accurately.

### Requirement: Cross-View Live Propagation and Clean Shutdown Teardown
Incremental catalog updates originating from Database Catalog, Scanner, or Media Harvester MUST propagate live across sibling views without recursive signal loops, and window shutdown MUST stop coalescing timers and disconnect incremental signals cleanly.

#### Scenario: Live updates propagate across sibling views without feedback loops
- **GIVEN** an application shell hosting Database Catalog, Scanner, and Media Harvester views (or Scanner and Media Harvester without Database Catalog)
- **WHEN** incremental catalog entries are indexed in Database Catalog or Scanner, or compiled in Media Harvester
- **THEN** sibling views SHALL schedule throttled live refreshes automatically without re-emitting incremental notifications in a loop, and Harvester updates SHALL reach Scanner even when Database Catalog is absent.

#### Scenario: Window close mid-sync stops coalescing timers and disconnects incremental signals
- **GIVEN** an active catalog sync or Harvester compilation emitting incremental updates with a pending coalescing timer
- **WHEN** the user closes the application window on Windows, Linux, or macOS
- **THEN** coalescing timers SHALL stop immediately, incremental worker signals SHALL be disconnected, and bounded worker shutdown SHALL complete without late timer callbacks or Qt runtime errors.

### Requirement: Visible Indexing Status Strip and Borderless Slim Progress Parity
Active catalog sync, file/folder linking, and copy-to-library operations MUST surface visible status text, bare filenames, and progress via a collapsible status strip and borderless 4px slim progress rail using centralized strings, hiding cleanly when idle while preserving minimum window width.

#### Scenario: Database Catalog displays collapsible status strip and borderless slim progress bar
- **GIVEN** Database Catalog idle with its status strip and 4px slim progress rail hidden
- **WHEN** the user runs Sync All, Add `.pklz`, Link Folder, or Copy to Built-in Library
- **THEN** the collapsible status strip and borderless 4px slim progress rail SHALL become visible with centralized indexing copy, bare filename, and tabular counter/percentage (or indeterminate progress for Copy to Built-in Library), read-only availability probes SHALL keep both hidden, and teardown SHALL hide both when idle.

#### Scenario: Scanner displays catalog sync progress when no identification scan is active
- **GIVEN** Multi-Engine Scanner idle with no identification scan running
- **WHEN** the user adds `.pklz` files, links a `.pklz` folder, or runs catalog Sync in Scanner
- **THEN** Scanner's collapsible status strip and borderless 4px slim progress rail SHALL display centralized catalog indexing progress with bare filename and tabular counter/percentage, hide cleanly on teardown, and remain hidden during read-only availability probes.

#### Scenario: Long archive filenames preserve minimum window width and theme/DPI parity
- **GIVEN** a `.pklz` archive with a very long filename indexed on Windows, Linux, or macOS at minimum window width in either Light or Dark theme and 100%–200% DPI scaling
- **WHEN** indexing progress renders in Database Catalog or Scanner
- **THEN** the status text SHALL truncate gracefully without widening the window or crowding topbar buttons, SHALL expose the full untruncated text via tooltip, and the borderless 4px progress bar SHALL render unclipped fill matching the active theme palette.
