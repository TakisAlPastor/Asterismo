# sqlite-integrity-and-lifecycle Specification

## Purpose

Defines atomic transactional execution for multi-statement SQLite schema migrations, bounded per-thread SQLite connection cleanup, and deterministic database shutdown across Windows, Linux, and macOS.

## Requirements

### Requirement: Atomic Multi-Statement SQLite Migrations
`MigrationManager.apply_all()` and `MigrationManager.rollback_to()` SHALL execute each SQL statement inside `DatabaseManager.transaction()` via `conn.execute()` rather than `conn.executescript()`, preserving backwards compatibility with `Migration(version, name, up_sql, down_sql)`.

#### Scenario: Failed multi-statement migration rolls back all prior DDL atomically
- **GIVEN** a multi-statement `Migration` (file-backed WAL or `:memory:`) whose first statements create tables/indexes and a later statement fails with a SQLite error
- **WHEN** `MigrationManager.apply_all()` runs
- **THEN** it SHALL raise `DatabaseError`, all tables and indexes created by earlier statements in that migration SHALL be rolled back, and `current_version()` SHALL remain unchanged.

#### Scenario: Failed multi-statement rollback restores prior schema atomically
- **GIVEN** an applied multi-statement `Migration` whose `down_sql` drops one object and then fails on a subsequent statement
- **WHEN** `MigrationManager.rollback_to()` runs
- **THEN** it SHALL raise `DatabaseError`, the dropped object SHALL remain intact after rollback, and `current_version()` SHALL remain unchanged.

#### Scenario: SQL statement splitting handles comments, quoted identifiers, triggers, and EOF remainders
- **GIVEN** a migration SQL string containing single-quoted literals with semicolons or `''` escapes, double-quoted (`""`), bracket (`[...]`), or backtick (`` `...` ``) identifiers with embedded quotes, `--` and `/* ... */` comments, multiple statements on one line, a `CREATE TRIGGER ... BEGIN ...; END;` block, or a final statement without a trailing semicolon
- **WHEN** the migration is applied or rolled back
- **THEN** each complete SQL statement (including a non-empty trailing statement at EOF) SHALL be executed individually in order without syntax errors or premature splitting.

#### Scenario: Malformed or unterminated trailing SQL at EOF triggers full atomic rollback
- **GIVEN** a migration containing a valid first statement followed by malformed or unterminated SQL at EOF (for example an unterminated string literal or incomplete `CREATE TRIGGER`)
- **WHEN** `MigrationManager.apply_all()` runs
- **THEN** the non-empty EOF remainder SHALL be passed to `conn.execute()`, raising `DatabaseError` and rolling back the earlier valid statement atomically.

#### Scenario: Existing V1, V2, and V3 migrations remain backwards-compatible
- **GIVEN** an empty database or an existing database at V1, V2, or V3
- **WHEN** `MigrationManager(db, migrations=ALL_MIGRATIONS).apply_all()` and `rollback_to(0)` execute
- **THEN** all existing tables, indexes, and `schema_migrations` entries SHALL be created and rolled back identically to the existing V1–V3 schema contract.

### Requirement: Bounded Per-Thread SQLite Connection Lifecycle
`DatabaseManager` SHALL provide explicit per-thread connection closure, connection count observability, context-manager support, and automatic cleanup when ephemeral worker threads exit.

#### Scenario: Explicit thread connection release closes only the calling thread's connection
- **GIVEN** a file-backed `DatabaseManager` with open connections on multiple threads and no active transaction on the calling thread
- **WHEN** a worker thread calls `db.close_thread_connection()`
- **THEN** that thread's SQLite connection SHALL be safely rolled back and closed, its thread-local transaction state SHALL reset, its finalizer SHALL be detached, `close_thread_connection()` SHALL return `True`, `db.open_connection_count` SHALL decrement by 1, and other threads' connections SHALL remain usable.

#### Scenario: Explicit thread connection release rejects calls during an active transaction
- **GIVEN** a file-backed `DatabaseManager` inside an active `with db.transaction():` scope (`tx_depth > 0`) on the calling thread
- **WHEN** `db.close_thread_connection()` is called
- **THEN** it SHALL raise `DatabaseError` without closing or corrupting the active transactional connection.

#### Scenario: Explicit thread connection release is a safe no-op for in-memory or unconnected threads
- **GIVEN** an in-memory `DatabaseManager` or a thread that has not opened a file-backed connection
- **WHEN** `db.close_thread_connection()` is called
- **THEN** it SHALL return `False` without closing the shared `:memory:` connection or raising an error.

