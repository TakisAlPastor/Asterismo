"""Unit tests for DatabaseManager WAL, transactions, concurrency, and connection lifecycle."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import gc
from pathlib import Path
import threading
import pytest

from src.core.config.constants import (
    MEMORY_DB_TARGET,
    SQLITE_CACHE_SIZE_KB,
    SQLITE_JOURNAL_MODE,
)
from src.core.database.connection import DatabaseError, DatabaseManager


def test_database_manager_enforces_wal_and_foreign_keys(tmp_path: Path) -> None:
    """Verify that file-backed SQLite connections activate WAL mode and foreign keys."""
    db_file = tmp_path / "test_store.db"
    db = DatabaseManager(db_file)
    try:
        conn = db.connect()
        cur_journal = conn.execute("PRAGMA journal_mode;").fetchone()
        cur_fk = conn.execute("PRAGMA foreign_keys;").fetchone()

        assert cur_journal[0].lower() == SQLITE_JOURNAL_MODE.lower()
        assert cur_fk[0] == 1
    finally:
        db.close()


def test_database_manager_enforces_conservative_cache_size_pragma(tmp_path: Path) -> None:
    """Verify PRAGMA cache_size equals SQLITE_CACHE_SIZE_KB (-16000) across file WAL, memory, and worker threads."""
    assert SQLITE_CACHE_SIZE_KB == -16000

    # 1. File-backed WAL connection on main thread and worker thread
    file_db = DatabaseManager(tmp_path / "cache_budget.db")
    try:
        main_conn = file_db.connect()
        assert main_conn.execute("PRAGMA cache_size;").fetchone()[0] == -16000
        assert main_conn.execute("PRAGMA journal_mode;").fetchone()[0].lower() == SQLITE_JOURNAL_MODE.lower()
        assert main_conn.execute("PRAGMA foreign_keys;").fetchone()[0] == 1

        worker_cache_sizes: list[int] = []
        worker_errors: list[Exception] = []

        def _worker() -> None:
            try:
                worker_conn = file_db.connect()
                row = worker_conn.execute("PRAGMA cache_size;").fetchone()
                worker_cache_sizes.append(int(row[0]))
            except Exception as exc:
                worker_errors.append(exc)

        thread = threading.Thread(target=_worker)
        thread.start()
        thread.join(timeout=5.0)
        assert not worker_errors
        assert worker_cache_sizes == [-16000]
    finally:
        file_db.close()

    # 2. In-memory connection on main thread and worker thread
    mem_db = DatabaseManager(MEMORY_DB_TARGET)
    try:
        mem_conn = mem_db.connect()
        assert mem_conn.execute("PRAGMA cache_size;").fetchone()[0] == -16000
        assert mem_conn.execute("PRAGMA foreign_keys;").fetchone()[0] == 1

        mem_worker_sizes: list[int] = []
        mem_worker_errors: list[Exception] = []

        def _mem_worker() -> None:
            try:
                row = mem_db.query_one("PRAGMA cache_size;")
                assert row is not None
                mem_worker_sizes.append(int(row[0]))
            except Exception as exc:
                mem_worker_errors.append(exc)

        mem_thread = threading.Thread(target=_mem_worker)
        mem_thread.start()
        mem_thread.join(timeout=5.0)
        assert not mem_worker_errors
        assert mem_worker_sizes == [-16000]
    finally:
        mem_db.close()


def test_database_manager_multithreaded_concurrent_access(tmp_path: Path) -> None:
    """Verify that file-backed SQLite connections are thread-local and support concurrent threads."""
    db_file = tmp_path / "concurrent_test.db"
    db = DatabaseManager(db_file)
    db.execute(
        "CREATE TABLE concurrent_records (id INTEGER PRIMARY KEY, thread_id INT, payload TEXT);"
    )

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
                row = db.query_one(
                    "SELECT count(*) as cnt FROM concurrent_records WHERE thread_id = ?;",
                    (worker_idx,),
                )
                assert row is not None
                assert row["cnt"] >= 1
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(thread_count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"Encountered thread errors: {errors}"

    total_row = db.query_one("SELECT count(*) as cnt FROM concurrent_records;")
    assert total_row is not None
    assert total_row["cnt"] == thread_count * rows_per_thread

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
    try:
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
    finally:
        db.close()


def test_database_manager_transaction_rollback_and_sql_error_wrapping(tmp_path: Path) -> None:
    """Verify transaction rollbacks, DatabaseError pass-through, and sqlite3.Error wrapping."""
    db_path = tmp_path / "tx_test.db"
    db = DatabaseManager(db_path)
    try:
        db.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT NOT NULL);")

        with pytest.raises(DatabaseError, match="Transaction failed"):
            with db.transaction() as conn:
                conn.execute("INSERT INTO items (name) VALUES (?);", ("rolled_back",))
                raise RuntimeError("boom inside transaction")

        assert db.query_all("SELECT name FROM items;") == []

        with pytest.raises(DatabaseError, match="already database error"):
            with db.transaction() as conn:
                conn.execute("INSERT INTO items (name) VALUES (?);", ("also_rolled_back",))
                raise DatabaseError("already database error")

        assert db.query_all("SELECT name FROM items;") == []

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
        db.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT NOT NULL);")

        with pytest.raises(DatabaseError, match="nested failure"):
            with db.transaction():
                db.execute("INSERT INTO items (name) VALUES (?);", ("first",))
                mid_row = db.query_one("SELECT COUNT(*) AS cnt FROM items;")
                assert mid_row is not None and mid_row["cnt"] == 1
                with db.transaction():
                    db.execute("INSERT INTO items (name) VALUES (?);", ("second",))
                raise RuntimeError("nested failure")

        assert db.query_all("SELECT name FROM items;") == []

        with pytest.raises(DatabaseError):
            with db.transaction():
                db.execute("INSERT INTO items (name) VALUES (?);", ("before_sql_err",))
                db.execute("INSERT INTO nonexistent_table VALUES (1);")

        assert db.query_all("SELECT name FROM items;") == []

        with db.transaction():
            db.execute("INSERT INTO items (name) VALUES (?);", ("poisoned_partial",))
            try:
                db.execute("INSERT INTO nonexistent_table VALUES (1);")
            except DatabaseError:
                pass

        assert db.query_all("SELECT name FROM items;") == []

        thread_errors: list[Exception] = []

        def worker() -> None:
            try:
                assert db.query_all("SELECT name FROM items;") == []
                db.execute("INSERT INTO items (name) VALUES (?);", ("from_worker",))
            except Exception as exc:  # pragma: no cover - asserted empty below
                thread_errors.append(exc)

        worker_thread = threading.Thread(target=worker)
        worker_thread.start()
        worker_thread.join(timeout=2.0)
        assert not worker_thread.is_alive()
        assert not thread_errors

        with db.transaction():
            db.execute("INSERT INTO items (name) VALUES (?);", ("committed_1",))
            with db.transaction():
                db.execute("INSERT INTO items (name) VALUES (?);", ("committed_2",))

        rows = db.query_all("SELECT name FROM items ORDER BY id;")
        assert [row["name"] for row in rows] == ["from_worker", "committed_1", "committed_2"]
    finally:
        db.close()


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
                assert db.open_connection_count == 1
                assert db.is_connected is True

            assert db.close_thread_connection() is True
            assert db.open_connection_count == 0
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
