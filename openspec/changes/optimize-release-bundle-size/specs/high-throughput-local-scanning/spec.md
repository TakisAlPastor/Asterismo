# Spec Delta

## MODIFIED Requirements

### Requirement: Compact Single-Precision Acoustic Landmark Extraction
Acoustic landmark extraction SHALL compute chunked `float32`/`complex64` STFT transforms and 1st-order IIR high-pass onset filtering in pure NumPy 2.x without `scipy`, store candidate peak flags as `bool` matrices, and provide a stdlib `wave` fallback reader in `audio_read.wavread()` while preserving deterministic landmark hash parity across Windows, Linux, and macOS.

#### Scenario: Compact float32 STFT and bool peak pruning preserve landmark hash parity
- **GIVEN** a multi-harmonic, transient-bearing audio waveform analyzed via `Analyzer.find_peaks()` and `peaks2landmarks()` / `landmarks2hashes()` on Windows, Linux, or macOS without `scipy` installed
- **WHEN** landmark extraction runs
- **THEN** the spectrogram and pure-NumPy 1st-order IIR high-pass filter (`apply_first_order_hpf`) SHALL operate in `float32`, `_decaying_threshold_fwd_prune()` SHALL allocate the `peaks` matrix with `dtype=bool` (8x smaller than `float64`), and the resulting deduplicated `(time, hash)` pairs SHALL match the independent `float64` reference implementation without accuracy regression.

#### Scenario: Chunked single-precision STFT bounds peak memory and preserves complex dtype
- **GIVEN** a multi-frame `float32` or `float64` 1D waveform passed to `stft.stft()` or `stft.stft_magnitude()`
- **WHEN** the transform executes across multiple frame chunks
- **THEN** `stft.stft()` SHALL preserve `float32` inputs as `complex64` (and `float64` inputs as `complex128`) using single-precision `numpy.fft.rfft` bit-exact with unchunked output, and `stft.stft_magnitude()` SHALL compute the `(n_fft // 2 + 1, num_frames)` magnitude spectrogram directly in the signal's floating dtype without allocating a full complex matrix or importing `scipy`.

#### Scenario: Stdlib wave fallback reads PCM WAV files and legacy MATLAB load fails cleanly without SciPy
- **GIVEN** a mono or stereo PCM WAV file (passed as `str` or `pathlib.Path`) passed to `audio_read.wavread()` and a call to `HashTable.load_matlab()` in an environment without `scipy`
- **WHEN** `audio_read.wavread()` reads the WAV file versus `HashTable.load_matlab()` is invoked
- **THEN** `audio_read.wavread()` SHALL accept both `str` and `os.PathLike` paths (normalizing via `os.fspath()` for Python 3.12 `wave.open`), decode and normalize 8/16/24/32-bit PCM samples (with proper 24-bit sign extension) using stdlib `wave` and NumPy (raising `ValueError` on unsupported non-PCM or unsupported sample widths), and `HashTable.load_matlab()` SHALL raise a clear `RuntimeError` stating that MATLAB `.mat` loading requires optional `scipy` rather than failing at module import time.

#### Scenario: Empty, silent, short, and float64 inputs are handled safely
- **GIVEN** an empty waveform (`len == 0`), an all-zero silent waveform, a 1-sample short waveform, or a `float64` waveform (such as from the `wavread` fallback)
- **WHEN** `Analyzer.find_peaks()` processes the input
- **THEN** empty and all-zero waveforms SHALL return `[]` without raising errors, 1-sample waveforms SHALL pad and transform cleanly without index errors, and `float64` inputs SHALL normalize to `float32` cleanly without precision-promotion crashes.

#### Scenario: End-to-end local Long Scan combines streamed PCM capture, compact STFT, and O(D) database matching
- **GIVEN** a candidate track scanned in local Long Scan mode against one or more `.pklz` databases
- **WHEN** `SilentProcessRunner.run_binary()`, `VariationSynthesizerService.iter_variations_pcm_parallel()`, `LocalMatcherService.extract_hashes_from_pcm()`, and `LocalMatcherService.match_batch_against_databases()` execute end to end
- **THEN** raw `bytearray` PCM buffers SHALL be hashed immediately through compact `float32`/`bool` NumPy-only landmark extraction and released prior to `O(D)` outer-DB `.pklz` loading, producing identical match scores, variation provenance metadata, and monotonic progress updates across Windows, Linux, and macOS.
