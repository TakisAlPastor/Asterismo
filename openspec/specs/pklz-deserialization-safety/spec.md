# pklz-deserialization-safety Specification

## Purpose

Defines safe deserialization, safe `HashTable` instantiation, pre-mutation attribute validation, graceful rejection across consumers, and deterministic gzip file handle closure for `.pklz` acoustic fingerprint databases across Windows, Linux, and macOS.

## Requirements

### Requirement: Allowlisted `.pklz` Deserialization
The `.pklz` unpickler SHALL restrict resolved globals to an explicit allowlist of `HashTable`, NumPy array/dtype/scalar reconstruction symbols, and legacy Python 2/3 pickle object-reconstruction primitives, rejecting all other globals before import or invocation and preventing `HashTable.__init__` execution.

#### Scenario: Malicious global payload is rejected without execution
- **GIVEN** a crafted `.pklz` archive whose pickle stream references a disallowed global such as `os.system`, `posix.system`, `nt.system`, `subprocess.Popen`, `builtins.eval`, or `builtins.getattr`
- **WHEN** the archive is loaded via `HashTable.load_pkl()`
- **THEN** deserialization SHALL fail immediately with `pickle.UnpicklingError` and the referenced callable SHALL NOT be imported or executed.

#### Scenario: Crafted pickle invoking HashTable constructor via REDUCE or NEWOBJ arguments is rejected
- **GIVEN** a crafted `.pklz` stream attempting to invoke `HashTable.__init__` via `REDUCE`, `NEWOBJ` with arguments, or `copy_reg._reconstructor(HashTable, HashTable, ...)` (for example passing `filename` or huge `hashbits`/`depth`)
- **WHEN** the archive is loaded via `HashTable.load_pkl()`
- **THEN** deserialization SHALL raise `pickle.UnpicklingError` before `HashTable.__init__` executes, preventing file access, Windows SMB/NTLM leaks, or OOM allocation.

#### Scenario: Valid `.pklz` archives remain compatible across NumPy 1.x/2.x, protocols 0–5, and dual-import module paths
- **GIVEN** a valid `HashTable` `.pklz` archive serialized with pickle protocol 0, 2, 4, or 5 under either `("hash_table", "HashTable")` or `("src.core.fingerprinter.audfprint.hash_table", "HashTable")` and using either `numpy.core.*` or `numpy._core.*`
- **WHEN** the archive is loaded via `HashTable.load_pkl()` from either a bare `import hash_table` or package `import src.core.fingerprinter.audfprint.hash_table` caller
- **THEN** the `HashTable` SHALL resolve directly to the local module's `HashTable` class, deserialize with intact `table`, `counts`, `names`, `hashesperid`, and `params`, and emit zero `numpy.core` deprecation warnings.

#### Scenario: Non-HashTable root object or incomplete HashTable shell is rejected before mutating self
- **GIVEN** a `.pklz` archive whose root object is not a `HashTable` instance (for example a plain `dict` or `ndarray`) OR is an empty/partial `HashTable` shell missing required attributes (`ht_version` as `int`, `params`, `hashbits`, `depth`, `maxtimebits` or `maxtime`, `table`, `counts`, `names`, `hashesperid`)
- **WHEN** the archive is loaded via `HashTable.load_pkl()`
- **THEN** deserialization SHALL raise `pickle.UnpicklingError` without partially mutating `self`.

#### Scenario: Vendored integrity marker remains intact
- **GIVEN** the patched `hash_table.py` module
- **WHEN** dependency integrity verification checks `AUDFPRINT_INTEGRITY_MARKERS["hash_table.py"]`
- **THEN** the `_NumpyCoreCompatUnpickler` symbol SHALL remain present and discoverable.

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
