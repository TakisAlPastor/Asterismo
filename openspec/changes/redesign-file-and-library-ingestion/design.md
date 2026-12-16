# Design

## Context

See `proposal.md` for motivation and scope. Existing SQLite tables (`scan_candidates` and `pklz_catalog`) already key records by `file_path TEXT NOT NULL UNIQUE` (resolved absolute paths), which means the persistence layer already supports arbitrary filesystem locations. The current directory-bound friction comes from four places:

1. `WorkspacePaths` and `SettingsView` enforce an internal `input_dir`, which `ScannerView` reconciles on startup and `Refresh Files`, while `HarvesterService` also stages `.staging_task_*` inside `input_dir` and `HarvesterView` pre-fills its disk compiler with `input_dir`.
2. `CandidateReconciler` only exposes `reconcile_directory(input_dir)` with no arbitrary-path ingestion or non-destructive existence verification.
3. `CatalogService` and `DatabaseCatalogView` operate on a single transient folder field and run `prune_nonexistent(..., global_prune=True)`, deleting offline `.pklz` entries on disconnected drives.
4. `ScannerView` and `DatabaseCatalogView` lack direct Add actions, drag-and-drop support, actionable empty states, and row-level `.pklz` management.

Constraints from the project architecture: `src/core` remains strictly decoupled from PySide6, vendored `audfprint` internals remain untouched, all heavy I/O runs off the Qt main thread with cooperative cancellation and bounded shutdown, all user-facing copy lives in `src/ui/strings.py`, and UI follows Asterismo's Operate-mode Category Standard (`DESIGN.md`, Light/Dark parity).

## Goals / Non-Goals

**Goals:**
- Retire `input_dir` cleanly without breaking upgrades from V1–V4 `asterismo_state.db` files.
- Provide zero-copy linking for `.pklz` files and folders by default, with an explicit atomic `Copy to Built-in Library` escape hatch.
- Keep `src/core` drop classification, candidate ingestion, and multi-source catalog sync 100% pure Python and independently testable.
- Enforce non-blocking Qt worker lifecycles with zero overlapping catalog mutations and deterministic shutdown.
- Define six pre-agreed public TDD seams so implementation proceeds in vertical red-green slices.

**Non-Goals:**
- Background OS filesystem watcher (`QFileSystemWatcher`) or automatic live-reload daemons.
- Deleting physical audio or `.pklz` files from user disks.
- Multi-profile workspaces or cloud library synchronization.

## Decisions

### 1. Retire `input_dir` Completely and Relocate Harvester Staging to `archive_dir`
- **Decision**: Remove `input_dir` from `WorkspacePaths` (`src/core/config/models.py`) and remove `DEFAULT_INPUT_DIRNAME` from `src/core/config/constants.py` and `src/core/config/__init__.py`. Stop creating `input/` in `ensure_directories()`, ignore legacy `"input_dir"` keys in `WorkspacePaths.from_dict()`, stage Harvester tasks under `settings.paths.archive_dir / f".staging_task_{task.id}_{task.prefix_label}"`, clean up `staging_dir` inside a per-task `finally:` block in `HarvesterService.run_queue()` (including on `stop()`), and skip `.`-prefixed path components in `AudioSplitterService.process_directory()`.
- **Rationale**: Staging inside `archive_dir` guarantees same-filesystem atomic moves when `keep_downloaded_audio=True`, eliminates collisions with Scanner candidates, and ensures stopped tasks never leave `.staging_task_*` artifacts that `AudioSplitterService` might later scan.
- **Alternatives considered**: Keeping `input_dir` as an optional watch folder was rejected because it perpetuates phantom files reappearing after queue removal and adds a redundant concept for casual users.

