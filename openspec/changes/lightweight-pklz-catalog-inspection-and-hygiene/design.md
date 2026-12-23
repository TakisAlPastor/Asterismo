# Design

## Context

See [proposal.md](proposal.md) for motivation and scope. Following the archived memory-optimization changes (`optimize-pklz-streaming-and-matching-memory`, `stream-long-scan-variations-and-compact-stft`, and `optimize-pklz-builder-memory-footprint`), full `.pklz` loads already stream through `_ChunkedGzipReader` and `_NumpyCoreCompatUnpickler` with `_SafeHashTableStub`, multi-part compilation uses compact `.afhb` extraction followed by single-table `assemble`, and `CatalogService` caches track names in SQLite V4 (`pklz_track_cache`) alongside V5 multi-source libraries (`library_sources`).

However, four memory hazards remain:
1. `FingerprintBuilderService.inspect_pklz()` and `CatalogService.get_database_track_names()` still instantiate full `HashTable` objects (419.4 MB `table` array) solely to read ~4 MB of metadata.
2. Concurrent heavy full-table operations across `LocalMatcherService` (Scanner), `FingerprintBuilderService` (Harvester/Builder), and full-load fallbacks can overlap two ~424 MB tables in RAM.
3. `DatabaseManager._create_connection()` sets `PRAGMA cache_size = -64000` (64 MB per thread).
4. `SilentProcessRunner.run_streaming()` accumulates unbounded `stdout_lines` and `stderr_chunks` lists even when `on_stdout_line` consumes output live.

Constraints:
- Maintain cross-platform parity across Windows, Linux, and macOS (handle closure, paths, subprocesses, PyInstaller frozen runtime).
- Keep `src/core` strictly decoupled from PySide6 and UI concerns.
- Keep modifications to vendored `src/core/fingerprinter/audfprint/hash_table.py` minimal, self-contained (preserving standalone `ImportError` fallback constants), and preserve `AUDFPRINT_INTEGRITY_MARKERS["hash_table.py"]` (`_NumpyCoreCompatUnpickler`).

## Goals / Non-Goals

**Goals:**
- Parse `.pklz` metadata (`names`, `counts`, `hashesperid`, `hashbits`, `depth`, `maxtimebits`, `ht_version`, `params`) in ~5–15 MB peak RAM by skipping the 419 MB `table` payload across pickle protocols 2–5 while enforcing identical allowlist security and validation.
- Serialize concurrent heavy full-table `.pklz` operations across core services via a pure-core, reentrant, cancellable coordinator injected in `src/main.py` without changing `MainWindow` signatures or blocking the Qt main thread.
- Bound `SilentProcessRunner.run_streaming()` retained stdout/stderr buffers via fixed-size tail deques when streaming callbacks are provided.
- Reduce per-connection SQLite `PRAGMA cache_size` to `-16000` (16 MB).

**Non-Goals:**
- Changing `.pklz` on-disk pickle format, matching algorithms, or multi-part `.afhb` extraction/assembly parallelism.
- Introducing new SQLite schema migrations or altering UI layouts/strings.
- Adding third-party dependencies.

## Decisions

### 1. Streaming `table`-Skipping Metadata Reader via Stdlib `pickle._Unpickler`

**Decision:** Implement `HashTableMetadata`, `_SkippedTableBuffer`, `_SkippedTableArray`, `_MetadataFallbackRequired`, `_MetadataOnlyUnpickler(pickle._Unpickler)`, and `load_pkl_metadata(name, file_object=None)` inside `src/core/fingerprinter/audfprint/hash_table.py`.

**Rationale & Alternatives Considered:**
- *Alternative A: Subclass C `_pickle.Unpickler` (`pickle.Unpickler`).* Rejected because C `_pickle` allocates the full 419 MB `BYTEARRAY8` / `BINBYTES8` / `BINBYTES` / `BINUNICODE` buffer in C before invoking Python hooks (`find_class` or `__setstate__`).
- *Alternative B: Custom hand-rolled pickle opcode parser.* Rejected because re-implementing pickle opcodes (`MEMOIZE`, `BINPUT`, `BINGET`, `FRAME`, `SETITEMS`, `BUILD`, protocols 0–5) risks subtle parsing bugs and security regressions.
- *Chosen approach:* Python 3.12's pure-Python `pickle._Unpickler` exposes `dispatch`, `self.stack`, `self.metastack`, `self._unframer`, and `find_class`, allowing targeted interception of only the `table` array buffer while delegating all other opcodes to stdlib.

