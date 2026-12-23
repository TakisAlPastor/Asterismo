# Design

## Context

See [proposal.md](proposal.md) for motivation, peak RAM figures (1.3–1.9 GB during multi-part `.pklz` compilation and ~1.27 GB during `newmerge`), and non-goals.

Empirical profiling in this runtime established two facts that directly shape the architecture:
- **Threads do not accelerate landmark extraction**: Running `find_peaks()` + `peaks2landmarks()` + deduplication across 8 synthetic 30-second tracks took `0.833s` sequentially vs `0.890s` with 4 Python threads (`0.94x` speedup) because `_decaying_threshold_fwd_prune`, `_decaying_threshold_bwd_prune_peaks`, and `peaks2landmarks` are GIL-bound Python loops. Multi-process extraction is therefore required to retain multi-core CPU throughput on large batches (`>= 16` tracks).
- **Raw extracted hashes are ~30x smaller than sparse `HashTable` arrays, and `ht.store()` is fast**: Each track produces ~16–75 KB of `(time, hash)` `int32` pairs (~40–75 MB for a full 1,000-track batch) versus 424 MB per `HashTable` (1.7 GB across 4 concurrent `audfprint new` workers plus 1.7 GB of uncompressed temp pickles). Inserting 100 tracks (~1,964 hashes each) into a single `HashTable` takes `0.901s` (~9 ms/track).

Modifying vendored `src/core/fingerprinter/audfprint/audfprint.py` is strictly justified here for two reasons:
1. The 3-table merge peak (~1.27 GB) originates directly in `audfprint.py:do_cmd()` (`merge`/`newmerge`), where Python evaluates `hash_table.HashTable(filename)` before unbinding the previous loop iteration's `hash_tab2`.
2. Implementing compact hash-bundle `extract` and `assemble` subcommands inside `audfprint.py` (using only stdlib `struct`, `heapq`, `contextlib`, and `numpy`, with zero mandatory `src.*` imports) preserves the unified `build_audfprint_command()` interface across source mode (`python -u .../audfprint.py`) and frozen PyInstaller mode (`Asterismo --audfprint-worker`) with zero changes to `src/main.py` or `asterismo.spec`.

Constraints:
- No SQLite schema changes or migrations are required.
- `src/core` remains strictly decoupled from PySide6 and UI concerns.
- No new third-party dependencies are added.
- Full cross-platform parity across Windows, Linux, and macOS (including frozen PyInstaller builds and deterministic file handle closure before unlinking on Windows) must be preserved.

## Goals / Non-Goals

**Goals:**
- Bound peak RAM during multi-worker `.pklz` compilation from 1.3–1.9 GB down to ~450–500 MB (at most one 424 MB `HashTable` alive in an isolated subprocess, zero `HashTable`s in extraction workers, and zero `HashTable`s in the main GUI process for large batches).
- Cut temporary disk footprint for multi-worker builds from ~1.7 GB (4 uncompressed 424 MB pickles) to ~40–75 MB (compact non-pickle binary hash bundles).
- Bound CLI `merge`/`newmerge` to at most two live `HashTable` instances (~848 MB instead of ~1.27 GB).
- Eliminate `HashTable` + parallel STFT memory overlap in `build_batch_inprocess()` and avoid allocating a 424 MB `HashTable` when all tracks in a parallel batch fail to decode.
- Preserve exact deterministic input track ordering, basename sanitization, fast gzip level 2, cooperative cancellation, and zero post-write `.pklz` reloads.

