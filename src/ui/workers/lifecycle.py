"""Shared Qt QThread lifecycle and bounded graceful shutdown helpers."""
from __future__ import annotations

import logging
from typing import Callable

from PySide6.QtCore import QObject, Qt, QThread
import shiboken6

from src.core.config.constants import WORKER_SHUTDOWN_TIMEOUT_MS

logger = logging.getLogger(__name__)

# Retains (thread, worker) pairs that did not stop within the shutdown budget
# until thread.finished fires, preventing PySide6 GC SIGABRT on running QThreads.
_DETACHED_THREADS: set[tuple[QThread, QObject | None]] = set()


def attach_worker_lifecycle(
    thread: QThread,
    worker: QObject,
    *,
    start_slot: Callable[[], None],
    on_teardown: Callable[[], None],
) -> None:
    """Bind a parentless QObject worker to a QThread with main-thread-only teardown.

    Workers are intentionally not connected to ``worker.deleteLater()`` so
    ``QObject::~QObject()`` never runs on the background ``QThread`` (avoiding
    PySide6 GIL vs Qt ``signalSlotLock`` AB-BA deadlocks). Callers release the
    worker on the main thread after ``finalize_finished_qthread()`` completes.
    """
    if worker.parent() is not None:
        raise ValueError(
            "Worker must not have a Qt parent before moveToThread()."
        )
    finished_signal = getattr(worker, "finished")

    worker.moveToThread(thread)
    thread.started.connect(start_slot)
    # DirectConnection lets fast workers exit QThread::exec() immediately
    # without waiting for main-thread event pumping.
    finished_signal.connect(thread.quit, Qt.ConnectionType.DirectConnection)
    thread.finished.connect(on_teardown)


def is_thread_running(thread: QThread | None) -> bool:
    """Safely check whether a QThread is valid and currently running."""
    if thread is None:
        return False
    try:
        if not shiboken6.isValid(thread):
            return False
        return bool(thread.isRunning())
    except RuntimeError:
        return False


def shutdown_qthread(
    thread: QThread | None,
    worker: QObject | None,
    timeout_ms: int,
    disconnect_signals: Callable[[], None] | None = None,
) -> bool:
    """Stop a QThread boundedly; detach unresponsive threads safely without QThread.terminate().

    Returns:
        True if the thread was already stopped or exited cleanly within ``timeout_ms``.
        False if the thread remained running and was detached into ``_DETACHED_THREADS``.
    """
    if thread is None:
        return True

    try:
        if not shiboken6.isValid(thread):
            return True
        was_running = bool(thread.isRunning())
        if was_running:
            thread.quit()
        if thread.wait(max(0, int(timeout_ms))):
            return True
    except RuntimeError:
        return True

    logger.warning(
        "Background QThread %r did not exit within %d ms; detaching safely to avoid blocking close.",
        thread,
        timeout_ms,
    )

    if disconnect_signals is not None:
        try:
            disconnect_signals()
        except RuntimeError:
            pass

    try:
        if shiboken6.isValid(thread):
            thread.setParent(None)
    except RuntimeError:
        return True

    entry: tuple[QThread, QObject | None] = (thread, worker)
    _DETACHED_THREADS.add(entry)

    if not was_running:
        return False

    def _cleanup_detached(
        cleanup_timeout_ms: int = WORKER_SHUTDOWN_TIMEOUT_MS,
    ) -> bool:
        try:
            if shiboken6.isValid(thread):
                thread.finished.disconnect(_cleanup_detached)
        except (RuntimeError, TypeError):
            pass

        finalized = finalize_finished_qthread(
            thread,
            worker=worker,
            timeout_ms=cleanup_timeout_ms,
        )
        if finalized:
            _DETACHED_THREADS.discard(entry)
            return True
        return False

    try:
        thread.finished.connect(_cleanup_detached)
    except RuntimeError:
        _DETACHED_THREADS.discard(entry)
        return True

    # Guard against the thread finishing between wait() and finished.connect()
    if not is_thread_running(thread):
        return _cleanup_detached(cleanup_timeout_ms=0)

    return False


def finalize_finished_qthread(
    thread: QThread | None,
    worker: QObject | None = None,
    timeout_ms: int = WORKER_SHUTDOWN_TIMEOUT_MS,
) -> bool:
    """Join a finished QThread before scheduling deleteLater() and releasing the worker.

    On Windows, ``QThread.finished`` can arrive on the main thread while the OS worker
    thread is still unwinding its epilogue and flushing ``DeferredDelete`` events.
    Holding a reference to ``worker`` until ``thread.wait()`` completes prevents
    Python/Shiboken from destroying a parentless worker QObject on the main thread
    while the worker thread is still active.
    """
    if thread is None:
        return True
    try:
        if not shiboken6.isValid(thread):
            return True
        if not thread.wait(max(0, int(timeout_ms))):
            logger.warning(
                "QThread %r did not finish OS teardown within %d ms; skipping deleteLater().",
                thread,
                timeout_ms,
            )
            try:
                if shiboken6.isValid(thread):
                    thread.setParent(None)
            except RuntimeError:
                return True
            _DETACHED_THREADS.add((thread, worker))
            return False
        thread.deleteLater()
        return True
    except RuntimeError:
        return True
