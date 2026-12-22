# Proposal

## Why

During Long Scan and multi-file local scanning of long audio tracks, RAM spikes from ~650 MB up to 1.4–1.9 GB. `MultiEngineMatcherService` accumulates all 10 synthesized PCM buffers in `pcm_variations` and retains them in scope throughout `match_batch_against_databases()`, while `SilentProcessRunner.run_binary()` double-buffers PCM via `stdout_chunks` + `b"".join()`. Meanwhile, `stft.stft()` and `Analyzer.find_peaks()` promote `float32` waveforms to `float64`/`complex128` (because `np.hanning()` returns `float64`) and allocate an 8-byte `float64` `peaks` matrix for binary flags—consuming ~358 MB per 15-minute track (up to ~1.4 GB across 4 concurrent extraction threads). Furthermore, in NumPy 2.x, naive `np.fft.rfft(float32)` still internally upcasts and spikes peak RAM unless computed via single-precision `scipy.fft.rfft`.

## What Changes

- Stream Long Scan PCM variation synthesis directly into `extract_hashes_from_pcm()` as each variation completes via a bounded-window generator (`iter_variations_pcm_parallel()`) in `VariationSynthesizerService` and `MultiEngineMatcherService` (`src/core/synthesizer/variation_synthesizer.py`, `src/core/matcher/multi_matcher.py`), discarding raw PCM buffers immediately and retaining only compact `(time, hash)` `int32` arrays before outer-DB `.pklz` matching starts.
- Eliminate ~2x binary-capture duplication in `SilentProcessRunner.run_binary()` (`src/core/process/runner.py`) by accumulating into and returning a `bytearray` directly (`BinaryProcessResult.stdout: bytes | bytearray`), and update `LocalMatcherService.extract_hashes_from_pcm()` (`src/core/matcher/local_matcher.py`) to consume `bytes | bytearray | memoryview` via zero-copy `memoryview` slicing and in-place `float32` scaling.
- Update `stft.stft()`, add `stft.stft_magnitude()` (`src/core/fingerprinter/audfprint/stft.py`), and update `Analyzer.find_peaks()` / `_decaying_threshold_fwd_prune()` / `_decaying_threshold_bwd_prune_peaks()` (`src/core/fingerprinter/audfprint/audfprint_analyze.py`) to compute chunked single-precision STFT via `scipy.fft.rfft` (`float32`/`complex64`), vectorized `float32` `scipy.signal.lfilter(..., axis=1)`, and `bool` `peaks` matrices (8x smaller), plus add `"scipy.fft"` to `asterismo.spec` `hidden_imports` for frozen PyInstaller parity.

## Capabilities

### New Capabilities
<!-- None -->

### Modified Capabilities
- `high-throughput-local-scanning`: Stream Long Scan PCM-to-hash extraction without retaining PCM buffers during database matching, eliminate binary-capture double-buffering, and use compact `float32`/`bool` landmark extraction while preserving cooperative cancellation and hash parity.

## Impact

- Core matching, synthesis, and runner: `src/core/matcher/multi_matcher.py`, `src/core/matcher/local_matcher.py`, `src/core/synthesizer/variation_synthesizer.py`, `src/core/process/runner.py`
- Vendored analysis engine & packaging: `src/core/fingerprinter/audfprint/stft.py`, `src/core/fingerprinter/audfprint/audfprint_analyze.py`, `asterismo.spec`
- Tests: `tests/unit/test_variation_synthesizer.py`, `tests/unit/test_multi_matcher_cascade.py`, `tests/unit/test_multi_matcher_batch.py`, `tests/unit/test_silent_runner.py`, `tests/unit/test_local_matcher.py`, `tests/unit/test_vendored_audfprint.py`, `tests/unit/test_packaging_spec.py`

## Non-Goals

- Changing `.pklz` file format or matching behavior (already shipped in `optimize-pklz-streaming-and-matching-memory`).
- Altering cloud Long Scan 44.1 kHz ephemeral WAV synthesis semantics.
- Refactoring `.pklz` builder parallelism (covered by `optimize-pklz-builder-memory-footprint`).
- Modifying catalog metadata inspection (covered by `lightweight-pklz-catalog-inspection-and-hygiene`).

## Key Risks

- **Landmark hash drift from `float32` arithmetic**: Mitigate with parity tests comparing chunked `scipy.fft.rfft` `float32`/`bool` extraction against reference `float64` hashes on synthetic and real audio (verified 100% exact overlap).
- **Cancellation responsiveness and buffer lifecycle safety**: Mitigate with cooperative `cancel_event` polling, deterministic generator/pool teardown, nested `memoryview` release guards, and explicit `"scipy.fft"` PyInstaller bundling.