**Exact Skip & Reconstruction Mechanics:**
- **Skip predicate (`_is_reading_table_buffer`)**: Only skip raw payload opcodes (`BYTEARRAY8`, `BINBYTES8`, `BINBYTES`, `SHORT_BINBYTES`, `BINSTRING`, `SHORT_BINSTRING`, `BINUNICODE`, `BINUNICODE8`) when BOTH:
  1. `metastack` confirms we are directly populating the root `HashTable.__dict__["table"]` entry (`metastack[0]` starts with `[HashTable, dict]` and the active dict key at that level is `"table"`, never inside nested dicts like `params = {"table": "..."}`).
  2. Stack context matches either:
     - **Protocol 5 (`_frombuffer`)**: `len(self.stack) == 0` immediately inside the argument tuple of the `_frombuffer` wrapper, OR
     - **Protocols 2–4 (`ndarray._reconstruct` + `BUILD`)**: `self.stack` holds the 4-element `ndarray.__setstate__` prefix `(int, tuple, np.dtype, bool)` (Protocols 3–4), or `metastack[-1]` ends with that prefix followed by the `_codecs.encode` wrapper and `len(self.stack) == 0` (Protocol 2).
- **Chunked draining**: When skipping `n` bytes, check `n > sys.maxsize` (raising `pickle.UnpicklingError`), then loop `self.read(min(remaining, PKLZ_STREAM_READ_CHUNK_BYTES))` discarding each chunk immediately and raising `EOFError` on premature EOF. Push `_SkippedTableBuffer(nbytes=n)` onto the stack.
- **Oversized `FRAME` guard**: Override `load_frame` so if a protocol 4/5 `FRAME` header declares `frame_size > PKLZ_STREAM_READ_CHUNK_BYTES`, the reader validates any exhausted prior frame and skips `self._unframer.load_frame(frame_size)` (in PEP 3154, `FRAME` is a read-ahead buffering hint; opcodes stream identically without buffering the full frame).
- **Array reconstruction interceptors**:
  - Metadata-only `_frombuffer` wrapper: returns `_SkippedTableArray(shape, dtype, nbytes)` if argument 0 is `_SkippedTableBuffer`; otherwise delegates to real `np._core.numeric._frombuffer` (or `numpy.core.numeric._frombuffer`).
  - Metadata-only `_codecs.encode` wrapper: passes `_SkippedTableBuffer` through unchanged; otherwise delegates to real `_codecs.encode`.
  - Overridden `load_build`: if `isinstance(inst, np.ndarray)` and `state` is a 5-tuple with `isinstance(state[4], _SkippedTableBuffer)`, replaces `stack[-1]` with `_SkippedTableArray(shape=state[1], dtype=state[2], nbytes=state[4].nbytes)` without invoking `ndarray.__setstate__`.
- **Security & fallback boundary**:
  - `_MetadataOnlyUnpickler.find_class` enforces the exact same `_HASH_TABLE_ALLOWED_MODULES`, `_ALLOWED_PICKLE_GLOBALS`, `_rewrite_numpy_core_module()`, and `_SafeHashTableStub` rules as `_NumpyCoreCompatUnpickler`.
  - `_validate_unpickled_hash_table(temp, allow_skipped_table=True)` validates root type, all `_REQUIRED_HASH_TABLE_ATTRS` (verifying `table` is present as `_SkippedTableArray` or `np.ndarray`), `maxtimebits`/`maxtime`, non-bool `int` `ht_version >= HT_OLD_COMPAT_VERSION`, and `dict` `params`.
  - Security and stream errors (`pickle.UnpicklingError`, `ValueError`, `EOFError`, `OSError`, `gzip.BadGzipFile`) propagate directly and **never** trigger fallback.
  - Only internal `_MetadataFallbackRequired` (e.g., if a `_SkippedTableBuffer` or `_SkippedTableArray` leaks into a non-`table` field via memo reuse) or `.mat` files fall back to allowlisted `HashTable.load()` under `PklzMemoryCoordinator`.
