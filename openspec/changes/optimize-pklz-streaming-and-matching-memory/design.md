# Design

## Context

See [proposal.md](proposal.md) for motivation, measured memory peaks (~853 MB per `.pklz` load, 96–192 MB worst-case hit pre-allocation on long tracks, and full-length `int64` column copies during approximate matching), and non-goals.

Modifying two vendored modules under `src/core/fingerprinter/audfprint/` (`hash_table.py` and `audfprint_match.py`) is strictly justified here because all three memory spikes originate directly inside those modules and affect every `.pklz` consumer (Scanner, Catalog, and Builder) identically:
- Python's `_compression.DecompressReader.readinto(b)` implements `readinto` by calling `self.read(len(byte_view))`, allocating a full 419.4 MB temporary buffer whenever `_pickle.Unpickler` reads `HashTable.table` directly from `gzip.GzipFile`.
- `HashTable.get_hits()` pre-allocates `np.zeros((nhashes * self.depth, 4), np.int32)` before shrinking with `hits.resize((nhits, 4))`.
- `Matcher._approx_match_counts()` unconditionally sorts a full copy of `hits` and copies `allids` and `alltimes` into full-length `int64` arrays.

Constraints:
- No SQLite schema changes or migrations are required.
- `src/core` remains strictly decoupled from PySide6 and UI concerns.
- No new external dependencies or PyInstaller hidden imports are introduced.
- Full on-disk `.pklz` compatibility and bit-for-bit acoustic match parity must hold across Windows, Linux, and macOS.

## Goals / Non-Goals

**Goals:**
- Eliminate the ~419 MB temporary gzip decompression buffer during `HashTable.load_pkl()` across pickle protocols 0–5 (empirically reducing Python traced peak by ~50% on protocols 3–5 via 4 MiB `readinto` slicing) while preserving `_NumpyCoreCompatUnpickler` allowlist enforcement, pre-mutation validation, and deterministic handle closure.
- Replace worst-case `(nhashes * self.depth, 4)` hit pre-allocation in `HashTable.get_hits()` with exact vectorized hit counting and single-pass contiguous slice writes.
- Eliminate full-length `int64` column copies and unnecessary `hits` sorting in `Matcher._approx_match_counts()` without mutating `hits` or risking `int32` overflow.

