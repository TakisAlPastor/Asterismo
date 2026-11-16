"""Unit tests for SQLite WAL connection, migrations, and SettingsRepository."""
from __future__ import annotations

from collections.abc import Iterator
import json
from pathlib import Path
import threading
import pytest

from src.core.config.constants import (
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
    MIGRATION_V1,
    Migration,
    MigrationManager,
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
        input_dir=tmp_path / "custom_in",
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
    assert loaded.paths.input_dir == tmp_path / "custom_in"

    # Act 2: Update existing settings (tests UPSERT / ON CONFLICT)
    custom_settings.theme = ThemeMode.SYSTEM
    repo.save(custom_settings)
    updated = repo.load()

    # Assert 2
    assert updated.theme == ThemeMode.SYSTEM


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