- **Handle closure & gzip trailer**: Path-based gzip reads wrap `gzip.open()` in `_ChunkedGzipReader` inside a `with` block and execute `chunked.read(1)` after `.load()` to trigger CRC32/ISIZE verification. Uncompressed pickles use raw `open()` inside `with`. Caller-supplied `file_object` streams are never closed (`file_object is not None` check preserves falsy streams).

### 2. Cross-Service Heavy `.pklz` Load Coordination (`PklzMemoryCoordinator`)

**Decision:** Add `src/core/fingerprinter/memory_coordinator.py` providing `PklzMemoryCoordinator`, `HeavyLoadCancelledError`, and `get_default_pklz_memory_coordinator()`.

**Rationale & Alternatives Considered:**
- *Alternative A: Global `threading.Lock` inside `hash_table.py`.* Rejected because `threading.Lock.acquire()` cannot cooperatively poll `cancel_event`, risks self-deadlock on reentrant calls, and couples vendored `hash_table.py` to application cancellation semantics.
- *Alternative B: Qt `QMutex` in UI workers.* Rejected because it violates `src/core` PySide6 decoupling and misses direct core-service callers.
- *Chosen approach:* Pure-Python `threading.Condition` + per-thread `threading.local` hold depth (reentrant for the owning thread, mutually exclusive across distinct threads up to `max_concurrent=1`). `acquire_heavy_load(cancel_event=None, owner="", timeout=None)` checks `cancel_event.is_set()` before waiting, polls with `Condition.wait(timeout=STREAM_POLL_INTERVAL_SECONDS)` (~50 ms), raises `HeavyLoadCancelledError` on cancellation, and decrements/notifies in `finally`.

**Service Wiring & Lock Scope:**
- `LocalMatcherService`, `FingerprintBuilderService`, and `CatalogService` accept optional `memory_coordinator: PklzMemoryCoordinator | None = None` (defaulting to `get_default_pklz_memory_coordinator()`; `CatalogService` inherits `builder.memory_coordinator` when a builder is supplied).
- `src/main.py:_bootstrap_with_resources()` creates a single `PklzMemoryCoordinator()` and injects it into `builder_service`, `catalog_service`, and `matcher_service` with zero changes to `MainWindow`.
- Lock scopes cover only ~424 MB full-table windows:
  - `LocalMatcherService.match_hashes_against_database()` (with optional `cancel_event: threading.Event | None = None`) and `match_batch_against_databases()`: wrap each single-DB `HashTable` load + match + `del ht` block (excluding query hash extraction and Long Scan PCM synthesis).
  - `FingerprintBuilderService.build_batch_inprocess()`: wrap `HashTable` allocation + store + save (after parallel extraction finishes when `worker_count > 1`).
  - `FingerprintBuilderService._build_batch_subprocess_with_stats()`: wrap `audfprint new` (`parts <= 1`), `audfprint assemble` (`parts > 1`), and `_sanitize_and_inspect_hashtable()` fallback — explicitly **not** multi-part `extract` workers.
  - `FingerprintBuilderService.inspect_pklz()` and `CatalogService.get_database_track_names()`: normal lightweight path acquires **no** heavy slot; fallback full-table loads acquire the slot honoring `cancel_event`.
- Each service translates `HeavyLoadCancelledError` to its domain cancellation error (`LocalMatcherCancelledError`, `FingerprintBuilderCancelledError`, `CatalogServiceCancelledError`).
- **Backwards-compatible `cancel_event` forwarding**: Existing UI/worker tests stub `inspect_pklz(path, compute_sha256=True)` and `get_database_track_names(path)` without a `cancel_event` parameter. A small signature-aware forwarding helper in `CatalogService` and `CatalogTrackLoaderWorker` inspects the target callable (or `MagicMock.side_effect`) and passes `cancel_event` only when accepted, avoiding `TypeError` regressions in existing mocks/stubs.

### 3. SQLite Per-Connection Cache Budget

