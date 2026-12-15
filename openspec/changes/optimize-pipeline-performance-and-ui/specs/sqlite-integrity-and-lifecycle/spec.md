# Spec Delta

## ADDED Requirements

### Requirement: V4 Catalog Track Cache Schema Migration
`MIGRATION_V4` (`004_pklz_track_cache`) SHALL atomically create `pklz_track_cache` keyed by `catalog_id` with `ON DELETE CASCADE` to `pklz_catalog(id)`, upgrade existing V1–V3 SQLite databases without altering existing `pklz_catalog` rows, and roll back cleanly to V3 or V0.

#### Scenario: Upgrading an existing V3 database applies V4 atomically without data loss
- **GIVEN** an existing SQLite database at schema version 3 containing `pklz_catalog`, `scan_candidates`, and `scan_matches` rows
- **WHEN** `MigrationManager(db, migrations=ALL_MIGRATIONS).apply_all()` runs on Windows, Linux, or macOS
- **THEN** `pklz_track_cache` SHALL be created inside a single transaction, `current_version()` SHALL advance to `4`, and all existing V1–V3 rows SHALL remain intact.

#### Scenario: Deleting a pklz_catalog row cascades to pklz_track_cache
- **GIVEN** a V4 SQLite database with a `pklz_catalog` entry and a corresponding `pklz_track_cache` row
- **WHEN** the `pklz_catalog` entry is deleted
- **THEN** the associated `pklz_track_cache` row SHALL be deleted automatically via `ON DELETE CASCADE`.

#### Scenario: Rolling back V4 drops pklz_track_cache cleanly
- **GIVEN** a database at schema version 4
- **WHEN** `MigrationManager.rollback_to(3)` or `rollback_to(0)` executes
- **THEN** `pklz_track_cache` SHALL be dropped cleanly inside a transaction and `current_version()` SHALL match the target version without errors.
