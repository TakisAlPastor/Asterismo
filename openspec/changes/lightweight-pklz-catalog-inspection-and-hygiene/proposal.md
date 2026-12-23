# Proposal

## Why

Indexing `.pklz` databases in Catalog Sync, Link Folder, Add Files, or Copy to Library (`CatalogService`, `FingerprintBuilderService.inspect_pklz()`) and inspecting an uncached archive's track list (`CatalogService.get_database_track_names()`) currently deserialize the entire 419 MB `HashTable.table` array just to read ~4 MB of metadata (`names`, `counts`, `hashesperid`, `params`). Worse, no cross-service memory coordination prevents heavy full-table `.pklz` loads or builds from overlapping across `LocalMatcherService` (Scanner), `FingerprintBuilderService` (Harvester/Builder in-process and subprocess `new`/`assemble` builds), and any full-load fallback during catalog inspection, allowing concurrent ~424 MB tables to double peak RAM. Finally, long-running sessions retain up to 64 MB SQLite page cache per worker thread (`SQLITE_CACHE_SIZE_KB = -64000`) and unbounded `stdout_lines`/`stderr_chunks` lists in `SilentProcessRunner.run_streaming()`.

## What Changes

- Add a lightweight, allowlist-enforced `.pklz` metadata reader (`load_pkl_metadata()` with `_MetadataOnlyUnpickler` in `src/core/fingerprinter/audfprint/hash_table.py`) that streams pickle payloads across protocols 0–5 while skipping allocation of the 419 MB `table` buffer, extracting `names`, `counts`, `hashesperid`, `hashbits`, `depth`, `maxtimebits`/`maxtime`, `ht_version`, and `params` in ~5–15 MB peak RAM with safe allowlisted fallback for unusual layouts or `.mat` files.
- Route `FingerprintBuilderService.inspect_pklz()` and `CatalogService.get_database_track_names()` through `load_pkl_metadata()` while preserving `pklz-deserialization-safety` rejection semantics, SQLite track caching, and offline library behavior.
- Add a pure-core, reentrant `PklzMemoryCoordinator` (`src/core/fingerprinter/memory_coordinator.py`) shared via `src/main.py` across `LocalMatcherService`, `FingerprintBuilderService`, and `CatalogService` fallback full loads so at most one heavy ~424 MB `HashTable` load/build executes at a time while honoring cooperative `cancel_event`.
- Lower `SQLITE_CACHE_SIZE_KB` from `-64000` (64 MB) to `-16000` (16 MB) in `src/core/config/constants.py`, and bound retained stdout/stderr tail buffers (`STREAM_MAX_RETAINED_LINES = 200`) in `SilentProcessRunner.run_streaming()` (`src/core/process/runner.py`) when streaming callbacks consume lines.

## Capabilities

### New Capabilities
- `lightweight-pklz-metadata-inspection`: Metadata-only `.pklz` parsing without allocating the 419 MB hash table, cross-service heavy-load coordination with cooperative cancellation, and bounded streaming subprocess diagnostic buffers.

### Modified Capabilities
- `pklz-deserialization-safety`: Lightweight metadata-only `.pklz` loading upholds identical allowlist security, `HashTable.__init__` prevention, root/attribute validation, chunked gzip streaming with trailer checks, and deterministic handle closure.
- `sqlite-integrity-and-lifecycle`: Conservative per-connection SQLite page cache budget (`-16000` / 16 MB).

## Impact

- Core modules: `src/core/fingerprinter/audfprint/hash_table.py`, `src/core/fingerprinter/memory_coordinator.py`, `src/core/fingerprinter/builder.py`, `src/core/fingerprinter/catalog_service.py`, `src/core/matcher/local_matcher.py`, `src/core/config/constants.py`, `src/core/process/runner.py`, `src/main.py`, `src/ui/workers/catalog_worker.py`
- Tests: `tests/unit/test_pklz_safety.py`, `tests/unit/test_pklz_memory_coordinator.py`, `tests/unit/test_fingerprint_builder.py`, `tests/unit/test_catalog_service.py`, `tests/unit/test_local_matcher.py`, `tests/unit/test_silent_runner.py`, `tests/unit/test_database_manager.py`

## Non-Goals

- Modifying `.pklz` file format, matching algorithms, or Long Scan PCM/STFT pipelines (already shipped).
- Changing `.pklz` multi-part `.afhb` build parallelism or single-table assembly (already shipped).
- Altering UI layouts, SQLite schema versions, or user-facing strings beyond existing status feedback.

## Key Risks

- **Security bypass in custom metadata reader**: Mitigate by sharing `_ALLOWED_PICKLE_GLOBALS`, `_HASH_TABLE_ALLOWED_MODULES`, `_SafeHashTableStub`, and attribute validation with `_NumpyCoreCompatUnpickler`, never falling back on `pickle.UnpicklingError`, and mirroring all malicious-payload tests.
- **Deadlock or UI stall from cross-job coordination**: Mitigate with per-thread reentrancy, strictly off-UI-thread acquisition, and `STREAM_POLL_INTERVAL_SECONDS` polling of `cancel_event` while waiting.
- **Breaking existing test stubs or streaming callers**: Mitigate by preserving optional `cancel_event` backwards compatibility and keeping bounded diagnostic tail retention (`STREAM_MAX_RETAINED_LINES`) when streaming callbacks are attached.
