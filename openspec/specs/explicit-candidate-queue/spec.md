# explicit-candidate-queue Specification

## Purpose

Replaces the fixed internal input directory with an explicit, persistent audio candidate queue that accepts files and folders from any filesystem location, verifies file availability non-destructively, and isolates Harvester staging in the archive directory.

## Requirements

### Requirement: Removal of Internal Input Directory and Backwards-Compatible Settings
Workspace configuration SHALL NOT require or create an internal `input` directory, SHALL ignore legacy `input_dir` keys when loading persisted settings, SHALL stage temporary Harvester downloads inside the archive directory, and SHALL leave the Harvester local-folder compiler path empty by default.

#### Scenario: Legacy settings payload containing input_dir loads without error
- **GIVEN** an existing SQLite settings record whose JSON includes a legacy `"input_dir"` path alongside `db_dir`, `archive_dir`, `output_dir`, and `logs_dir`
- **WHEN** application settings are loaded on Windows, Linux, or macOS
- **THEN** settings SHALL deserialize cleanly without raising a configuration error, active workspace directories SHALL be created without creating an `input/` directory, and saving settings SHALL omit `input_dir`.

#### Scenario: Harvester stages task downloads inside archive directory
- **GIVEN** a queued media harvest task running after `input_dir` retirement
- **WHEN** the harvest pipeline creates its temporary `.staging_task_*` working directory and either completes, skips, or stops
- **THEN** the staging directory SHALL be created under the configured `archive_dir` and cleaned up in a per-task `finally` block without requiring any `input/` directory, and local directory audio splitting SHALL skip `.`-prefixed subdirectories.

#### Scenario: Harvester local disk compiler starts without pointing to an input folder
- **GIVEN** a fresh launch of the Media Harvester view
- **WHEN** the local folder compiler strip renders
- **THEN** the source folder field SHALL start empty with a descriptive placeholder rather than pre-filling a Scanner input directory.

### Requirement: Explicit Arbitrary-Path Candidate Ingestion
Candidate ingestion SHALL accept any combination of individual audio files and directories located anywhere on disk, recursively discover supported audio formats while skipping hidden `.`-prefixed subdirectories, deduplicate by resolved path, and persist records atomically.

#### Scenario: Mixed files and nested folders from arbitrary locations are ingested
- **GIVEN** individual audio files and a nested folder containing supported audio files (`.mp3`, `.wav`, `.flac`, `.mp4`, `.webm`) plus a hidden `.cache/` subdirectory and an unsupported `.txt` file
- **WHEN** explicit candidate ingestion runs on Windows, Linux, or macOS
- **THEN** all supported audio files outside `.`-prefixed subdirectories SHALL be registered in a single atomic transaction, duplicates by resolved path SHALL NOT create duplicate queue entries, and hidden or unsupported files SHALL be ignored.

#### Scenario: Nonexistent or unreadable paths fail safely without aborting valid files
- **GIVEN** an ingestion request containing both valid audio files and a nonexistent path or permission-denied subdirectory
- **WHEN** explicit candidate ingestion runs via `os.walk` with error collection
- **THEN** valid audio files SHALL still be registered, invalid or unreadable paths/subdirectories SHALL be reported in the ingestion summary without crashing, symlinks pointing outside a dropped folder SHALL preserve deterministic `relative_path` values without raising `ValueError`, and no partial transaction corruption SHALL occur.

#### Scenario: Re-ingesting a missing previously scanned candidate preserves scanned status
- **GIVEN** a `MISSING` candidate in SQLite that has `quick_scanned_at` or `long_scanned_at` populated
- **WHEN** the file reappears on disk and is re-ingested via explicit ingestion
- **THEN** the candidate status SHALL restore to `SCANNED` rather than downgrading to `PENDING`.

### Requirement: Non-Destructive Startup Verification and Queue Cleanup
Candidate verification SHALL check on-disk availability of registered queue entries without scanning any fixed folder, preserve previously scanned status when a temporarily missing file reappears, and provide explicit metadata-only queue clearing operations.

#### Scenario: Vanished candidate is marked missing and restored when file returns
- **GIVEN** a previously scanned candidate whose file temporarily becomes unavailable on disk (for example on a disconnected drive)
- **WHEN** existence verification runs while the file is absent and runs again after the file returns
- **THEN** the missing file SHALL be marked `MISSING` without deleting its record or match history, and once the file is present again its status SHALL restore to `SCANNED` when scan timestamps exist (or `PENDING` if never scanned).

#### Scenario: Clearing scanned or all candidates removes metadata only
- **GIVEN** a candidate queue containing both `PENDING` and `SCANNED` entries with stored match hits
- **WHEN** the user clears scanned candidates or clears the entire queue
- **THEN** only the matching candidate records and their cascaded match rows SHALL be removed from SQLite, while all audio files on disk SHALL remain untouched.
