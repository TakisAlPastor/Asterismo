# high-throughput-local-scanning Specification

## Purpose

Defines single-pass outer-database `.pklz` acoustic matching (`O(D)` loads), bounded concurrent query hash extraction, and direct 11,025 Hz mono local Long Scan synthesis across Windows, Linux, and macOS.

## Requirements

### Requirement: Single-Pass Outer-Database Local Matching
Local acoustic matching SHALL pre-extract compact query landmark hashes across candidate tracks and Long Scan variations using bounded parallelism and iterate target `.pklz` databases in the outer loop so each archive is loaded at most once per scan phase (`O(D)` loads), releasing memory once per database while emitting optional backwards-compatible per-stage and per-database progress updates and preserving early-stop semantics and cooperative cancellation.

#### Scenario: Multi-candidate Quick Scan loads each target database once
- **GIVEN** a batch of `C` candidate audio tracks and `D` valid `.pklz` target databases in Quick Scan mode
- **WHEN** batch local matching executes
- **THEN** each `.pklz` archive SHALL be opened and deserialized at most once across all `C` candidates, no per-pair `gc.collect()` stall SHALL occur inside the inner candidate loop, and each candidate's matches SHALL be persisted with identical scoring and dominance filtering to single-candidate matching.

#### Scenario: Long Scan and Both modes avoid redundant reloads and skip matched Quick Scan candidates
- **GIVEN** a batch of candidates scanned in `ScanMode.BOTH` with `stop_on_first_match=True` where candidate A achieves a conclusive hit during Quick Scan and candidate B does not
- **WHEN** the scan advances from Quick Scan to Long Scan
- **THEN** Long Scan SHALL NOT synthesize pitch or speed variations for candidate A, SHALL pre-extract variation hashes only for candidate B, and SHALL load each `.pklz` archive at most once across all active variations of candidate B.

#### Scenario: Early stop skips remaining variations and databases for matched candidates only
- **GIVEN** two candidates B and C in a batch scan with `stop_on_first_match=True` across databases `db1.pklz` and `db2.pklz`
- **WHEN** candidate B achieves a conclusive match (`aligned_hashes >= early_stop_threshold`) in `db1.pklz` while candidate C has no conclusive hit
- **THEN** candidate B SHALL be marked early-stopped and skipped for any remaining variations and for `db2.pklz`, while candidate C SHALL continue matching against `db2.pklz`.

#### Scenario: Corrupt or missing database is skipped without aborting the batch
- **GIVEN** a target database sequence containing a missing path, a corrupted `.pklz` file, and a valid `.pklz` file
- **WHEN** batch local matching runs across Windows, Linux, or macOS
- **THEN** the missing and corrupted databases SHALL be logged as warnings and skipped, and all candidates SHALL still match against the valid `.pklz` database.

#### Scenario: Cooperative cancellation aborts mid-extraction or between databases
- **GIVEN** an active batch local scan (multi-engine or legacy `LocalMatcherService`) with a `threading.Event` cancellation token
- **WHEN** cancellation is signaled during parallel query hash extraction or before loading the next `.pklz` database
- **THEN** pending extraction futures SHALL be cancelled without blocking on `ThreadPoolExecutor` wait, in-flight `audio_read` FFmpeg subprocesses SHALL be terminated immediately, no subsequent databases SHALL be loaded, and the scan SHALL terminate with a cancellation error.

#### Scenario: Multi-candidate legacy local scan routes through batch matching
- **GIVEN** `MatcherWorker` configured with a standalone `LocalMatcherService` and more than one candidate track
- **WHEN** the scan executes
- **THEN** it SHALL route through `LocalMatcherService.batch_match()` so each target `.pklz` archive is loaded at most once (`O(D)`), while preserving `match_single_candidate()` for single-candidate scans.

#### Scenario: Parallel hash extraction reports per-item completion on the orchestrator thread
- **GIVEN** multiple candidate audio tracks and an optional extraction progress callback
- **WHEN** parallel query hash extraction executes
- **THEN** the callback SHALL be invoked once per completed track in serialized order on the calling orchestrator thread (including the single-item fast path), and callers omitting the callback SHALL continue functioning identically.

#### Scenario: Outer-database matching emits per-database progress at O(D) boundaries only
- **GIVEN** pre-extracted query items and `D` target `.pklz` databases with optional database start and completion progress callbacks
- **WHEN** outer-database matching executes
- **THEN** progress callbacks SHALL fire strictly at database boundaries (`1..D`) without per-hash or per-track inner-loop overhead, preserving single-pass `O(D)` archive loading.

#### Scenario: Missing or corrupt database advances progress callback while skipping the unreadable archive
- **GIVEN** a target database sequence containing a missing or corrupted `.pklz` archive alongside valid archives on Windows, Linux, or macOS
- **WHEN** outer-database matching runs with progress callbacks
- **THEN** the skipped archive SHALL still report database step completion so overall progress advances cleanly without aborting the batch, while cooperative cancellation halts subsequent progress callbacks immediately.

### Requirement: Direct 11,025 Hz Mono Local Long Scan Synthesis
When cloud Long Scan is disabled, Long Scan variation synthesis SHALL render directly to 11,025 Hz mono 16-bit PCM piped in memory with bounded parallelism, normalizing input sample rate before `asetrate` so any source sample rate yields exact speed-drift percentages without temporary WAV files or secondary FFmpeg decoding, while preserving 44.1 kHz WAV synthesis when cloud Long Scan is enabled.

