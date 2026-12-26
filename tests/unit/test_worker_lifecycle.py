"""Unit tests for QThread lifecycle helpers (shutdown_qthread, is_thread_running, finalize_finished_qthread)."""
from __future__ import annotations

import gc
import threading
import weakref
from typing import Callable
from unittest.mock import call, patch

import pytest
import shiboken6
from PySide6.QtCore import QObject, QThread, Signal
from PySide6.QtWidgets import QApplication, QLineEdit

from src.core.config import WORKER_SHUTDOWN_TIMEOUT_MS
from src.ui.workers import lifecycle as lifecycle_module
from src.ui.workers.lifecycle import (
    _DETACHED_THREADS,
    attach_worker_lifecycle,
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
    _DETACHED_THREADS.discard((thread, None))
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


class _FastWorker(QObject):
    """Minimal worker that emits finished immediately without blocking."""

    finished = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.run_called = False

    def run(self) -> None:
        self.run_called = True
        self.finished.emit()


class _NoFinishedWorker(QObject):
    """Invalid worker missing the required finished signal."""

    def __init__(self) -> None:
        super().__init__()
        self.run_called = False

    def run(self) -> None:
        self.run_called = True


def test_attach_worker_lifecycle_moves_worker_exits_fast_and_releases_on_main_thread(
    qapp: QApplication,
) -> None:
    """Verify parentless moveToThread, DirectConnection fast exit, no deleteLater(), and zero weakref leak."""
    main_thread = QThread.currentThread()
    thread = QThread()
    worker: _FastWorker | None = _FastWorker()
    worker_ref = weakref.ref(worker)

    destroyed_on_threads: list[QThread | None] = []
    weakref.finalize(worker, lambda: destroyed_on_threads.append(QThread.currentThread()))

    teardown_state: dict[str, object] = {"called": False, "worker_valid_at_teardown": False}

    def _on_teardown() -> None:
        nonlocal worker
        teardown_state["called"] = True
        teardown_state["worker_valid_at_teardown"] = (
            worker is not None and shiboken6.isValid(worker)
        )
        local_worker = worker
        worker = None
        assert finalize_finished_qthread(thread, worker=local_worker) is True
        del local_worker

    with patch.object(worker, "deleteLater") as mock_delete_later:
        attach_worker_lifecycle(
            thread,
            worker,
            start_slot=worker.run,
            on_teardown=_on_teardown,
        )
        assert worker.thread() is thread

        thread.start()
        # DirectConnection to thread.quit must let the fast worker exit without pumping main-thread events
        assert thread.wait(2000) is True
        assert worker is not None and worker.run_called is True

        # Process queued thread.finished -> _on_teardown on the main thread
        qapp.sendPostedEvents()
        qapp.processEvents()
        mock_delete_later.assert_not_called()

    gc.collect()

    assert teardown_state["called"] is True
    assert teardown_state["worker_valid_at_teardown"] is True
    assert worker_ref() is None
    assert destroyed_on_threads == [main_thread]


def test_attach_worker_lifecycle_rejects_parented_worker_atomically(
    qapp: QApplication,
) -> None:
    """Verify ValueError on parented worker leaves thread affinity and signal connections untouched."""
    parent = QObject()
    worker = _FastWorker(parent=parent)
    thread = QThread()
    teardown_called = False

    def _on_teardown() -> None:
        nonlocal teardown_called
        teardown_called = True

    with pytest.raises(ValueError, match="parent"):
        attach_worker_lifecycle(
            thread,
            worker,
            start_slot=worker.run,
            on_teardown=_on_teardown,
        )

    assert worker.thread() is QThread.currentThread()

    thread.start()
    thread.quit()
    assert thread.wait(2000) is True
    qapp.sendPostedEvents()
    qapp.processEvents()
    assert worker.run_called is False
    assert teardown_called is False

    thread.deleteLater()
    parent.deleteLater()
    qapp.sendPostedEvents()
    qapp.processEvents()


def test_attach_worker_lifecycle_rejects_missing_finished_signal_atomically(
    qapp: QApplication,
) -> None:
    """Verify AttributeError when worker.finished is absent leaves thread affinity and signals untouched."""
    worker = _NoFinishedWorker()
    thread = QThread()
    teardown_called = False

    def _on_teardown() -> None:
        nonlocal teardown_called
        teardown_called = True

    with pytest.raises(AttributeError):
        attach_worker_lifecycle(
            thread,
            worker,
            start_slot=worker.run,
            on_teardown=_on_teardown,
        )

    assert worker.thread() is QThread.currentThread()

    thread.start()
    thread.quit()
    assert thread.wait(2000) is True
    qapp.sendPostedEvents()
    qapp.processEvents()
    assert worker.run_called is False
    assert teardown_called is False

    thread.deleteLater()
    del worker
    qapp.sendPostedEvents()
    qapp.processEvents()


def test_shutdown_qthread_joins_valid_already_stopped_thread_via_wait(
    qapp: QApplication,
) -> None:
    """Verify shutdown_qthread still calls wait() for a valid QThread with isRunning() == False."""
    thread = QThread()
    worker = QObject()
    try:
        with (
            patch.object(thread, "isRunning", return_value=False),
            patch.object(thread, "quit") as mock_quit,
            patch.object(thread, "wait", return_value=True) as mock_wait,
        ):
            assert shutdown_qthread(thread, worker, timeout_ms=123) is True

        mock_quit.assert_not_called()
        mock_wait.assert_called_once_with(123)
    finally:
        thread.deleteLater()
        del worker
        qapp.sendPostedEvents()
        qapp.processEvents()


def test_shutdown_qthread_not_was_running_timeout_detaches_without_double_blocking(
    qapp: QApplication,
) -> None:
    """Verify timeout when not was_running detaches, unparents, and returns False without double-blocking."""
    parent_obj = QObject()
    thread = QThread(parent_obj)
    worker = QObject()
    entry = (thread, worker)
    disconnected = {"called": False}

    try:
        with (
            patch.object(thread, "isRunning", return_value=False),
            patch.object(thread, "quit") as mock_quit,
            patch.object(thread, "wait", return_value=False) as mock_wait,
        ):
            result = shutdown_qthread(
                thread,
                worker,
                timeout_ms=40,
                disconnect_signals=lambda: disconnected.__setitem__("called", True),
            )

        assert result is False
        mock_quit.assert_not_called()
        mock_wait.assert_called_once_with(40)
        assert disconnected["called"] is True
        assert thread.parent() is None
        assert entry in _DETACHED_THREADS
    finally:
        _DETACHED_THREADS.discard(entry)
        thread.deleteLater()
        parent_obj.deleteLater()
        del worker
        qapp.sendPostedEvents()
        qapp.processEvents()


def test_shutdown_qthread_post_connect_race_guard_uses_zero_timeout_and_returns_actual_bool(
    qapp: QApplication,
) -> None:
    """Verify post-connect race guard passes timeout_ms=0 and returns the real finalize bool."""
    # Case 1: wait(0) still times out -> returns False and keeps entry retained
    thread_timeout = QThread()
    worker_timeout = QObject()
    entry_timeout = (thread_timeout, worker_timeout)
    try:
        with (
            patch.object(thread_timeout, "isRunning", side_effect=[True, False]),
            patch.object(thread_timeout, "quit"),
            patch.object(thread_timeout, "wait", side_effect=[False, False]) as mock_wait,
        ):
            assert shutdown_qthread(thread_timeout, worker_timeout, timeout_ms=50) is False

        assert mock_wait.call_args_list == [call(50), call(0)]
        assert entry_timeout in _DETACHED_THREADS
    finally:
        _DETACHED_THREADS.discard(entry_timeout)
        thread_timeout.deleteLater()
        del worker_timeout

    # Case 2: wait(0) succeeds -> returns True and discards entry
    thread_ok = QThread()
    worker_ok = QObject()
    entry_ok = (thread_ok, worker_ok)
    try:
        with (
            patch.object(thread_ok, "isRunning", side_effect=[True, False]),
            patch.object(thread_ok, "quit"),
            patch.object(thread_ok, "wait", side_effect=[False, True]) as mock_wait_ok,
        ):
            assert shutdown_qthread(thread_ok, worker_ok, timeout_ms=50) is True

        assert mock_wait_ok.call_args_list == [call(50), call(0)]
        assert entry_ok not in _DETACHED_THREADS
    finally:
        _DETACHED_THREADS.discard(entry_ok)
        del worker_ok
        qapp.sendPostedEvents()
        qapp.processEvents()


def test_detached_cleanup_finalizes_and_destroys_worker_on_main_thread_without_delete_later(
    qapp: QApplication,
) -> None:
    """Verify detached cleanup uses finalize_finished_qthread(), avoids worker.deleteLater(), and destroys on main thread."""
    main_thread = QThread.currentThread()
    release = threading.Event()
    thread = QThread()
    worker: _BlockingWorker | None = _BlockingWorker(release)
    worker_ref = weakref.ref(worker)
    destroyed_on_threads: list[QThread | None] = []
    weakref.finalize(worker, lambda: destroyed_on_threads.append(QThread.currentThread()))

    worker.moveToThread(thread)
    thread.started.connect(worker.run)
    worker.finished.connect(thread.quit)

    thread.start()
    assert worker.started_event.wait(timeout=2.0)

    with (
        patch.object(worker, "deleteLater") as mock_worker_delete_later,
        patch.object(
            lifecycle_module,
            "finalize_finished_qthread",
            wraps=finalize_finished_qthread,
        ) as spy_finalize,
    ):
        assert shutdown_qthread(thread, worker, timeout_ms=30) is False
        # Drop local reference so only _DETACHED_THREADS retains the worker
        worker = None

        release.set()
        assert thread.wait(2000) is True
        qapp.sendPostedEvents()
        qapp.processEvents()

        mock_worker_delete_later.assert_not_called()
        assert spy_finalize.call_count >= 1

    del mock_worker_delete_later, spy_finalize
    # Pump deferred delete of the finalized QThread so its signal connections release cleanly
    qapp.sendPostedEvents()
    qapp.processEvents()
    gc.collect()
    assert not any(t is thread for t, _ in _DETACHED_THREADS)
    assert worker_ref() is None
    assert destroyed_on_threads == [main_thread]


@pytest.mark.parametrize("disconnect_error", [RuntimeError("already disconnected"), TypeError("invalid slot")])
def test_detached_cleanup_catches_runtime_and_type_error_on_disconnect(
    qapp: QApplication,
    disconnect_error: Exception,
) -> None:
    """Verify _cleanup_detached catches both RuntimeError and TypeError when disconnecting thread.finished."""
    thread = QThread()
    worker = QObject()
    entry = (thread, worker)
    captured_callbacks: list[object] = []

    class _FakeSignal:
        def connect(self, cb: object) -> None:
            captured_callbacks.append(cb)

        def disconnect(self, cb: object) -> None:
            raise disconnect_error

    fake_finished = _FakeSignal()
    try:
        with (
            patch.object(thread, "isRunning", return_value=True),
            patch.object(thread, "quit"),
            patch.object(thread, "wait", side_effect=[False, True]),
            patch.object(thread, "finished", fake_finished),
        ):
            assert shutdown_qthread(thread, worker, timeout_ms=20) is False
            assert len(captured_callbacks) == 1
            cleanup_cb = captured_callbacks[0]
            assert callable(cleanup_cb)
            assert cleanup_cb() is True

        assert entry not in _DETACHED_THREADS
    finally:
        _DETACHED_THREADS.discard(entry)
        del worker
        qapp.sendPostedEvents()
        qapp.processEvents()


def test_finalize_finished_qthread_unparents_thread_before_detaching_on_timeout(
    qapp: QApplication,
) -> None:
    """Verify finalize_finished_qthread calls thread.setParent(None) before retaining in _DETACHED_THREADS."""
    parent_obj = QObject()
    thread = QThread(parent_obj)
    worker = QObject()
    entry = (thread, worker)
    try:
        with (
            patch.object(thread, "wait", return_value=False),
            patch.object(thread, "deleteLater") as mock_delete_later,
        ):
            assert finalize_finished_qthread(thread, worker=worker, timeout_ms=50) is False

        assert thread.parent() is None
        assert entry in _DETACHED_THREADS
        mock_delete_later.assert_not_called()
    finally:
        _DETACHED_THREADS.discard(entry)
        thread.deleteLater()
        parent_obj.deleteLater()
        del worker
        qapp.sendPostedEvents()
        qapp.processEvents()


_STRESS_ITERATIONS = 30
_STRESS_WORKERS_PER_BATCH = 4
_STRESS_WIDGETS_PER_ITERATION = 8
_STRESS_THREAD_WAIT_MS = 2000


class _EmittingWorker(QObject):
    """Fast worker that emits a data signal before finished to exercise signalSlotLock."""

    payload = Signal(str)
    finished = Signal()

    def __init__(self, label: str) -> None:
        super().__init__()
        self._label = label

    def run(self) -> None:
        self.payload.emit(self._label)
        self.finished.emit()


def test_concurrent_worker_finishes_with_main_thread_line_edits_no_deadlock_or_leak(
    qapp: QApplication,
) -> None:
    """Stress-test repeated worker completions concurrently with QLineEdit creation, setText, and signal connects."""
    worker_refs: list[weakref.ReferenceType[_EmittingWorker]] = []
    received_payloads: list[str] = []
    teardown_count = 0

    for iteration in range(_STRESS_ITERATIONS):
        batch_slots: list[dict[str, object]] = []

        for idx in range(_STRESS_WORKERS_PER_BATCH):
            thread = QThread()
            worker = _EmittingWorker(f"iter-{iteration}-w-{idx}")
            worker_refs.append(weakref.ref(worker))
            slot: dict[str, object] = {"thread": thread, "worker": worker}
            batch_slots.append(slot)

            def _make_teardown(
                bound_slot: dict[str, object],
            ) -> Callable[[], None]:
                def _on_teardown() -> None:
                    nonlocal teardown_count
                    t = bound_slot["thread"]
                    w = bound_slot["worker"]
                    bound_slot["thread"] = None
                    bound_slot["worker"] = None
                    assert isinstance(t, QThread)
                    assert finalize_finished_qthread(t, worker=w if isinstance(w, QObject) else None) is True
                    del w
                    teardown_count += 1

                return _on_teardown

            worker.payload.connect(received_payloads.append)
            attach_worker_lifecycle(
                thread,
                worker,
                start_slot=worker.run,
                on_teardown=_make_teardown(slot),
            )
            thread.start()
            del worker, thread

        # Exercise Qt signalSlotLock + Python GIL on the main thread while workers finish
        edits: list[QLineEdit] = []
        observed_texts: list[str] = []
        for widget_idx in range(_STRESS_WIDGETS_PER_ITERATION):
            edit = QLineEdit()
            edit.textChanged.connect(observed_texts.append)
            edit.setText(f"value-{iteration}-{widget_idx}")
            edits.append(edit)

        for slot in batch_slots:
            t = slot["thread"]
            if isinstance(t, QThread):
                assert t.wait(_STRESS_THREAD_WAIT_MS) is True

        for edit in edits:
            edit.deleteLater()
        edits.clear()

        # First pump runs queued thread.finished -> _on_teardown; second pump flushes thread.deleteLater()
        qapp.sendPostedEvents()
        qapp.processEvents()
        qapp.sendPostedEvents()
        qapp.processEvents()
        batch_slots.clear()

    gc.collect()
    total_workers = _STRESS_ITERATIONS * _STRESS_WORKERS_PER_BATCH
    assert teardown_count == total_workers
    assert len(received_payloads) == total_workers
    assert all(ref() is None for ref in worker_refs)
