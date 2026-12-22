# Spec Delta

## ADDED Requirements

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
