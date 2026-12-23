# Spec Delta

## ADDED Requirements

### Requirement: Conservative Per-Connection SQLite Page Cache Budget
`DatabaseManager` SHALL configure every new file-backed WAL and in-memory SQLite connection with a conservative per-connection page cache limit (`SQLITE_CACHE_SIZE_KB = -16000`, 16 MB) to bound long-running multi-thread worker memory retention across Windows, Linux, and macOS.

#### Scenario: File-backed WAL and in-memory connections apply the 16 MB cache_size pragma
- **GIVEN** a new file-backed WAL or `:memory:` `DatabaseManager` on Windows, Linux, or macOS
- **WHEN** a connection is opened on the main thread or on background worker threads
- **THEN** `PRAGMA cache_size;` SHALL report `-16000` (16 MB) on every connection while preserving WAL journal mode, foreign keys, synchronous mode, busy timeout, and transaction semantics.
