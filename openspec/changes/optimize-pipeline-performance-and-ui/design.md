# Design

## Context

See `proposal.md` for motivation and bottlenecks. Currently:
- `LocalMatcherService.match_single_candidate()` and `batch_match()` reload every `.pklz` archive per `(candidate x variation x database)` and invoke `gc.collect()` in `finally:` on every pair, while `MatcherWorker._run_multi_engine_scan()` and `_run_legacy_local_scan()` process candidates one at a time.
- `VariationSynthesizerService.synthesize_variation()` renders 44.1 kHz stereo WAV files to disk, which `audio_read.py` immediately re-spawns FFmpeg to downsample to 11,025 Hz mono.
- `hash_table.py` writes level-9 gzip by default and runs pure-Python `sum(self.counts)` twice per load/save across 1,048,576 bins; `FingerprintBuilderService.build_batch_subprocess()` reloads and rewrites `.pklz` to sanitize names and `build_batches()` reloads it a third time to inspect stats; small batches (2–15 tracks) run sequentially in `build_batch_inprocess()`.
- `DatabaseCatalogView._on_tree_selection_changed()` calls `CatalogService.get_database_track_names()` synchronously on the Qt main thread, `ScannerView._apply_candidate_filter()` executes per-row `get_matches_for_candidate()` N+1 queries, and `ScannerView.reload_candidates()` (also called on every `_on_candidate_completed()`) walks `input_dir` synchronously on the Qt main thread.
- `AudioSplitterService.process_directory()` slices sequentially, `CandidateReconciler.reconcile_directory()` probes durations and commits SQLite rows sequentially, `HarvesterService._discover_items()` commits one item per transaction, `AcoustIDAdapter`/`AudioTagAdapter`/`WebDirectoryCrawler` recreate `httpx` clients per request (`WebDirectoryCrawler.crawl()` also uses `list.pop(0)`), and `HarvesterService.run_queue()` ignores `settings.skip_already_fingerprinted`.

## Goals / Non-Goals

**Goals:**
- Reduce local `.pklz` deserialization from `O(C * V * D)` to `O(D)` per scan phase while preserving scoring math, dominance filtering, `stop_on_first_match`, and deterministic cancellation.
- Eliminate double FFmpeg decoding and temp WAV disk I/O during local-only Long Scan while preserving exact drift math across arbitrary input sample rates (44.1/48/96 kHz) and avoiding pipe deadlocks.
- Cut `.pklz` build I/O to a single level-2 gzip write with zero post-write reloads (and raw uncompressed multi-part intermediates), plus parallel small-batch extraction and cancellable `newmerge`.
- Keep the Qt main thread strictly non-blocking for catalog track inspection (without orphaned `QThread`s or concurrent 400 MB loads), candidate reconciliation, and candidate filtering/progress refreshes, preserving `WORKER_SHUTDOWN_TIMEOUT_MS` multi-worker teardown.
- Batch SQLite writes inside repositories, parallelize slicing/probing with non-blocking cancellation, pool HTTP clients with clean close/recreate lifecycle, and honor `settings.skip_already_fingerprinted`.

**Non-Goals:**
- Changing `.pklz` format incompatibly with upstream `audfprint` or altering landmark matching math/thresholds.
- Changing `src/core` decoupling from PySide6 or modifying frozen runtime `LD_LIBRARY_PATH` sanitization (`fix-crossplatform-pklz-and-runtime-parity`).

## Decisions

