# pklz-build-integrity-and-parity Specification

## Purpose

Ensures `.pklz` acoustic fingerprint compilation fails fast instead of producing silent zero-hash databases, normalizes track filenames and FFmpeg header parsing across Windows, Linux, and macOS, and aligns Scanner and Harvester audio discovery behavior.

## Requirements

### Requirement: Zero-Hash `.pklz` Rejection and Unreadable Track Isolation
`Analyzer.ingest()` SHALL NOT register zero-hash tracks, `audfprint.py` (`new`/`extract`) SHALL NOT raise `ZeroDivisionError` on zero duration, `audfprint.py assemble` SHALL validate non-pickle hash bundles with bounds checks and skip `HashTable` allocation when empty, and `FingerprintBuilderService` SHALL reject zero-hash batches via `FingerprintBuilderError` without allocating a parallel `HashTable` or saving/cataloging an empty `.pklz`.

#### Scenario: In-process batch with all unreadable files fails without writing a 0-hash `.pklz`
- **GIVEN** a batch of audio files where decoding fails or yields 0 hashes for every track (with `worker_count == 1` or `worker_count > 1`)
- **WHEN** `FingerprintBuilderService.build_batch_inprocess()` or `build_batches()` runs
- **THEN** when `worker_count > 1` and `len(audio_files) >= 2`, `HashTable` SHALL NOT be instantiated at all, no `.pklz` or temporary `.tmp` file SHALL remain on disk, no entry SHALL be inserted into `pklz_catalog`, and `FingerprintBuilderError` SHALL be raised with the unreadable file count and diagnostic guidance.

#### Scenario: Subprocess batch with all unreadable files fails cleanly without ZeroDivisionError
- **GIVEN** a single-part (`new`) or multi-part (`extract` + `assemble`) subprocess batch where every input audio file fails to decode under `-C` (`--continue-on-error`)
- **WHEN** `audfprint.py` executes `new` or `extract`/`assemble` and `FingerprintBuilderService.build_batch_subprocess()` inspects the structured stats or archive result
- **THEN** `audfprint.py` SHALL NOT crash with `ZeroDivisionError`, `extract` SHALL write valid empty bundle headers, `assemble` SHALL emit 0-hash `ASTERISMO_PKLZ_STATS` without allocating a `HashTable` or writing `.pklz.tmp`, `build_batch_subprocess()` SHALL unlink any temporary archive and part intermediates and raise `FingerprintBuilderError`, and no 0-hash `.pklz` SHALL be saved or cataloged.

#### Scenario: Partial batch excludes unreadable tracks from HashTable.names and logs summary
- **GIVEN** a batch containing valid audio files (including distinct source paths sharing a basename) and an unreadable file
- **WHEN** `FingerprintBuilderService.build_batches()` and `HarvesterService.run_local_disk_folder()` compile the batch (via parallel in-process extraction or multi-worker `extract` + `assemble`)
- **THEN** only valid tracks with `> 0` hashes SHALL appear in `ht.names` in exact deterministic input order with bare filenames, distinct input paths sharing a basename SHALL remain separate entries prior to `--basename-only` finalization during `assemble`, the unreadable file SHALL be reported in `unreadable_files`, the resulting `.pklz` SHALL have `total_hashes > 0`, temporary files SHALL use a single `.pklz.tmp` suffix (never `.pklz.pklz.tmp`), and `run_local_disk_folder()` SHALL log per-batch track, hash, and unreadable counts.

#### Scenario: Corrupt or truncated compact hash bundle fails cleanly without pickle or unbounded allocation
- **GIVEN** a temporary compact hash bundle (`.afhb`) with invalid header magic, truncated record header or payload, or an oversized declared name/hash length exceeding remaining file bytes
- **WHEN** `audfprint.py assemble` reads the bundle on Windows, Linux, or macOS
- **THEN** it SHALL fail cleanly with `ValueError` without invoking `pickle` or allocating beyond remaining file bytes, close all opened bundle handles deterministically, and `build_batch_subprocess()` SHALL raise `FingerprintBuilderError` and remove all temporary `.part*` and `.pklz.tmp` files in `finally`.

### Requirement: Cross-Platform Track Name Sanitization and FFmpeg Stream Parsing
Track display names extracted from `.pklz` databases (including names sanitized before saving via `audfprint.py --basename-only` or via `builder._sanitize_hashtable_names()`) SHALL strip both POSIX `/` and Windows `\` path prefixes regardless of host OS, `audio_read.FFmpegAudioFile._get_info()` SHALL match FFmpeg audio stream headers specifically with stderr diagnostics on EOF, and `audfprint_match.process_info()` SHALL use modern `psutil` APIs on all platforms.

#### Scenario: Windows-authored `.pklz` path displays bare filename on Linux and macOS
- **GIVEN** a `.pklz` track entry containing a Windows path such as `C:\Users\demo\Music\song.mp3`
- **WHEN** `extract_crossplatform_filename()` runs in `audfprint.py --basename-only`, `builder._sanitize_hashtable_names()`, `ScannerView`, or `MatcherWorker` on Linux, macOS, or Windows
- **THEN** it SHALL resolve `"song.mp3"` rather than returning the full Windows path string.

#### Scenario: Linux path or metadata containing colon and "audio:" does not break FFmpeg header parsing
- **GIVEN** an audio file on Linux whose path or container metadata contains `"audio:"` (for example `/tmp/Audio: Tape 1/clip.wav`)
- **WHEN** `audio_read.FFmpegAudioFile._get_info()` reads FFmpeg stderr
- **THEN** it SHALL ignore non-stream lines containing `"audio:"`, parse the actual `Stream #<n>:<m>... Audio:` line, and decode PCM samples normally; if FFmpeg exits before printing stream info, the raised `ValueError` SHALL include a preview of captured stderr output.

#### Scenario: audfprint_match.process_info works on Linux, macOS, and Windows
- **GIVEN** a Linux, macOS, or Windows runtime with `psutil >= 2.0`
- **WHEN** `audfprint_match.process_info()` is called
- **THEN** it SHALL return `(rss, usrtime)` using `psutil.Process.memory_info()` and `cpu_times()` without raising `AttributeError`.

### Requirement: Scanner and Harvester Audio Discovery Parity
Scanner candidate discovery (`AUDIO_EXTENSIONS_SUPPORTED`) SHALL support the same audio/container extensions as Harvester (`SUPPORTED_AUDIO_EXTENSIONS`, including `.mp4` and `.webm`), and `CandidateReconciler.ingest_paths()` SHALL skip hidden and staging subdirectories whose path components start with `.`.

#### Scenario: CandidateReconciler discovers .mp4 and .webm alongside standard audio formats
- **GIVEN** a folder containing `.mp3`, `.wav`, `.mp4`, and `.webm` files
- **WHEN** `CandidateReconciler.ingest_paths()` ingests that folder
- **THEN** all four files SHALL be discovered and registered as scan candidates consistently across Windows, Linux, and macOS.

#### Scenario: CandidateReconciler ignores Harvester .staging_task_* directories inside input_dir
- **GIVEN** a folder containing a normal candidate file `clip.mp3` and a hidden or staging folder `.staging_task_1_channel/temp.m4a`
- **WHEN** `CandidateReconciler.ingest_paths()` ingests that folder
- **THEN** `clip.mp3` SHALL be discovered while files inside `.staging_task_1_channel/` (or any hidden `.`-prefixed subdirectory) SHALL be ignored.
