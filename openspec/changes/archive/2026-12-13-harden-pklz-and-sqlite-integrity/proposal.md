# Proposal

## Why

Loading `.pklz` acoustic databases currently uses an unrestricted `pickle.Unpickler`, exposing users to arbitrary code execution (RCE) whenever untrusted archives are scanned, inspected, or matched, while unclosed `gzip.open()` handles risk truncated archives and Windows file locks. Simultaneously, `MigrationManager` runs `conn.executescript()` inside `DatabaseManager.transaction()`, breaking DDL atomicity on mid-migration failure, and ephemeral worker threads leak thread-local SQLite connections that are never closed on application exit.

## What Changes

- Restrict `_NumpyCoreCompatUnpickler.find_class()` in `src/core/fingerprinter/audfprint/hash_table.py` to an explicit allowlist, resolve `HashTable` via a safe unpickling stub that blocks `HashTable.__init__` invocation and dual-import identity mismatches, validate required `HashTable` attributes before mutating `self`, and close `gzip.open()` handles via context managers in `save()` and `load_pkl()`.
- Replace `conn.executescript()` in `MigrationManager.apply_all()` and `rollback_to()` with transactional per-statement execution while preserving the `Migration(version, name, up_sql, down_sql)` contract.
- Add deterministic per-thread connection cleanup (`close_thread_connection()`), `open_connection_count`, context-manager support, and automatic thread-exit finalization via `weakref.finalize` to `DatabaseManager`.
- Close `db_manager` on startup failure inside `bootstrap_application()`, connect `app.aboutToQuit` to `db_manager.close`, and close `db_manager` in `src/main.py:main()`'s `finally` block without coupling `MainWindow` to `DatabaseManager`.

## Capabilities

### New Capabilities
- `pklz-deserialization-safety`: Allowlisted `.pklz` unpickling, safe `HashTable` stub construction, pre-mutation attribute validation, graceful rejection across consumers, and deterministic gzip handle closure.
- `sqlite-integrity-and-lifecycle`: Atomic multi-statement SQLite migrations, bounded per-thread connection lifecycle, and clean database shutdown on exit or startup failure.

### Modified Capabilities
<!-- None — openspec/specs/ has no existing capability specs. -->

## Non-Goals

- Migrating `.pklz` away from pickle to a non-executable format (e.g., `.npz` + JSON).
- Modifying other vendored `audfprint` modules beyond `hash_table.py`.
- Implementing full `QThread` cancellation/wait in `MainWindow.closeEvent` (covered by `fix-crossplatform-packaging-and-lifecycle`).
- Adding new SQLite schema versions (V4+).

## Key Risks

- **Legacy `.pklz` compatibility**: An overly narrow allowlist could reject community `.pklz` files created with Python 2 / NumPy 1.x. Mitigated by supporting protocols 0–5 reconstruction helpers (`copy_reg`/`copyreg._reconstructor`, `__builtin__`/`builtins.object`, `_codecs.encode`) and NumPy 1.x/2.x core namespaces.
- **SQL statement splitting**: Naive `;` splitting breaks quoted literals, comments, identifiers, or triggers. Mitigated with a quote/comment/identifier-aware scanner paired with `sqlite3.complete_statement()` and EOF remainder execution.
- **Premature DB close on shutdown**: Closing SQLite while the Qt event loop is active could fail in-flight queries. Mitigated by closing via `app.aboutToQuit` and `main()`'s `finally` block after `app.exec()` exits.

## Impact

- Affected code: `src/core/fingerprinter/audfprint/hash_table.py`, `src/core/database/migrations.py`, `src/core/database/connection.py`, `src/main.py`, and unit/integration tests under `tests/unit/` and `tests/integration/`.
- No new dependencies; zero changes to existing SQLite V1–V3 schemas or `MainWindow` signatures.
