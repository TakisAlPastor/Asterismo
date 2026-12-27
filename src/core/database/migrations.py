"""Transactional schema migration engine.

Tracks applied schema versions and supports clean rollbacks.
"""
from __future__ import annotations

from dataclasses import dataclass
import sqlite3

from src.core.config.constants import (
    MIGRATION_V1_NAME,
    MIGRATION_V1_VERSION,
    MIGRATION_V2_NAME,
    MIGRATION_V2_VERSION,
    MIGRATION_V3_NAME,
    MIGRATION_V3_VERSION,
    MIGRATION_V4_NAME,
    MIGRATION_V4_VERSION,
    MIGRATION_V5_NAME,
    MIGRATION_V5_VERSION,
    MIGRATION_V6_NAME,
    MIGRATION_V6_VERSION,
)
from src.core.database.connection import DatabaseError, DatabaseManager


@dataclass(frozen=True, slots=True)
class Migration:
    """Represents a discrete database schema migration."""

    version: int
    name: str
    up_sql: str
    down_sql: str


# V1: Only settings and migrations table
MIGRATION_V1 = Migration(
    version=MIGRATION_V1_VERSION,
    name=MIGRATION_V1_NAME,
    up_sql="""
    CREATE TABLE IF NOT EXISTS app_settings (
        key TEXT PRIMARY KEY NOT NULL,
        value_json TEXT NOT NULL,
        updated_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    """,
    down_sql="""
    DROP TABLE IF EXISTS app_settings;
    """,
)

# V2: Harvester queue, items deduplication, and pklz catalog
MIGRATION_V2 = Migration(
    version=MIGRATION_V2_VERSION,
    name=MIGRATION_V2_NAME,
    up_sql="""
    CREATE TABLE IF NOT EXISTS harvest_queue (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        raw_url TEXT NOT NULL,
        normalized_url TEXT NOT NULL UNIQUE,
        source_type TEXT NOT NULL,
        prefix_label TEXT NOT NULL,
        title TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending',
        total_items INTEGER NOT NULL DEFAULT 0,
        completed_items INTEGER NOT NULL DEFAULT 0,
        skipped_items INTEGER NOT NULL DEFAULT 0,
        error_message TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now'))
    );

    CREATE INDEX IF NOT EXISTS idx_harvest_queue_status ON harvest_queue(status);

    CREATE TABLE IF NOT EXISTS harvest_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id INTEGER NOT NULL,
        item_key TEXT NOT NULL UNIQUE,
        title TEXT NOT NULL DEFAULT '',
        source_url TEXT NOT NULL DEFAULT '',
        duration_seconds REAL,
        status TEXT NOT NULL DEFAULT 'pending',
        pklz_filename TEXT NOT NULL DEFAULT '',
        fingerprinted_at TEXT,
        FOREIGN KEY (task_id) REFERENCES harvest_queue(id) ON DELETE CASCADE
    );

    CREATE INDEX IF NOT EXISTS idx_harvest_items_task_status ON harvest_items(task_id, status);

    CREATE TABLE IF NOT EXISTS pklz_catalog (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        file_path TEXT NOT NULL UNIQUE,
        file_name TEXT NOT NULL,
        prefix_label TEXT NOT NULL,
        batch_index INTEGER NOT NULL DEFAULT 1,
        track_count INTEGER NOT NULL DEFAULT 0,
        total_hashes INTEGER NOT NULL DEFAULT 0,
        file_size_bytes INTEGER NOT NULL DEFAULT 0,
        sha256_hash TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now'))
    );

    CREATE INDEX IF NOT EXISTS idx_pklz_catalog_prefix ON pklz_catalog(prefix_label);
    """,
    down_sql="""
    DROP INDEX IF EXISTS idx_pklz_catalog_prefix;
    DROP TABLE IF EXISTS pklz_catalog;
    DROP INDEX IF EXISTS idx_harvest_items_task_status;
    DROP TABLE IF EXISTS harvest_items;
    DROP INDEX IF EXISTS idx_harvest_queue_status;
    DROP TABLE IF EXISTS harvest_queue;
    """,
)

