"""Unit tests for SQLite WAL connection, migrations, and SettingsRepository."""
from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import gc
import json
from pathlib import Path
import threading
import pytest

from src.core.config.constants import (
    APP_SETTINGS_ROW_KEY,
    MEMORY_DB_TARGET,
    SQLITE_JOURNAL_MODE,
)
from src.core.config.models import (
    AppSettings,
    ConfigurationError,
    ScanMode,
    ThemeMode,
    WorkspacePaths,
)
from src.core.database.connection import DatabaseError, DatabaseManager
from src.core.database.migrations import (
    ALL_MIGRATIONS,
    MIGRATION_V1,
    Migration,
    MigrationManager,
    _split_sql_statements,
)
from src.core.database.settings_repository import SettingsRepository


@pytest.fixture
def in_memory_db() -> Iterator[DatabaseManager]:
    """Fixture providing an active in-memory DatabaseManager."""
    db = DatabaseManager(MEMORY_DB_TARGET)
    yield db
    db.close()


def test_database_manager_enforces_wal_and_foreign_keys(tmp_path: Path) -> None:
    """Verify that file-backed SQLite connections activate WAL mode and foreign keys."""
    # Arrange
    db_file = tmp_path / "test_store.db"
    db = DatabaseManager(db_file)

    try:
        # Act
        conn = db.connect()
        cur_journal = conn.execute("PRAGMA journal_mode;").fetchone()
        cur_fk = conn.execute("PRAGMA foreign_keys;").fetchone()

        # Assert
        assert cur_journal[0].lower() == SQLITE_JOURNAL_MODE.lower()
        assert cur_fk[0] == 1
    finally:
        db.close()


def test_migration_manager_apply_and_rollback_v1(in_memory_db: DatabaseManager) -> None:
    """Verify applying V1 migration creates tables and rollback properly destroys them."""
    # Arrange
    manager = MigrationManager(in_memory_db, migrations=(MIGRATION_V1,))

    # Act 1: Initial state
    assert manager.current_version() == 0

    # Act 2: Apply V1
    applied = manager.apply_all()
    assert applied == 1
    assert manager.current_version() == 1

    # Verify app_settings table exists
    row = in_memory_db.query_one(
        "SELECT count(*) as cnt FROM sqlite_master WHERE type='table' AND name='app_settings'"
    )
    assert row is not None
    assert row["cnt"] == 1

    # Act 3: Rollback to 0
    rolled_back = manager.rollback_to(0)
    assert rolled_back == 1
    assert manager.current_version() == 0

    # Verify app_settings table is dropped
    row_after = in_memory_db.query_one(
        "SELECT count(*) as cnt FROM sqlite_master WHERE type='table' AND name='app_settings'"
    )
    assert row_after is not None
    assert row_after["cnt"] == 0


def test_migration_manager_is_idempotent(in_memory_db: DatabaseManager) -> None:
    """Verify subsequent calls to apply_all() do not re-apply existing migrations."""
    # Arrange
    manager = MigrationManager(in_memory_db, migrations=(MIGRATION_V1,))

    # Act
    assert manager.apply_all() == 1
    assert manager.apply_all() == 0
    assert manager.current_version() == 1


