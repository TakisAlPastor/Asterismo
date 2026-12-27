"""Unit tests for SQLite schema migrations (V1-V5), atomicity, and rollbacks."""
from __future__ import annotations

from collections.abc import Iterator
import json
from pathlib import Path
import pytest

from src.core.config.constants import (
    MEMORY_DB_TARGET,
    MIGRATION_V1_VERSION,
    MIGRATION_V2_VERSION,
    MIGRATION_V3_VERSION,
    MIGRATION_V4_VERSION,
    MIGRATION_V5_VERSION,
    MIGRATION_V6_VERSION,
)
from src.core.database.connection import DatabaseError, DatabaseManager
from src.core.database.migrations import (
    ALL_MIGRATIONS,
    MIGRATION_V1,
    MIGRATION_V2,
    MIGRATION_V3,
    MIGRATION_V4,
    MIGRATION_V5,
    MIGRATION_V6,
    Migration,
    MigrationManager,
)


@pytest.fixture
def empty_db() -> Iterator[DatabaseManager]:
    """Fresh in-memory SQLite database with no migrations applied."""
    db = DatabaseManager(MEMORY_DB_TARGET)
    yield db
    db.close()


def test_migration_manager_apply_and_rollback_v1(empty_db: DatabaseManager) -> None:
    """Verify applying V1 migration creates app_settings and rollback drops it."""
    manager = MigrationManager(empty_db, migrations=(MIGRATION_V1,))

    assert manager.current_version() == 0

    applied = manager.apply_all()
    assert applied == 1
    assert manager.current_version() == MIGRATION_V1_VERSION

    row = empty_db.query_one(
        "SELECT count(*) as cnt FROM sqlite_master WHERE type='table' AND name='app_settings'"
    )
    assert row is not None and row["cnt"] == 1

    rolled_back = manager.rollback_to(0)
    assert rolled_back == 1
    assert manager.current_version() == 0

    row_after = empty_db.query_one(
        "SELECT count(*) as cnt FROM sqlite_master WHERE type='table' AND name='app_settings'"
    )
    assert row_after is not None and row_after["cnt"] == 0


def test_migration_manager_is_idempotent(empty_db: DatabaseManager) -> None:
    """Verify subsequent calls to apply_all() do not re-apply existing migrations."""
    manager = MigrationManager(empty_db, migrations=(MIGRATION_V1,))

    assert manager.apply_all() == 1
    assert manager.apply_all() == 0
    assert manager.current_version() == MIGRATION_V1_VERSION


def test_migration_v2_apply_and_rollback_to_v1(empty_db: DatabaseManager) -> None:
    """Verify V2 creates harvest/catalog tables and rollback to V1 preserves V1 data."""
    manager = MigrationManager(empty_db, migrations=(MIGRATION_V1, MIGRATION_V2))

    assert manager.apply_all() == 2
    assert manager.current_version() == MIGRATION_V2_VERSION

    for table_name in ("harvest_queue", "harvest_items", "pklz_catalog"):
        row = empty_db.query_one(
            "SELECT count(*) as cnt FROM sqlite_master WHERE type='table' AND name=?;",
            (table_name,),
        )
        assert row is not None and row["cnt"] == 1, f"Table {table_name} missing"

    payload = json.dumps({"test": 123})
    empty_db.execute(
        "INSERT INTO app_settings (key, value_json) VALUES (?, ?);",
        ("test_key", payload),
    )

    assert manager.rollback_to(MIGRATION_V1_VERSION) == 1
    assert manager.current_version() == MIGRATION_V1_VERSION

    for table_name in ("harvest_queue", "harvest_items", "pklz_catalog"):
        row = empty_db.query_one(
            "SELECT count(*) as cnt FROM sqlite_master WHERE type='table' AND name=?;",
            (table_name,),
        )
        assert row is not None and row["cnt"] == 0, f"Table {table_name} was not dropped"

    preserved = empty_db.query_one(
        "SELECT value_json FROM app_settings WHERE key = ?;",
        ("test_key",),
    )
    assert preserved is not None and preserved["value_json"] == payload


