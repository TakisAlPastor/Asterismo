# Spec Delta

## MODIFIED Requirements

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