### 1. Scanner Loop Inversion (`O(D)`) and Multi-Engine Batch Orchestration
- **Choice**:
  - Extract an internal `LocalMatcherService._match_hashes_against_loaded_table(query_hashes, ht, db_name, candidate_id, min_aligned_hashes, hop_time)` helper that runs `audfprint_match.Matcher().match_hashes(ht, query_hashes)` and applies identical deduplication and `LOCAL_MATCH_DOMINANCE_RATIO` filtering.
  - Guard `LocalMatcherService._ensure_environment()` with a `threading.Lock` and invoke it once *before* submitting parallel extraction tasks (never mutating `os.environ` from worker threads while sibling threads copy `os.environ` in `audio_read.py`).
  - Add `LocalMatcherService.match_batch_against_databases(query_items, target_databases, options, cancel_event, on_database_matched)`: iterates `target_databases` in the **outer loop**, loads each `.pklz` once via `hash_table.HashTable(str(resolved_db))`, matches all active (non-early-stopped) `query_items` against that `HashTable`, marks matched candidates early-stopped when `stop_on_first_match` triggers (`aligned_hashes >= early_stop_threshold`), and releases `ht` once per database (removing per-pair `gc.collect()`).
  - Pre-extract candidate query hashes concurrently using a manually managed `ThreadPoolExecutor` (never `with ThreadPoolExecutor(...)`, which forces blocking `shutdown(wait=True)` on exception): on cancellation, invoke `pool.shutdown(wait=False, cancel_futures=True)` and `audio_read.terminate_active_ffmpeg_processes()` so in-flight FFmpeg decoders terminate immediately.
  - Update `MultiEngineMatcherService.batch_match()` with explicit candidate-aware callbacks:
    - `on_engine_finished(candidate: ScanCandidateRecord, engine_name: str, hits: Sequence[ScanMatchRecord], variation_label: str)`
    - `on_engine_error(candidate: ScanCandidateRecord, engine_name: str, error_msg: str)`
    - `on_variation_started(candidate: ScanCandidateRecord, variation_label: str)`
    - `on_candidate_completed(result: MultiEngineCandidateResult)` (emitted in deterministic input order as each candidate finishes: at end of Phase A if `QUICK` or early-stopped in `BOTH`, or at end of Phase B for remaining candidates).
    - **Lazy match clearing**: Call `clear_matches_for_candidate(candidate.id)` only when a candidate actually enters execution (before its first phase persists hits or records completion), so early cancellation never wipes match history of unreached candidates and 0-hit rescans still clear stale rows.
    - **Phase A (Quick Scan, when `QUICK` or `BOTH`)**: Pre-extract raw hashes for all candidates → single outer-DB local pass (`O(D)`) → cloud cascade only for candidates not early-stopped → persist hits and `record_quick_scan()`.
    - **Phase B (Long Scan, when `LONG` or `BOTH` for remaining non-early-stopped candidates)**: Synthesize & extract variation PCM hashes only for candidates that still need Long Scan → single outer-DB local pass (`O(D)`) across all `(candidate, variation)` hash arrays, respecting per-candidate `stop_on_first_match` → if `allow_cloud_long_scan=True`, run cloud cascade on ephemeral 44.1 kHz WAVs only for candidates not early-stopped locally → `record_long_scan()`.
  - Inside `MultiEngineMatcherService.match_candidate()` (single-candidate path), also invert Long Scan variations against `target_databases` (`O(D)` loads instead of `O(V * D)`).
  - In `MatcherWorker`:
    - `_run_multi_engine_scan()` routes `len(self._candidates) == 1` through `match_candidate()` and `len(self._candidates) > 1` through `batch_match()` with full candidate-aware callback/webhook forwarding.
    - `_run_legacy_local_scan()` routes `len(self._candidates) == 1` through `match_single_candidate()` and `len(self._candidates) > 1` through `LocalMatcherService.batch_match()` (`O(D)` loads).
- **Existing Test Alignment**:
  - Update `tests/unit/test_matcher_worker.py::test_matcher_worker_cancels_mid_batch` (which currently passes 2 candidates while mocking only `match_candidate`) to configure `batch_match`, and add dedicated single-candidate vs multi-candidate routing tests.
  - Update `tests/unit/test_multi_matcher.py` local-only Long Scan tests (which currently assert `iterate_ephemeral_variations` + `match_single_candidate`) to verify direct PCM synthesis + outer-DB batch matching when `allow_cloud_long_scan=False`, while retaining `iterate_ephemeral_variations` assertions when `allow_cloud_long_scan=True`.
- **Rationale**: Prevents `ScanMode.BOTH` from synthesizing variations for tracks already matched in Quick Scan, keeps RAM bounded to one `HashTable` + compact `(N, 2) int32` query arrays (~48 KB per 5-minute track), and avoids deadlocks or hangs on cancellation.
- **Alternative Considered**: LRU caching multiple 400 MB `HashTable` objects in RAM. Rejected due to multi-gigabyte memory blowup on large libraries.

