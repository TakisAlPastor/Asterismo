# Design

## Context

See `proposal.md` for motivation and scope. Two core constraints shape this design:
1. `src/core/fingerprinter/audfprint/hash_table.py` is vendored code, already patched in commit `2d35f18` with `_NumpyCoreCompatUnpickler` (tracked by `AUDFPRINT_INTEGRITY_MARKERS["hash_table.py"]`). Further edits here are strictly justified to close an active RCE vulnerability, block `HashTable.__init__` side-effect attacks, and fix unclosed `gzip.open()` file descriptor leaks.
2. `src/core` must stay strictly decoupled from `PySide6`, and all SQLite/file behavior must work cleanly across Windows, Linux, and macOS (including WAL sidecar release on Windows).

## Goals / Non-Goals

**Goals:**
- Prevent arbitrary code execution and `HashTable.__init__` abuse during `.pklz` deserialization while maintaining full read/write compatibility with legacy (Python 2 / NumPy 1.x / protocols 0–2) and modern (Python 3 / NumPy 2.x / protocols 3–5) `audfprint` archives across both bare and package module imports.
- Guarantee deterministic closure of `gzip.open()` file handles in `hash_table.py`.
- Make multi-statement SQLite migrations truly atomic inside `DatabaseManager.transaction()`.
- Eliminate unbounded per-thread SQLite connection retention and ensure deterministic `DatabaseManager.close()` on startup failure and application exit without coupling `MainWindow` to `DatabaseManager`.

**Non-Goals:**
- Replacing `.pklz` with a new non-pickle archive format.
- Adding new SQLite schema versions or altering V1/V2/V3 table definitions.
- Refactoring Qt worker lifecycle / `MainWindow.closeEvent` thread waiting (tracked in `fix-crossplatform-packaging-and-lifecycle`).

## Decisions

### 1. Safe Unpickler Allowlist, `_SafeHashTableStub`, Pre-Mutation Validation & Gzip Context Managers (`hash_table.py`)
- **Decision**:
  - Define a private subclass `_SafeHashTableStub(HashTable)` whose `__new__(cls, *args, **kwargs)` rejects any positional or keyword arguments with `pickle.UnpicklingError` and returns `object.__new__(HashTable)`, and whose `__init__(self, *args, **kwargs)` unconditionally raises `pickle.UnpicklingError`.
    - In `_NumpyCoreCompatUnpickler.find_class(self, module, name)`: if `(module, name)` is `("hash_table", "HashTable")` or `("src.core.fingerprinter.audfprint.hash_table", "HashTable")`, return `_SafeHashTableStub` directly (never delegating to `super().find_class()`).
    - This solves two issues simultaneously: (a) avoids dual-import class identity mismatch when `hash_table.py` is loaded as both `"hash_table"` and `"src.core.fingerprinter.audfprint.hash_table"`, and (b) blocks crafted `REDUCE`, argument-bearing `NEWOBJ`, or `copy_reg._reconstructor(stub, stub, state)` payloads from invoking `HashTable.__init__` (preventing Windows SMB/NTLM leaks, arbitrary file opens, or OOM allocations). For protocol 0–1 streams, `copy_reg._reconstructor(_SafeHashTableStub, object, None)` invokes `object.__new__(_SafeHashTableStub)`, which still satisfies `isinstance(temp, HashTable)` without calling `__init__`.
  - Compute an immutable allowlist via `_allowed_pickle_globals(prefer_modern=_HAS_NUMPY_MODERN_CORE)` for non-`HashTable` symbols:
    - `("numpy", "ndarray")` and `("numpy", "dtype")`
    - `(f"{core_prefix}.multiarray", "_reconstruct")`, `(f"{core_prefix}.multiarray", "scalar")`, and `(f"{core_prefix}.numeric", "_frombuffer")` (where `core_prefix` is `NUMPY_CORE_MODERN_PREFIX` on NumPy 2.x and `NUMPY_CORE_LEGACY_PREFIX` on NumPy 1.x; `_frombuffer` is emitted by NumPy 2.x under pickle protocol 5)
    - Protocol 0–2 reconstruction primitives: `("copy_reg", "_reconstructor")`, `("copyreg", "_reconstructor")`, `("__builtin__", "object")`, `("builtins", "object")`, and `("_codecs", "encode")` (emitted by Python 3 for `bytes` across protocols 0–2)
  - For all other globals, rewrite `module` via `_rewrite_numpy_core_module(module)`, verify `(rewritten_module, name)` is in the allowlist, raise `pickle.UnpicklingError(f"Disallowed pickle global: {module}.{name}")` if absent, and only then delegate to `super().find_class(rewritten_module, name)`.
  - In `HashTable.load_pkl()`: validate `isinstance(temp, HashTable)` AND verify required attributes (`ht_version` as `int` excluding `bool`, `params` as `dict`, `hashbits`, `depth`, `maxtimebits` or `maxtime`, `table`, `counts`, `names`, `hashesperid`) BEFORE mutating any attribute on `self`, raising `pickle.UnpicklingError` on malformed/partial shells.
  - Replace `if file_object:` with `if file_object is not None:` and wrap `gzip.open(name, ...)` in `with gzip.open(...) as f:` in both `save()` and `load_pkl()`, leaving caller-supplied `file_object` streams open.
