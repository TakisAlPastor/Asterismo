"""SQLite database connection and PRAGMA management.

Enforces WAL mode, foreign keys, and secure transactional boundaries.
"""
from __future__ import annotations
from src.core.config.constants import (
    MEMORY_DB_TARGET,
    SQLITE_BUSY_TIMEOUT_MS,
    SQLITE_CACHE_SIZE_KB,
    SQLITE_FOREIGN_KEYS_ON,
    SQLITE_JOURNAL_MODE,
    SQLITE_SYNCHRONOUS,
    SQLITE_TEMP_STORE,
)

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, nullcontext
import os
from pathlib import Path
import sqlite3
import threading
from typing import TypeVar
import weakref

_T = TypeVar("_T")


class DatabaseError(RuntimeError):
    """Domain exception raised when database operations fail."""


def _safe_close_connection(conn: sqlite3.Connection) -> None:
    """Roll back any uncommitted state and close a SQLite connection safely."""
    try:
        conn.rollback()
    except sqlite3.Error:
        pass
    try:
        conn.close()
    except sqlite3.Error:
        pass


def _finalize_thread_connection(
    conn: sqlite3.Connection,
    open_connections: set[sqlite3.Connection],
    lock: threading.RLock,
) -> None:
    """Release and close a thread-local SQLite connection when its thread exits."""
    with lock:
        if conn not in open_connections:
            return
        open_connections.discard(conn)
    _safe_close_connection(conn)


class _ThreadConnectionSlot:
    """Weak-referenceable holder binding a thread-local connection to its exit finalizer."""

    __slots__ = ("conn", "finalizer", "__weakref__")

    def __init__(
        self,
        conn: sqlite3.Connection,
        open_connections: set[sqlite3.Connection],
        lock: threading.RLock,
    ) -> None:
        self.conn = conn
        # weakref.finalize holds only a weak reference to self (no reference cycle)
        self.finalizer = weakref.finalize(
            self,
            _finalize_thread_connection,
            conn,
            open_connections,
            lock,
        )


