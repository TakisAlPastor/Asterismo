# fast-pklz-compilation-and-indexing Specification

## Purpose

Defines fast single-write `.pklz` compilation, uncompressed multi-part intermediates, vectorized hash counts, parallel small-batch/slicing/probing pipelines, batched SQLite upserts, pooled HTTP clients, and harvest deduplication setting compliance.

## Requirements

### Requirement: Fast Single-Write `.pklz` Compilation and Vectorized Counts
`.pklz` compilation SHALL default to fast standard gzip compression (level 2), write ephemeral multi-part intermediates uncompressed, vectorize hash count summations via NumPy, avoid post-write `.pklz` reload/rewrite cycles by sanitizing names and emitting stats before saving, and parallelize in-process hash extraction for small batches (2–15 tracks) in deterministic order.

#### Scenario: Final `.pklz` archive uses fast standard gzip compatible with upstream audfprint
- **GIVEN** a batch of valid audio files compiled in-process or via subprocess
- **WHEN** the final `.pklz` database is saved
- **THEN** the file SHALL be a valid gzip-compressed pickle written at fast compression level (`2`), SHALL be readable by standard `gzip.open()` and upstream `audfprint`, and hash count summaries SHALL use vectorized `np.sum()` rather than Python `sum()`.

#### Scenario: Multi-part subprocess build uses uncompressed intermediates, cancellable merge, and zero post-write reloads
- **GIVEN** a batch large enough for multi-part subprocess compilation (`parts > 1`)
- **WHEN** `build_batch_subprocess()` and `build_batches()` execute on Windows, Linux, or macOS
- **THEN** part workers SHALL write uncompressed intermediate pickles (`--compress-level 0`), `newmerge` SHALL run with cooperative `cancel_event` support, sanitize track names (`--basename-only`), save the final `.pklz` once at compression level `2`, emit structured inspection metadata, clean up all intermediate part files in `finally`, and `build_batches()` SHALL register the catalog entry (including cached track names) without reloading the written `.pklz` from disk.

#### Scenario: Small in-process batch extracts hashes concurrently in deterministic order
- **GIVEN** a batch of 2 to 15 audio files (including an unreadable file) with `worker_count > 1`
- **WHEN** `build_batch_inprocess()` runs
- **THEN** audio decoding and landmark extraction SHALL execute concurrently across bounded worker threads using isolated analyzer instances, valid tracks SHALL be stored into the hash table sequentially in deterministic input order with bare filenames, unreadable files SHALL be excluded from `ht.names` and returned in `unreadable_files`, and cancellation SHALL abort pending work without leaving `.pklz.tmp` behind.

#### Scenario: Fallback single-load inspection when structured metadata is absent
- **GIVEN** a subprocess build whose stdout omits the structured stats marker
- **WHEN** `build_batch_subprocess()` completes
- **THEN** it SHALL perform at most a single load to sanitize names if needed and inspect statistics, still rejecting zero-hash outputs with `FingerprintBuilderError`.

### Requirement: Parallel Audio Slicing and Candidate Probing
Directory audio splitting SHALL slice multiple long audio files concurrently within the configured worker bound while preserving deterministic output ordering and per-file rollback, and explicit candidate ingestion SHALL probe uncached audio durations in parallel.

#### Scenario: Multiple long audio files split concurrently with deterministic ordering
- **GIVEN** a folder containing multiple audio files exceeding `threshold_seconds` and `worker_count > 1`
- **WHEN** `AudioSplitterService.process_directory()` runs
- **THEN** long files SHALL be sliced concurrently up to `worker_count`, `resulting_files` SHALL remain deterministically ordered matching sorted input order, and if any segment of one file fails, that file's partial pieces SHALL be rolled back while preserving its original file and without corrupting sibling files.

#### Scenario: Cancellation during parallel splitting rolls back in-progress pieces without blocking pool wait
- **GIVEN** an active parallel `process_directory()` or `probe_durations_parallel()` run with a `threading.Event` cancel token
- **WHEN** cancellation is signaled mid-split or mid-probe
- **THEN** pending futures SHALL be cancelled without blocking on `ThreadPoolExecutor` wait, active subprocesses SHALL terminate cleanly across Windows, Linux, and macOS, partial piece files SHALL be removed, and `AudioSplitterCancelledError` SHALL be raised.

#### Scenario: Candidate reconciliation probes uncached durations in parallel
- **GIVEN** arbitrary audio files or folders containing multiple newly discovered audio files without stored durations and `probe_durations=True`
- **WHEN** `CandidateReconciler.ingest_paths()` runs
- **THEN** existing candidate records SHALL be preloaded in a single query and all files needing duration probing SHALL be probed concurrently via `probe_durations_parallel()` rather than sequentially per file.

### Requirement: Batched SQLite Upserts, Pooled HTTP Clients, and Harvest Deduplication Toggle
Harvester discovery and explicit candidate ingestion SHALL batch SQLite upserts inside single transactions, HTTP adapters and web directory crawling SHALL reuse persistent `httpx` clients (with `collections.deque` BFS), and harvester queue execution SHALL honor `settings.skip_already_fingerprinted`.

#### Scenario: Discovery and candidate reconciliation batch upserts in a single transaction
- **GIVEN** a playlist, web directory, or added audio folder with hundreds of items
- **WHEN** `HarvesterService._discover_items()` or `CandidateReconciler.ingest_paths()` persists discovered records
- **THEN** upserts SHALL execute inside a single `DatabaseManager.transaction()` rather than committing per row, rolling back atomically on SQLite error.

#### Scenario: Cloud adapters and web crawler reuse persistent HTTP clients and recreate cleanly after close
- **GIVEN** `AcoustIDAdapter`, `AudioTagAdapter`, or `WebDirectoryCrawler` executing multiple requests or consecutive runs/scans
- **WHEN** no external `http_client` was injected
- **THEN** each service SHALL lazily reuse an internal persistent `httpx` client across requests, close and reset it in `aclose()`/`close()` (including in `HarvesterService.run_queue()`'s `finally:`), transparently recreate a fresh client on subsequent runs without raising closed-client errors, `WebDirectoryCrawler.crawl()` SHALL use `collections.deque.popleft()` for O(1) BFS, and when an external `http_client` IS injected it SHALL NOT be closed by `aclose()`/`close()`.

#### Scenario: Harvester honors skip_already_fingerprinted setting
- **GIVEN** a harvest task whose discovered items include tracks already marked `FINGERPRINTED` in SQLite
- **WHEN** `HarvesterService.run_queue()` runs with `settings.skip_already_fingerprinted = False` vs `True`
- **THEN** when `True`, already-fingerprinted items SHALL be skipped; when `False`, all discovered items SHALL be downloaded and re-fingerprinted.