# V3: Scan candidates and matches
MIGRATION_V3 = Migration(
    version=MIGRATION_V3_VERSION,
    name=MIGRATION_V3_NAME,
    up_sql="""
    CREATE TABLE IF NOT EXISTS scan_candidates (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        file_path TEXT NOT NULL UNIQUE,
        file_name TEXT NOT NULL,
        relative_path TEXT NOT NULL,
        file_size_bytes INTEGER NOT NULL,
        duration_seconds REAL,
        status TEXT NOT NULL DEFAULT 'pending',
        quick_scanned_at TEXT,
        long_scanned_at TEXT,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now'))
    );

    CREATE INDEX IF NOT EXISTS idx_scan_candidates_status ON scan_candidates(status);

    CREATE TABLE IF NOT EXISTS scan_matches (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        candidate_id INTEGER NOT NULL,
        engine TEXT NOT NULL DEFAULT 'audfprint',
        matched_track TEXT NOT NULL,
        matched_database TEXT NOT NULL,
        aligned_hashes INTEGER NOT NULL DEFAULT 0,
        raw_hashes INTEGER NOT NULL DEFAULT 0,
        offset_seconds REAL NOT NULL DEFAULT 0.0,
        confidence REAL NOT NULL DEFAULT 0.0,
        details_json TEXT NOT NULL DEFAULT '{}',
        matched_at TEXT NOT NULL DEFAULT (datetime('now')),
        FOREIGN KEY (candidate_id) REFERENCES scan_candidates(id) ON DELETE CASCADE
    );

    CREATE INDEX IF NOT EXISTS idx_scan_matches_candidate ON scan_matches(candidate_id);
    """,
    down_sql="""
    DROP INDEX IF EXISTS idx_scan_matches_candidate;
    DROP TABLE IF EXISTS scan_matches;
    DROP INDEX IF EXISTS idx_scan_candidates_status;
    DROP TABLE IF EXISTS scan_candidates;
    """,
)

# V4: Cached .pklz track name lists for instant catalog inspection
MIGRATION_V4 = Migration(
    version=MIGRATION_V4_VERSION,
    name=MIGRATION_V4_NAME,
    up_sql="""
    CREATE TABLE IF NOT EXISTS pklz_track_cache (
        catalog_id INTEGER PRIMARY KEY,
        track_names_json TEXT NOT NULL,
        updated_at TEXT NOT NULL DEFAULT (datetime('now')),
        FOREIGN KEY (catalog_id) REFERENCES pklz_catalog(id) ON DELETE CASCADE
    );
    """,
    down_sql="""
    DROP TABLE IF EXISTS pklz_track_cache;
    """,
)

# V5: Multi-source .pklz library registry with single built-in folder invariant
MIGRATION_V5 = Migration(
    version=MIGRATION_V5_VERSION,
    name=MIGRATION_V5_NAME,
    up_sql="""
    CREATE TABLE IF NOT EXISTS library_sources (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source_path TEXT NOT NULL UNIQUE,
        source_type TEXT NOT NULL CHECK (source_type IN ('folder', 'file')),
        is_builtin INTEGER NOT NULL DEFAULT 0 CHECK (is_builtin IN (0, 1)),
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now')),
        CHECK (is_builtin = 0 OR source_type = 'folder')
    );

    CREATE INDEX IF NOT EXISTS idx_library_sources_type ON library_sources(source_type);

    CREATE UNIQUE INDEX IF NOT EXISTS idx_library_sources_single_builtin
        ON library_sources(is_builtin) WHERE is_builtin = 1;
    """,
    down_sql="""
    DROP INDEX IF EXISTS idx_library_sources_single_builtin;
    DROP INDEX IF EXISTS idx_library_sources_type;
    DROP TABLE IF EXISTS library_sources;
    """,
)

# V6: Harvester resilience tracking (failed counts, per-item errors, staged paths)
MIGRATION_V6 = Migration(
    version=MIGRATION_V6_VERSION,
    name=MIGRATION_V6_NAME,
    up_sql="""
    ALTER TABLE harvest_queue ADD COLUMN failed_items INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE harvest_items ADD COLUMN error_message TEXT NOT NULL DEFAULT '';
    ALTER TABLE harvest_items ADD COLUMN local_path TEXT NOT NULL DEFAULT '';
    """,
    down_sql="""
    ALTER TABLE harvest_items DROP COLUMN local_path;
    ALTER TABLE harvest_items DROP COLUMN error_message;
    ALTER TABLE harvest_queue DROP COLUMN failed_items;
    """,
)

ALL_MIGRATIONS: tuple[Migration, ...] = (
    MIGRATION_V1,
    MIGRATION_V2,
    MIGRATION_V3,
    MIGRATION_V4,
    MIGRATION_V5,
    MIGRATION_V6,
)