### 2. Explicit Candidate Queue API (`CandidateReconciler` & `CandidateRepository`)
- **Decision**:
  - Remove legacy `CandidateReconciler.reconcile_directory()` (avoiding dead parallel codepaths) and provide two explicit operations on `CandidateReconciler`:
    - `ingest_paths(paths: Sequence[Path], probe_durations: bool = False, cancel_event: threading.Event | None = None, progress_callback: Callable[[int, int, str], None] | None = None) -> CandidateIngestionResult`: accepts mixed files and directories, walks directories with `os.walk(root, followlinks=False, onerror=...)` pruning `dirnames[:] = [d for d in dirnames if not d.startswith(".")]` before descent, collects unreadable/permission-denied paths into `failed_paths`, filters by `AUDIO_EXTENSIONS_SUPPORTED` (case-insensitive), deduplicates by resolved path, optionally probes missing durations in parallel via `AudioSplitterService.probe_durations_parallel()`, and persists in a single transaction via `CandidateRepository.apply_reconciliation_batch()`. Computes `relative_path` against the logical walk path before resolving symlinks: `f"{root.name}/{rel.as_posix()}"` when `root.name` is non-empty, `rel.as_posix()` for filesystem-root drops (`/` or `C:\`), and `file_path.name` for individual files; `file_path` stores the full resolved path.
    - `verify_existing_candidates(cancel_event: threading.Event | None = None) -> CandidateVerificationResult`: checks `cand.file_path.is_file()` across registered `scan_candidates` rows without walking any directory; marks absent rows `MISSING` and restores reappeared `MISSING` rows to `SCANNED` when `quick_scanned_at` or `long_scanned_at` is non-null, otherwise `PENDING`.
  - Update both `ON CONFLICT(file_path)` clauses in `CandidateRepository.upsert_candidate()` and `apply_reconciliation_batch()` so re-ingesting a `MISSING` candidate with `quick_scanned_at IS NOT NULL OR long_scanned_at IS NOT NULL` restores `'scanned'` instead of downgrading to `'pending'`.
  - Add `delete_scanned_candidates() -> int` and `delete_all_candidates() -> int` to `CandidateRepository` (cascading to `scan_matches` via existing `ON DELETE CASCADE`).
  - Chunk all `IN (?, ...)` parameter lists in `CandidateRepository` (`mark_missing`, `delete_candidates`, `apply_reconciliation_batch`) into batches of 500 inside `self._db.transaction()` so large queues never hit `SQLITE_MAX_VARIABLE_NUMBER`.
- **Alternatives considered**: Copying dropped audio into an internal workspace folder was rejected because it duplicates user media and breaks expectations set by Audacity, MusicBrainz Picard, and foobar2000.

### 3. Linked `.pklz` Library with SQLite Migration V5 (`library_sources`)
- **Decision**:
  - Add **Migration V5 (`005_pklz_library_sources`)** in `src/core/database/migrations.py` enforcing the single built-in folder invariant at the schema level:
    ```sql
    CREATE TABLE IF NOT EXISTS library_sources (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source_path TEXT NOT NULL UNIQUE,
        source_type TEXT NOT NULL CHECK (source_type IN ('folder', 'file')),
        is_builtin INTEGER NOT NULL DEFAULT 0 CHECK (is_builtin IN (0, 1)),
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now')),
        CHECK (is_builtin = 0 OR source_type = 'folder')
    );
    CREATE INDEX IF NOT EXISTS idx_library_sources_type ON library_sources(source_type);
    CREATE UNIQUE INDEX IF NOT EXISTS idx_library_sources_single_builtin
        ON library_sources(is_builtin) WHERE is_builtin = 1;
    ```
    Rollback (`down_sql`):
    ```sql
    DROP INDEX IF EXISTS idx_library_sources_single_builtin;
    DROP INDEX IF EXISTS idx_library_sources_type;
    DROP TABLE IF EXISTS library_sources;
    ```
  - Add `LibrarySourceType(StrEnum)` (`FOLDER = "folder"`, `FILE = "file"`), `LibrarySourceRecord`, and `LibrarySyncResult` to `src/core/config/models.py`.
  - Add source CRUD to `CatalogRepository`: `upsert_source()`, `set_builtin_source(db_dir)` (inside a single transaction: clears `is_builtin = 0` on any prior built-in row, then `INSERT ... ON CONFLICT(source_path) DO UPDATE SET source_type = 'folder', is_builtin = 1, updated_at = datetime('now')` so promoting an already-linked external folder never hits `UNIQUE`), `list_sources()`, `get_source_by_path()`, `delete_source_by_path()`. Chunk `CatalogRepository.delete_by_paths()` into 500-item batches inside a transaction.
  - Extend `CatalogService` with (and retain internal `_scan_folder` using `os.walk(followlinks=False, onerror=...)` with `.`-prefixed directory pruning instead of `rglob`):
    - `ensure_builtin_source(db_dir: Path) -> LibrarySourceRecord`: idempotently registers/promotes `db_dir` as the sole `is_builtin=True` folder source (invoked during `src/main.py` bootstrap and from `MainWindow.on_settings_saved()` when `db_dir` changes).
    - `try_acquire_mutation() -> bool` / `release_mutation() -> None` (backed by a non-blocking `threading.Lock.acquire(blocking=False)`): shared cross-view mutation gate checked by both `ScannerView` and `DatabaseCatalogView` before spawning background catalog workers or executing synchronous `unlink_source()` / `remove_entry()` / `prune_nonexistent()` so concurrent mutations are rejected cleanly without ever blocking the Qt main thread.
    - `add_pklz_files(paths: Sequence[Path], cancel_event=None, progress_callback=None) -> LibrarySyncResult`: link-in-place (zero copies); validates `.pklz`, inspects via `builder.inspect_pklz()`, derives `prefix_label` using the enclosing linked `folder` source as `root_dir` when covered (preventing prefix drift with `sync_all_sources()`), upserts `pklz_catalog` + `pklz_track_cache`, and registers each file as `source_type='file'` unless already covered by an active `folder` source.
    - `link_folder(folder: Path, cancel_event=None, progress_callback=None) -> LibrarySyncResult`: upserts `folder` as `source_type='folder'` and indexes `.pklz` files recursively via `os.walk` (pruning `.`-prefixed dirs) without pruning other entries.
    - `unlink_source(source_path: Path, remove_entries: bool = True) -> int`: refuses to unlink `is_builtin=True` (`CatalogServiceError`); deletes the source row and, when `remove_entries=True`, deletes `pklz_catalog` rows under that source not covered by another active source. Never deletes disk files.
    - `sync_all_sources(builtin_db_dir: Path, cancel_event=None, progress_callback=None) -> LibrarySyncResult`: ensures built-in source, walks all available `folder` sources (pruning `.`-prefixed dirs) and verifies `file` sources, skips unchanged files by size fast-path, isolates corrupt `.pklz` files into `failed_files`, returns an in-memory availability map (`path -> bool`) for UI rendering, and **never auto-prunes offline/missing entries** (`prune_missing=False`).
    - `get_cached_database_track_names(file_path: Path, allow_offline: bool = False) -> list[str] | None`: when `allow_offline=True` and the file is absent on disk, returns cached track names directly from `pklz_track_cache` so offline `.pklz` entries remain inspectable.
    - `remove_entry(file_path: Path) -> bool`: removes one `pklz_catalog` entry and any matching standalone `file` source row without touching disk.
    - `copy_to_library(file_path: Path, builtin_db_dir: Path, cancel_event=None) -> PklzCatalogEntry`: rejects with `CatalogServiceError` when `file_path.resolve().is_relative_to(builtin_db_dir.resolve())`; streams source `.pklz` in chunks **outside any DB transaction/lock** to a collision-safe `<target>.tmp` inside `builtin_db_dir` (checking `cancel_event` between chunks), atomically renames via `os.replace`, inspects & upserts the new copy in `pklz_catalog` + `pklz_track_cache`, and—if the source was a standalone external `file` link—deletes both the old `library_sources` row AND the old `pklz_catalog` row atomically in the same transaction (when the source belongs to a linked external `folder`, both entries coexist until that folder is unlinked); always preserves the original physical file on disk and unlinks `.tmp` on failure or cancellation.
- **Alternatives considered**: Always copying `.pklz` files on import (Calibre model) was rejected because `.pklz` collections frequently reach tens of gigabytes and are shared across tools or stored on external drives.

### 4. Pure Core Drop Classifier (`src/core/matcher/drop_classifier.py`)
- **Decision**: Implement `classify_dropped_paths(paths: Sequence[Path]) -> ClassifiedDrop` in `src/core` returning frozen dataclass tuples: `audio_files`, `audio_folders`, `pklz_files`, `pklz_folders`, `mixed_folders`, `ignored_paths`. Uses `os.walk(root, followlinks=False)` pruning `.`-prefixed directories AND **short-circuits each folder's walk immediately** once `has_audio and has_pklz` are both `True` so huge directory drops never stall the UI event loop.
- **Rationale**: Keeps Qt views thin (`QMimeData.urls()` -> `[Path(u.toLocalFile()) ...]`), guarantees identical classification on Windows, Linux, and macOS, and enables fast unit tests with zero Qt runtime dependency.

### 5. Qt Worker & Threading Boundaries + PyInstaller Packaging Impact
- **Workers** (legacy `CandidateReconcileWorker` and `CatalogWorker` are removed cleanly):
  - `src/ui/workers/candidate_worker.py`:
    - `CandidateIngestWorker(reconciler, paths, probe_durations=False)` -> runs `ingest_paths()` off the main thread.
    - `CandidateVerifyWorker(reconciler)` -> runs `verify_existing_candidates()` on startup off the main thread.
  - `src/ui/workers/catalog_worker.py`:
    - `CatalogSyncWorker(catalog_service, mode, builtin_db_dir, paths=(), folder=None)` -> handles `sync_all`, `add_files`, `link_folder`, and `probe_availability` off the main thread; acquires `catalog_service.try_acquire_mutation()` before mutating and always releases in `finally:`.
    - `CatalogCopyWorker(catalog_service, source_path, builtin_db_dir)` -> executes `copy_to_library()` off the main thread with cancellation support and releases the mutation gate in `finally:`.
  - Existing `CatalogTrackLoaderWorker` remains intact with depth-1 latest-wins queueing.
- **Dependency Injection, Contention & Shutdown**:
  - `ScannerView.__init__` accepts `catalog_service: CatalogService | None = None` (injected by `MainWindow._init_layout()`). When `catalog_service is None` (e.g., isolated unit tests), `.pklz` mutation actions are gracefully disabled.
  - `ScannerView` maintains a pending-ingestion queue (`_pending_ingest_paths: list[Path]`) so user drops or `+ Add` actions arriving while `CandidateVerifyWorker` runs on startup are never discarded—they launch immediately on teardown.
  - `ScannerView.request_cancel()` and `shutdown_worker()` cooperatively cancel and boundedly wait on all three worker slots (`MatcherWorker`, `CandidateVerifyWorker`/`CandidateIngestWorker`, and `CatalogSyncWorker`) within the shared `WORKER_SHUTDOWN_TIMEOUT_MS` budget.
  - `DatabaseCatalogView.request_cancel()` and `shutdown_worker()` cancel and wait on `CatalogSyncWorker`, `CatalogCopyWorker`, and `CatalogTrackLoaderWorker`.
  - Neither `DatabaseCatalogView._apply_filter()` nor `ScannerView.reload_databases()` calls blocking `is_file()` on the Qt main thread during keystrokes; availability is probed asynchronously via `CatalogSyncWorker` and cached in memory (`_availability_cache: dict[Path, bool]`).
  - `MainWindow` wires `catalog_updated` signals bidirectionally between `DatabaseCatalogView` and `ScannerView`. `MainWindow.on_settings_saved()` calls `catalog_service.ensure_builtin_source(settings.paths.db_dir)` and removes the obsolete `self._catalog_view.set_archive_dir(...)` call.
- **Report Export API**:
  - Add optional `target_path: Path | None = None` to `ReportExporterService.export_report()` (`src/core/notifications/report_exporter.py`), routing directly to `export_csv`/`export_json`/`export_markdown` when `target_path` is provided so custom extensions or filenames containing dots work identically on Windows, Linux, and macOS.
  - Wire `ScannerView`'s Export menu actions to `_prompt_and_export_report(format_type)` (which opens `QFileDialog.getSaveFileName` defaulting to `settings.paths.output_dir / <timestamped_name>`), keeping `ScannerView.export_report(format_type, target_path=None)` non-modal for programmatic callers and tests.
- **PyInstaller Packaging Impact**:
  - Zero new third-party dependencies, hidden imports, or native binaries.
  - Improves Linux AppImage (`~/.local/share/Asterismo/`) and Windows portable `.zip` ergonomics directly: users never need to locate internal workspace folders to add audio or `.pklz` files.
  - Cross-platform `Reveal in File Manager` / `Open Folder` uses `QDesktopServices.openUrl(QUrl.fromLocalFile(str(target_dir)))`, which works natively on Windows, Linux (XDG), and macOS without spawning custom shell commands.

### 6. Operate-Mode UI Design Contract (`/impeccable` & `DESIGN.md`)
- Preserves Asterismo's Canon visual system (`DESIGN.md`): neutral zinc Dark/Light palettes, 56px topbars, hairline borders (`border` / `border_subtle`), zero nested cards, single blue accent (`accent`), tabular monospace metrics, 1.75px SVG icons (`src/ui/icons.py`), centralized copy (`src/ui/strings.py`). All status and `[Offline]` text colors are sourced from `get_palette(theme)` tokens (never hardcoded `Qt.GlobalColor.red` or raw hex literals) and refreshed on theme changes.
- **ScannerView**:
  - Candidate pane uses a `QStackedWidget` switching between an actionable `.dropzone` empty state (`+ Add Files...`, `+ Add Folder...`) and the dense `QTableWidget` (with `name_item.setToolTip(str(cand.file_path))`). Header toolbar: `+ Add Files` (`Ctrl+O`), `+ Add Folder` (`Ctrl+Shift+O`), `Select` (`All` / `Unscanned`), `Clear` dropdown (`Remove Selected`, `Clear Scanned`, `Clear Missing`, `Clear All`). `Ctrl+O` and `Ctrl+Shift+O` use `Qt.ShortcutContext.WidgetWithChildrenShortcut` so they never trigger outside Scanner.
  - Target Databases pane uses a `QStackedWidget` switching between a compact empty state (`+ Add .pklz...`, `+ Link Folder...`) and the checkable `QTreeWidget`. Header adds `+ Add` menu (`Add .pklz Files...`, `Link Folder...`) plus `All`, `None`, `Sync`. `reload_databases(auto_check_paths: set[Path] | None = None)` preserves existing user checkbox states across reloads and tab switches while auto-checking newly added paths. Offline `.pklz` entries display `[Offline]` prefix, palette warning/muted styling, and unchecked state.
  - Smart Drag & Drop on `ScannerView` highlights the drop target (`dragActive="true"` dynamic QSS property), auto-routes single-type drops with zero modals, and shows a concise 3-way dialog (`Add Audio`, `Link .pklz`, `Both`, `Cancel`) only when a mixed folder is dropped.
- **DatabaseCatalogView**:
  - Topbar: `Sync All` (primary), `+ Add .pklz...`, `+ Link Folder...`, `Clean Missing` (ghost).
  - Inline `.source-strip` below the metric strip displays a non-removable `Built-in Library` chip (with Open button) and removable `.source-chip` pills for each linked external folder.
  - Catalog tree supports Drag & Drop, `Delete` key (`Remove from Catalog`), context menu (`Remove from Catalog`, `Copy to Built-in Library` enabled only for external files, `Reveal in File Manager`), offline track inspection from SQLite cache with an offline badge, and an actionable empty state.
- **SettingsView**:
  - Removes `Input Audio` row; displays `Built-in Library (.pklz)`, `Harvested Audio Archive`, `Default Export Folder`, and `Application Logs`, each with `Browse...` and `Open` buttons.
- **HarvesterView**:
  - Local disk compiler `Source Folder` starts empty with placeholder `ui_strings.HARVESTER_DISK_FOLDER_PLACEHOLDER`.

### 7. Pre-Agreed TDD Testing Seams
All tests follow `/tdd` vertical slices (one failing behavioral test at a public seam -> minimal implementation -> green; no internal mocking, no tautological assertions):

| # | Public Seam | What It Catches | What It Misses |
|---|---|---|---|
| 1 | **Schema V5 & Legacy Settings Migration** (`MigrationManager`, `SettingsRepository`, `WorkspacePaths.from_dict`) | V4->V5 upgrade, V5->V4 rollback, legacy `"input_dir"` JSON tolerance, `ensure_directories()` omitting `input/` | Visual rendering of `SettingsView` |
| 2 | **Pure Drop Classifier** (`classify_dropped_paths`) | Audio vs `.pklz` vs mixed folder classification, hidden `.`-dir skipping, case-insensitivity, unsupported file filtering | Qt `QMimeData` URL extraction |
| 3 | **Candidate Ingestion & Verification** (`CandidateReconciler.ingest_paths`, `verify_existing_candidates`, `CandidateRepository.delete_scanned_candidates`/`delete_all_candidates`) | Multi-location ingestion, deduplication, `.mp4`/`.webm` parity, parallel duration probing, atomic batch upserts, `MISSING` marking & `SCANNED`-preserving restoration | Qt thread marshalling |
| 4 | **Linked `.pklz` Library & Atomic Copy** (`CatalogService`, `CatalogRepository` source CRUD) | Zero-copy linking, multi-source sync, offline preservation (no auto-prune), built-in source protection, collision-safe atomic copy & `.tmp` cleanup, metadata-only removal | UI tree checkboxes & source chips |
| 5 | **Harvester Archive Staging** (`HarvesterService.run_queue`) | Staging created under `archive_dir` instead of retired `input_dir`, cleanup on completion/skip | Live network `yt-dlp` downloads |
| 6 | **Qt Views & Async Worker Lifecycle** (`ScannerView`, `DatabaseCatalogView`, `SettingsView`, `HarvesterView`, `MainWindow` via offscreen Qt) | Empty-state/table switching, drag-and-drop routing (single-type & mixed), `+ Add`/Clear/Save As flows, source chips, context actions, cooperative cancel & bounded shutdown | Subjective visual pixel alignment |

## Risks / Trade-offs

- **Legacy `pklz_catalog` rows created before V5** -> On upgrade, existing rows outside `db_dir` remain visible in `pklz_catalog` (never deleted). `sync_all_sources()` only scans registered `library_sources` while preserving existing catalog rows until explicitly removed or cleaned.
- **Large mixed folder drops** -> `classify_dropped_paths()` walks subdirectories; for very deep trees, classification runs fast for typical drops and avoids opening/parsing file contents (extension-only inspection). If a folder contains only hidden files or unsupported extensions, it reports cleanly as ignored.
- **Concurrent catalog writes from Scanner and Catalog views** -> Both views share the same `CatalogService` and SQLite WAL DB; disabling mutation triggers while a worker is active and emitting `catalog_updated` keeps views synchronized without SQLite lock contention.
- **External drives reconnecting with changed drive letters (Windows)** -> Entries under an unavailable drive letter remain safely marked `[Offline]` without data loss; users can re-link the new drive letter or clean old missing entries manually.

## Migration Plan

1. On startup, `MigrationManager.apply_all()` applies `MIGRATION_V5` (`005_pklz_library_sources`) atomically inside a SQLite transaction.
2. `SettingsRepository.load()` deserializes existing `app_settings` JSON while ignoring any legacy `"input_dir"` key.
3. `CatalogService.ensure_builtin_source(app_settings.paths.db_dir)` runs during application bootstrap so `db_dir` is registered as `is_builtin=1` before any view renders.
4. **Rollback**: Running `MigrationManager.rollback_to(4)` drops `library_sources` and its index while preserving `pklz_catalog`, `pklz_track_cache`, `scan_candidates`, and `app_settings`. Pre-V5 builds ignore unknown tables/files cleanly if rolled back to V4.