#### Scenario: Ephemeral worker threads automatically release SQLite connections on exit
- **GIVEN** a file-backed `DatabaseManager` accessed by short-lived worker threads (`threading.Thread`, `ThreadPoolExecutor`, or `QThread`) that exit without calling `close_thread_connection()`
- **WHEN** those threads have fully terminated (for `QThread`, after `qthread.wait()` completes, not merely the `finished` signal) and garbage collection runs
- **THEN** their thread-local SQLite connections SHALL be automatically closed and untracked so `db.open_connection_count` returns to the count of live threads only.

#### Scenario: Cross-thread close and context-manager exit are idempotent
- **GIVEN** a `DatabaseManager` used with `with DatabaseManager(path) as db:` or closed explicitly from another thread while worker finalizers are registered
- **WHEN** `db.close()` runs multiple times or races with thread-exit finalization
- **THEN** all open connections SHALL be rolled back and closed cleanly without raising `sqlite3.Error`, and `db.open_connection_count` SHALL be `0`.

### Requirement: Deterministic Database Shutdown on Application Exit
The desktop application entrypoint SHALL close its `DatabaseManager` cleanly on startup failure and after the Qt event loop terminates, without coupling `MainWindow` to `DatabaseManager`.

#### Scenario: Startup failure during bootstrap closes the database manager
- **GIVEN** `src/main.py:bootstrap_application()` after `DatabaseManager` has been created and migrations have opened a connection
- **WHEN** any subsequent initialization step (such as settings loading, directory creation, or `MainWindow` construction) raises an exception
- **THEN** `db_manager.close()` SHALL execute before the exception propagates so no SQLite connections or WAL locks leak.

#### Scenario: Application exit closes the database manager without coupling MainWindow
- **GIVEN** the application initialized via `bootstrap_application()` and launched via `src/main.py:main()`
- **WHEN** the Qt event loop exits normally (triggering `app.aboutToQuit`) or `main()` terminates via an unhandled exception
- **THEN** `bootstrap_application()` SHALL preserve its `(QApplication, MainWindow)` return signature with zero changes to `MainWindow`, and `db_manager.close()` SHALL run deterministically so WAL sidecars (`-wal`/`-shm`) are released on Windows and file descriptors are reclaimed on Linux/macOS.

### Requirement: V4 Catalog Track Cache Schema Migration
`MIGRATION_V4` (`004_pklz_track_cache`) SHALL atomically create `pklz_track_cache` keyed by `catalog_id` with `ON DELETE CASCADE` to `pklz_catalog(id)`, upgrade existing V1–V3 SQLite databases without altering existing `pklz_catalog` rows, and roll back cleanly to V3 or V0.

#### Scenario: Upgrading an existing V3 database applies V4 atomically without data loss
- **GIVEN** an existing SQLite database at schema version 3 containing `pklz_catalog`, `scan_candidates`, and `scan_matches` rows
- **WHEN** `MigrationManager(db, migrations=ALL_MIGRATIONS).apply_all()` runs on Windows, Linux, or macOS
- **THEN** `pklz_track_cache` SHALL be created inside a single transaction, `current_version()` SHALL advance to `4`, and all existing V1–V3 rows SHALL remain intact.

#### Scenario: Deleting a pklz_catalog row cascades to pklz_track_cache
- **GIVEN** a V4 SQLite database with a `pklz_catalog` entry and a corresponding `pklz_track_cache` row
- **WHEN** the `pklz_catalog` entry is deleted
- **THEN** the associated `pklz_track_cache` row SHALL be deleted automatically via `ON DELETE CASCADE`.

#### Scenario: Rolling back V4 drops pklz_track_cache cleanly
- **GIVEN** a database at schema version 4
- **WHEN** `MigrationManager.rollback_to(3)` or `rollback_to(0)` executes
- **THEN** `pklz_track_cache` SHALL be dropped cleanly inside a transaction and `current_version()` SHALL match the target version without errors.

### Requirement: Conservative Per-Connection SQLite Page Cache Budget
`DatabaseManager` SHALL configure every new file-backed WAL and in-memory SQLite connection with a conservative per-connection page cache limit (`SQLITE_CACHE_SIZE_KB = -16000`, 16 MB) to bound long-running multi-thread worker memory retention across Windows, Linux, and macOS.

#### Scenario: File-backed WAL and in-memory connections apply the 16 MB cache_size pragma
- **GIVEN** a new file-backed WAL or `:memory:` `DatabaseManager` on Windows, Linux, or macOS
- **WHEN** a connection is opened on the main thread or on background worker threads
- **THEN** `PRAGMA cache_size;` SHALL report `-16000` (16 MB) on every connection while preserving WAL journal mode, foreign keys, synchronous mode, busy timeout, and transaction semantics.