def test_settings_repository_returns_defaults_when_empty(
    in_memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify load() returns AppSettings.default when table is empty."""
    # Arrange
    MigrationManager(in_memory_db).apply_all()
    repo = SettingsRepository(in_memory_db, base_dir=tmp_path)

    # Act
    settings = repo.load()

    # Assert
    expected = AppSettings.default(tmp_path)
    assert settings.theme == expected.theme
    assert settings.scan_mode == expected.scan_mode
    assert settings.paths == expected.paths


def test_settings_repository_save_and_load_roundtrip(
    in_memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify save() upserts AppSettings and load() faithfully restores them."""
    # Arrange
    MigrationManager(in_memory_db).apply_all()
    repo = SettingsRepository(in_memory_db, base_dir=tmp_path)

    custom_paths = WorkspacePaths(
        db_dir=tmp_path / "custom_db",
        output_dir=tmp_path / "custom_out",
        logs_dir=tmp_path / "custom_logs",
        bin_dir=tmp_path / "custom_bin",
        archive_dir=tmp_path / "custom_archive",
    )
    custom_settings = AppSettings(
        paths=custom_paths,
        theme=ThemeMode.LIGHT,
        scan_mode=ScanMode.LONG,
        split_long_audio=False,
        split_threshold_seconds=900,
        split_segment_seconds=450,
        max_concurrent_downloads=8,
        fp_worker_count=6,
        keep_downloaded_audio=True,
    )

    # Act 1: Initial Save & Load
    repo.save(custom_settings)
    loaded = repo.load()

    # Assert 1
    assert loaded.theme == ThemeMode.LIGHT
    assert loaded.scan_mode == ScanMode.LONG
    assert loaded.split_long_audio is False
    assert loaded.split_threshold_seconds == 900
    assert loaded.split_segment_seconds == 450
    assert loaded.max_concurrent_downloads == 8
    assert loaded.fp_worker_count == 6
    assert loaded.keep_downloaded_audio is True
    assert loaded.paths.db_dir == tmp_path / "custom_db"
    assert "input_dir" not in loaded.paths.to_dict()

    # Act 2: Update existing settings (tests UPSERT / ON CONFLICT)
    custom_settings.theme = ThemeMode.SYSTEM
    repo.save(custom_settings)
    updated = repo.load()

    # Assert 2
    assert updated.theme == ThemeMode.SYSTEM


def test_settings_repository_loads_legacy_input_dir_and_omits_on_save(
    in_memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify legacy app_settings JSON with input_dir loads cleanly and drops input_dir on save."""
    MigrationManager(in_memory_db).apply_all()
    repo = SettingsRepository(in_memory_db, base_dir=tmp_path)

    legacy_payload = {
        "paths": {
            "input_dir": str(tmp_path / "legacy_input"),
            "db_dir": str(tmp_path / "db"),
            "archive_dir": str(tmp_path / "archive"),
            "output_dir": str(tmp_path / "output"),
            "logs_dir": str(tmp_path / "logs"),
        },
        "theme": "dark",
    }
    repo.set_value(APP_SETTINGS_ROW_KEY, json.dumps(legacy_payload))

    loaded = repo.load()
    assert not hasattr(loaded.paths, "input_dir")
    assert loaded.paths.db_dir == tmp_path / "db"
    assert loaded.paths.archive_dir == tmp_path / "archive"
    assert loaded.paths.output_dir == tmp_path / "output"
    assert loaded.paths.logs_dir == tmp_path / "logs"

    loaded.paths.ensure_directories()
    assert not (tmp_path / "legacy_input").exists()
    assert not (tmp_path / "input").exists()

    repo.save(loaded)
    persisted_raw = repo.get_value(APP_SETTINGS_ROW_KEY)
    assert persisted_raw is not None
    persisted = json.loads(persisted_raw)
    assert "input_dir" not in persisted["paths"]


def test_settings_repository_sql_injection_prevented(
    in_memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify that SQL injection payloads are safely stored as literal values."""
    # Arrange
    MigrationManager(in_memory_db).apply_all()
    repo = SettingsRepository(in_memory_db, base_dir=tmp_path)

    malicious_key = "test_key'; DROP TABLE app_settings; --"
    malicious_payload = json.dumps({"value": "admin' OR '1'='1"})

    # Act: Attempt to insert with malicious key and value
    repo.set_value(malicious_key, malicious_payload)
    read_back = repo.get_value(malicious_key)

    # Assert: Key and payload treated strictly as data
    assert read_back == malicious_payload

    # Assert: Table was NOT dropped
    row = in_memory_db.query_one(
        "SELECT count(*) as cnt FROM sqlite_master WHERE type='table' AND name='app_settings'"
    )
    assert row is not None
    assert row["cnt"] == 1


def test_database_manager_transaction_rolls_back_on_error(
    in_memory_db: DatabaseManager,
) -> None:
    """Verify transaction context manager rolls back changes on exception."""
    # Arrange
    in_memory_db.execute(
        "CREATE TABLE test_tx (id INTEGER PRIMARY KEY, val TEXT);")

    # Act & Assert
    with pytest.raises(DatabaseError, match="Transaction failed"):
        with in_memory_db.transaction() as conn:
            conn.execute("INSERT INTO test_tx (val) VALUES ('first_value');")
            # Force an error
            raise RuntimeError("Simulated transaction fault")

    # Verify rollback
    count_row = in_memory_db.query_one("SELECT count(*) as cnt FROM test_tx;")
    assert count_row is not None
    assert count_row["cnt"] == 0


def test_database_manager_multithreaded_concurrent_access(tmp_path: Path) -> None:
    """Verify that file-backed SQLite connections are thread-local and support concurrent threads."""
    db_file = tmp_path / "concurrent_test.db"
    db = DatabaseManager(db_file)

    # 1. Initialize table on main thread
    db.execute(
        "CREATE TABLE concurrent_records (id INTEGER PRIMARY KEY, thread_id INT, payload TEXT);")

    # 2. Concurrently insert and read across 8 worker threads
    thread_count = 8
    rows_per_thread = 5
    errors: list[Exception] = []

    def worker(worker_idx: int) -> None:
        try:
            for row_idx in range(rows_per_thread):
                db.execute(
                    "INSERT INTO concurrent_records (thread_id, payload) VALUES (?, ?);",
                    (worker_idx, f"payload_{worker_idx}_{row_idx}"),
                )
                # Concurrently query
                row = db.query_one(
                    "SELECT count(*) as cnt FROM concurrent_records WHERE thread_id = ?;", (worker_idx,))
                assert row is not None
                assert row["cnt"] >= 1
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,))
               for i in range(thread_count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"Encountered thread errors: {errors}"

    # Verify total rows
    total_row = db.query_one("SELECT count(*) as cnt FROM concurrent_records;")
    assert total_row is not None
    assert total_row["cnt"] == thread_count * rows_per_thread

    # 3. Teardown from another thread should not raise ProgrammingError
    teardown_error: list[Exception] = []

    def closer() -> None:
        try:
            db.close()
        except Exception as exc:
            teardown_error.append(exc)

    t_close = threading.Thread(target=closer)
    t_close.start()
    t_close.join()
    assert not teardown_error


def test_database_manager_in_memory_multithreaded() -> None:
    """Verify that in-memory DatabaseManager can be queried from multiple threads safely."""
    db = DatabaseManager(MEMORY_DB_TARGET)
    db.execute("CREATE TABLE mem_items (val INT);")

    errors: list[Exception] = []

    def worker(val: int) -> None:
        try:
            db.execute("INSERT INTO mem_items VALUES (?);", (val,))
            res = db.query_all("SELECT val FROM mem_items;")
            assert len(res) >= 1
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"Encountered thread errors in memory DB: {errors}"
    total = db.query_one("SELECT count(*) as cnt FROM mem_items;")
    assert total is not None
    assert total["cnt"] == 5
    db.close()


def test_database_manager_transaction_rollback_and_sql_error_wrapping(tmp_path: Path) -> None:
    """Verify transaction rollbacks, DatabaseError pass-through, and sqlite3.Error wrapping."""
    db_path = tmp_path / "tx_test.db"
    db = DatabaseManager(db_path)
    try:
        db.execute(
            "CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT NOT NULL);")

        # Generic exception rolls back and wraps into DatabaseError("Transaction failed: ...")
        with pytest.raises(DatabaseError, match="Transaction failed"):
            with db.transaction() as conn:
                conn.execute(
                    "INSERT INTO items (name) VALUES (?);", ("rolled_back",))
                raise RuntimeError("boom inside transaction")

        assert db.query_all("SELECT name FROM items;") == []

        # Existing DatabaseError inside transaction also rolls back and preserves exact message
        with pytest.raises(DatabaseError, match="already database error"):
            with db.transaction() as conn:
                conn.execute("INSERT INTO items (name) VALUES (?);",
                             ("also_rolled_back",))
                raise DatabaseError("already database error")

        assert db.query_all("SELECT name FROM items;") == []

        # execute / query_one / query_all wrap sqlite3.Error into DatabaseError
        with pytest.raises(DatabaseError):
            db.execute("INSERT INTO nonexistent_table VALUES (1);")
        with pytest.raises(DatabaseError):
            db.query_one("SELECT * FROM nonexistent_table;")
        with pytest.raises(DatabaseError):
            db.query_all("SELECT * FROM nonexistent_table;")
    finally:
        db.close()


@pytest.mark.parametrize("use_memory", [False, True], ids=["file_wal", "memory"])
def test_database_manager_nested_transactions_roll_back_atomically(
    tmp_path: Path, use_memory: bool
) -> None:
    """Verify nested transaction/execute/query calls commit only at outer scope and never deadlock."""
    target: Path | str = MEMORY_DB_TARGET if use_memory else tmp_path / "nested_tx.db"
    db = DatabaseManager(target)
    try:
        db.execute(
            "CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT NOT NULL);")

        # 1. Nested execute/query_one/transaction inside outer transaction must not commit early
        with pytest.raises(DatabaseError, match="nested failure"):
            with db.transaction():
                db.execute("INSERT INTO items (name) VALUES (?);", ("first",))
                mid_row = db.query_one("SELECT COUNT(*) AS cnt FROM items;")
                assert mid_row is not None and mid_row["cnt"] == 1
                with db.transaction():
                    db.execute(
                        "INSERT INTO items (name) VALUES (?);", ("second",))
                raise RuntimeError("nested failure")

        assert db.query_all("SELECT name FROM items;") == []

        # 2. Inner SQL error inside nested execute rolls back prior uncommitted work cleanly
        with pytest.raises(DatabaseError):
            with db.transaction():
                db.execute("INSERT INTO items (name) VALUES (?);",
                           ("before_sql_err",))
                db.execute("INSERT INTO nonexistent_table VALUES (1);")

        assert db.query_all("SELECT name FROM items;") == []

        # Caught inner failure marks outer scope aborted so partial work never commits
        with db.transaction():
            db.execute("INSERT INTO items (name) VALUES (?);",
                       ("poisoned_partial",))
            try:
                db.execute("INSERT INTO nonexistent_table VALUES (1);")
            except DatabaseError:
                pass

        assert db.query_all("SELECT name FROM items;") == []

        # 3. Locks are released on failure so another thread can immediately use the manager
        thread_errors: list[Exception] = []

        def worker() -> None:
            try:
                assert db.query_all("SELECT name FROM items;") == []
                db.execute("INSERT INTO items (name) VALUES (?);",
                           ("from_worker",))
            except Exception as exc:  # pragma: no cover - asserted empty below
                thread_errors.append(exc)

        worker_thread = threading.Thread(target=worker)
        worker_thread.start()
        worker_thread.join(timeout=2.0)
        assert not worker_thread.is_alive()
        assert not thread_errors

        # 4. Outermost clean exit commits all nested work atomically
        with db.transaction():
            db.execute("INSERT INTO items (name) VALUES (?);",
                       ("committed_1",))
            with db.transaction():
                db.execute("INSERT INTO items (name) VALUES (?);",
                           ("committed_2",))

        rows = db.query_all("SELECT name FROM items ORDER BY id;")
        assert [row["name"] for row in rows] == [
            "from_worker", "committed_1", "committed_2"]
    finally:
        db.close()


class TestSplitSqlStatements:
    """Unit tests for the SQLite-aware SQL statement splitter."""

    def test_split_sql_empty_and_comments_only(self) -> None:
        """Whitespace, bare semicolons, and comment-only scripts yield no statements."""
        assert _split_sql_statements("") == []
        assert _split_sql_statements("   \n\t  ") == []
        assert _split_sql_statements(";;;") == []
        assert _split_sql_statements("-- just a line comment\n") == []
        assert _split_sql_statements("/* block comment; with; semicolons */") == []

    def test_split_sql_single_and_multiline_statements(self) -> None:
        """Splits single-line, multi-line, and multiple statements on the same line."""
        sql = """
        CREATE TABLE a (id INTEGER PRIMARY KEY);
        CREATE TABLE b (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL
        );
        INSERT INTO a VALUES (1); INSERT INTO b VALUES (1, 'ok');
        """
        stmts = _split_sql_statements(sql)
        assert len(stmts) == 4
        assert stmts[0] == "CREATE TABLE a (id INTEGER PRIMARY KEY);"
        assert stmts[1].startswith("CREATE TABLE b (")
        assert stmts[1].endswith(");")
        assert stmts[2] == "INSERT INTO a VALUES (1);"
        assert stmts[3] == "INSERT INTO b VALUES (1, 'ok');"

    def test_split_sql_ignores_semicolons_and_quotes_in_comments(self) -> None:
        """Line (--) and block (/* ... */) comments with semicolons/quotes do not split statements."""
        sql = """
        -- Create table; don't split on 'quotes' or ; semicolons
        CREATE TABLE items (
            id INTEGER PRIMARY KEY, -- inline comment; 'unclosed quote in comment
            /* block comment; with "quotes" and ; semicolons */
            val TEXT NOT NULL
        );
        -- Trailing comment after final statement; ignored
        /* Trailing block comment */
        """
        stmts = _split_sql_statements(sql)
        assert len(stmts) == 1
        assert "CREATE TABLE items" in stmts[0]
        assert stmts[0].endswith(");")

    def test_split_sql_handles_single_quoted_literals_with_escaped_quotes(self) -> None:
        """Single-quoted string literals with doubled '' escapes and embedded semicolons stay intact."""
        sql = (
            "INSERT INTO notes (body) VALUES ('hello; it''s a ; test');\n"
            "INSERT INTO notes (body) VALUES ('second; ''quoted'' value');"
        )
        stmts = _split_sql_statements(sql)
        assert stmts == [
            "INSERT INTO notes (body) VALUES ('hello; it''s a ; test');",
            "INSERT INTO notes (body) VALUES ('second; ''quoted'' value');",
        ]

    def test_split_sql_handles_quoted_identifiers(self) -> None:
        """Double-quoted, bracketed [...], and backtick `...` identifiers with quotes/semicolons stay intact."""
        sql = (
            'CREATE TABLE "semi; ""quoted"" tbl" ('
            '[col; with \'quote\'] TEXT, '
            '`back``tick; col` INTEGER'
            ');\n'
            'CREATE INDEX "idx;1" ON "semi; ""quoted"" tbl"([col; with \'quote\']);'
        )
        stmts = _split_sql_statements(sql)
        assert len(stmts) == 2
        assert stmts[0].startswith('CREATE TABLE "semi; ""quoted"" tbl"')
        assert stmts[1].startswith('CREATE INDEX "idx;1"')

    def test_split_sql_preserves_create_trigger_begin_end_block(self) -> None:
        """Compound CREATE TRIGGER ... BEGIN ...; END; blocks are kept as a single statement."""
        sql = """
        CREATE TABLE audit (msg TEXT);
        CREATE TRIGGER trg_items_insert AFTER INSERT ON items
        BEGIN
            INSERT INTO audit (msg) VALUES ('inserted; item');
            INSERT INTO audit (msg) VALUES ('done');
        END;
        CREATE INDEX idx_audit_msg ON audit(msg);
        """
        stmts = _split_sql_statements(sql)
        assert len(stmts) == 3
        assert stmts[0] == "CREATE TABLE audit (msg TEXT);"
        assert stmts[1].startswith("CREATE TRIGGER trg_items_insert")
        assert stmts[1].endswith("END;")
        assert stmts[2] == "CREATE INDEX idx_audit_msg ON audit(msg);"

    def test_split_sql_emits_trailing_semicolonless_statement(self) -> None:
        """A valid trailing statement without a final semicolon is emitted at EOF."""
        sql = "CREATE TABLE a (id INT);\nINSERT INTO a VALUES (1)"
        stmts = _split_sql_statements(sql)
        assert stmts == [
            "CREATE TABLE a (id INT);",
            "INSERT INTO a VALUES (1)",
        ]

    def test_split_sql_emits_malformed_or_unterminated_trailing_sql(self) -> None:
        """Malformed or unterminated trailing SQL at EOF is emitted rather than silently dropped."""
        unterminated_literal = "CREATE TABLE a (id INT); INSERT INTO a VALUES ('unclosed"
        stmts_lit = _split_sql_statements(unterminated_literal)
        assert stmts_lit == [
            "CREATE TABLE a (id INT);",
            "INSERT INTO a VALUES ('unclosed",
        ]

        incomplete_trigger = (
            "CREATE TABLE a (id INT);\n"
            "CREATE TRIGGER trg AFTER INSERT ON a BEGIN INSERT INTO a VALUES (1);"
        )
        stmts_trg = _split_sql_statements(incomplete_trigger)
        assert len(stmts_trg) == 2
        assert stmts_trg[0] == "CREATE TABLE a (id INT);"
        assert stmts_trg[1].startswith("CREATE TRIGGER trg")


class TestAtomicMigrations:
    """Verify multi-statement migrations apply and roll back atomically."""

    @pytest.mark.parametrize("use_memory", [False, True], ids=["file_wal", "memory"])
    def test_apply_all_rolls_back_atomically_on_mid_migration_failure(
        self, tmp_path: Path, use_memory: bool
    ) -> None:
        """A failing statement mid-migration rolls back prior DDL/DML and keeps current_version unchanged."""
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
            assert table_row is not None
            assert table_row["cnt"] == 0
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
            assert table_row is not None
            assert table_row["cnt"] == 0
        finally:
            db.close()

    @pytest.mark.parametrize("use_memory", [False, True], ids=["file_wal", "memory"])
    def test_rollback_to_rolls_back_atomically_on_mid_down_sql_failure(
        self, tmp_path: Path, use_memory: bool
    ) -> None:
        """A failing statement mid-rollback restores previously dropped tables and preserves current_version."""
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
            assert row is not None
            assert row["payload"] == "important_data"
        finally:
            db.close()

    @pytest.mark.parametrize("use_memory", [False, True], ids=["file_wal", "memory"])
    def test_all_migrations_v1_to_v3_and_trigger_migration_roundtrip(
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
            assert audit is not None
            assert audit["msg"] == "added; theme"

            assert manager.rollback_to(0) == expected_count
            assert manager.current_version() == 0
            remaining_tables = db.query_all(
                "SELECT name FROM sqlite_master WHERE type='table' AND name != 'schema_migrations' AND name NOT LIKE 'sqlite_%';"
            )
            assert remaining_tables == []
        finally:
            db.close()

    @pytest.mark.parametrize("use_memory", [False, True], ids=["file_wal", "memory"])
    def test_migration_v4_upgrade_from_v3_cascade_and_rollback(
        self, tmp_path: Path, use_memory: bool
    ) -> None:
        """MIGRATION_V4 upgrades V3 atomically without data loss, enforces ON DELETE CASCADE, and rolls back cleanly."""
        from src.core.config.constants import MIGRATION_V4_NAME, MIGRATION_V4_VERSION
        from src.core.database.migrations import MIGRATION_V2, MIGRATION_V3, MIGRATION_V4

        assert MIGRATION_V4.version == MIGRATION_V4_VERSION == 4
        assert MIGRATION_V4.name == MIGRATION_V4_NAME == "004_pklz_track_cache"
        assert MIGRATION_V4 in ALL_MIGRATIONS

        target: Path | str = MEMORY_DB_TARGET if use_memory else tmp_path / "v4_upgrade.db"
        db = DatabaseManager(target)
        try:
            # Start at V3 with existing data
            v3_manager = MigrationManager(
                db, migrations=(MIGRATION_V1, MIGRATION_V2, MIGRATION_V3)
            )
            assert v3_manager.apply_all() == 3
            assert v3_manager.current_version() == 3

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

            # Upgrade to V4
            v4_manager = MigrationManager(
                db, migrations=(MIGRATION_V1, MIGRATION_V2, MIGRATION_V3, MIGRATION_V4)
            )
            assert v4_manager.apply_all() == 1
            assert v4_manager.current_version() == 4

            # Existing catalog row preserved
            preserved = db.query_one("SELECT file_name, sha256_hash FROM pklz_catalog WHERE id = ?;", (catalog_id,))
            assert preserved is not None
            assert preserved["file_name"] == "db1.pklz"
            assert preserved["sha256_hash"] == "abc123"

            # Insert cache row and verify ON DELETE CASCADE
            db.execute(
                "INSERT INTO pklz_track_cache (catalog_id, track_names_json) VALUES (?, ?);",
                (catalog_id, '["Song A", "Song B"]'),
            )
            db.execute("DELETE FROM pklz_catalog WHERE id = ?;", (catalog_id,))
            cache_after_delete = db.query_one(
                "SELECT count(*) AS cnt FROM pklz_track_cache WHERE catalog_id = ?;",
                (catalog_id,),
            )
            assert cache_after_delete is not None
            assert cache_after_delete["cnt"] == 0

            # Rollback to V3 drops pklz_track_cache cleanly
            assert v4_manager.rollback_to(3) == 1
            assert v4_manager.current_version() == 3
            table_row = db.query_one(
                "SELECT count(*) AS cnt FROM sqlite_master WHERE type='table' AND name='pklz_track_cache';"
            )
            assert table_row is not None
            assert table_row["cnt"] == 0

            # Re-apply V4 and rollback all the way to V0
            assert v4_manager.apply_all() == 1
            assert v4_manager.rollback_to(0) == 4
            assert v4_manager.current_version() == 0
        finally:
            db.close()

    def test_apply_all_and_rollback_never_use_executescript(
        self, in_memory_db: DatabaseManager, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Migrations execute per-statement via conn.execute() and never call conn.executescript()."""
        original_transaction = in_memory_db.transaction
        executed_sql: list[str] = []

        class _NoExecuteScriptProxy:
            def __init__(self, inner: object) -> None:
                self._inner = inner

            def execute(self, sql: str, *args: object, **kwargs: object) -> object:
                executed_sql.append(sql)
                return self._inner.execute(sql, *args, **kwargs)  # type: ignore[attr-defined]

            def executescript(self, _sql: str) -> object:
                raise AssertionError("MigrationManager must not call conn.executescript()")

            def __getattr__(self, name: str) -> object:
                return getattr(self._inner, name)

        @contextmanager
        def _guarded_transaction() -> Iterator[_NoExecuteScriptProxy]:
            with original_transaction() as conn:
                yield _NoExecuteScriptProxy(conn)

        monkeypatch.setattr(in_memory_db, "transaction", _guarded_transaction)

        manager = MigrationManager(in_memory_db, migrations=ALL_MIGRATIONS)
        assert manager.apply_all() == len(ALL_MIGRATIONS)
        assert manager.current_version() == ALL_MIGRATIONS[-1].version
        assert manager.rollback_to(0) == len(ALL_MIGRATIONS)
        assert manager.current_version() == 0
        # Verify multi-statement migrations were split into individual conn.execute() calls
        assert any("CREATE TABLE IF NOT EXISTS harvest_queue" in s for s in executed_sql)
        assert any("CREATE INDEX IF NOT EXISTS idx_pklz_catalog_prefix" in s for s in executed_sql)


class TestConnectionLifecycle:
    """Unit tests for bounded per-thread SQLite connection cleanup and context management."""

    def test_close_thread_connection_releases_only_calling_thread(
        self, tmp_path: Path
    ) -> None:
        """Closing a worker thread's connection decrements count and leaves other threads intact."""
        db = DatabaseManager(tmp_path / "thread_release.db")
        try:
            db.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, val TEXT);")
            assert db.open_connection_count == 1
            assert db.is_connected is True

            worker_connected = threading.Event()
            allow_worker_close = threading.Event()
            worker_closed = threading.Event()
            worker_result: list[bool] = []
            worker_errors: list[Exception] = []

            def worker() -> None:
                try:
                    db.execute("INSERT INTO items (val) VALUES (?);", ("from_worker",))
                    assert db.is_connected is True
                    worker_connected.set()
                    allow_worker_close.wait(timeout=5.0)
                    closed = db.close_thread_connection()
                    worker_result.append(closed)
                    assert db.is_connected is False
                    # Second call on already-closed thread is a safe no-op
                    assert db.close_thread_connection() is False
                except Exception as exc:
                    worker_errors.append(exc)
                finally:
                    worker_closed.set()

            thread = threading.Thread(target=worker)
            thread.start()
            assert worker_connected.wait(timeout=5.0)
            assert db.open_connection_count == 2

            allow_worker_close.set()
            assert worker_closed.wait(timeout=5.0)
            thread.join(timeout=5.0)

            assert not worker_errors
            assert worker_result == [True]
            assert db.open_connection_count == 1
            # Main thread's connection remains usable
            row = db.query_one("SELECT val FROM items;")
            assert row is not None
            assert row["val"] == "from_worker"
        finally:
            db.close()
        assert db.open_connection_count == 0

    def test_close_thread_connection_rejects_active_transaction(
        self, tmp_path: Path
    ) -> None:
        """Calling close_thread_connection() inside an active transaction raises DatabaseError."""
        db = DatabaseManager(tmp_path / "mid_tx_close.db")
        try:
            db.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, val TEXT);")
            with db.transaction():
                db.execute("INSERT INTO items (val) VALUES (?);", ("pending",))
                with pytest.raises(DatabaseError, match="transaction is active"):
                    db.close_thread_connection()
                # Connection must still be alive and tracked inside the transaction
                assert db.open_connection_count == 1
                assert db.is_connected is True

            # After transaction commits cleanly, close_thread_connection() succeeds
            assert db.close_thread_connection() is True
            assert db.open_connection_count == 0
            # Re-connecting reads the committed row
            row = db.query_one("SELECT val FROM items;")
            assert row is not None
            assert row["val"] == "pending"
        finally:
            db.close()

    def test_close_thread_connection_noop_for_memory_and_unconnected(
        self, tmp_path: Path
    ) -> None:
        """In-memory managers and unconnected threads return False without closing shared state."""
        mem_db = DatabaseManager(MEMORY_DB_TARGET)
        try:
            mem_db.execute("CREATE TABLE t (x INT);")
            mem_db.execute("INSERT INTO t VALUES (42);")
            assert mem_db.open_connection_count == 1
            assert mem_db.close_thread_connection() is False
            assert mem_db.open_connection_count == 1
            row = mem_db.query_one("SELECT x FROM t;")
            assert row is not None and row["x"] == 42
        finally:
            mem_db.close()

        file_db = DatabaseManager(tmp_path / "unconnected.db")
        try:
            assert file_db.open_connection_count == 0
            assert file_db.close_thread_connection() is False
        finally:
            file_db.close()

    def test_context_manager_closes_all_connections(self, tmp_path: Path) -> None:
        """DatabaseManager supports with-statement context management and closes on exit."""
        db_file = tmp_path / "ctx_mgr.db"
        with DatabaseManager(db_file) as db:
            db.execute("CREATE TABLE ctx (val TEXT);")
            db.execute("INSERT INTO ctx VALUES ('ok');")
            assert db.open_connection_count == 1

        assert db.open_connection_count == 0
        assert db.is_connected is False

    def test_ephemeral_threads_and_pool_auto_cleanup_connections(
        self, tmp_path: Path
    ) -> None:
        """Short-lived threading.Thread and ThreadPoolExecutor workers release connections on exit."""
        db = DatabaseManager(tmp_path / "ephemeral_cleanup.db")
        try:
            db.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, worker TEXT);")
            assert db.open_connection_count == 1

            # 1. Short-lived threading.Thread workers
            def thread_worker(idx: int) -> None:
                db.execute("INSERT INTO events (worker) VALUES (?);", (f"t-{idx}",))

            threads = [threading.Thread(target=thread_worker, args=(i,)) for i in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5.0)
            threads.clear()
            gc.collect()

            assert db.open_connection_count == 1

            # 2. ThreadPoolExecutor workers
            def pool_worker(idx: int) -> None:
                db.execute("INSERT INTO events (worker) VALUES (?);", (f"p-{idx}",))

            with ThreadPoolExecutor(max_workers=4) as executor:
                list(executor.map(pool_worker, range(8)))
            gc.collect()

            assert db.open_connection_count == 1
            total = db.query_one("SELECT count(*) AS cnt FROM events;")
            assert total is not None and total["cnt"] == 14
        finally:
            db.close()
        assert db.open_connection_count == 0

    def test_cross_thread_close_is_idempotent(self, tmp_path: Path) -> None:
        """Calling close() repeatedly from another thread with active worker finalizers is safe."""
        db = DatabaseManager(tmp_path / "idempotent_close.db")
        db.execute("CREATE TABLE probe (x INT);")

        worker_ready = threading.Event()
        release_worker = threading.Event()

        def worker() -> None:
            db.execute("INSERT INTO probe VALUES (1);")
            worker_ready.set()
            release_worker.wait(timeout=5.0)

        t = threading.Thread(target=worker)
        t.start()
        assert worker_ready.wait(timeout=5.0)
        assert db.open_connection_count == 2

        close_errors: list[Exception] = []

        def closer() -> None:
            try:
                db.close()
                db.close()
            except Exception as exc:
                close_errors.append(exc)

        c = threading.Thread(target=closer)
        c.start()
        c.join(timeout=5.0)
        assert not close_errors
        assert db.open_connection_count == 0

        release_worker.set()
        t.join(timeout=5.0)
        gc.collect()
        assert db.open_connection_count == 0
