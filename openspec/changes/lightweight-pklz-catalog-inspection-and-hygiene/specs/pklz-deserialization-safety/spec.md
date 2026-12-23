# Spec Delta

## ADDED Requirements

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
