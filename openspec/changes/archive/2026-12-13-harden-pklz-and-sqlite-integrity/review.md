# Goldfish Review

## Findings

### Blocker
1. **Dual-import `HashTable` class identity mismatch** (`src/core/fingerprinter/audfprint/hash_table.py:95`, `src/core/fingerprinter/builder.py:54-59,222-230`, `tests/unit/test_dependency_doctor.py:115,140-141`): Loading `hash_table.py` under both `"hash_table"` and `"src.core.fingerprinter.audfprint.hash_table"` produces distinct class objects, causing `super().find_class()` + `isinstance(temp, HashTable)` to fail on valid `.pklz` files.
2. **Direct `HashTable` return from `find_class()` allows `HashTable.__init__()` via `REDUCE` / argument-bearing `NEWOBJ`** (`src/core/fingerprinter/audfprint/hash_table.py:97-108,237-243,286-302`): Crafted `.pklz` streams could invoke `HashTable(filename=...)` (Windows SMB/NTLMv2 leak or arbitrary file read) or `HashTable(hashbits=30, depth=1000)` (OOM DoS).

### Major
3. **`_split_sql_statements` omitted EOF remainder and SQLite `[...]` / `` `...` `` identifier quoting** (`src/core/database/migrations.py:205,231`): Dropping incomplete EOF remainders would silently skip trailing semicolon-less statements or commit partial DDL when trailing SQL is malformed/unterminated; apostrophes inside `[...]` or `` `...` `` identifiers would desynchronize scanning.
4. **`DatabaseManager` thread-connection cleanup lacked mid-transaction handling, independent rollback/close error guards, finalizer detachment, and lock-safe `_local` swap** (`src/core/database/connection.py:42,133-176,214-226`): Calling `close_thread_connection()` during `tx_depth > 0` would corrupt active transactions; rollback errors in a single `try` could skip `conn.close()`; dead finalizers stayed registered; replacing `self._local` inside `self._lock` relied on lock re-entrancy.
5. **Startup failure leak in `bootstrap_application()` and unnecessary `MainWindow` coupling** (`src/main.py:50-134`, `src/ui/main_window.py:52-85`): Exceptions after `DatabaseManager` instantiation leaked open SQLite connections, and passing `db_manager` through `MainWindow` coupled the UI shell to `DatabaseManager` solely to close it in `main()`.
6. **Empty/partial `HashTable` shells pass `isinstance(temp, HashTable)`** (`src/core/fingerprinter/audfprint/hash_table.py:257-285`): Crafted shells missing required attributes could partially mutate `self` before failing with `AttributeError`.

### Nit
7. **`QThread` exit timing in tests** (`specs/sqlite-integrity-and-lifecycle/spec.md`): PySide6 `QThread.finished` fires before OS thread exit destroys `threading.local`; tests asserting `open_connection_count` must call `qthread.wait()`.
8. **Minor design precision** (`design.md`, `src/core/fingerprinter/audfprint/hash_table.py:224,253`): `("_codecs", "encode")` also occurs in protocol 2; `hash_table.py` should switch `if file_object:` to `if file_object is not None:`; removed inaccurate note claiming existing tests reference `_open_connections`.

## Decisions & Applied Updates

- **Approved & applied #1 and #2 (Blockers)**: Updated `proposal.md`, `specs/pklz-deserialization-safety/spec.md`, and `design.md` to resolve both `("hash_table", "HashTable")` and `("src.core.fingerprinter.audfprint.hash_table", "HashTable")` directly to a private `_SafeHashTableStub(HashTable)` whose `__new__` rejects arguments and returns `object.__new__(HashTable)` and whose `__init__` raises `pickle.UnpicklingError`. Zero Blockers remain.
- **Approved & applied #3 (Major)**: Updated `specs/sqlite-integrity-and-lifecycle/spec.md` and `design.md` to emit non-empty EOF remainders to `conn.execute()` and track `[...]` / `` `...` `` / `""` SQLite identifiers.
- **Approved & applied #4 (Major)**: Updated `specs/sqlite-integrity-and-lifecycle/spec.md` and `design.md` with `_safe_close_connection()` (separate rollback/close `sqlite3.Error` guards), `DatabaseError` rejection when `close_thread_connection()` is called with `tx_depth > 0`, `tx_depth`/`tx_aborted` reset, `finalizer.detach()`, and releasing `old_local` outside `self._lock`.
- **Approved & applied #5 (Major — Option A)**: Updated `proposal.md`, `specs/sqlite-integrity-and-lifecycle/spec.md`, and `design.md` to wrap post-`DatabaseManager` startup in `bootstrap_application()` with `try/except: db_manager.close(); raise`, connect `app.aboutToQuit.connect(db_manager.close)`, factor `_bootstrap_with_resources()` for `main()`'s `finally: db_manager.close()`, and keep `MainWindow` completely decoupled from `DatabaseManager`.
- **Approved & applied #6 (Major)**: Updated `specs/pklz-deserialization-safety/spec.md` and `design.md` to validate all required `HashTable` attributes before mutating `self` in `load_pkl()`.
- **Approved & applied #7 and #8 (Nits)**: Added `qthread.wait()` clarification to `specs/sqlite-integrity-and-lifecycle/spec.md` and `design.md`, documented protocol 0–2 for `_codecs.encode`, specified `if file_object is not None:`, and removed the inaccurate `_open_connections` test note.