#### Scenario: Local-only speed drift on 48 kHz stereo input yields exact drift with zero temp WAV files
- **GIVEN** a 48 kHz stereo candidate file and a Long Scan with `allow_cloud_long_scan=False` and speed drift `+4.167%`
- **WHEN** the variation is synthesized and hashed for local matching
- **THEN** FFmpeg SHALL normalize the stream to mono 11,025 Hz before applying `asetrate` and final resampling, SHALL stream raw `s16le` PCM directly into landmark extraction without writing any `.wav` file to disk or spawning a second FFmpeg decoder, and SHALL produce landmarks matching the exact `+4.167%` drift rather than a 4x sample-rate pitch shift.

#### Scenario: Local-only semitone pitch shift outputs 11,025 Hz mono PCM
- **GIVEN** a candidate audio file and a local-only Long Scan semitone step (`+1.0` st)
- **WHEN** FFmpeg runs with `rubberband` available (or `asetrate+atempo+aresample` fallback when unavailable)
- **THEN** synthesis SHALL downmix to mono and output 11,025 Hz `s16le` PCM directly in memory without leaving temporary files on disk.

#### Scenario: Cloud-enabled Long Scan preserves 44.1 kHz WAV variation files
- **GIVEN** a Long Scan with `allow_cloud_long_scan=True` and a cloud adapter enabled
- **WHEN** variations are generated for cloud recognition
- **THEN** ephemeral 44.1 kHz WAV files SHALL still be produced and cleaned up deterministically after each variation is processed.

#### Scenario: FFmpeg failure, truncated PCM, or cancellation cleans up subprocesses cross-platform
- **GIVEN** a local-only Long Scan running FFmpeg PCM synthesis on Windows, Linux, or macOS
- **WHEN** FFmpeg produces empty or odd-byte truncated PCM, exits non-zero, times out, or cancellation is triggered
- **THEN** empty/odd-byte PCM buffers SHALL be safely truncated to even 16-bit sample boundaries (or yield an empty `(0, 2)` int32 array without raising `ValueError`), stdout and stderr SHALL be drained concurrently without pipe deadlock, subprocesses SHALL execute with platform-appropriate stealth and frozen environment sanitization (`CREATE_NO_WINDOW`/`SW_HIDE` on Windows; `LD_LIBRARY_PATH`/`DYLD_LIBRARY_PATH` sanitization on frozen Linux/macOS), be terminated promptly via the shared process runner, and raise a typed synthesis or cancellation error on failure/cancel.

### Requirement: Bounded-Memory Local Matching Allocations
Local acoustic matching against a `.pklz` hash table SHALL allocate hit matrices to the exact pre-computed hit count rather than worst-case bucket capacity and SHALL evaluate approximate time-skew alignment counts without allocating full-length `int64` copies of hit IDs or skew times, preserving identical match scores, time offsets, rank ordering, and `O(D)` outer-database loading across Windows, Linux, and macOS.

#### Scenario: Exact-size hit allocation matches worst-case pre-allocation bit-for-bit
- **GIVEN** a populated `HashTable` containing empty, partially filled, and full (at-depth or overfull) hash buckets and a query sequence of `(time, hash)` pairs (including unseen hashes, unmasked hashes above `2^hashbits`, and pairs yielding negative delta times)
- **WHEN** `HashTable.get_hits()` resolves hits for the query
- **THEN** the returned `int32` matrix SHALL be allocated directly to the exact `(total_hits, 4)` shape without pre-allocating `(nhashes * depth, 4)` memory or calling `.resize()`, and its shape, `int32` dtype, row order, and values SHALL match the reference implementation identically.

#### Scenario: Empty query or zero-hit query returns an empty hit matrix without error
- **GIVEN** a populated `HashTable` and either an empty query hash sequence (`0` hashes, as list or NumPy array) or a non-empty query whose hashes have zero stored entries in the table
- **WHEN** `HashTable.get_hits()` and `Matcher.match_hashes()` execute
- **THEN** `get_hits()` SHALL return an empty `(0, 4)` `int32` array with zero wasted capacity and `match_hashes()` SHALL return an empty `(0, 7)` `int32` result array without raising index or reduction errors.

#### Scenario: Approximate match counting avoids full-array int64 copies while preserving exact parity
- **GIVEN** a `Matcher` configured in approximate mode (`exact_count=False`) querying a `HashTable` with tracks producing positive, zero, and negative time skews (covering `find_time_range=False`, `find_time_range=True`, multiple alignments per track, and `hashesfor=0`)
- **WHEN** `Matcher.match_hashes()` executes on Windows, Linux, or macOS
- **THEN** approximate alignment counting SHALL operate on zero-copy `int32` views of hit IDs and skew times without allocating full-length `int64` copies, SHALL NOT mutate the input `hits` matrix in place, and SHALL produce identical track IDs, aligned hash counts, modal time skews, raw counts, time ranges, and unique match hashes as the reference implementation without `int32` overflow.

#### Scenario: Outer-database batch matching combines bounded gzip loading and exact-size matching
- **GIVEN** a batch of candidate tracks matched against one or more `.pklz` databases via `LocalMatcherService`
- **WHEN** local scanning loads each database at most once (`O(D)`) and evaluates candidate query hashes
- **THEN** `.pklz` decompression SHALL stream in bounded chunks, hit evaluation SHALL use exact-size allocation without full-column `int64` copies, and persisted `ScanMatchRecord` scores, time offsets, dominance filtering, and early-stop semantics SHALL remain unchanged across Windows, Linux, and macOS.
