# linked-pklz-library Specification

## Purpose

Provides a persistent multi-source `.pklz` fingerprint library that links external files and folders in place without copying gigabytes, preserves offline entries, keeps Asterismo's built-in library transparent, supports optional atomic copy-to-library, and classifies dropped filesystem paths cleanly.

## Requirements

### Requirement: Persistent Multi-Source Library Registry
The SQLite state store SHALL maintain a `library_sources` table (schema V5) recording linked `.pklz` folders, standalone linked `.pklz` files, and a single protected built-in library folder, with backwards-compatible upgrade from V4 and clean rollback to V4.

#### Scenario: Upgrading an existing V4 database preserves catalog and registers built-in source
- **GIVEN** an existing V4 SQLite database containing indexed `pklz_catalog` and `pklz_track_cache` rows
- **WHEN** schema migrations run and library initialization ensures the built-in source for the configured `db_dir`
- **THEN** all existing catalog entries and cached track names SHALL remain intact, `library_sources` SHALL enforce a single built-in `folder` source invariant at the schema level, `db_dir` SHALL be registered as built-in, updating `db_dir` to an already-linked external folder SHALL promote it to built-in atomically without a `UNIQUE` violation, and attempting to unlink the built-in source SHALL be rejected with an explicit error.

#### Scenario: Rolling back migration V5 removes library_sources cleanly
- **GIVEN** a SQLite database migrated to schema V5
- **WHEN** rollback to schema V4 executes
- **THEN** `library_sources` and its index SHALL be dropped cleanly while `pklz_catalog`, `pklz_track_cache`, `scan_candidates`, and `app_settings` remain intact.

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

### Requirement: Optional Atomic Copy to Built-in Library
Users SHALL be able to explicitly copy an external linked `.pklz` archive into Asterismo's built-in library directory atomically with collision-safe naming, without deleting the original source file.

#### Scenario: Copying an external archive into built-in library handles name collisions atomically
- **GIVEN** an external linked file `pack-1.pklz` and an existing `pack-1.pklz` already inside the built-in library directory
- **WHEN** the user invokes copy-to-library on the external archive
- **THEN** the file SHALL be written via a temporary `.tmp` file and atomically renamed to a non-colliding filename (such as `pack-1_2.pklz`), indexed in `pklz_catalog` with its track cache, any replaced standalone external `file` source AND its old `pklz_catalog` row SHALL be deleted atomically (while folder-linked entries coexist until the folder is unlinked), and the original external file on disk SHALL remain untouched.

#### Scenario: Copying an archive already inside the built-in library is rejected
- **GIVEN** a `.pklz` archive whose resolved path is already inside the built-in library directory
- **WHEN** copy-to-library is invoked on that archive
- **THEN** the operation SHALL fail fast with an explicit error without creating a duplicate file or catalog entry.

#### Scenario: Failed or cancelled copy leaves no partial temporary file
- **GIVEN** an in-progress copy-to-library operation interrupted by cancellation or an I/O error
- **WHEN** the operation aborts
- **THEN** any `.tmp` file inside the built-in library directory SHALL be removed and existing catalog records SHALL remain unmodified.

### Requirement: Cross-Platform Drop Path Classification
Path classification for drag-and-drop SHALL execute as a pure core domain operation decoupled from UI frameworks, separating audio files, `.pklz` archives, audio-only folders, `.pklz`-only folders, mixed folders, and unsupported files consistently across Windows, Linux, and macOS.

#### Scenario: Dropped paths classify audio, pklz, mixed folders, and unsupported files deterministically
- **GIVEN** a dropped list containing an `.mp3` file, a `.pklz` file, a folder containing only `.wav` files, a folder containing only `.pklz` files, a mixed folder containing both `.flac` and `.pklz` files (plus a hidden `.tmp/` subfolder), and an unsupported `.txt` file
- **WHEN** drop path classification runs
- **THEN** each item SHALL be placed into its exact category (`audio_files`, `pklz_files`, `audio_folders`, `pklz_folders`, `mixed_folders`, `ignored_paths`) case-insensitively while ignoring `.`-prefixed hidden subdirectories.
