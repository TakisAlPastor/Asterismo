## MODIFIED Requirements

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
