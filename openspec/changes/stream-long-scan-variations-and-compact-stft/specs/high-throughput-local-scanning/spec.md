# Spec Delta

## MODIFIED Requirements

### Requirement: Direct 11,025 Hz Mono Local Long Scan Synthesis
When cloud Long Scan is disabled, Long Scan variation synthesis SHALL render directly to 11,025 Hz mono 16-bit PCM piped in memory with bounded parallelism, normalizing input sample rate before `asetrate` without temporary WAV files or secondary FFmpeg decoding, streaming variations into landmark hashing so raw PCM is discarded before outer-DB `.pklz` matching via single-buffer `bytearray` capture, while preserving 44.1 kHz WAV synthesis when cloud Long Scan is enabled.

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

#### Scenario: Streamed local Long Scan discards raw PCM buffers before database matching
- **GIVEN** a single-candidate or multi-candidate batch Long Scan with local `.pklz` matching enabled and multiple non-zero speed-drift and semitone variations
- **WHEN** `VariationSynthesizerService` and `MultiEngineMatcherService` execute local Long Scan synthesis and hash extraction
- **THEN** in-flight and buffered PCM variations SHALL remain bounded to at most `max_workers` items at any instant, variations SHALL be yielded in deterministic order (speed drifts then semitone shifts, skipping `0.0`), each raw PCM buffer SHALL be released immediately after `extract_hashes_from_pcm()` so zero raw PCM buffers coexist with `.pklz` loading during `match_batch_against_databases()`, and cancellation or extraction errors SHALL deterministically close the variation stream and shut down the worker pool without blocking.

#### Scenario: Single-buffer binary capture avoids double-buffering across platforms
- **GIVEN** a subprocess executed via `SilentProcessRunner.run_binary()` on Windows, Linux, or macOS producing raw binary stdout alongside concurrent stderr output
- **WHEN** `run_binary()` completes normally and its output is passed to `LocalMatcherService.extract_hashes_from_pcm()`
- **THEN** `run_binary()` SHALL accumulate stdout into a single `bytearray` returned directly in `BinaryProcessResult.stdout` without `b"".join()` or `bytes()` full-buffer duplication (while remaining equality-compatible with `bytes` and guarding live-thread safety on cancellation), and `extract_hashes_from_pcm()` SHALL accept `bytes`, `bytearray`, or `memoryview` via zero-copy even-byte slicing without leaving exported buffer locks.

## ADDED Requirements

### Requirement: Compact Single-Precision Acoustic Landmark Extraction
Acoustic landmark extraction SHALL compute STFT transforms, magnitude spectrograms, and high-pass onset filtering in single-precision (`float32`/`complex64`) using bounded frame chunks and vectorized row filtering, and SHALL store candidate peak flags as `bool` matrices while preserving deterministic landmark hash parity across Windows, Linux, and macOS.

#### Scenario: Compact float32 STFT and bool peak pruning preserve landmark hash parity
- **GIVEN** a multi-harmonic, transient-bearing audio waveform analyzed via `Analyzer.find_peaks()` and `peaks2landmarks()` / `landmarks2hashes()` on Windows, Linux, or macOS
- **WHEN** landmark extraction runs
- **THEN** the spectrogram and vectorized `scipy.signal.lfilter(..., axis=1)` high-pass filter SHALL operate in `float32`, `_decaying_threshold_fwd_prune()` SHALL allocate the `peaks` matrix with `dtype=bool` (8x smaller than `float64`), and the resulting deduplicated `(time, hash)` pairs SHALL match the reference `float64` implementation without accuracy regression.

#### Scenario: Chunked single-precision STFT bounds peak memory and preserves complex dtype
- **GIVEN** a multi-frame `float32` or `float64` 1D waveform passed to `stft.stft()` or `stft.stft_magnitude()`
- **WHEN** the transform executes across multiple frame chunks
- **THEN** `stft.stft()` SHALL preserve `float32` inputs as `complex64` (and `float64` inputs as `complex128`) using single-precision `scipy.fft.rfft` bit-exact with unchunked output, and `stft.stft_magnitude()` SHALL compute the `(n_fft // 2 + 1, num_frames)` magnitude spectrogram directly in the signal's floating dtype without allocating a full complex matrix.

#### Scenario: Empty, silent, short, and float64 inputs are handled safely
- **GIVEN** an empty waveform (`len == 0`), an all-zero silent waveform, a 1-sample short waveform, or a `float64` waveform (such as from the `wavread` fallback)
- **WHEN** `Analyzer.find_peaks()` processes the input
- **THEN** empty and all-zero waveforms SHALL return `[]` without raising errors, 1-sample waveforms SHALL pad and transform cleanly without index errors, and `float64` inputs SHALL normalize to `float32` cleanly without precision-promotion crashes.

#### Scenario: End-to-end local Long Scan combines streamed PCM capture, compact STFT, and O(D) database matching
- **GIVEN** a candidate track scanned in local Long Scan mode against one or more `.pklz` databases
- **WHEN** `SilentProcessRunner.run_binary()`, `VariationSynthesizerService.iter_variations_pcm_parallel()`, `LocalMatcherService.extract_hashes_from_pcm()`, and `LocalMatcherService.match_batch_against_databases()` execute end to end
- **THEN** raw `bytearray` PCM buffers SHALL be hashed immediately through compact `float32`/`bool` landmark extraction and released prior to `O(D)` outer-DB `.pklz` loading, producing identical match scores, variation provenance metadata, and monotonic progress updates across Windows, Linux, and macOS.