### 2. Cancellable Binary Runner & Direct 11,025 Hz Mono Piped PCM Long Scan Synthesis
- **Choice**:
  - Widen `SilentProcessRunner._active_processes` to `dict[int, subprocess.Popen[Any]]`, add `BinaryProcessResult(returncode: int, stdout: bytes, stderr: str, command: tuple[str, ...])`, and implement `SilentProcessRunner.run_binary(command, timeout, env, cwd, cancel_event)` in `src/core/process/runner.py`.
  - To prevent OS pipe buffer deadlocks (FFmpeg writes megabytes to stdout while emitting diagnostics to stderr) and blocking `communicate()` stalls, `run_binary()` spawns two daemon reader threads — one reading raw `bytes` chunks (`BUFFER_CHUNK_SIZE_BYTES`) from `proc.stdout` into a `list[bytes]`, and one reading/decoding `proc.stderr` lines — while the calling thread polls at `STREAM_POLL_INTERVAL_SECONDS` checking `cancel_event` and monotonic `deadline`, calling `_terminate_and_drain()` on cancel/timeout. It inherits `_sanitize_frozen_linux_env()`, Win32 `CREATE_NO_WINDOW`/`SW_HIDE` flags, and `_active_processes` tracking identically to `run()`/`run_streaming()`.
  - Add `VariationSynthesizerService.synthesize_variation_pcm(input_path, variation_type, parameter_value, target_sr=AUDFPRINT_DEFAULT_SAMPLERATE, channels=1, use_rubberband=True, cancel_token=None) -> tuple[bytes, str]` and bounded parallel helper `synthesize_variations_pcm_parallel(...)` (using manually managed non-blocking `ThreadPoolExecutor` teardown on cancel):
    - **Speed drift filter**: `aformat=channel_layouts=mono,aresample={target_sr},asetrate={int(round(target_sr * drift_scale))},aresample={target_sr}`. Normalizing to `target_sr` *before* `asetrate` guarantees exact drift percentages for 44.1 kHz, 48 kHz, and 96 kHz inputs without a 4x pitch error.
    - **Semitone pitch filter**: With `rubberband`, `aformat=channel_layouts=mono,rubberband=pitch={pitch_scale:.6f}:tempo=1.0,aresample={target_sr}` (halves CPU via mono while keeping full-bandwidth pitch-shift quality before final 11,025 Hz downsampling). Fallback without `rubberband`: `aformat=channel_layouts=mono,aresample={target_sr},asetrate={int(round(target_sr * pitch_scale))},atempo={1.0/pitch_scale:.6f},aresample={target_sr}`.
    - FFmpeg writes `-f s16le -ac 1 -ar 11025 -` to stdout; zero temp WAV files are created.
  - Add `LocalMatcherService.extract_hashes_from_pcm(pcm_bytes: bytes, sample_rate: int = AUDFPRINT_DEFAULT_SAMPLERATE, density: float = AUDFPRINT_DEFAULT_DENSITY) -> np.ndarray`: short-circuits to `np.empty((0, 2), dtype=np.int32)` when `len(pcm_bytes) < 2`, trims any truncated trailing odd byte via `pcm_bytes[: len(pcm_bytes) & ~1]`, converts via `np.frombuffer(..., dtype="<i2").astype(np.float32) / 32768.0`, and runs `Analyzer.find_peaks()` → `peaks2landmarks()` → `landmarks2hashes()` → deduplication.
  - Preserve existing `build_speed_drift_filter()`, `build_semitone_filter()`, and `synthesize_variation()` (44.1 kHz WAV) defaults unchanged for `allow_cloud_long_scan=True` and existing unit tests.
- **Rationale**: Eliminates both temp disk I/O and the secondary FFmpeg spawn in `audio_read.py`, cutting Long Scan FFmpeg process count in half with full cancellation safety.
- **Alternative Considered**: Writing 11,025 Hz mono WAV files to disk. Rejected because it still spawns a second FFmpeg process in `audio_read.py` and writes/unlinks temp files under Windows antivirus scanning.