class DatabaseManager:
    """Manages SQLite connections and PRAGMA settings with thread-safe connection pooling."""

    def __init__(self, db_target: Path | str) -> None:
        if isinstance(db_target, Path):
            self._target: Path | str = db_target.resolve()
        else:
            self._target = db_target

        self._is_memory = str(self._target) == MEMORY_DB_TARGET
        self._local = threading.local()
        self._lock = threading.RLock()
        self._open_connections: set[sqlite3.Connection] = set()
        self._memory_conn: sqlite3.Connection | None = None
        self._memory_tx_depth: int = 0
        self._memory_tx_aborted: bool = False

    @property
    def target(self) -> Path | str:
        """Return the configured database path or memory token."""
        return self._target

    @property
    def is_connected(self) -> bool:
        """Check if an active connection exists for the current context."""
        if self._is_memory:
            return self._memory_conn is not None
        return getattr(self._local, "slot", None) is not None

    @property
    def open_connection_count(self) -> int:
        """Return the number of currently tracked open SQLite connections."""
        with self._lock:
            return len(self._open_connections)

    @property
    def _conn(self) -> sqlite3.Connection | None:
        """Compatibility accessor returning connection for current thread or memory DB."""
        if self._is_memory:
            return self._memory_conn
        slot: _ThreadConnectionSlot | None = getattr(self._local, "slot", None)
        return slot.conn if slot is not None else None

    def _create_connection(self) -> sqlite3.Connection:
        """Instantiate a new SQLite connection with configured PRAGMAs applied."""
        target_str: str
        if isinstance(self._target, Path):
            self._target.parent.mkdir(parents=True, exist_ok=True)
            target_str = str(self._target)
        else:
            target_str = self._target

        try:
            # check_same_thread=False allows cross-thread teardown/cleanup without ProgrammingError
            conn = sqlite3.connect(
                target_str,
                autocommit=True,
                check_same_thread=False,
            )
            conn.row_factory = sqlite3.Row

            # Apply performance, integrity, and concurrency PRAGMAs outside transactions
            conn.execute(f"PRAGMA foreign_keys = {SQLITE_FOREIGN_KEYS_ON};")
            conn.execute(f"PRAGMA synchronous = {SQLITE_SYNCHRONOUS};")
            conn.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS};")
            conn.execute(f"PRAGMA temp_store = {SQLITE_TEMP_STORE};")
            conn.execute(f"PRAGMA cache_size = {SQLITE_CACHE_SIZE_KB};")
            if not self._is_memory:
                conn.execute(f"PRAGMA journal_mode = {SQLITE_JOURNAL_MODE};")

            # Switch autocommit to False for explicit transaction management
            conn.autocommit = False

            self._open_connections.add(conn)
            return conn
        except sqlite3.Error as err:
            raise DatabaseError(
                f"Failed to initialize SQLite connection to {self._target}: {err}") from err

    def connect(self) -> sqlite3.Connection:
        """Open or reuse connection for the calling thread and enforce PRAGMAs."""
        if self._is_memory:
            with self._lock:
                if self._memory_conn is not None:
                    return self._memory_conn
                conn = self._create_connection()
                self._memory_conn = conn
                return conn

        slot: _ThreadConnectionSlot | None = getattr(self._local, "slot", None)
        if slot is not None:
            return slot.conn

        with self._lock:
            conn = self._create_connection()
            self._local.slot = _ThreadConnectionSlot(
                conn, self._open_connections, self._lock
            )
            return conn

    @contextmanager
    def _connection_scope(self) -> Iterator[sqlite3.Connection]:
        """Yield the active connection while serializing shared in-memory access."""
        lock_ctx = self._lock if self._is_memory else nullcontext()
        with lock_ctx:
            yield self.connect()

    def _get_tx_state(self) -> tuple[int, bool]:
        """Return current (nesting_depth, aborted) for the active connection."""
        if self._is_memory:
            return self._memory_tx_depth, self._memory_tx_aborted
        return (
            int(getattr(self._local, "tx_depth", 0)),
            bool(getattr(self._local, "tx_aborted", False)),
        )

    def _set_tx_state(self, depth: int, aborted: bool) -> None:
        """Store (nesting_depth, aborted) on the active connection state."""
        if self._is_memory:
            self._memory_tx_depth = depth
            self._memory_tx_aborted = aborted
        else:
            self._local.tx_depth = depth
            self._local.tx_aborted = aborted

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Provide re-entrant atomic transaction scope committing on outer exit or rolling back on error."""
        with self._connection_scope() as conn:
            depth, aborted = self._get_tx_state()
            is_outer = depth == 0
            self._set_tx_state(depth + 1, False if is_outer else aborted)
            try:
                yield conn
                if is_outer:
                    _, current_aborted = self._get_tx_state()
                    if current_aborted:
                        conn.rollback()
                    else:
                        conn.commit()
            except Exception as err:
                if is_outer:
                    conn.rollback()
                else:
                    cur_depth, _ = self._get_tx_state()
                    self._set_tx_state(cur_depth, True)
                if isinstance(err, DatabaseError):
                    raise
                raise DatabaseError(f"Transaction failed: {err}") from err
            finally:
                cur_depth, cur_aborted = self._get_tx_state()
                next_depth = max(0, cur_depth - 1)
                self._set_tx_state(
                    next_depth, False if next_depth == 0 else cur_aborted)

    def execute(self, sql: str, params: Sequence[object] = ()) -> sqlite3.Cursor:
        """Execute a parameterized query inside an immediate transaction."""
        with self.transaction() as conn:
            try:
                return conn.execute(sql, params)
            except sqlite3.Error as err:
                raise DatabaseError(
                    f"Database execution error: {err}") from err

    def _run_query(
        self,
        sql: str,
        params: Sequence[object],
        reader: Callable[[sqlite3.Cursor], _T],
    ) -> _T:
        """Run a parameterized read query, committing only when outside an active transaction."""
        with self._connection_scope() as conn:
            depth, _ = self._get_tx_state()
            try:
                cursor = conn.execute(sql, params)
                result = reader(cursor)
                if depth == 0:
                    conn.commit()
                return result
            except sqlite3.Error as err:
                if depth == 0:
                    conn.rollback()
                raise DatabaseError(f"Database query error: {err}") from err

    def query_one(self, sql: str, params: Sequence[object] = ()) -> sqlite3.Row | None:
        """Query a single row using parameterized values."""
        return self._run_query(sql, params, lambda cursor: cursor.fetchone())

    def query_all(self, sql: str, params: Sequence[object] = ()) -> list[sqlite3.Row]:
        """Query multiple rows using parameterized values."""
        return self._run_query(sql, params, lambda cursor: cursor.fetchall())

    def close_thread_connection(self) -> bool:
        """Close and untrack the calling thread's file-backed SQLite connection.

        Returns True if a thread-local connection was closed, or False for
        in-memory databases or threads without an open connection. Raises
        DatabaseError if called while a transaction is active on this thread.
        """
        if self._is_memory:
            return False

        slot: _ThreadConnectionSlot | None = getattr(self._local, "slot", None)
        if slot is None:
            return False

        depth, _ = self._get_tx_state()
        if depth > 0:
            raise DatabaseError(
                "Cannot close thread SQLite connection while a transaction is active."
            )

        slot.finalizer.detach()
        self._local.slot = None
        self._set_tx_state(0, False)

        with self._lock:
            was_tracked = slot.conn in self._open_connections
            self._open_connections.discard(slot.conn)

        if was_tracked:
            _safe_close_connection(slot.conn)
        return was_tracked

    def close(self) -> None:
        """Close all tracked SQLite connections safely and idempotently."""
        with self._lock:
            conns = list(self._open_connections)
            self._open_connections.clear()
            self._memory_conn = None
            self._memory_tx_depth = 0
            self._memory_tx_aborted = False
            old_local = self._local
            self._local = threading.local()

        for conn in conns:
            _safe_close_connection(conn)
        # Release old_local outside the lock so any thread-local finalizer never re-enters self._lock
        del old_local

    def __enter__(self) -> DatabaseManager:
        """Enter context manager and return self."""
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        """Close all tracked connections when exiting context manager."""
        self.close()
