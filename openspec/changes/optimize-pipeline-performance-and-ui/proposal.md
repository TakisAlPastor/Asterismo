# Proposal

## Why

At scale, Asterismo's local scanning, `.pklz` compilation, Long Scan synthesis, and catalog/candidate indexing hit severe I/O, CPU, and UI-thread bottlenecks. Local matching reloads every 400 MB `.pklz` per `(candidate x variation x database)` (`O(C * V * D)`), subprocess `.pklz` builds do triple loads and double level-9 gzip writes, Long Scan double-resamples 44.1 kHz stereo WAVs to 11,025 Hz mono, and Catalog/Scanner views block Qt's main thread with synchronous `.pklz` unpickling and N+1 SQLite queries.

## What Changes

- **Scanner loop inversion (`LocalMatcherService`, `MultiEngineMatcherService`, `MatcherWorker`)**: Pre-extract query hashes across candidates and Long Scan variations (bounded parallelism) and iterate `.pklz` databases in the outer loop (`O(D)` loads), preserving `stop_on_first_match` early-stop semantics and eliminating per-pair `gc.collect()` stalls.
- **Fast `.pklz` compilation (`FingerprintBuilderService`, `hash_table.py`, `audfprint.py`)**: Eliminate post-write sanitize/inspect reloads, lower gzip `compresslevel` (default `2`) while keeping full `.pklz` compatibility, use uncompressed multi-part intermediates, vectorize `sum(self.counts)` via `np.sum()`, and enable parallel extraction for small batches (2–15 tracks).
- **Long Scan synthesis (`VariationSynthesizerService`, `SilentProcessRunner`)**: Synthesize directly to 11,025 Hz mono piped PCM when cloud Long Scan is disabled, with bounded parallel synthesis.
- **Non-blocking UI & batched indexing (`DatabaseCatalogView`, `ScannerView`, `CatalogService`, `CandidateReconciler`, `AudioSplitterService`, cloud adapters, `WebDirectoryCrawler`, `HarvesterService`)**: Cache catalog track names in SQLite with async `QThread` fallback, run candidate reconciliation off the main thread, replace per-row `ScannerView` match counts with one `GROUP BY` query, use `probe_durations_parallel()`, parallelize slicing, batch SQLite upserts, reuse persistent `httpx` clients (plus `deque` BFS), and honor `settings.skip_already_fingerprinted`.

## Capabilities

### New Capabilities
- `high-throughput-local-scanning`: Single-pass `.pklz` loading (`O(D)`), concurrent query hash extraction, and direct 11,025 Hz mono piped Long Scan synthesis.
- `fast-pklz-compilation-and-indexing`: Single-write `.pklz` compilation with fast gzip, uncompressed intermediates, vectorized counts, parallel small-batch/slicing/probing, batched SQLite writes, and pooled HTTP clients.
- `non-blocking-catalog-and-scanner-ui`: Cached/async catalog track inspection, background candidate reconciliation, and single-query match counts off the Qt main thread.

### Modified Capabilities
- `pklz-build-integrity-and-parity`: Single-pass sanitize/inspect during `.pklz` builds preserving zero-hash rejection, `.pklz.tmp` naming, and cross-platform filename sanitization.
- `pklz-deserialization-safety`: Magic-byte detection for raw uncompressed multi-part intermediates under allowlisted unpickling and deterministic handle closure.
- `qt-worker-and-process-lifecycle`: Multi-worker cancellation and bounded `WORKER_SHUTDOWN_TIMEOUT_MS` teardown in `DatabaseCatalogView` and `ScannerView`.
- `sqlite-integrity-and-lifecycle`: Additive `MIGRATION_V4` (`004_pklz_track_cache`) with atomic apply/rollback.

## Non-Goals

- Changing `.pklz` format incompatibly with upstream `audfprint`.
- Altering acoustic landmark matching math or scoring thresholds.
- Introducing external database servers or background daemons.
- Fixing frozen Linux `LD_LIBRARY_PATH` or zero-hash `.pklz` bugs (covered by `fix-crossplatform-pklz-and-runtime-parity`).

## Key Risks

- **Peak memory usage**: Mitigated by loading one `.pklz` at a time and keeping compact `(time, hash)` int32 arrays.
- **SQLite schema migration**: `MIGRATION_V4` (`pklz_track_cache`) requires atomic apply/rollback and V1–V3 backwards compatibility.
- **Qt cancellation & shutdown**: Parallel pools and new UI workers must preserve cooperative cancellation and `WORKER_SHUTDOWN_TIMEOUT_MS` teardown.

## Impact

- `src/core/matcher/`, `src/core/fingerprinter/`, `src/core/synthesizer/`, `src/core/harvester/`, `src/core/database/`, `src/core/process/`, `src/ui/views/`, `src/ui/workers/`, `src/ui/strings.py`, `asterismo.spec`
