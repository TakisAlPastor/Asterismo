# Goldfish Review

## Findings

### Blocker
1. **`ScannerView` lacked `CatalogService` dependency injection** (`src/ui/views/scanner_view.py:103-114`, `src/ui/main_window.py:227-237`): `ScannerView` only accepted `catalog_repo` and could not launch `CatalogSyncWorker` for `.pklz` ingestion/linking/sync.
2. **Cross-view concurrent catalog mutation guard risked race conditions or Qt UI-thread deadlock** (`design.md`, `src/ui/views/database_catalog_view.py:587-595`, `src/ui/main_window.py:215-280`): Per-view worker guards did not prevent `ScannerView` and `DatabaseCatalogView` from mutating simultaneously, while a blocking lock in `CatalogService` would freeze the Qt UI thread.
3. **`db_dir` change ownership and `UNIQUE` collision in `set_builtin_source()`** (`src/ui/main_window.py:528-550`, `src/ui/views/database_catalog_view.py:596-598`): `MainWindow.on_settings_saved()` called the removed `set_archive_dir()`, and updating `source_path` in place failed if `new_db_dir` was already a linked external folder.
4. **`copy_to_library()` left duplicate `pklz_catalog` entries and lacked same-directory guard** (`design.md`, `specs/linked-pklz-library/spec.md`): Replacing a standalone external `file` link did not delete the old `pklz_catalog` row, and copying a file already inside `builtin_db_dir` created redundant duplicates.
5. **`ReportExporterService` API mismatch and modal-vs-programmatic conflict** (`src/core/notifications/report_exporter.py:173-194`, `src/ui/views/scanner_view.py:413-415,870-894`): `ReportExporterService.export_report()` did not accept `target_path: Path`, and making `ScannerView.export_report()` modal would break programmatic callers and tests.

### Major
1. **`Path.rglob()` silently ignored unreadable subdirectories and diverged on hidden dirs/symlinks** (`src/core/matcher/candidate_reconciler.py:72-78`, `src/core/fingerprinter/catalog_service.py:111-113`).
2. **Offline `.pklz` track cache was blocked by `is_file()` guard and main-thread `is_file()` froze UI on offline/UNC paths** (`src/core/fingerprinter/catalog_service.py:184-199`, `src/ui/views/database_catalog_view.py:298,342-354`, `src/ui/views/scanner_view.py:699,707`).
3. **Re-ingesting a `MISSING` previously-scanned candidate downgraded status to `PENDING`** (`src/core/database/candidate_repository.py:77-80,229-232`).
4. **Migration V5 DDL lacked schema-level enforcement for the single built-in folder invariant** (`design.md`).
5. **Unchunked SQLite `IN (?, ...)` clauses could exceed `SQLITE_MAX_VARIABLE_NUMBER` on large drops/unlinks** (`src/core/database/candidate_repository.py:174,193,264,274`, `src/core/database/catalog_repository.py:108`).
6. **Synchronous `classify_dropped_paths()` in `dropEvent()` lacked short-circuiting on large mixed directories** (`design.md`).
7. **Worker contention between startup `CandidateVerifyWorker` and user drops, plus incomplete `ScannerView.shutdown_worker()`** (`src/ui/views/scanner_view.py:134-135,796,1200-1275`).
8. **`ScannerView.reload_databases()` clobbered user checkbox state and `Ctrl+O`/`Ctrl+Shift+O` leaked across tabs** (`src/ui/views/scanner_view.py:687-730`, `src/ui/main_window.py:509-516`).

### Nit
1. **Leftover `.staging_task_*` in `archive_dir` on Harvester `stop()` and `AudioSplitterService` hidden-dir traversal** (`src/core/harvester/service.py:312-314`, `src/core/harvester/audio_splitter.py:378`).
2. **Missing files in `proposal.md` Impact and `DEFAULT_INPUT_DIRNAME` re-export** (`src/main.py`, `src/core/config/__init__.py`, `src/core/notifications/report_exporter.py`).
3. **Unspecified disposition of legacy directory-bound APIs** (`CandidateReconciler.reconcile_directory`, `CandidateReconcileWorker`, `CatalogWorker`).
4. **Filesystem-root drop edge case in `relative_path` and `ScannerView` path tooltip** (`src/ui/views/scanner_view.py:929-930`).
5. **Prefix derivation drift in `add_pklz_files()` and hardcoded Qt status colors** (`src/core/fingerprinter/catalog_service.py:53-72`, `src/ui/views/scanner_view.py:716,921-925`).

## Decisions & Applied Updates

All 18 findings (5 Blockers, 8 Majors, 5 Nits) were approved by the user and applied to `proposal.md`, `specs/`, and `design.md`:
- **Blockers 1–5**: Added optional `catalog_service` injection to `ScannerView`; added shared non-blocking `try_acquire_mutation()` gate in `CatalogService` with file copy outside DB locks; specified `MainWindow.on_settings_saved()` calling `ensure_builtin_source()` and atomic `ON CONFLICT` promotion in `set_builtin_source()`; added same-dir rejection and atomic old-row deletion in `copy_to_library()`; added `target_path: Path | None = None` to `ReportExporterService.export_report()` and separated modal `_prompt_and_export_report()` from non-modal `export_report()`.
- **Majors 1–8**: Standardized `os.walk(followlinks=False, onerror=...)` with `.`-dir pruning and logical `relative_path`; added `allow_offline=True` track cache inspection and off-UI-thread availability probing; updated `ON CONFLICT` SQL to preserve `SCANNED` on re-ingestion; added `CHECK` constraints and partial unique index `WHERE is_builtin = 1` to V5 DDL; added 500-item `IN (...)` chunking; added short-circuiting to `classify_dropped_paths()`; added pending-drop queueing during startup verification and 3-worker shutdown in `ScannerView`; preserved `_db_tree` checkbox state on reload and scoped `Ctrl+O`/`Ctrl+Shift+O` via `WidgetWithChildrenShortcut`.
- **Nits 1–5**: Added per-task `finally:` staging cleanup in `HarvesterService` and `.`-dir skipping in `AudioSplitterService`; updated `proposal.md` Impact and `DEFAULT_INPUT_DIRNAME` removal; explicitly retired legacy `reconcile_directory`/`CandidateReconcileWorker`/`CatalogWorker`; handled root-drop `relative_path` and full `file_path` tooltip; aligned `add_pklz_files()` prefix derivation with enclosing folder sources and palette-driven `[Offline]`/status colors.
