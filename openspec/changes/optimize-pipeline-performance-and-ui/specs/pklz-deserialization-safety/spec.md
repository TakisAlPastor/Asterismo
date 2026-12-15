# Spec Delta

## MODIFIED Requirements

### Requirement: Graceful Rejection Across `.pklz` Consumers
Core services that load `.pklz` files SHALL translate unpickling rejections into domain errors without executing untrusted payloads or aborting batch operations, including when catalog track-name caching falls back to disk for uncached archives.

#### Scenario: Catalog reconciliation isolates rejected `.pklz` files
- **GIVEN** a directory containing both valid `.pklz` databases and a crafted `.pklz` archive referencing a disallowed pickle global
- **WHEN** `CatalogService.reconcile_directory()` scans the directory
- **THEN** the crafted archive SHALL be recorded in `ReconciliationResult.failed_files`, a warning SHALL be logged, no cache entry SHALL be written for it, and all valid `.pklz` databases SHALL still be indexed.

#### Scenario: Direct inspection and track listing raise domain errors on rejected `.pklz`
- **GIVEN** a crafted `.pklz` archive referencing a disallowed pickle global that is not cached in SQLite
- **WHEN** `FingerprintBuilderService.inspect_pklz()` or `CatalogService.get_database_track_names()` is called on that file
- **THEN** `inspect_pklz()` SHALL raise `FingerprintBuilderError` and `get_database_track_names()` SHALL raise `CatalogServiceError`.

#### Scenario: Local matcher skips rejected `.pklz` during candidate scans
- **GIVEN** a single-candidate or outer-database batch scan targeting a sequence of `.pklz` databases where one archive contains a disallowed pickle global
- **WHEN** `LocalMatcherService.match_single_candidate()` or `batch_match()` runs across those databases
- **THEN** `match_hashes_against_database()` / database loading SHALL raise `LocalMatcherError` for the crafted archive, and the scan SHALL log a warning and continue scanning the remaining valid databases.

### Requirement: Deterministic Gzip File Handle Closure
`HashTable.save()` and `HashTable.load_pkl()` SHALL deterministically close any file handle opened via `gzip.open()` or raw `open()` (for uncompressed multi-part intermediates detected via gzip magic bytes `\x1f\x8b`) on both success and failure paths, ALWAYS deserializing through `_NumpyCoreCompatUnpickler`, while leaving caller-supplied `file_object` streams open.

#### Scenario: File handle is closed immediately after saving or loading by path
- **GIVEN** a gzip-compressed `.pklz` or uncompressed intermediate pickle file path on Windows, Linux, or macOS
- **WHEN** `HashTable.save(path, compresslevel=...)` or `HashTable.load_pkl(path)` completes (or fails with `pickle.UnpicklingError` / `OSError`)
- **THEN** the underlying gzip or raw file descriptor SHALL be flushed and closed before returning, allowing immediate `os.replace()` or file deletion without `PermissionError` on Windows or descriptor leaks on Linux/macOS.

#### Scenario: Uncompressed intermediate pickle still enforces allowlisted unpickling
- **GIVEN** an uncompressed pickle file lacking the `\x1f\x8b` gzip header that references a disallowed global such as `os.system`
- **WHEN** `HashTable.load_pkl(path)` is called
- **THEN** deserialization SHALL route through `_NumpyCoreCompatUnpickler`, fail immediately with `pickle.UnpicklingError`, and close the raw file handle before returning.

#### Scenario: Caller-supplied file_object remains open
- **GIVEN** an open `io.BytesIO` or file-like `file_object` passed to `HashTable.save(..., file_object=buf)` or `HashTable.load_pkl(..., file_object=buf)`
- **WHEN** the call returns
- **THEN** `buf.closed` SHALL remain `False`.
