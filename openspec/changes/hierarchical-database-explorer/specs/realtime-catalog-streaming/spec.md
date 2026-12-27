# Spec Delta

## MODIFIED Requirements

### Requirement: Throttled Live UI Coalescing with Final Flush and State Preservation
Catalog and Scanner views MUST coalesce incremental catalog updates through a fixed-window single-shot timer (~150–200 ms) so rapid bursts refresh smoothly without starving during sustained indexing, flush immediately on completion or cancellation teardown, and preserve user interaction state.

#### Scenario: Rapid indexing burst coalesces without debounce starvation
- **GIVEN** a Database Catalog or Scanner view receiving dozens of incremental catalog entry notifications in rapid succession during a sustained sync
- **WHEN** entries arrive faster than the coalescing interval (~175 ms)
- **THEN** the view SHALL coalesce notifications into bounded periodic refreshes rather than refreshing once per file or resetting the timer indefinitely until job completion.

#### Scenario: Completion or mid-flight cancellation flushes immediately and cancels pending timers
- **GIVEN** a view with a pending coalescing refresh timer during an active catalog sync, link, or harvest
- **WHEN** the operation completes or tears down after mid-flight cancellation
- **THEN** any pending coalescing timer SHALL be stopped immediately and an authoritative refresh SHALL run once so no stale rows remain and no trailing duplicate reload fires afterward.

#### Scenario: Live refreshes preserve user selection, filters, scroll position, and checkbox states
- **GIVEN** an active live refresh in Database Catalog (with an active search filter, active source-chip filter, chosen `Tree` or `Flat` view mode, expanded/collapsed branches, selected row, and scroll offset) and in Scanner (with an active database filter, expanded/collapsed branches, some existing databases unchecked by the user, and a scroll offset) on Windows, Linux, or macOS
- **WHEN** newly indexed `.pklz` entries stream in during file linking, folder linking, or Sync All
- **THEN** Database Catalog SHALL preserve the search filter, active source-chip filter, `Tree | Flat` mode, branch expand/collapse state, active selection, and vertical scroll position while updating metric cards from a single catalog query, and Scanner SHALL preserve the active database filter, branch expand/collapse state, existing user checkbox states, and scroll position while auto-checking newly added or linked databases (without re-checking previously unchecked databases during Sync All).

#### Scenario: Re-indexed offline archive updates availability immediately without blocking UI
- **GIVEN** a catalog entry previously marked offline in view availability cache whose `.pklz` file is now reachable on disk
- **WHEN** an incremental catalog entry notification arrives for that path
- **THEN** the view SHALL immediately mark that path as online in its in-memory availability cache without performing synchronous filesystem probing on the Qt main thread.