def test_migration_v3_apply_and_rollback_to_v2(empty_db: DatabaseManager) -> None:
    """Verify applying V1-V3 migrations creates scan tables and rollback to V2 drops them."""
    manager = MigrationManager(
        empty_db, migrations=(MIGRATION_V1, MIGRATION_V2, MIGRATION_V3)
    )
    assert manager.apply_all() == 3
    assert manager.current_version() == MIGRATION_V3_VERSION

    for table_name in ("scan_candidates", "scan_matches"):
        row = empty_db.query_one(
            "SELECT count(*) as cnt FROM sqlite_master WHERE type='table' AND name=?;",
            (table_name,),
        )
        assert row is not None and row["cnt"] == 1, f"Table {table_name} missing"

    assert manager.rollback_to(MIGRATION_V2_VERSION) == 1
    assert manager.current_version() == MIGRATION_V2_VERSION

    for table_name in ("scan_candidates", "scan_matches"):
        row = empty_db.query_one(
            "SELECT count(*) as cnt FROM sqlite_master WHERE type='table' AND name=?;",
            (table_name,),
        )
        assert row is not None and row["cnt"] == 0, f"Table {table_name} was not dropped"


class TestAtomicMigrations:
    """Verify multi-statement migrations apply and roll back atomically."""

    @pytest.mark.parametrize("use_memory", [False, True], ids=["file_wal", "memory"])
    def test_apply_all_rolls_back_atomically_on_mid_migration_failure(
        self, tmp_path: Path, use_memory: bool
    ) -> None:
        """A failing statement mid-migration rolls back prior DDL/DML and preserves version."""
        target: Path | str = MEMORY_DB_TARGET if use_memory else tmp_path / "atomic_apply.db"
        db = DatabaseManager(target)
        try:
            failing_v2 = Migration(
                version=2,
                name="failing_v2",
                up_sql="""
                CREATE TABLE partial_table (id INTEGER PRIMARY KEY, label TEXT NOT NULL);
                INSERT INTO partial_table (label) VALUES ('should_not_persist');
                CREATE INDEX idx_broken ON nonexistent_table(col);
                """,
                down_sql="DROP TABLE IF EXISTS partial_table;",
            )
            manager = MigrationManager(db, migrations=(MIGRATION_V1, failing_v2))

            with pytest.raises(DatabaseError, match="Migration 2"):
                manager.apply_all()

            assert manager.current_version() == 1
            table_row = db.query_one(
                "SELECT count(*) AS cnt FROM sqlite_master WHERE type='table' AND name='partial_table';"
            )
            assert table_row is not None and table_row["cnt"] == 0
        finally:
            db.close()

    @pytest.mark.parametrize("use_memory", [False, True], ids=["file_wal", "memory"])
    def test_apply_all_rolls_back_atomically_on_malformed_eof_sql(
        self, tmp_path: Path, use_memory: bool
    ) -> None:
        """Malformed/unterminated trailing SQL at EOF raises DatabaseError and rolls back prior DDL."""
        target: Path | str = MEMORY_DB_TARGET if use_memory else tmp_path / "atomic_eof.db"
        db = DatabaseManager(target)
        try:
            malformed_v2 = Migration(
                version=2,
                name="malformed_eof_v2",
                up_sql=(
                    "CREATE TABLE eof_table (id INTEGER PRIMARY KEY, val TEXT);\n"
                    "INSERT INTO eof_table (val) VALUES ('unterminated_literal"
                ),
                down_sql="DROP TABLE IF EXISTS eof_table;",
            )
            manager = MigrationManager(db, migrations=(MIGRATION_V1, malformed_v2))

            with pytest.raises(DatabaseError, match="Migration 2"):
                manager.apply_all()

            assert manager.current_version() == 1
            table_row = db.query_one(
                "SELECT count(*) AS cnt FROM sqlite_master WHERE type='table' AND name='eof_table';"
            )
            assert table_row is not None and table_row["cnt"] == 0
        finally:
            db.close()

    @pytest.mark.parametrize("use_memory", [False, True], ids=["file_wal", "memory"])
    def test_rollback_to_rolls_back_atomically_on_mid_down_sql_failure(
        self, tmp_path: Path, use_memory: bool
    ) -> None:
        """A failing statement mid-rollback restores dropped tables and preserves current_version."""
        target: Path | str = MEMORY_DB_TARGET if use_memory else tmp_path / "atomic_rollback.db"
        db = DatabaseManager(target)
        try:
            v2_with_broken_down = Migration(
                version=2,
                name="broken_rollback_v2",
                up_sql="""
                CREATE TABLE keep_me (id INTEGER PRIMARY KEY, payload TEXT NOT NULL);
                INSERT INTO keep_me (payload) VALUES ('important_data');
                """,
                down_sql="""
                DROP TABLE keep_me;
                DROP TABLE nonexistent_table_without_if_exists;
                """,
            )
            manager = MigrationManager(db, migrations=(MIGRATION_V1, v2_with_broken_down))
            assert manager.apply_all() == 2
            assert manager.current_version() == 2

            with pytest.raises(DatabaseError, match="Rollback of migration 2"):
                manager.rollback_to(1)

            assert manager.current_version() == 2
            row = db.query_one("SELECT payload FROM keep_me;")
            assert row is not None and row["payload"] == "important_data"
        finally:
            db.close()

    @pytest.mark.parametrize("use_memory", [False, True], ids=["file_wal", "memory"])
    def test_all_migrations_and_trigger_migration_roundtrip(
        self, tmp_path: Path, use_memory: bool
    ) -> None:
        """Existing migrations and compound trigger migrations apply and roll back cleanly."""
        target: Path | str = MEMORY_DB_TARGET if use_memory else tmp_path / "all_migrations.db"
        db = DatabaseManager(target)
        try:
            next_version = ALL_MIGRATIONS[-1].version + 1
            expected_count = len(ALL_MIGRATIONS) + 1
            next_trigger = Migration(
                version=next_version,
                name=f"trigger_test_v{next_version}",
                up_sql="""
                CREATE TABLE trigger_audit (id INTEGER PRIMARY KEY, msg TEXT NOT NULL);
                CREATE TRIGGER trg_settings_audit AFTER INSERT ON app_settings
                BEGIN
                    INSERT INTO trigger_audit (msg) VALUES ('added; ' || NEW.key);
                END;
                """,
                down_sql="""
                DROP TRIGGER IF EXISTS trg_settings_audit;
                DROP TABLE IF EXISTS trigger_audit;
                """,
            )
            manager = MigrationManager(db, migrations=(*ALL_MIGRATIONS, next_trigger))

            assert manager.apply_all() == expected_count
            assert manager.current_version() == next_version

            db.execute(
                "INSERT INTO app_settings (key, value_json) VALUES (?, ?);",
                ("theme", '"dark"'),
            )
            audit = db.query_one("SELECT msg FROM trigger_audit;")
            assert audit is not None and audit["msg"] == "added; theme"

            assert manager.rollback_to(0) == expected_count
            assert manager.current_version() == 0
            remaining_tables = db.query_all(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name != 'schema_migrations' AND name NOT LIKE 'sqlite_%';"
            )
            assert remaining_tables == []
        finally:
            db.close()

    @pytest.mark.parametrize("use_memory", [False, True], ids=["file_wal", "memory"])
    def test_migration_v4_upgrade_from_v3_cascade_and_rollback(
        self, tmp_path: Path, use_memory: bool
    ) -> None:
        """MIGRATION_V4 upgrades V3 without data loss, enforces ON DELETE CASCADE, and rolls back."""
        target: Path | str = MEMORY_DB_TARGET if use_memory else tmp_path / "v4_upgrade.db"
        db = DatabaseManager(target)
        try:
            v3_manager = MigrationManager(
                db, migrations=(MIGRATION_V1, MIGRATION_V2, MIGRATION_V3)
            )
            assert v3_manager.apply_all() == 3
            assert v3_manager.current_version() == MIGRATION_V3_VERSION

            db.execute(
                """
                INSERT INTO pklz_catalog (
                    file_path, file_name, prefix_label, batch_index,
                    track_count, total_hashes, file_size_bytes, sha256_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """,
                ("/tmp/db1.pklz", "db1.pklz", "pack", 1, 2, 100, 512, "abc123"),
            )
            cat_row = db.query_one("SELECT id FROM pklz_catalog WHERE file_name = ?;", ("db1.pklz",))
            assert cat_row is not None
            catalog_id = int(cat_row["id"])

            v4_manager = MigrationManager(
                db, migrations=(MIGRATION_V1, MIGRATION_V2, MIGRATION_V3, MIGRATION_V4)
            )
            assert v4_manager.apply_all() == 1
            assert v4_manager.current_version() == MIGRATION_V4_VERSION

            preserved = db.query_one(
                "SELECT file_name, sha256_hash FROM pklz_catalog WHERE id = ?;",
                (catalog_id,),
            )
            assert preserved is not None
            assert preserved["file_name"] == "db1.pklz"
            assert preserved["sha256_hash"] == "abc123"

            db.execute(
                "INSERT INTO pklz_track_cache (catalog_id, track_names_json) VALUES (?, ?);",
                (catalog_id, '["Song A", "Song B"]'),
            )
            db.execute("DELETE FROM pklz_catalog WHERE id = ?;", (catalog_id,))
            cache_after_delete = db.query_one(
                "SELECT count(*) AS cnt FROM pklz_track_cache WHERE catalog_id = ?;",
                (catalog_id,),
            )
            assert cache_after_delete is not None and cache_after_delete["cnt"] == 0

            assert v4_manager.rollback_to(MIGRATION_V3_VERSION) == 1
            assert v4_manager.current_version() == MIGRATION_V3_VERSION
            table_row = db.query_one(
                "SELECT count(*) AS cnt FROM sqlite_master WHERE type='table' AND name='pklz_track_cache';"
            )
            assert table_row is not None and table_row["cnt"] == 0

            assert v4_manager.apply_all() == 1
            assert v4_manager.rollback_to(0) == 4
            assert v4_manager.current_version() == 0
        finally:
            db.close()

    def test_migration_v5_upgrade_from_v4_constraints_and_rollback(
        self, empty_db: DatabaseManager, tmp_path: Path
    ) -> None:
        """V4->V5 upgrade enforces library_sources invariants and V5->V4 rollback preserves data."""
        v4_manager = MigrationManager(
            empty_db,
            migrations=(MIGRATION_V1, MIGRATION_V2, MIGRATION_V3, MIGRATION_V4),
        )
        assert v4_manager.apply_all() == 4
        assert v4_manager.current_version() == MIGRATION_V4_VERSION

        pklz_path = str((tmp_path / "existing.pklz").resolve())
        empty_db.execute(
            """
            INSERT INTO pklz_catalog (
                file_path, file_name, prefix_label, batch_index,
                track_count, total_hashes, file_size_bytes, sha256_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (pklz_path, "existing.pklz", "legacy", 1, 2, 100, 2048, "sha_v4"),
        )
        cat_row = empty_db.query_one("SELECT id FROM pklz_catalog WHERE file_path = ?;", (pklz_path,))
        assert cat_row is not None
        catalog_id = int(cat_row["id"])
        empty_db.execute(
            "INSERT INTO pklz_track_cache (catalog_id, track_names_json) VALUES (?, ?);",
            (catalog_id, '["Track 1", "Track 2"]'),
        )

        v5_manager = MigrationManager(
            empty_db,
            migrations=(MIGRATION_V1, MIGRATION_V2, MIGRATION_V3, MIGRATION_V4, MIGRATION_V5),
        )
        assert v5_manager.apply_all() == 1
        assert v5_manager.current_version() == MIGRATION_V5_VERSION

        assert empty_db.query_one("SELECT id FROM pklz_catalog WHERE id = ?;", (catalog_id,)) is not None
        cache_row = empty_db.query_one(
            "SELECT track_names_json FROM pklz_track_cache WHERE catalog_id = ?;",
            (catalog_id,),
        )
        assert cache_row is not None and cache_row["track_names_json"] == '["Track 1", "Track 2"]'

        # Invalid source_type rejected
        with pytest.raises(DatabaseError):
            empty_db.execute(
                "INSERT INTO library_sources (source_path, source_type, is_builtin) VALUES (?, ?, ?);",
                (str(tmp_path / "bad_type"), "archive", 0),
            )

        # Builtin source must be a folder, never a file
        with pytest.raises(DatabaseError):
            empty_db.execute(
                "INSERT INTO library_sources (source_path, source_type, is_builtin) VALUES (?, ?, ?);",
                (str(tmp_path / "builtin_file.pklz"), "file", 1),
            )

        # Partial unique index allows at most one builtin row
        empty_db.execute(
            "INSERT INTO library_sources (source_path, source_type, is_builtin) VALUES (?, ?, ?);",
            (str(tmp_path / "builtin_a"), "folder", 1),
        )
        with pytest.raises(DatabaseError):
            empty_db.execute(
                "INSERT INTO library_sources (source_path, source_type, is_builtin) VALUES (?, ?, ?);",
                (str(tmp_path / "builtin_b"), "folder", 1),
            )

        # Multiple non-builtin folders and files are allowed
        empty_db.execute(
            "INSERT INTO library_sources (source_path, source_type, is_builtin) VALUES (?, ?, ?);",
            (str(tmp_path / "ext_1"), "folder", 0),
        )
        empty_db.execute(
            "INSERT INTO library_sources (source_path, source_type, is_builtin) VALUES (?, ?, ?);",
            (str(tmp_path / "standalone.pklz"), "file", 0),
        )

        assert v5_manager.rollback_to(MIGRATION_V4_VERSION) == 1
        assert v5_manager.current_version() == MIGRATION_V4_VERSION

        table_row = empty_db.query_one(
            "SELECT count(*) AS cnt FROM sqlite_master WHERE type='table' AND name='library_sources';"
        )
        assert table_row is not None and table_row["cnt"] == 0
        assert empty_db.query_one("SELECT id FROM pklz_catalog WHERE id = ?;", (catalog_id,)) is not None
        cache_after = empty_db.query_one(
            "SELECT track_names_json FROM pklz_track_cache WHERE catalog_id = ?;",
            (catalog_id,),
        )
        assert cache_after is not None and cache_after["track_names_json"] == '["Track 1", "Track 2"]'

    @pytest.mark.parametrize("use_memory", [False, True], ids=["file_wal", "memory"])
    def test_migration_v6_upgrade_from_v5_and_rollback(
        self, tmp_path: Path, use_memory: bool
    ) -> None:
        """V5->V6 adds resilience tracking columns preserving rows and V6->V5 rolls back cleanly."""
        target: Path | str = MEMORY_DB_TARGET if use_memory else tmp_path / "v6_upgrade.db"
        db = DatabaseManager(target)
        try:
            v5_manager = MigrationManager(
                db,
                migrations=(MIGRATION_V1, MIGRATION_V2, MIGRATION_V3, MIGRATION_V4, MIGRATION_V5),
            )
            assert v5_manager.apply_all() == 5
            assert v5_manager.current_version() == MIGRATION_V5_VERSION

            # Seed existing V5 rows before upgrading to V6
            db.execute(
                """
                INSERT INTO harvest_queue (
                    raw_url, normalized_url, source_type, prefix_label, title, status,
                    total_items, completed_items, skipped_items
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    "https://example.com/playlist",
                    "https://example.com/playlist",
                    "ytdlp_url",
                    "legacy_pack",
                    "Legacy Playlist",
                    "pending",
                    3,
                    1,
                    0,
                ),
            )
            task_row = db.query_one(
                "SELECT id FROM harvest_queue WHERE normalized_url = ?;",
                ("https://example.com/playlist",),
            )
            assert task_row is not None
            task_id = int(task_row["id"])

            db.execute(
                """
                INSERT INTO harvest_items (
                    task_id, item_key, title, source_url, duration_seconds, status
                ) VALUES (?, ?, ?, ?, ?, ?);
                """,
                (task_id, "yt:legacy1", "Legacy Track", "https://example.com/1", 120.0, "pending"),
            )

            v6_manager = MigrationManager(db, migrations=ALL_MIGRATIONS)
            assert MIGRATION_V6 in ALL_MIGRATIONS
            assert v6_manager.apply_all() == 1
            assert v6_manager.current_version() == MIGRATION_V6_VERSION

            # Verify new columns and preserved rows with defaults
            queue_cols = {
                str(r["name"]) for r in db.query_all("PRAGMA table_info(harvest_queue);")
            }
            item_cols = {
                str(r["name"]) for r in db.query_all("PRAGMA table_info(harvest_items);")
            }
            assert "failed_items" in queue_cols
            assert {"error_message", "local_path"}.issubset(item_cols)

            preserved_task = db.query_one(
                "SELECT title, completed_items, failed_items FROM harvest_queue WHERE id = ?;",
                (task_id,),
            )
            assert preserved_task is not None
            assert preserved_task["title"] == "Legacy Playlist"
            assert preserved_task["completed_items"] == 1
            assert preserved_task["failed_items"] == 0

            preserved_item = db.query_one(
                "SELECT title, error_message, local_path FROM harvest_items WHERE item_key = ?;",
                ("yt:legacy1",),
            )
            assert preserved_item is not None
            assert preserved_item["title"] == "Legacy Track"
            assert preserved_item["error_message"] == ""
            assert preserved_item["local_path"] == ""

            # Verify writing to new columns succeeds
            db.execute(
                "UPDATE harvest_queue SET failed_items = ? WHERE id = ?;",
                (2, task_id),
            )
            db.execute(
                "UPDATE harvest_items SET error_message = ?, local_path = ? WHERE item_key = ?;",
                ("socket timeout", "/tmp/staged.m4a", "yt:legacy1"),
            )

            # Rollback V6 -> V5 drops the new columns while preserving existing rows
            assert v6_manager.rollback_to(MIGRATION_V5_VERSION) == 1
            assert v6_manager.current_version() == MIGRATION_V5_VERSION

            queue_cols_after = {
                str(r["name"]) for r in db.query_all("PRAGMA table_info(harvest_queue);")
            }
            item_cols_after = {
                str(r["name"]) for r in db.query_all("PRAGMA table_info(harvest_items);")
            }
            assert "failed_items" not in queue_cols_after
            assert "error_message" not in item_cols_after
            assert "local_path" not in item_cols_after

            row_after = db.query_one(
                "SELECT title, completed_items FROM harvest_queue WHERE id = ?;",
                (task_id,),
            )
            assert row_after is not None
            assert row_after["title"] == "Legacy Playlist"
            assert row_after["completed_items"] == 1

            item_after = db.query_one(
                "SELECT title FROM harvest_items WHERE item_key = ?;",
                ("yt:legacy1",),
            )
            assert item_after is not None and item_after["title"] == "Legacy Track"
        finally:
            db.close()
