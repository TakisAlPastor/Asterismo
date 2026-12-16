# Proposal

## Why

Asterismo currently forces users to place audio snippets into an internal `input/` directory (hidden under `~/.local/share/Asterismo/` on Linux AppImage) and manage `.pklz` databases through a single ephemeral folder field with no direct Add or drag-and-drop actions. This CLI-era workflow creates unnecessary friction, hides where files belong, collides with Harvester staging inside `input_dir`, and silently prunes offline `.pklz` databases on disconnected drives.

## What Changes

- **BREAKING**: Retire `input_dir` from `WorkspacePaths` and Settings; replace directory-driven candidate discovery with an explicit, persistent **Candidate Queue** supporting `+ Add Files` (`Ctrl+O`), `+ Add Folder` (`Ctrl+Shift+O`), smart drag-and-drop, actionable empty states, queue cleanup (`Remove`, `Clear Scanned`, `Clear Missing`, `Clear All`), and non-destructive startup existence verification.
- Relocate Harvester task staging directories from `input_dir` to `archive_dir` and clear `HarvesterView`'s default disk-folder field. Ignore legacy `"input_dir"` keys when loading existing `app_settings` JSON.
- Introduce a **Linked `.pklz` Library** backed by SQLite migration V5 (`library_sources`): link `.pklz` files and external folders in place by default (zero bytes copied), keep Asterismo's built-in `db_dir` as a transparent non-removable source, preserve offline/missing entries instead of auto-pruning, and add optional async `Copy to Built-in Library` and metadata-only `Remove from Catalog`.
- Upgrade Scanner, Database Catalog, and Settings UX following Asterismo's Operate-mode design system (`DESIGN.md`): inline source chips, actionable empty dropzones, smart drag-and-drop routing, native Save As dialog for report exports, and simplified Storage settings with `Open` folder buttons.

## Capabilities

### New Capabilities
- `explicit-candidate-queue`: Arbitrary-path audio candidate ingestion, non-destructive existence verification, queue clearing, and retirement of `input_dir` across settings and Harvester staging.
- `linked-pklz-library`: Multi-source `.pklz` library registry (built-in folder, linked external folders, standalone files), zero-copy linking, offline preservation, optional atomic copy-to-library, and pure cross-platform drop classification.
- `workbench-ingestion-ux`: Operate-mode desktop ingestion UX for Scanner, Database Catalog, Settings, and Harvester (empty dropzones, source chips, smart drag-and-drop, shortcuts, Save As export, Light/Dark token parity).

### Modified Capabilities
- `non-blocking-catalog-and-scanner-ui`: Replace `input_dir`/`Refresh Files` reconciliation with async candidate ingestion, startup existence verification, multi-source catalog sync, and async copy-to-library workers.
- `pklz-build-integrity-and-parity`: Update audio discovery parity scenarios from `reconcile_directory(input_dir)` to explicit `ingest_paths(...)` while preserving `.mp4`/`.webm` support and hidden-directory exclusion.
- `fast-pklz-compilation-and-indexing`: Update parallel candidate probing and batched upsert scenarios from `reconcile_directory(input_dir)` to `ingest_paths(...)`.

## Non-Goals

- No background OS filesystem watcher daemon (`QFileSystemWatcher`).
- No deletion of user audio or `.pklz` files from disk (queue/catalog removal is metadata-only).
- No changes to vendored `audfprint` internals (`src/core/fingerprinter/audfprint`).
- No cloud sync or multi-profile workspaces.

## Key Risks

- **Legacy state upgrades**: Existing SQLite databases hold `"input_dir"` in `app_settings` JSON and pre-V5 `pklz_catalog` rows without `library_sources`; migration and startup backfill must remain backwards-compatible and non-destructive.
- **Drag-and-drop edge cases**: Mixed folders containing both audio and `.pklz`, symlinks/UNC paths on Windows, unreadable files, and unsupported extensions require deterministic routing and clear feedback.
- **Worker lifecycle safety**: New async ingestion, sync, and copy workers must enforce cooperative cancellation and bounded shutdown on window close.

## Impact

- **Core**: `src/main.py`, `src/core/config/__init__.py`, `models.py`, `constants.py`, `src/core/database/migrations.py` (V5), `candidate_repository.py`, `catalog_repository.py`, `src/core/matcher/candidate_reconciler.py`, new `src/core/matcher/drop_classifier.py`, `src/core/fingerprinter/catalog_service.py`, `src/core/harvester/service.py`, `audio_splitter.py`, `src/core/notifications/report_exporter.py`.
- **UI**: `scanner_view.py`, `database_catalog_view.py`, `settings_view.py`, `harvester_view.py`, `main_window.py`, `candidate_worker.py`, `catalog_worker.py`, `theme.py`, `icons.py`, `strings.py`.
- **Tests**: Unit and Qt behavioral tests covering all six public seams plus updates to tests assuming `input_dir`.
