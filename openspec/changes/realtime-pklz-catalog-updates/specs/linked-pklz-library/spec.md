# Spec Delta

## MODIFIED Requirements

### Requirement: Zero-Copy Linking, Multi-Source Sync, and Offline Preservation
Library management SHALL link `.pklz` files and external folders in place without copying data, synchronize all registered sources without automatically pruning offline or missing entries, isolate corrupt archives, invoke optional per-entry indexing callbacks for newly indexed or updated archives, and allow non-destructive removal from the catalog.

#### Scenario: Linking standalone files and external folders indexes without copying
- **GIVEN** standalone `.pklz` archives in one directory and a folder tree of `.pklz` archives on another directory or drive on Windows, Linux, or macOS
- **WHEN** the user links those files and links that external folder
- **THEN** each valid `.pklz` SHALL be inspected, indexed with its track cache in SQLite, and registered in `library_sources` at its original path with zero file copies created.

#### Scenario: Multi-source sync preserves offline databases and cached tracks on disconnected drives
- **GIVEN** a catalog containing entries from the built-in library and a linked external folder that is currently offline or missing on disk
- **WHEN** multi-source synchronization runs and the user inspects an offline entry
- **THEN** available sources SHALL index new or resized `.pklz` files (skipping `.`-prefixed hidden subdirectories), corrupt or unreadable `.pklz` files SHALL be skipped and reported in the sync summary, and offline entries SHALL remain in SQLite with their cached metadata and track names still readable from `pklz_track_cache` until explicitly removed or cleaned by the user.

#### Scenario: Unlinking a folder or removing a catalog entry never deletes files on disk
- **GIVEN** a linked external folder or standalone `.pklz` entry present in the catalog
- **WHEN** the user unlinks the source folder or removes the entry from the catalog
- **THEN** only the SQLite catalog and source records not covered by another active source SHALL be deleted, and the physical `.pklz` files on disk SHALL remain untouched.

#### Scenario: Incremental per-entry callback fires only for newly indexed or updated archives
- **GIVEN** standalone `.pklz` files, a linked external folder, or multi-source synchronization containing new, resized, unchanged, and corrupt `.pklz` files on Windows, Linux, or macOS
- **WHEN** file linking, folder linking, or multi-source sync executes with an optional per-entry callback (or with the default `None`)
- **THEN** the callback SHALL fire once per newly indexed or updated entry only after SQLite catalog and source records are persisted, SHALL NOT fire for unchanged skips or corrupt archives, and omitting the callback SHALL preserve backwards-compatible behavior.