### 3. Fast Single-Write `.pklz` Compilation & Justified Vendored `audfprint` Patches
Modifying `src/core/fingerprinter/audfprint/` is restricted unless strictly justified. Three minimal patches are strictly justified because the bottlenecks and untracked subprocesses reside inside vendored `audfprint` modules and cannot be solved cleanly from callers alone:
1. **`src/core/fingerprinter/audfprint/hash_table.py`**:
   - Add `compresslevel=2` default parameter to `HashTable.save(name, params=None, file_object=None, compresslevel=2)` (sourced from `PKLZ_DEFAULT_COMPRESSLEVEL = 2` with standalone fallback `2`). When `compresslevel == 0`, write raw uncompressed pickle via `with open(name, 'wb') as f:` (ephemeral multi-part intermediates only). When `compresslevel > 0`, use `with gzip.open(name, 'wb', compresslevel=compresslevel) as f:`.
   - In `HashTable.load_pkl(name, file_object=None)`: when loading by path, peek the first 2 bytes (`b"\x1f\x8b"`): if gzip, open via `with gzip.open(name, 'rb') as f:`; otherwise open via `with open(name, 'rb') as f:`. Both paths ALWAYS deserialize through `_NumpyCoreCompatUnpickler` and deterministically close their handle before returning.
   - Replace pure-Python `sum(self.counts)`, `sum(np.minimum(self.depth, self.counts))`, and `sum(num_hashes_per_hash)` (lines 278, 280, 292, 294, 462) with `int(np.sum(...))`.
   - Preserve `_NumpyCoreCompatUnpickler` (`AUDFPRINT_INTEGRITY_MARKERS["hash_table.py"]`).
2. **`src/core/fingerprinter/audfprint/audfprint.py`**:
   - Add optional CLI flags `--compress-level <val> [default: 2]` and `--basename-only` to `USAGE`, and replace `sum(hash_tabx.counts)` with `int(np.sum(hash_tabx.counts))`.
   - When `--basename-only` is set, sanitize `hash_tab.names` via `extract_crossplatform_filename()` (with stdlib fallback) *before* `hash_tab.save(dbasename, compresslevel=...)`.
   - After saving, emit a single structured line `ASTERISMO_PKLZ_STATS <json>` containing `track_count`, `total_hashes`, `stored_hashes`, `sample_rate`, `hashbits`, `bucketsize`, `maxtime`, and `track_names`.
   - Preserve `reconfigure(encoding="utf-8")` (`AUDFPRINT_INTEGRITY_MARKERS["audfprint.py"]`).
3. **`src/core/fingerprinter/audfprint/audio_read.py`**:
   - Track live `FFmpegAudioFile.proc` handles in a lightweight stdlib-only `_ACTIVE_FFMPEG_PROCS: set[subprocess.Popen]` guarded by `_ACTIVE_PROCS_LOCK`, removing handles in `close()`, and expose `terminate_active_ffmpeg_processes()` so parallel in-process extraction (`LocalMatcherService`, `FingerprintBuilderService`) can kill in-flight decoders immediately on cooperative cancellation without exceeding `WORKER_SHUTDOWN_TIMEOUT_MS`.
   - Preserve `"-vn"` (`AUDFPRINT_INTEGRITY_MARKERS["audio_read.py"]`).
4. **`src/core/fingerprinter/builder.py`**:
   - Add optional defaulted `track_names: tuple[str, ...] = ()` to `PklzInspectionStats` (preserving all existing constructors in `test_catalog_service.py`) and populate it in `inspect_hashtable()` and structured stats parsing.
   - Keep `build_batch_subprocess()`'s public 2-tuple return `(Path, list[Path])` intact for `test_splitter_and_builder.py`, delegating to internal `_build_batch_subprocess_with_stats()` used by `build_batches()` so `PklzInspectionStats` (including `track_names`) flows directly into `register_in_catalog()` with zero `.pklz` reloads.
   - Pass `--compress-level 0 --basename-only` to part workers (`parts > 1`), `--compress-level 2 --basename-only` to `newmerge` and single-part `new`, and run `newmerge` via `self._runner.run_streaming(..., cancel_event=cancel_event)` so merging is cooperatively cancellable. If `ASTERISMO_PKLZ_STATS` is absent (e.g., mocked runner in unit tests), fall back cleanly to a single load via `_sanitize_and_inspect_hashtable()` (keeping `_sanitize_hashtable_names()` intact).
   - `build_batch_inprocess()`: add `worker_count: int = 1` parameter (wired from `build_batches()`). When `worker_count > 1` and `len(audio_files) >= 2`, run `Analyzer.wavfile2hashes()` across a manually managed `ThreadPoolExecutor(max_workers=min(worker_count, len(audio_files)))` (one `Analyzer` per task; non-blocking `shutdown(wait=False, cancel_futures=True)` + `audio_read.terminate_active_ffmpeg_processes()` on cancel), and call `ht.store(file_path.name, hashes)` sequentially in deterministic input order. Save with `compresslevel=PKLZ_DEFAULT_COMPRESSLEVEL`.
