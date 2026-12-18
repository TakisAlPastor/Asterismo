"""Unit tests for QThread lifecycle helpers (shutdown_qthread, is_thread_running, finalize_finished_qthread)."""
from __future__ import annotations

import gc
import threading
from unittest.mock import patch

from PySide6.QtCore import QObject, QThread, Signal
from PySide6.QtWidgets import QApplication

from src.core.config import WORKER_SHUTDOWN_TIMEOUT_MS
from src.ui.workers.lifecycle import (
    _DETACHED_THREADS,
    finalize_finished_qthread,
    is_thread_running,
    shutdown_qthread,
)


class _BlockingWorker(QObject):
    """Test worker blocking on an event to simulate cooperative or unresponsive QThreads."""

    ping = Signal(str)
    finished = Signal()

    def __init__(self, release_event: threading.Event) -> None:
        super().__init__()
        self._release_event = release_event
        self.started_event = threading.Event()

    def run(self) -> None:
        self.started_event.set()
        self._release_event.wait(timeout=5.0)
        self.ping.emit("done")
        self.finished.emit()


def test_shutdown_qthread_detaches_unresponsive_thread_without_sigabrt_on_gc(
    qapp: QApplication,
) -> None:
    """Verify unresponsive QThread detaches into _DETACHED_THREADS, disconnects signals, and survives GC."""
    release = threading.Event()
    parent_obj = QObject()
    thread = QThread(parent_obj)
    worker = _BlockingWorker(release)
    worker.moveToThread(thread)

    received: list[str] = []
    thread.started.connect(worker.run)
    worker.ping.connect(received.append)
    worker.finished.connect(thread.quit)

    thread.start()
    assert worker.started_event.wait(timeout=2.0)
    assert is_thread_running(thread) is True

    disconnected = {"called": False}

    def _disconnect() -> None:
        disconnected["called"] = True
        try:
            worker.ping.disconnect(received.append)
        except RuntimeError:
            pass

    stopped = shutdown_qthread(
        thread,
        worker,
        timeout_ms=50,
        disconnect_signals=_disconnect,
    )
    assert stopped is False
    assert disconnected["called"] is True
    assert thread.parent() is None
    assert any(t is thread for t, _ in _DETACHED_THREADS)

    # Deleting parent and forcing GC while thread is still running must NOT abort the process
    del parent_obj
    gc.collect()

    release.set()
    assert thread.wait(2000) is True
    qapp.sendPostedEvents()
    qapp.processEvents()
    assert not any(t is thread for t, _ in _DETACHED_THREADS)
    assert received == []


def test_shutdown_qthread_and_is_thread_running_handle_none_and_deleted_wrappers(
    qapp: QApplication,
) -> None:
    """Verify lifecycle helpers safely handle None and already-deleted QThread wrappers."""
    assert is_thread_running(None) is False
    assert shutdown_qthread(None, None, timeout_ms=WORKER_SHUTDOWN_TIMEOUT_MS) is True

    thread = QThread()
    thread.deleteLater()
    qapp.sendPostedEvents()
    qapp.processEvents()
    assert is_thread_running(thread) is False
    assert shutdown_qthread(thread, None, timeout_ms=100) is True


def test_finalize_finished_qthread_waits_before_delete_later(qapp: QApplication) -> None:
    """Verify finalize_finished_qthread joins the OS thread via wait() before calling deleteLater()."""
    events: list[str] = []
    thread = QThread()

    with (
        patch.object(thread, "wait", side_effect=lambda ms=0: (events.append(f"wait:{ms}"), True)[1]),
        patch.object(thread, "deleteLater", side_effect=lambda: events.append("deleteLater")),
    ):
        assert finalize_finished_qthread(thread, timeout_ms=250) is True

    assert events == ["wait:250", "deleteLater"]

    events.clear()
    with (
        patch.object(thread, "wait", side_effect=lambda ms=0: (events.append(f"wait:{ms}"), False)[1]),
        patch.object(thread, "deleteLater", side_effect=lambda: events.append("deleteLater")),
    ):
        assert finalize_finished_qthread(thread, timeout_ms=50) is False

    assert events == ["wait:50"]
    thread.deleteLater()
    qapp.sendPostedEvents()
    qapp.processEvents()


def test_finalize_finished_qthread_retains_worker_on_wait_timeout(qapp: QApplication) -> None:
    """Verify finalize_finished_qthread retains (thread, worker) in _DETACHED_THREADS if wait() times out."""
    thread = QThread()
    worker = QObject()
    entry = (thread, worker)
    try:
        with (
            patch.object(thread, "wait", return_value=False),
            patch.object(thread, "deleteLater") as mock_delete_later,
        ):
            assert finalize_finished_qthread(thread, worker=worker, timeout_ms=50) is False

        assert entry in _DETACHED_THREADS
        mock_delete_later.assert_not_called()
    finally:
        _DETACHED_THREADS.discard(entry)
        worker.deleteLater()
        thread.deleteLater()
        qapp.sendPostedEvents()
        qapp.processEvents()