- **Alternatives considered**:
  - *Returning `HashTable` directly from `super().find_class()`*: Vulnerable to `REDUCE` -> `HashTable.__init__()` and breaks under dual-module imports.
  - *Replacing pickle with `.npz` + JSON*: Breaks compatibility with existing community `.pklz` archives; deferred to a future change.
- **Consumer integration**: Existing `except Exception` handlers in `FingerprintBuilderService.inspect_pklz()`, `CatalogService.reconcile_directory()` / `get_database_track_names()`, and `LocalMatcherService.match_hashes_against_database()` already catch `pickle.UnpicklingError` and translate it into domain errors without aborting batches.

### 2. Transactional Statement-by-Statement SQLite Migrations (`migrations.py`)
- **Decision**: Add `_split_sql_statements(sql: str) -> list[str]` using a character-level scanner that tracks single-quoted strings (`'...'` with `''` escapes), double-quoted identifiers (`"..."` with `""` escapes), SQLite bracket (`[...]`) and backtick (`` `...` ``) identifiers, `--` line comments, and `/* ... */` block comments, validating completeness at unquoted `;` boundaries via `sqlite3.complete_statement()`.
  - At EOF, if any non-empty, non-comment remainder remains (for example a trailing statement without `;` or malformed/unterminated SQL), emit it as a final statement so `conn.execute()` executes valid semicolon-less statements and raises `sqlite3.Error` -> `DatabaseError` + full rollback on malformed trailing SQL.
- In `MigrationManager.apply_all()` and `rollback_to()`, iterate `for stmt in _split_sql_statements(...): conn.execute(stmt)` inside `with self._db.transaction() as conn:`.
- **Alternatives considered**:
  - *`sql.split(";")`*: Breaks on semicolons inside literals, comments, identifiers, or `CREATE TRIGGER ... BEGIN ...; END;`.
  - *Dropping EOF remainders that fail `complete_statement()`*: Silently skips semicolon-less statements and masks malformed trailing SQL while still recording `schema_migrations`.
- **Backwards-Compatibility & Rollback Notes**:
  - Zero schema changes to V1, V2, or V3 tables or `schema_migrations`.
  - Existing `asterismo_state.db` files remain 100% compatible with no data migration required.
  - Because SQLite DDL (`CREATE TABLE`, `CREATE INDEX`, `DROP TABLE`, `DROP INDEX`) is transactional under `autocommit=False`, a failed migration or rollback leaves the database at its exact pre-operation state.
  - Reverting this code change requires no database rollback steps.