- **Alternative Considered**: Replacing `newmerge` subprocess with in-process merging. Rejected because existing unit tests (`test_splitter_and_builder.py`) assert `newmerge` subprocess invocation for `parts > 1`, and keeping cancellable `newmerge` with uncompressed intermediates + `--basename-only` + `ASTERISMO_PKLZ_STATS` achieves identical zero-reload single-write performance.

### 4. Non-Blocking Catalog & Scanner UI + SQLite V4 Track Cache
- **Choice**:
  - **SQLite V4 Track Cache (`pklz_track_cache`)**:
    - Add `CatalogRepository.upsert_track_cache(catalog_id: int, track_names: Sequence[str]) -> None` and `CatalogRepository.get_track_cache(file_path: Path) -> tuple[int, list[str]] | None` (joining `pklz_catalog` and `pklz_track_cache` to return `(file_size_bytes, track_names)`).
    - `FingerprintBuilderService.register_in_catalog()` and `CatalogService.reconcile_directory()` write `stats.track_names` to `pklz_track_cache` via `CatalogRepository.upsert_track_cache()` whenever `stats.track_names` is non-empty.
    - `CatalogService.get_database_track_names(file_path)` checks `get_track_cache(file_path)` first (verifying file exists and `st_size == cached_file_size`); on cache miss (pre-V4 DB or changed size), loads from `.pklz` via `HashTable` (raising `CatalogServiceError` on crafted/corrupt files) and backfills `pklz_track_cache` if the entry exists in `pklz_catalog`.
  - **Single-Active `CatalogTrackLoaderWorker` + `_pending_track_request`** (in `src/ui/workers/catalog_worker.py`):
    - `DatabaseCatalogView` maintains one active `(_track_thread, _track_worker)` slot, a monotonic `_track_load_request_id: int`, a depth-1 latest-wins `_pending_track_request: tuple[int, Path] | None`, and `_shutting_down: bool`.
    - On row selection: check fast SQLite cache first (`CatalogService.get_cached_database_track_names(file_path)`). On hit, render immediately without spawning a thread. On miss, increment `_track_load_request_id`, display `ui_strings.CATALOG_LOADING_TRACKS`, and if `_track_thread` is idle start `CatalogTrackLoaderWorker(request_id, file_path)`; if `_track_thread` is already running, simply overwrite `_pending_track_request = (request_id, file_path)` (never spawning a second concurrent 400 MB load and never overwriting/orphaning `_track_thread`).
    - When `_on_track_load_teardown()` runs after `_track_thread.finished`, call `finalize_finished_qthread(thread)`; if `_pending_track_request` is set and not `_shutting_down`, pop it and start the single pending load. Result/error `@Slot` handlers discard emissions whose `request_id != self._track_load_request_id`.
  - **Single-Query Match Counts**: Add `CandidateRepository.get_match_counts_by_candidate() -> dict[int, int]` executing `SELECT candidate_id, COUNT(*) AS cnt FROM scan_matches GROUP BY candidate_id;`. `ScannerView` caches `_match_counts: dict[int, int]` alongside `self._candidates` so `_apply_candidate_filter()` executes zero SQLite queries per row. Update `create_autospec(CandidateRepository)` fixtures in `tests/unit/test_scanner_view.py` and `tests/unit/test_window_lifecycle.py` to configure `get_match_counts_by_candidate.return_value = {}` (and guard non-dict returns defensively in `ScannerView`).
  - **Async `CandidateReconcileWorker`** (in new `src/ui/workers/candidate_worker.py`): Decouple `ScannerView.refresh_candidates_from_db()` (instant SQLite read + `get_match_counts_by_candidate()`) from `ScannerView.start_candidate_reconciliation()` (background `QThread` calling `CandidateReconciler.reconcile_directory(input_dir, probe_durations=False)`, preserving existing non-probing startup behavior so `ffprobe` is not spawned on launch).
    - `ScannerView.__init__()` calls `refresh_candidates_from_db()` immediately (preserving immediate table population in `test_scanner_view.py`) and launches `start_candidate_reconciliation()` asynchronously if `input_dir.is_dir()`.
    - `_on_candidate_completed()`, `_on_scan_completed()`, `purge_missing_candidates()`, and `_delete_selected_candidates()` call `refresh_candidates_from_db()` (never walking disk).
    - `Refresh Files` invokes `start_candidate_reconciliation()` (displaying `ui_strings.SCANNER_RECONCILING_CANDIDATES`). `reload_candidates()` remains as a backwards-compatible wrapper triggering `refresh_candidates_from_db()` + async reconciliation.
  - Add all new user-facing UI strings to `src/ui/strings.py`.