**Decision:** Lower `SQLITE_CACHE_SIZE_KB` from `-64000` (64 MB) to `-16000` (16 MB) in `src/core/config/constants.py`.

**Rationale:** Asterismo's SQLite state store holds lightweight metadata tables (catalog rows, track names, candidates, matches, settings). A 16 MB per-connection cache ceiling is still far larger than typical DB size while cutting per-worker-thread retention by 4x.

### 4. Bounded Diagnostic Tail Buffers in `SilentProcessRunner.run_streaming()`

**Decision:** Add `STREAM_MAX_RETAINED_LINES: int = 200` in `src/core/config/constants.py` and an optional `max_retained_lines: int | None = None` parameter to `SilentProcessRunner.run_streaming()`.

**Rationale & Behavior:**
- If `max_retained_lines is not None and max_retained_lines < 0`, raise `ValueError` before spawning a subprocess.
- Effective stdout cap: `max_retained_lines` if explicitly provided, else `STREAM_MAX_RETAINED_LINES` when `on_stdout_line is not None`, else `None` (unbounded, preserving full backwards compatibility for non-callback callers).
- When bounded: stdout uses `collections.deque(maxlen=effective_stdout_limit)` (or skips appending when `0`), while `on_stdout_line` still receives every line in order. Stderr uses `collections.deque(maxlen=max(effective_stdout_limit, STREAM_MAX_RETAINED_LINES))` so failure diagnostics (`res.stderr or res.stdout`) retain recent error context even when `max_retained_lines=0`.
- `stdout_queue` remains unbounded so `_drain_stdout` can never block on `put()` during cancellation or process teardown.

## Qt Worker/Threading & PyInstaller Packaging Impact

- **Qt threading boundaries**: `PklzMemoryCoordinator` lives purely in `src/core` and is acquired strictly on background `QThread` workers (`MatcherWorker`, `HarvesterWorker`, `CatalogSyncWorker`, `CatalogCopyWorker`, `CatalogTrackLoaderWorker`). The Qt main thread never calls `acquire_heavy_load()`. Window close or user Stop sets `cancel_event`, waking any waiting worker within ~50 ms (well inside `WORKER_SHUTDOWN_TIMEOUT_MS = 5000`).
- **PyInstaller frozen runtime**: Zero new external packages are introduced (`pickle`, `collections.deque`, `threading`, `inspect` are Python stdlib). `src/core/fingerprinter/memory_coordinator.py` is imported directly by core services and traced automatically by PyInstaller. `hash_table.py` retains its `try/except ImportError` fallback constants and `_NumpyCoreCompatUnpickler` symbol required by `AUDFPRINT_INTEGRITY_MARKERS["hash_table.py"]`.

## Migration Plan

- **SQLite schema**: No schema migration (`ALL_MIGRATIONS` remains at V5). `PRAGMA cache_size = -16000` is applied dynamically per new connection, is 100% backwards-compatible with existing SQLite files, and rolls back cleanly by reverting `SQLITE_CACHE_SIZE_KB`.
- **`.pklz` format**: Unchanged; existing and newly compiled `.pklz` archives remain fully compatible.
- **Rollback**: All changes are strictly in-process and reversible without data migration.

## Risks / Trade-offs

- **[Risk] Pure-Python `pickle._Unpickler` CPU overhead on metadata payloads** → Mitigation: Only small metadata objects (`counts` 4 MB, `names`, `params`) are decoded in Python while the 419 MB `table` is drained in large C-level `gzip` chunks; net latency improves dramatically because 419 MB allocation and page-faulting are eliminated.
- **[Risk] Reliance on stdlib `pickle._Unpickler` internals across Python versions** → Mitigation: Project pins `MIN_PYTHON_VERSION = (3, 12)`, cross-protocol tests cover protocols 0, 2, 3, 4, and 5, and any unexpected non-security layout mismatch falls back safely to allowlisted `HashTable.load_pkl()`.
- **[Risk] Waiting worker pauses briefly while another heavy `.pklz` job holds the coordinator** → Mitigation: Lightweight catalog inspection and multi-part `extract` bypass the coordinator entirely, heavy single-DB matcher scopes release between databases, and `cancel_event` aborts waits within ~50 ms.
