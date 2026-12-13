"""Shared Qt QThread lifecycle and bounded graceful shutdown helpers."""
from __future__ import annotations

import logging
from typing import Callable

from PySide6.QtCore import QObject, QThread
import shiboken6

logger = logging.getLogger(__name__)

# Retains (thread, worker) pairs that did not stop within the shutdown budget
# until thread.finished fires, preventing PySide6 GC SIGABRT on running QThreads.
_DETACHED_THREADS: set[tuple[QThread, QObject | None]] = set()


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
    if not is_thread_running(thread):
        return True

    assert thread is not None
    try:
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

    def _cleanup_detached() -> None:
        _DETACHED_THREADS.discard(entry)
        if worker is not None:
            try:
                if shiboken6.isValid(worker):
                    worker.deleteLater()
            except RuntimeError:
                pass
        try:
            if shiboken6.isValid(thread):
                thread.deleteLater()
        except RuntimeError:
            pass

    try:
        thread.finished.connect(_cleanup_detached)
    except RuntimeError:
        _DETACHED_THREADS.discard(entry)
        return True

    # Guard against the thread finishing between wait() and finished.connect()
    if not is_thread_running(thread):
        _cleanup_detached()
        return True

    return False