- **Rationale**: Guarantees instant (<5 ms) track inspection on reconciled catalogs, prevents orphaned `QThread` `SIGABRT` and concurrent 400 MB RAM spikes on rapid clicks, and keeps the Qt main thread strictly non-blocking.

### 5. Parallel Slicing, Parallel Probing, Encapsulated Batched SQLite Writes, Pooled HTTP & Settings Toggle
- **Choice**:
  - `AudioSplitterService`: Fix `probe_durations_parallel()` and implement concurrent `process_directory()` file slicing using manually managed `ThreadPoolExecutor`s (`try/except AudioSplitterCancelledError: pool.shutdown(wait=False, cancel_futures=True); raise` and `else: pool.shutdown(wait=True)`), indexing `AudioSplitResult` by original position to preserve deterministic `resulting_files` order and per-file rollback.
  - `CandidateRepository.apply_reconciliation_batch(...)`: Encapsulate candidate upserts, missing restorations, missing markings/deletions, and total count inside a single `self._db.transaction()` on `CandidateRepository` (so `CandidateReconciler` never accesses `self._repo._db`). `CandidateReconciler.reconcile_directory()` preloads `existing_by_path` in one `list_candidates()` call, runs `self._splitter.probe_durations_parallel()` once for unprobed files when `probe_durations=True`, builds the change sets in memory (eliminating O(N²) `any(...)` checks), and commits via `apply_reconciliation_batch()`.
  - `HarvestRepository.upsert_items_batch(items)`: Execute all discovered item upserts inside a single `self._db.transaction()`, called by `HarvesterService._discover_items()`.
  - `AcoustIDAdapter` & `AudioTagAdapter`: Lazily create `self._owned_client: httpx.AsyncClient | None = None` in `_get_client()` (recreating if `None` or `is_closed`) when `http_client is None`, reuse across all requests/polls, and close + reset `self._owned_client = None` in `aclose()` so reused `MultiEngineMatcherService` instances work across consecutive `asyncio.run()` scans. Never close externally injected `http_client`.
  - `WebDirectoryCrawler`: Lazily create a thread-safe `self._owned_client: httpx.Client | None = None` (guarded by `threading.Lock`, recreated if `None` or `is_closed`) when `http_client is None`, provide `close()` (closing and resetting `self._owned_client = None`, never closing external `http_client`) and context-manager support, call `self._crawler.close()` in `HarvesterService.run_queue()`'s `finally:` block, and replace `queue.pop(0)` with `collections.deque.popleft()` in `crawl()`.
  - `HarvesterService.run_queue()`: Check `if settings.skip_already_fingerprinted:` before filtering `already_fingerprinted`; when `False`, set `already_fingerprinted = set()` so all discovered items are downloaded and re-fingerprinted.

## SQLite Schema Migration (`MIGRATION_V4`)

- **Constants** (`src/core/config/constants.py`):
  - `MIGRATION_V4_VERSION = 4`
  - `MIGRATION_V4_NAME = "004_pklz_track_cache"`
- **DDL** (`src/core/database/migrations.py`):
  - `up_sql`:
    ```sql
    CREATE TABLE IF NOT EXISTS pklz_track_cache (
        catalog_id INTEGER PRIMARY KEY,
        track_names_json TEXT NOT NULL,
        updated_at TEXT NOT NULL DEFAULT (datetime('now')),
        FOREIGN KEY (catalog_id) REFERENCES pklz_catalog(id) ON DELETE CASCADE
    );
    ```
  - `down_sql`:
    ```sql
    DROP TABLE IF EXISTS pklz_track_cache;
    ```
- **Backwards-Compatibility**: Existing V1–V3 databases upgrade atomically via `MigrationManager.apply_all()`. Existing `pklz_catalog` rows remain untouched; missing `pklz_track_cache` rows seamlessly trigger the async background loader and backfill on first inspection or next reconciliation.
- **Rollback**: `MigrationManager.rollback_to(3)` drops `pklz_track_cache` atomically without touching `pklz_catalog`, `scan_candidates`, or `scan_matches`.
- **Existing Test Alignment**: Update `tests/unit/test_m2_repositories.py::test_migration_v3_apply_and_rollback_to_v2` to pass `migrations=(MIGRATION_V1, MIGRATION_V2, MIGRATION_V3)` and `tests/unit/test_sqlite_settings.py` (`v4_trigger`) to compute `next_version = ALL_MIGRATIONS[-1].version + 1` so adding `MIGRATION_V4` to `ALL_MIGRATIONS` does not collide with fixture version numbers.

