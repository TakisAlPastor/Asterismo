# Spec Delta

## MODIFIED Requirements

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
