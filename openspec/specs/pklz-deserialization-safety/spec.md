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

### Requirement: Chunked Gzip Streaming Deserialization
Loading gzip-compressed `.pklz` archives by path SHALL stream decompressed payload reads in bounded chunks rather than issuing unbounded full-buffer reads to the gzip decompressor, preserving identical deserialized state, allowlisted unpickling, pre-mutation validation, pickle protocol 0–5 compatibility, and deterministic file handle closure across Windows, Linux, and macOS.

#### Scenario: Large gzip-compressed archive deserializes via bounded-size stream reads across protocols 0–5
- **GIVEN** a valid gzip-compressed `.pklz` archive serialized with pickle protocol 0, 2, 3, 4, or 5 whose decompressed payload exceeds the configured streaming chunk bound
- **WHEN** the archive is loaded by file path via `HashTable.load_pkl()`
- **THEN** every read delegated to the underlying gzip stream SHALL remain bounded to at most the configured chunk size (avoiding a full-table temporary decompression buffer), and the loaded `table`, `counts`, `names`, `hashesperid`, and `params` SHALL match the source archive bit-for-bit across Windows, Linux, and macOS.

#### Scenario: Chunked streaming preserves allowlist rejection, pre-mutation safety, and deterministic handle closure
- **GIVEN** a gzip-compressed `.pklz` archive containing a disallowed pickle global or an incomplete `HashTable` shell
- **WHEN** `HashTable.load_pkl()` reads the archive through the chunked gzip stream on Windows, Linux, or macOS
- **THEN** deserialization SHALL fail immediately with `pickle.UnpicklingError`, existing `HashTable` state SHALL remain unmutated, and the underlying gzip handle SHALL be closed before returning so the file can be immediately replaced or deleted without Windows lock errors or POSIX descriptor leaks.

#### Scenario: Truncated or corrupted gzip stream fails cleanly and closes file handles
- **GIVEN** a truncated or corrupted gzip `.pklz` file whose decompressed stream ends mid-payload or fails CRC integrity checks
- **WHEN** `HashTable.load_pkl()` attempts to load the file on Windows, Linux, or macOS
- **THEN** loading SHALL raise `EOFError`, `OSError`/`gzip.BadGzipFile`, or `pickle.UnpicklingError`, existing `HashTable` state SHALL remain unmutated, and the underlying gzip handle SHALL be closed deterministically before returning.

#### Scenario: Uncompressed pickle files and caller-supplied streams preserve existing semantics
- **GIVEN** an uncompressed intermediate pickle file (lacking the `\x1f\x8b` gzip header) or a caller-supplied open file-like `file_object` (including streams whose boolean truthiness is `False`)
- **WHEN** `HashTable.load_pkl()` loads the payload
- **THEN** uncompressed files SHALL continue to enforce allowlisted unpickling via `_NumpyCoreCompatUnpickler` and deterministic handle closure without gzip wrapping, and caller-supplied `file_object` streams SHALL remain open (`closed == False`) after loading completes.

### Requirement: Lightweight Metadata-Only .pklz Deserialization Safety
Lightweight metadata-only `.pklz` loading SHALL enforce the identical global allowlist, `HashTable.__init__` prevention, root and required-attribute validation (including presence of `table`), chunked gzip streaming with EOF CRC32/ISIZE verification, and deterministic handle closure as full `HashTable.load_pkl()`, without ever falling back to full deserialization on security rejections.

#### Scenario: Malicious globals and constructor abuse are rejected immediately without execution or fallback
- **GIVEN** a crafted `.pklz` archive referencing disallowed globals (`os.system`, `posix.system`, `nt.system`, `subprocess.Popen`, `builtins.eval`, or `builtins.getattr`) or attempting to invoke `HashTable.__init__` via `REDUCE`, `NEWOBJ` with positional arguments, `NEWOBJ_EX` with keyword arguments, or `copy_reg._reconstructor(HashTable, HashTable, ...)`
- **WHEN** the archive is read via lightweight metadata-only inspection on Windows, Linux, or macOS
- **THEN** deserialization SHALL fail immediately with `pickle.UnpicklingError`, zero disallowed callables or `HashTable.__init__` calls SHALL execute, full-load fallback SHALL NOT be invoked, and any opened file handle SHALL be closed deterministically before returning.

#### Scenario: Non-HashTable roots and incomplete shells missing required attributes or table are rejected
- **GIVEN** a `.pklz` archive whose root object is not a `HashTable` instance or whose `HashTable` shell omits any required attribute (`table`, `counts`, `names`, `hashesperid`, `params`, `hashbits`, `depth`, `ht_version`, or `maxtimebits`/`maxtime`) or provides invalid `ht_version` or `params` types
- **WHEN** the archive is read via lightweight metadata-only inspection
- **THEN** deserialization SHALL fail immediately with `pickle.UnpicklingError` without falling back to full deserialization.

#### Scenario: Truncated or corrupted gzip streams, uncompressed pickles, and caller streams preserve safety and handle closure
- **GIVEN** a truncated or CRC-corrupted gzip `.pklz` file, an uncompressed intermediate pickle referencing a disallowed global, or a caller-supplied open `file_object` (including streams whose boolean truthiness is `False`) on Windows, Linux, or macOS
- **WHEN** lightweight metadata-only inspection runs
- **THEN** truncated or corrupted gzip streams SHALL raise `EOFError`, `OSError`/`gzip.BadGzipFile`, or `pickle.UnpicklingError` and close opened handles immediately so files can be replaced or deleted without Windows lock errors or POSIX descriptor leaks, uncompressed pickles SHALL enforce the allowlist and close raw handles, and caller-supplied `file_object` streams SHALL remain open (`closed == False`).