def _split_sql_statements(sql: str) -> list[str]:
    """Split a SQLite script into individual executable statements.

    Tracks SQLite lexical contexts (single-quoted literals, double-quoted,
    bracketed, and backticked identifiers, plus ``--`` and ``/* ... */``
    comments) and validates semicolon boundaries with
    ``sqlite3.complete_statement()`` so compound blocks such as
    ``CREATE TRIGGER ... BEGIN ...; END;`` are kept intact.

    Any non-empty, non-comment remainder at EOF (whether a valid semicolon-less
    statement or malformed/unterminated SQL) is emitted as a final statement so
    ``conn.execute()`` either executes it or raises ``sqlite3.Error``.
    """
    statements: list[str] = []
    buf: list[str] = []
    has_sql_token = False
    length = len(sql)
    i = 0

    while i < length:
        ch = sql[i]

        # Line comment: -- ... \n
        if ch == "-" and i + 1 < length and sql[i + 1] == "-":
            start = i
            i += 2
            while i < length and sql[i] != "\n":
                i += 1
            if i < length:
                i += 1
            buf.append(sql[start:i])
            continue

        # Block comment: /* ... */
        if ch == "/" and i + 1 < length and sql[i + 1] == "*":
            start = i
            i += 2
            while i + 1 < length and not (sql[i] == "*" and sql[i + 1] == "/"):
                i += 1
            if i + 1 < length:
                i += 2
            else:
                i = length
            buf.append(sql[start:i])
            continue

        # Single-quoted literal, double-quoted or backticked identifier (doubled escape)
        if ch in ("'", '"', "`"):
            quote = ch
            has_sql_token = True
            start = i
            i += 1
            while i < length:
                if sql[i] == quote:
                    i += 1
                    if i < length and sql[i] == quote:
                        i += 1
                        continue
                    break
                i += 1
            buf.append(sql[start:i])
            continue

        # Bracketed identifier: [...]
        if ch == "[":
            has_sql_token = True
            start = i
            i += 1
            while i < length and sql[i] != "]":
                i += 1
            if i < length:
                i += 1
            buf.append(sql[start:i])
            continue

        # Statement terminator candidate outside quotes/comments
        if ch == ";":
            if not has_sql_token:
                buf.clear()
                i += 1
                continue
            buf.append(ch)
            candidate = "".join(buf).strip()
            if sqlite3.complete_statement(candidate):
                statements.append(candidate)
                buf.clear()
                has_sql_token = False
            i += 1
            continue

        if not ch.isspace():
            has_sql_token = True
        buf.append(ch)
        i += 1

    if has_sql_token:
        remainder = "".join(buf).strip()
        if remainder:
            statements.append(remainder)

    return statements


class MigrationManager:
    """Executes schema migrations in transactional sequence."""

    def __init__(
        self,
        db: DatabaseManager,
        migrations: tuple[Migration, ...] = ALL_MIGRATIONS,
    ) -> None:
        self._db = db
        # Sort migrations ascending by version
        self._migrations = tuple(sorted(migrations, key=lambda m: m.version))

    def ensure_migrations_table(self) -> None:
        """Create schema_migrations table if not already present."""
        with self._db.transaction() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    applied_at TEXT NOT NULL DEFAULT (datetime('now'))
                );
                """
            )

    def current_version(self) -> int:
        """Return the highest applied schema version or 0."""
        self.ensure_migrations_table()
        row = self._db.query_one(
            "SELECT COALESCE(MAX(version), 0) AS version FROM schema_migrations")
        if row is None:
            return 0
        return int(row["version"])

    def apply_all(self) -> int:
        """Apply all pending migrations in ascending order. Returns count of applied migrations."""
        self.ensure_migrations_table()
        current = self.current_version()
        applied_count = 0

        for migration in self._migrations:
            if migration.version > current:
                with self._db.transaction() as conn:
                    try:
                        for stmt in _split_sql_statements(migration.up_sql):
                            conn.execute(stmt)
                        conn.execute(
                            "INSERT INTO schema_migrations (version, name) VALUES (?, ?)",
                            (migration.version, migration.name),
                        )
                        applied_count += 1
                    except sqlite3.Error as err:
                        raise DatabaseError(
                            f"Migration {migration.version} ({migration.name}) failed: {err}"
                        ) from err

        return applied_count

    def rollback_to(self, target_version: int) -> int:
        """Rollback migrations with version > target_version in reverse order. Returns count of rolled back migrations."""
        self.ensure_migrations_table()
        current = self.current_version()
        if target_version >= current:
            return 0

        rolled_back_count = 0
        # Iterate in reverse version order
        for migration in reversed(self._migrations):
            if migration.version <= current and migration.version > target_version:
                with self._db.transaction() as conn:
                    try:
                        for stmt in _split_sql_statements(migration.down_sql):
                            conn.execute(stmt)
                        conn.execute(
                            "DELETE FROM schema_migrations WHERE version = ?",
                            (migration.version,),
                        )
                        rolled_back_count += 1
                    except sqlite3.Error as err:
                        raise DatabaseError(
                            f"Rollback of migration {migration.version} ({migration.name}) failed: {err}"
                        ) from err

        return rolled_back_count