**Non-Goals:**
- See [proposal.md](proposal.md#non-goals) (no `.pklz` binary format changes, no Long Scan STFT/PCM changes, no multi-part `.pklz` builder refactoring, and no metadata-only catalog skipping).

## Decisions

### 1. Chunked Gzip Stream Wrapper (`_ChunkedGzipReader`) in `HashTable.load_pkl()`

**Decision:** Introduce a lightweight internal `_ChunkedGzipReader` wrapping the `gzip.open(name, 'rb')` stream inside `HashTable.load_pkl()`'s `with` block, reading in bounded slices of `PKLZ_STREAM_READ_CHUNK_BYTES` (`4 * 1024 * 1024` = 4 MiB).

- `readinto(b)`: Acquire `with memoryview(b) as view, view.cast("B") as byte_view:` and loop `n = self._stream.readinto(byte_view[offset:end])` in chunks of at most `self._chunk_size` until `offset == total` or `not n`. This handles short reads, zero-length buffers, non-byte views, and truncated streams cleanly.
- `read(size=-1)`: Fast-path `0 <= size <= self._chunk_size` directly to `self._stream.read(size)`. For larger bounded requests (e.g., pickle protocol 2 `BINSTRING`/`BINBYTES`) or unbounded reads (`size is None or size < 0`), read in `self._chunk_size` slices and join them so the underlying gzip stream is never asked for more than 4 MiB at once.
- `readline(size=-1)`: Delegate directly to `self._stream.readline(...)` as required by `_pickle.Unpickler` and protocol 0.
- **Constant placement:** Define `PKLZ_STREAM_READ_CHUNK_BYTES: int = 4 * 1024 * 1024` in `src/core/config/constants.py` and import it in `src/core/fingerprinter/audfprint/hash_table.py` inside the existing `try: from src.core.config.constants import (...) except ImportError:` fallback block so standalone/frozen `--audfprint-worker` invocations remain self-contained.
- **Scope of wrapping:** Wrap only `gzip.open(name, 'rb')`. Raw uncompressed `open(name, 'rb')` (`io.BufferedReader` over `FileIO`) already reads directly into buffers without double-buffering, and caller-supplied `file_object` streams remain untouched and unclosed (`closed == False`). Because `_ChunkedGzipReader` lives strictly inside the `with gzip.open(name, 'rb') as f:` block, handle closure remains deterministic on both success and error paths.

**Alternatives considered:**
- *Subclassing `gzip.GzipFile` or monkey-patching `_compression.DecompressReader`*: Rejected as brittle across Python standard library releases.
- *Manual `zlib.decompressobj` framing*: Rejected as unnecessary re-implementation of gzip headers, trailers, and CRC validation.
- *Calling `self._stream.read(chunk)` inside `readinto`*: Rejected because delegating to `self._stream.readinto(byte_view[offset:end])` avoids an extra 4 MiB chunk copy inside `BufferedReader` (empirically 42.1 MB vs 46.3 MB traced peak on a 32 MiB array).

### 2. Exact-Size Hit Allocation in `HashTable.get_hits()`

**Decision:** Pre-compute the exact hit count via vectorized bucket lookup before allocating `hits`, then fill rows via contiguous slice writes.

- Normalize `hashes` with `hashes_arr = np.asarray(hashes)` (zero-copy when already an `np.ndarray`, while preserving support for Python lists of `(time, hash)` tuples). Return `np.empty((0, 4), dtype=np.int32)` immediately when `hashes_arr.size == 0`.
- Compute `masked_hashes = hashes_arr[:, 1] & hashmask`, `bucket_counts = np.minimum(self.depth, self.counts[masked_hashes])`, and `total_hits = int(np.sum(bucket_counts))`. If `total_hits == 0`, return `np.empty((0, 4), dtype=np.int32)`.
- Allocate `hits = np.empty((total_hits, 4), dtype=np.int32)` once and remove `hits.resize((nhits, 4))`.
- In the fill loop, skip `nids == 0` entries and write contiguous slices `hits[nhits:end, col]` instead of `nhits + np.arange(nids)` fancy indexing (eliminating per-hash temporary index arrays).
- **NumPy 2.x (NEP 50) signed subtraction safety:** Keep unsigned shift `(tabvals >> self.maxtimebits) - 1` for column 0, and compute column 1 as `(tabvals & maxtimemask).astype(np.int32) - time_`. Since `tabvals & maxtimemask <= (1 << maxtimebits) - 1` fits safely in signed `int32`, this prevents `uint32` underflow when `time_ > (tabvals & maxtimemask)` or when `time_` is a Python `int`.

**Alternatives considered:**
- *Chunked dynamic growth with `np.vstack`*: Rejected because reallocation copies add peak overhead when exact counting is `O(nhashes)` vectorized and sub-millisecond.
- *Fully vectorized ragged gather*: Rejected due to complex variable-length index construction and temporary index arrays exceeding simple contiguous slice writes.

### 3. Zero-Copy `int32` Views, Conditional Sorting, and Per-ID Normalization in `Matcher._approx_match_counts()`

**Decision:** Operate on zero-copy `int32` column views, sort `hits` only when `self.find_time_range` is `True`, and normalize skew times per candidate ID without mutating `hits`.

- **Conditional sort:** Compute `work_hits = hits[hits[:, 3].argsort()] if self.find_time_range else hits`. When `find_time_range` is `False` (the default in `LocalMatcherService`), `np.bincount` is order-independent, so skipping the sort avoids a full duplicate copy of `hits` plus an `int64` `argsort()` index array.
- **Zero-copy views:** Replace `allids = sorted_hits[:, 0].astype(int)` and `alltimes = sorted_hits[:, 1].astype(int)` with `allids = work_hits[:, 0]` and `alltimes = work_hits[:, 1]`.
- **Non-mutating per-ID normalization:** Never mutate `hits[:, 1]` in place, since `_calculate_time_ranges()` and `match_hashes(..., hashesfor=...)` (`_unique_match_hashes()`) require unshifted skew times. For each candidate `id`, slice `id_times = alltimes[allids == id]`, skip if empty, compute `id_mintime = int(np.amin(id_times))`, and compute `shifted_times = id_times.astype(np.int64, copy=False) - id_mintime` only on the small per-ID subset before `np.bincount(shifted_times)` and `mode + id_mintime`.
- **Parity proof:** Because `id_mintime` is an actual element in `id_times` (bin count `>= 1`), `locmax` evaluates `nbr[0] == True` identically to `nbr[k] = (vec[k] >= 0) == True` under global `mintime`, and window sums/clearing below index `0` only touch leading zeros. Every mode, count, and skew offset is mathematically identical while also shrinking the temporary `bincounts` and `keep_local_maxes` (`float64`) arrays to the per-ID skew span and preventing `int32` overflow across Windows, Linux, and macOS.

### 4. Qt Worker/Threading Boundaries and PyInstaller Packaging

- **Qt & threading boundaries:** All changes reside in `src/core/fingerprinter/audfprint/` and `src/core/config/constants.py` with zero PySide6 imports. `_ChunkedGzipReader` stores only per-call local state (`_stream`, `_chunk_size`), keeping concurrent or sequential calls from `QThread` workers (`MatcherWorker`, `CatalogSyncWorker`, `FingerprintBuilderWorker`) thread-safe.
- **PyInstaller & dual-import parity:** `hash_table.py` is imported both as `src.core.fingerprinter.audfprint.hash_table` and via bare `import hash_table` inside frozen `--audfprint-worker` subprocesses. Preserving the `ImportError` constant fallback and keeping `_NumpyCoreCompatUnpickler` intact ensures `AUDFPRINT_INTEGRITY_MARKERS["hash_table.py"]` passes and frozen builds require no spec or hidden-import changes.

## Risks / Trade-offs

- **[Short reads or truncated gzip EOF inside `_ChunkedGzipReader.readinto()`]** → Loop until `offset == total` or `n == 0`, return the exact byte count read, and verify truncated/corrupted gzip streams and small patched chunk sizes across pickle protocols 0, 2, 3, 4, and 5 in unit tests.
- **[NumPy 2.x NEP 50 unsigned underflow or platform `int` width drift across Windows/Linux/macOS]** → Cast `(tabvals & maxtimemask)` to `np.int32` before subtracting query `time_`, use explicit `np.int32` / `np.int64` dtypes in `_approx_match_counts()`, and assert exact `dtype` and negative-skew parity in unit tests.
- **[Accidental in-place mutation of `hits` breaking `_calculate_time_ranges()` or `match_hashes(..., hashesfor=0)`]** → Treat `hits` strictly as read-only via column views and per-ID slices, and add explicit non-mutation, `find_time_range=True`, and `hashesfor=0` unit tests.
- **[Vendored integrity marker or standalone subprocess fallback regression]** → Keep `_NumpyCoreCompatUnpickler` intact, maintain `ImportError` fallback for `PKLZ_STREAM_READ_CHUNK_BYTES`, and verify integrity marker and bare/package dual-import tests.

## Migration Plan

No SQLite schema migration, `.pklz` file-format change, or user-facing configuration migration is required. Rollback is a clean revert of `src/core/fingerprinter/audfprint/hash_table.py`, `src/core/fingerprinter/audfprint/audfprint_match.py`, and the `PKLZ_STREAM_READ_CHUNK_BYTES` constant in `src/core/config/constants.py`.