## Qt Worker & Threading Boundaries

- **`DatabaseCatalogView`** owns two independent worker slots: reconciliation (`_worker_thread`, `_worker`) and single-active track loading (`_track_thread`, `_track_worker`, `_pending_track_request`, `_shutting_down`). `request_cancel()` sets `_shutting_down = True`, clears `_pending_track_request`, and cancels both active workers; `shutdown_worker(timeout_ms)` shuts down both via `shutdown_qthread()` sharing the remaining monotonic `timeout_ms` budget. All error/result handlers use `@Slot` methods (never lambdas) for safe signal disconnection.
- **`ScannerView`** owns two independent worker slots: scanning (`_worker_thread`, `_worker`) and candidate reconciliation (`_reconcile_thread`, `_reconcile_worker`). `request_cancel()` cancels both; `shutdown_worker(timeout_ms)` shuts down both boundedly within the remaining shared `WORKER_SHUTDOWN_TIMEOUT_MS` budget.
- **`DatabaseManager`** thread-local connections are automatically cleaned up on `QThread` exit via existing `weakref.finalize` tracking (`sqlite-integrity-and-lifecycle`).

## PyInstaller Packaging Impact

- Add `"src.ui.workers.candidate_worker"` to `hidden_imports` in `asterismo.spec` and assert its presence in `tests/unit/test_packaging_spec.py`.
- Vendored `src/core/fingerprinter/audfprint/*.py` files remain collected via `datas` in `asterismo.spec`, and `AUDFPRINT_INTEGRITY_MARKERS` (`_NumpyCoreCompatUnpickler` in `hash_table.py`, `reconfigure(encoding="utf-8")` in `audfprint.py`, `-vn` in `audio_read.py`) remain intact.
- `SilentProcessRunner.run_binary()` applies `sanitize_frozen_external_env()` identically to `run()` so frozen Linux/macOS FFmpeg PCM pipes work out of the box.

## Risks / Trade-offs

- **[Risk] Peak RAM during parallel PCM Long Scan synthesis** → Mitigated by bounding synthesis concurrency (`min(4, os.cpu_count())`) and immediately converting each ~6.6 MB mono 11,025 Hz PCM buffer to a compact ~48 KB `(time, hash)` `int32` array before releasing the PCM buffer.
- **[Trade-off] Double variation synthesis when `allow_cloud_long_scan=True` with local matching enabled** → Phase B intentionally runs fast in-memory PCM synthesis for the local pass first and only synthesizes 44.1 kHz WAV files for candidates not early-stopped locally, minimizing temp disk usage and avoiding cloud synthesis/quota spend on locally matched tracks.
- **[Risk] `asetrate` sample-rate mismatch on non-44.1 kHz audio** → Mitigated by explicitly prepending `aresample=11025` before `asetrate` in the local-only PCM filtergraph.
- **[Risk] Rapid selection clicks in `DatabaseCatalogView` causing orphaned `QThread` `SIGABRT` or concurrent 400 MB RAM spikes** → Mitigated by single-active worker + depth-1 latest-wins `_pending_track_request` queue + `_shutting_down` guard + monotonic `_track_load_request_id`.
- **[Risk] Uncompressed multi-part intermediates consuming temporary disk space during large builds** → Mitigated by writing inside `work_dir` and unconditionally unlinking all part files in `finally:` on success, error, or cancellation.
- **[Risk] OS pipe deadlock or non-cancellable FFmpeg hangs** → Mitigated by dual-thread stdout/stderr draining in `run_binary()`, non-blocking `ThreadPoolExecutor` cancellation, and `audio_read.terminate_active_ffmpeg_processes()`.

## Migration Plan

1. Schema V4 applies automatically on application startup via `MigrationManager.apply_all()` with zero manual steps.
2. Existing `.pklz` files created with level-9 gzip remain 100% readable; newly built `.pklz` files use standard level-2 gzip compatible with upstream `audfprint`.
3. Rollback is a standard git revert plus optional `MigrationManager.rollback_to(3)` (older app versions ignore the extra `pklz_track_cache` table even without explicit rollback).