**Non-Goals:**
- See [proposal.md](proposal.md#non-goals) (no `.pklz` format or matching changes, no audio splitting changes, and no catalog metadata inspection changes).

## Decisions

### 1. Deterministic `hash_tab2` Release in `audfprint.py` (`merge` / `newmerge`)

**Decision:** Wrap the per-iteration merge body in `do_cmd()` (`cmd in ('merge', 'newmerge')`) with `try ... finally: del hash_tab2`.

- Python evaluates the right-hand side of `hash_tab2 = hash_table.HashTable(filename)` before rebinding `hash_tab2`, so without an explicit `del`, the previous part table remains live while the next part is unpickled (3 full 424 MB tables simultaneously).
- Placing `del hash_tab2` in `finally:` guarantees the previous part's 419 MB `table` and 4 MB `counts` arrays are released immediately before the next iteration loads—and even if a `samplerate` assertion or `merge()` call raises—bounding peak merge memory to at most 2 tables (`hash_tab` + current `hash_tab2`).

### 2. Deferred `HashTable` Allocation and Intermediate Release in `build_batch_inprocess()` and `build_batches()`

**Decision:** Move `HashTable` instantiation in `FingerprintBuilderService.build_batch_inprocess()` inside each execution branch so the parallel branch (`worker_count > 1 and total_files >= 2`) allocates `HashTable` only after extraction succeeds, clears each intermediate hash array immediately after `ht.store()`, and skips `HashTable` allocation entirely if zero valid hashes were extracted. Release `in_memory_ht = None` in `build_batches()` immediately after `inspect_hashtable()`.

- **Parallel branch (`worker_count > 1 and total_files >= 2`):**
  1. Execute `ThreadPoolExecutor` extraction and `pool.shutdown(wait=True)` first (zero `HashTable` allocated while parallel STFT/FFmpeg peaks occur).
  2. Check `cancel_event`.
  3. Check whether any entry in `extracted` has `hashes is not None and len(hashes) > 0`. If none, populate `unreadable` with all `audio_files`, release `extracted`, and raise `FingerprintBuilderError` without ever instantiating `HashTable`.
  4. Allocate `ht = hash_table.HashTable(hashbits=hashbits, depth=bucketsize, maxtime=maxtime)` and set `ht.params["samplerate"] = sample_rate`.
  5. Iterate `for idx, file_path in enumerate(audio_files):`, grab `hashes = extracted[idx]`, immediately clear `extracted[idx] = None`, check `cancel_event`, and either append `file_path` to `unreadable` or call `ht.store(file_path.name, hashes)` followed by `del hashes`.
  6. Execute `del extracted` before `ht.save(str(tmp_pklz))` so zero intermediate hash arrays coexist with gzip serialization.
- **Sequential branch (`worker_count <= 1 or total_files < 2`):**
  - Keep allocating `ht` inside the `else:` branch and streaming tracks via `analyzer.ingest(ht, file_str)`. This prevents buffering all hashes in memory if a caller invokes `build_batch_inprocess(..., worker_count=1)` on a large track list, and preserves compatibility with existing unit tests that patch `Analyzer.ingest`.
- **Catalog handoff in `build_batches()`:**
  - After `stats = self.inspect_hashtable(in_memory_ht, final_path, compute_sha256=True)`, set `in_memory_ht = None` before calling `self.register_in_catalog(...)` and `on_batch_built(batch_result)` so the 424 MB table is freed before SQLite/UI callbacks run.

### 3. Compact Non-Pickle Binary Hash Bundles (`.afhb`) and `extract` / `assemble` CLI Commands

**Decision:** Add a self-contained, bounds-checked, non-pickle binary hash-bundle codec and two single-process CLI commands (`extract` and `assemble`) to `src/core/fingerprinter/audfprint/audfprint.py`.

- **Binary format (`.afhb` — Asterismo Fingerprint Hash Bundle):**
  - Local named constants in `audfprint.py` (no mandatory `src.*` imports):
    - `_HASH_BUNDLE_MAGIC = b"AFHB0001"` (8 bytes)
    - `_HASH_BUNDLE_RECORD_STRUCT = struct.Struct("<III")` (12 bytes: `track_idx`, `name_len`, `num_hashes`)
    - `_HASH_PAIR_DTYPE = np.dtype("<i4")` (little-endian `int32`)
    - `_HASH_PAIR_BYTES = 8` (2 x 4-byte `int32` per `(time, hash)` pair)
    - `_MAX_BUNDLE_NAME_BYTES = 65536`
  - Layout: 8-byte magic header followed by 0 or more records:
    - `track_idx: uint32` (`index_offset + local_idx * index_stride`), `name_len: uint32`, `num_hashes: uint32`
    - `name_bytes: bytes[name_len]` (UTF-8)
    - `hash_bytes: bytes[num_hashes * 8]` (`np.ascontiguousarray(hashes, dtype="<i4").tobytes()`, shape `(num_hashes, 2)`)
  - **Defensive streaming reader:**
    - Uses zero `pickle` (immune to arbitrary code execution).
    - Checks `magic == _HASH_BUNDLE_MAGIC`; raises `ValueError` on mismatch.
    - Computes `file_size = os.fstat(f.fileno()).st_size`; before reading each record's payload, validates `name_len <= _MAX_BUNDLE_NAME_BYTES`, `num_hashes > 0`, and `name_len + num_hashes * _HASH_PAIR_BYTES <= file_size - f.tell()`. Raises `ValueError` on truncation or oversized length without attempting unbounded allocations.
    - Returns `(track_idx, track_name, np.frombuffer(raw_hashes, dtype=_HASH_PAIR_DTYPE).reshape((num_hashes, 2)))` one record at a time.

- **CLI `USAGE` and `extract` command:**
  - Extend `USAGE` with `extract | assemble` and options `--index-offset <val> [default: 0]` and `--index-stride <val> [default: 1]`. Exclude `extract` and `assemble` from `ncores > 1` multiproc dispatch (parallelism is orchestrated externally by `FingerprintBuilderService`).
  - For `cmd == "extract"`:
    - `hash_tab = None` (0 `HashTable`s allocated); validate `--dbase` is provided and call `ensure_dir(...)`.
    - Open `dbasename` in `"wb"` mode, write `_HASH_BUNDLE_MAGIC` immediately (so an all-unreadable part still produces a valid 8-byte empty bundle).
    - For `ix, filename in enumerate(filename_iter)`:
      - Emit `time.ctime() + " ingesting #" + str(ix) + ": " + filename + " ..."` (preserving `_INGESTING_REGEX` progress parsing).
      - Call `hashes = analyzer.wavfile2hashes(filename)`. Under `-C`, unreadable files print `wavfile2peaks: Error reading ... skipping` and return `[]`.
      - If `len(hashes) > 0`, encode `track_name` (sanitizing via `_extract_crossplatform_filename` only if `--basename-only` is set) and stream record with `track_idx = index_offset + ix * index_stride`; immediately `del hashes`.
    - Guard `hashes_per_sec` with `if analyzer.soundfiletotaldur > 0.0 else 0.0` (no `ZeroDivisionError`).

- **CLI `assemble` command:**
  - `analyzer = None`; validate `--dbase` and call `ensure_dir(...)`; do NOT pre-allocate `hash_tab`.
  - Open all input bundle files inside `contextlib.ExitStack` so every handle closes deterministically on success or error (preventing Windows `WinError 32` file locks when `builder.py` unlinks part files).
  - Perform a streaming `k`-way merge using a `heapq` min-heap storing only `(track_idx, part_idx)` tuples, with active `(track_name, hashes)` held in a per-part dict (at most `effective_parts <= 4` tracks live in RAM at once, ~200 KB total; `heapq` never compares NumPy arrays).
  - **Zero-hash fast path:** If the heap is initially empty (0 valid tracks across all bundles), emit `ASTERISMO_PKLZ_STATS <json>` with `track_count=0, total_hashes=0, stored_hashes=0, track_names=[]` and return cleanly with **0 `HashTable` allocated** and without writing an empty `.pklz.tmp`.
  - **Normal path:** Allocate ONE `hash_tab = hash_table.HashTable(...)`, set `hash_tab.params["samplerate"] = int(args["--samplerate"])`, pop `(track_idx, part_idx)` in ascending order, call `hash_tab.store(track_name, hashes)`, immediately `del hashes`, and advance that part's iterator.
  - Existing `main()` save block then applies `--basename-only` via `_extract_crossplatform_filename` right before `hash_tab.save(dbasename, compresslevel=compress_level)` and prints `ASTERISMO_PKLZ_STATS <json>`. Storing full paths during `assemble` and sanitizing right before save ensures distinct input paths sharing a basename (e.g., `dir1/song.mp3` and `dir2/song.mp3`) remain distinct track IDs rather than silently colliding in `HashTable.name_to_id()`.

**Alternatives considered:**
- *Using `ThreadPoolExecutor` (`build_batch_inprocess`) for all batch sizes*: Rejected because empirical benchmarking proved 4 threads yield `0.94x` speedup due to GIL-bound peak/landmark loops.
- *Reusing upstream `audfprint precompute` (`.afpt` files)*: Rejected because `file_precompute_peaks_or_hashes()` strips directory/extension (causing collisions between `song.mp3` and `song.wav` or same-named tracks in different folders), writes 1,000 tiny files (poor NTFS/AV I/O on Windows), and uses a slow per-hash Python `struct.pack`/`struct.unpack` loop.
- *Assembling bundles in-process inside `builder.py`*: Rejected because it would allocate the 424 MB `HashTable` inside the long-lived PySide6 GUI process and prevent cooperative cancellation during `gzip`/`pickle.dump` (`ht.save()`), whereas an isolated `assemble` subprocess is cancellable within `STREAM_POLL_INTERVAL_SECONDS` (50 ms) and returns 100% of memory to the OS upon exit.

### 4. Bounded-Memory Multi-Worker Orchestration in `FingerprintBuilderService`

**Decision:** Define `PKLZ_HASH_BUNDLE_SUFFIX: str = ".afhb"` in `src/core/config/constants.py` and refactor `_build_batch_subprocess_with_stats()` (`parts > 1` branch) in `src/core/fingerprinter/builder.py` to execute parallel `extract` workers followed by a single `assemble` worker.

- **Phase 1 (Parallel Extraction):**
  - Partition `audio_files` round-robin (`audio_files[k::effective_parts]`) into `part_lists` (`{stem}.part{k+1}.txt`) for load balancing across clustered long/short tracks, targeting `part_bundles` (`{stem}.part{k+1}.afhb`).
  - Spawn `effective_parts` workers via `build_audfprint_command(["extract", "-C", "--density", str(density), "--ncores", "1", "--index-offset", str(part_idx), "--index-stride", str(effective_parts), "--dbase", str(p_bundle), "--list", str(p_lst)], audfprint_dir=audfprint_dir, unbuffered=True)`. Note `--basename-only` is omitted on `extract` and applied on `assemble`.
  - Reuse `_part_line` (`_UNREADABLE_MARKER`, `_INGESTING_REGEX`) and `cancel_event` via `self._runner.run_streaming(...)`. All extraction workers exit before Phase 2 starts.
- **Phase 2 (Single-Table Assembly):**
  - Spawn one worker via `build_audfprint_command(["assemble", "--compress-level", str(PKLZ_DEFAULT_COMPRESSLEVEL), "--basename-only", "--dbase", str(tmp_pklz), *(str(b) for b in part_bundles)], audfprint_dir=audfprint_dir, unbuffered=True)`.
  - Capture `ASTERISMO_PKLZ_STATS` via `_handle_assemble_line` with `cancel_event`.
  - On `assemble_res.is_success`: if parsed stats report `total_hashes <= 0`, pass parsed stats directly to `_finalize_tmp_pklz()` (raising the zero-hash `FingerprintBuilderError` cleanly even though `assemble` skipped writing `tmp_pklz`). Otherwise require `tmp_pklz.is_file()` and call `_finalize_tmp_pklz(parsed)` (zero post-write `.pklz` reloads when stats are present; single-load fallback when absent).
- **Cleanup (`finally:`):** Unlink all `part_lists`, `part_bundles`, and `tmp_pklz` with `missing_ok=True`.

### 5. Qt Worker/Threading Boundaries and PyInstaller Packaging

- **Qt & threading boundaries:** All changes live in `src/core/` with zero PySide6 imports. `HarvesterWorker` invokes `HarvesterService` -> `FingerprintBuilderService.build_batches()` on its background `QThread`; `progress_callback` and `on_batch_built` preserve exact signatures, thread safety, and cooperative cancellation semantics.
- **PyInstaller packaging:** `asterismo.spec` already collects all `src/core/fingerprinter/audfprint/*.py` as `datas` and lists `src.core.fingerprinter.audfprint_runtime`, `src.core.fingerprinter.builder`, and `src.core.config.constants` in `hidden_imports`. `build_audfprint_command()` emits `[sys.executable, "--audfprint-worker", "extract" | "assemble", ...]` in frozen mode with `PYTHONUNBUFFERED="1"` and no `PYTHONPATH`. `AUDFPRINT_INTEGRITY_MARKERS` remain intact. Zero changes are needed to `src/main.py` or `asterismo.spec`.

## Risks / Trade-offs

- **[Corrupt or truncated `.afhb` bundle during assembly]** → Mitigated by magic check, `_MAX_BUNDLE_NAME_BYTES`, and remaining-file-size bounds checks prior to reading (raising `ValueError` without `pickle` or large allocations), plus `finally` cleanup of all `.part*` and `.pklz.tmp` files.
- **[Windows `WinError 32` file-in-use errors when unlinking bundles]** → Mitigated by `contextlib.ExitStack` closing all bundle file handles inside `assemble` before process exit, and unlinking only after `run_streaming()` returns.
- **[Duplicate basenames from distinct source directories]** → Mitigated by omitting `--basename-only` during `extract` and applying `--basename-only` during `assemble` right before `ht.save()`, keeping distinct track IDs intact before final filename sanitization.
- **[Structured stats omitted by custom/mocked runner]** → Preserved single-load fallback via `_sanitize_and_inspect_hashtable()` inside `_finalize_tmp_pklz()`.

## Migration Plan

No SQLite schema migration, `.pklz` file-format change, or user configuration migration is required. Rollback is a clean revert of `src/core/fingerprinter/audfprint/audfprint.py`, `src/core/fingerprinter/builder.py`, and `src/core/config/constants.py`.