### 3. Per-Thread SQLite Connection Cleanup & Application Shutdown (`connection.py`, `main.py`)
- **Decision**:
  - Add a shared `_safe_close_connection(conn: sqlite3.Connection) -> None` helper that executes `conn.rollback()` and `conn.close()` in separate `try ... except sqlite3.Error:` blocks so a rollback error never prevents closing the file descriptor.
  - Wrap each thread-local `sqlite3.Connection` in `_ThreadConnectionSlot` (`__slots__ = ("conn", "finalizer", "__weakref__")`) stored on `self._local.slot`, with `weakref.finalize(slot, _finalize_thread_connection, conn, self._open_connections, self._lock)`. Storing `finalizer` on `slot` creates no reference cycle because `weakref.finalize` holds only a weak reference to `slot`.
  - `_finalize_thread_connection` acquires `lock`, checks `if conn in open_connections`, removes it, and calls `_safe_close_connection(conn)`.
  - Expose on `DatabaseManager`:
    - `close_thread_connection() -> bool`: returns `False` for `:memory:` or unconnected threads; raises `DatabaseError` if `tx_depth > 0` on the calling thread; otherwise detaches `slot.finalizer`, resets `self._local.slot = None`, `tx_depth = 0`, `tx_aborted = False`, removes `conn` from `self._open_connections` under `self._lock`, calls `_safe_close_connection(conn)`, and returns `True`.
    - `open_connection_count -> int` read-only property under `self._lock`.
    - `__enter__` / `__exit__` context-manager methods delegating to `close()`.
  - In `DatabaseManager.close()`: under `self._lock`, snapshot and clear `self._open_connections`, reset memory connection/tx state, and capture `old_local = self._local; self._local = threading.local()`. Close snapshotted connections via `_safe_close_connection()` and release `old_local` outside `with self._lock:` so no finalizer re-enters the lock.
- **Qt Worker & Threading Boundaries**:
  - Background `QThread` workers (`CatalogWorker`, `HarvesterWorker`, `MatcherWorker`) and `ThreadPoolExecutor` threads in `HarvesterService` each receive their own thread-local connection and release it automatically on thread termination (for `QThread`, after `qthread.wait()` finishes tearing down `PyThreadState`/`threading.local`), keeping `src/core` completely decoupled from `PySide6`.
  - In `src/main.py`: factor an internal helper `_bootstrap_with_resources(base_dir: Path | None = None) -> tuple[QApplication, MainWindow, DatabaseManager]` that wraps all post-`DatabaseManager` startup steps in `try ... except Exception: db_manager.close(); raise` and connects `app.aboutToQuit.connect(db_manager.close)`. `bootstrap_application()` delegates to it and returns `(app, window)` unchanged (zero changes or coupling in `MainWindow`). `main()` calls `_bootstrap_with_resources()` and wraps `window.show(); return app.exec()` in `try ... finally: db_manager.close()`.
- **PyInstaller Packaging Impact**:
  - Uses only Python standard library modules (`pickle`, `gzip`, `sqlite3`, `weakref`). Adds zero third-party dependencies, zero new hidden imports, and works identically in source and frozen builds.

## Risks / Trade-offs

- **GC timing on non-CPython / `QThread` teardown** → CPython refcounting collects `_ThreadConnectionSlot` immediately once a thread's `threading.local` dict is destroyed; tests verifying `QThread` cleanup must call `qthread.wait()` (not only await `finished`), and `close_thread_connection()` provides an immediate deterministic release API.
- **Legacy `.pklz` edge cases** → Unit tests verify protocols 0, 2, and 4 plus NumPy 1.x/2.x prefixes and dual-import module paths; any future legitimate symbol can be added cleanly in one centralized allowlist helper in `hash_table.py`.
- **Mid-transaction `close_thread_connection()` misuse** → Failing fast with `DatabaseError` prevents closing a connection out from under an active `with db.transaction():` block.
