# Design

## Context

See [proposal.md](proposal.md) for motivation, peak RAM figures (~650 MB to 1.4–1.9 GB during Long Scan and multi-file local scanning), and non-goals.

Modifying two vendored modules under `src/core/fingerprinter/audfprint/` (`stft.py` and `audfprint_analyze.py`) is strictly justified here because empirical profiling in this environment confirmed that the dominant per-track extraction spikes originate directly inside those modules:
- `MultiEngineMatcherService.match_candidate()` and `batch_match()` materialize all 10 variation PCM buffers in `pcm_variations` (~200 MB for a 15-minute track at 11,025 Hz mono `s16le`) and retain them in local scope throughout `match_batch_against_databases()` while 424 MB `.pklz` tables are loaded.
- `SilentProcessRunner.run_binary()` accumulates `stdout_chunks: list[bytes]` and calls `b"".join(stdout_chunks)`, peaking at 2.00x (41.98 MB on a 20 MiB stream). Naively accumulating into `bytearray` and returning `bytes(buf)` actually worsens peak to 2.12x (44.42 MB), whereas returning `bytearray` directly drops peak to 1.12x (23.58 MB, -44%).
- In NumPy 2.5.5, `np.fft.rfft(float32)` still internally upcasts to double precision and peaks at 159.07 MB on a 5-minute track (50% worse than `float64`'s 106.05 MB). Replacing it with chunked single-precision `scipy.fft.rfft(..., overwrite_x=True)` drops 5-minute `find_peaks()` peak from 119.29 MB (~358 MB for 15-min) down to ~48.21 MB (~145 MB for 15-min) for complex STFT and ~35 MB (~105 MB for 15-min) for `stft_magnitude()`, running 1.24x faster with 100.000% (19,545 / 19,545) bit-exact hash parity.
- `scipy.signal.lfilter([1, -1], [1, -HPF_POLE], s_row)` inside a Python list comprehension allocates 257 row arrays plus an `np.array` copy and promotes `float32` back to `float64` because Python float list coefficients default to `float64`.
- `Analyzer._decaying_threshold_fwd_prune()` allocates `peaks = np.zeros((srows, scols))` as 8-byte `float64` (~79.4 MB on a 15-minute track) to store binary flags instead of 1-byte `bool` (~9.9 MB).

Constraints:
- No SQLite schema changes or migrations are required.
- `src/core` remains strictly decoupled from PySide6 and UI concerns.
- No new third-party dependencies are added (`scipy>=1.14.0` and `numpy>=2.0.0` are already required in `pyproject.toml`).
- Full cross-platform parity across Windows, Linux, and macOS (including frozen PyInstaller builds and standalone `--audfprint-worker` invocations) must be preserved.

## Goals / Non-Goals

**Goals:**
- Stream Long Scan PCM synthesis into landmark hashing with a bounded in-flight window (`<= effective_workers`) and release every raw PCM buffer before outer-DB `.pklz` matching starts.
- Eliminate 2x binary-capture duplication in `SilentProcessRunner.run_binary()` and duplicate waveform copies in `LocalMatcherService.extract_hashes_from_pcm()`.
- Cut per-track STFT and peak-pruning peak RAM by ~60–71% using chunked `scipy.fft.rfft`, `stft_magnitude()`, vectorized `float32` `lfilter(..., axis=1)`, and `bool` peak matrices while preserving bit-exact landmark hash parity.

**Non-Goals:**
- See [proposal.md](proposal.md#non-goals) (no `.pklz` format/matching changes, no cloud 44.1 kHz WAV synthesis changes, no `.pklz` builder parallelism refactor, and no catalog metadata inspection changes).

## Decisions

### 1. Single-Buffer `bytearray` Capture and Zero-Copy PCM Ingestion

**Decision:** Update `BinaryProcessResult.stdout` to `bytes | bytearray` and drain `proc.stdout` directly into `stdout_buf = bytearray()` (and `proc.stderr` into `stderr_buf = bytearray()`), returning `stdout_buf` directly on normal completion; update `LocalMatcherService.extract_hashes_from_pcm()` to accept `bytes | bytearray | memoryview` using zero-copy `memoryview` slicing and in-place `float32` scaling.

- **Runner behavior (`src/core/process/runner.py`):**
  - `_drain_stdout()` appends chunks via `stdout_buf.extend(chunk)` using `BUFFER_CHUNK_SIZE_BYTES`.
  - On normal completion, `stdout_done` is set and `stdout_thread.join(timeout=1.0)` completes before returning `stdout_buf` directly (zero copy; `bytearray == bytes` remains `True` for all equality checks).
  - On cooperative cancellation, `_terminate_and_drain()` kills the subprocess and joins `stdout_thread`; if `stdout_thread.is_alive()` is still `True` after join timeout (rare edge case), return `bytes(stdout_buf)` to avoid racing with a still-running daemon reader, otherwise return `stdout_buf`.
- **Zero-copy PCM ingestion (`src/core/matcher/local_matcher.py`):**
  - Replace `even_bytes = pcm_bytes[: len(pcm_bytes) & ~1]` (which copies an entire `bytearray` on slice) with nested context managers:
    ```python
    with memoryview(pcm_bytes) as pcm_view, pcm_view[: len(pcm_view) & ~1] as even_view:
        samples = np.frombuffer(even_view, dtype="<i2").astype(np.float32)
    samples /= np.float32(32768.0)
    ```
  - Nested `memoryview` release prevents `BufferError` if callers later resize/clear a `bytearray`, and in-place `samples /= np.float32(32768.0)` eliminates a second full `float32` waveform copy (~40 MB saved on 15-min tracks) while remaining bit-exact with `astype(np.float32) / 32768.0`.

**Alternatives considered:**
- *Accumulating into `bytearray` and returning `bytes(stdout_buf)`*: Rejected because empirical `tracemalloc` measurement proved it peaks higher (44.42 MB) than the existing `list[bytes]` + `b"".join()` (41.98 MB) on 20 MiB.
- *Streaming PCM chunks directly into incremental STFT*: Rejected because `stft.stft()` requires `np.pad(..., mode='reflect')` and `Analyzer.find_peaks()` requires global `np.max(sgram)` and `np.mean(sgram)` over the full track.

### 2. Bounded-Window Streaming PCM Synthesis and Immediate Disposal

**Decision:** Introduce `VariationSynthesizerService.iter_variations_pcm_parallel(...) -> Iterator[tuple[bytes | bytearray, str]]` with a bounded submission window (`len(pending) + len(ready) < effective_workers`), delegate `synthesize_variations_pcm_parallel()` to `list(self.iter_variations_pcm_parallel(...))`, and stream variations directly into `extract_hashes_from_pcm()` in `MultiEngineMatcherService`.

- **Backpressure and deterministic order (`src/core/synthesizer/variation_synthesizer.py`):**
  - Maintain `pending: dict[Future[tuple[bytes | bytearray, str]], int]` and `ready: dict[int, tuple[bytes | bytearray, str]]`, with `next_submit_idx = 0` and `next_yield_idx = 0`.
  - Submit new variation specs only while `next_submit_idx < len(specs)` and `len(pending) + len(ready) < effective_workers`. Even when out-of-order completions occur, total live PCM buffers (in-flight + buffered + active in consumer) remain bounded to `<= effective_workers` instead of all 10.
  - Yield directly via `yield ready.pop(next_yield_idx)` without binding a local variable in the generator frame so freeing `pcm_bytes` in the consumer immediately drops its refcount to zero before the generator even resumes.
  - In `finally:`, always clear `ready` and call `pool.shutdown(wait=True)` when cleanly exhausted (`next_yield_idx == len(specs)` and not `pending`), or `pool.shutdown(wait=False, cancel_futures=True)` on cancellation, worker error, or early consumer `break`/`.close()`.
- **Immediate disposal in orchestrator (`src/core/matcher/multi_matcher.py`):**
  - In both `match_candidate()` and `batch_match()`, iterate `iter_variations_pcm_parallel(...)` inside a `try ... finally` block that deterministically calls `close()` if callable on the stream (safe for both real generators and `list`/`iter` test mocks).
  - Immediately after `var_hashes = self._local_matcher.extract_hashes_from_pcm(pcm_bytes)`, execute `del pcm_bytes` and unbind the stream reference before invoking `match_batch_against_databases()`, ensuring 0 bytes of raw PCM coexist with `.pklz` table loads.
  - Existing `on_variation_started` order and `ScanProgressTracker` monotonic budgets remain identical, with real-time per-variation progress updates arriving as each variation completes rather than bursting at the end of synthesis.

**Alternatives considered:**
- *Completion-order yielding with deferred `BatchQueryItem` sorting*: Rejected because bounded-window deterministic yielding already caps live PCM to `<= effective_workers`, preserves deterministic `on_variation_started` ordering, and avoids an extra reordering layer.
- *Running `extract_hashes_from_pcm()` inside synthesizer worker threads*: Rejected because 4 concurrent STFTs would multiply peak STFT RAM by 4x and complicate orchestrator-thread progress serialization.

### 3. Chunked Single-Precision STFT (`scipy.fft.rfft`), Vectorized `float32` HPF, and `bool` Peak Matrix

**Decision:** Update `src/core/fingerprinter/audfprint/stft.py` to use chunked single-precision `scipy.fft.rfft` (plus a dedicated `stft_magnitude()` helper) and update `src/core/fingerprinter/audfprint/audfprint_analyze.py` to execute spectrogram normalization and vectorized `lfilter(..., axis=1)` in `float32` with a `bool` `peaks` matrix.

- **Chunked single-precision STFT (`src/core/fingerprinter/audfprint/stft.py`):**
  - Define `_DEFAULT_STFT_CHUNK_FRAMES = 2048` locally (zero `src.*` imports so standalone `--audfprint-worker` stays self-contained).
  - In `stft(signal, n_fft, hop_length=None, window=None)`: normalize `signal = np.asarray(signal)`, compute `work_dtype = signal.dtype if np.issubdtype(signal.dtype, np.floating) else np.float32`, cast `window` to `work_dtype`, compute `complex_dtype = np.complex64 if work_dtype == np.float32 else np.complex128`, pre-allocate `out = np.empty((num_frames, n_fft // 2 + 1), dtype=complex_dtype)`, and fill in `_DEFAULT_STFT_CHUNK_FRAMES` chunks via `scipy.fft.rfft(frames[start:end] * window, n_fft, overwrite_x=True)` before returning `out.transpose()`.
  - Add `stft_magnitude(signal, n_fft, hop_length=None, window=None)`: pre-allocate `out = np.empty((n_fft // 2 + 1, num_frames), dtype=work_dtype)` and fill `out[:, start:end] = np.abs(scipy.fft.rfft(frames[start:end] * window, n_fft, overwrite_x=True)).T` per chunk, avoiding the full `complex64` intermediate entirely.
- **Compact `float32` analysis and `bool` peaks (`src/core/fingerprinter/audfprint/audfprint_analyze.py`):**
  - In `Analyzer.find_peaks()`: return `[]` if `len(d) == 0`; normalize `d = np.asarray(d, dtype=np.float32)` (zero-copy when already `float32`, safely converts `wavread()` `float64` or Python sequences); build `mywin = np.hanning(self.n_fft + 2)[1:-1].astype(np.float32)`; compute `sgram = stft.stft_magnitude(d, n_fft=self.n_fft, hop_length=self.n_hop, window=mywin)`.
  - When `sgrammax > 0.0`, apply in-place `np.maximum(sgram, sgrammax / np.float32(1e6), out=sgram)`, `np.log(sgram, out=sgram)`, and `sgram -= np.mean(sgram)` (keeping `float32` throughout and computing mean over all 257 bins before dropping Nyquist).
  - Run vectorized single-precision HPF: `hpf_b = np.array([1.0, -1.0], dtype=np.float32)` and `hpf_a = np.array([1.0, -(HPF_POLE ** (1 / OVERSAMP))], dtype=np.float32)`, computing `sgram = scipy.signal.lfilter(hpf_b, hpf_a, sgram[:-1, :], axis=1)` (slicing Nyquist before row-independent filtering is mathematically identical and saves filtering the discarded row).
  - In `_decaying_threshold_fwd_prune()`: allocate `peaks = np.zeros((srows, scols), dtype=bool)` and assign `peaks[peakpos, col] = True`; in `_decaying_threshold_bwd_prune_peaks()`: clear pruned peaks with `False`.

**Alternatives considered:**
- *Keeping `np.fft.rfft` on `float32`*: Rejected because empirical profiling on NumPy 2.5.5 proved `np.fft.rfft(float32)` upcasts internally and peaks at 159.07 MB vs 106.05 MB for `float64` (+50% regression).
- *Keeping per-row list comprehension for `scipy.signal.lfilter`*: Rejected because it creates 257 temporary arrays plus an `np.array` copy and promotes to `float64` with Python list coefficients.

### 4. Qt Worker/Threading Boundaries and PyInstaller Packaging

- **Qt & threading boundaries:** All modifications live in `src/core/` and `asterismo.spec` with zero PySide6 imports. Stream consumption, `extract_hashes_from_pcm()`, `on_variation_started`, and `ScanProgressTracker` updates execute sequentially on the orchestrator/worker thread (`MatcherWorker` `QThread`), preserving Qt signal safety and monotonic progress accounting.
- **PyInstaller & dual-import parity:** `stft.py` and `audfprint_analyze.py` remain importable both via package path and bare `sys.path` in frozen `--audfprint-worker` subprocesses without `src.*` imports. Adding `"scipy.fft"` to `hidden_imports` in `asterismo.spec` explicitly guarantees `scipy.fft` is bundled alongside `scipy.signal` on Windows, Linux, and macOS. `AUDFPRINT_INTEGRITY_MARKERS` remain untouched.

## Risks / Trade-offs

- **[Landmark hash drift from `float32` arithmetic]** → Verified 100.000% exact hash overlap (19,545 / 19,545) on 5-minute synthetic multi-harmonic/transient audio; guard with dedicated `float32` vs reference `float64` parity tests in `tests/unit/test_vendored_audfprint.py`.
- **[Thread-pool or buffer leak when consumer cancels or breaks mid-stream]** → Enforce `finally` cleanup in `iter_variations_pcm_parallel()` (`ready.clear()` + non-blocking `pool.shutdown(wait=False, cancel_futures=True)`) and deterministic stream `.close()` in `MultiEngineMatcherService`, covered by cancellation and error-abort unit tests.
- **[`bytearray` mutability or `BufferError` from unreleased `memoryview` / live reader thread]** → Release `memoryview` via nested `with` blocks in `extract_hashes_from_pcm()` and fall back to `bytes(stdout_buf)` in `run_binary()` only if `stdout_thread.is_alive()` after cancel join timeout; verify via unit tests.
- **[Missing `scipy.fft` in frozen PyInstaller bundles]** → Add `"scipy.fft"` to `hidden_imports` in `asterismo.spec` and verify via `tests/unit/test_packaging_spec.py`.

## Migration Plan

No SQLite schema migration, `.pklz` file-format change, or user-facing configuration migration is required. Rollback is a clean revert of `src/core/process/runner.py`, `src/core/matcher/local_matcher.py`, `src/core/synthesizer/variation_synthesizer.py`, `src/core/matcher/multi_matcher.py`, `src/core/fingerprinter/audfprint/stft.py`, `src/core/fingerprinter/audfprint/audfprint_analyze.py`, and `asterismo.spec`.
