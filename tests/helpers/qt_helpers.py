"""Shared Qt worker/thread/signal waiting helpers for tests."""
from __future__ import annotations

import time
from typing import Any

from PySide6.QtCore import QCoreApplication, QEventLoop, QObject, QThread, QTimer
import shiboken6


def run_worker_in_qthread(
    worker: QObject,
    timeout_ms: int = 5000,
) -> None:
    """Move a QObject worker onto a real QThread, run it, and wait boundedly for completion."""
    thread = QThread()
    worker.moveToThread(thread)
    loop = QEventLoop()

    thread.started.connect(worker.run)  # type: ignore[attr-defined]
    worker.finished.connect(thread.quit)  # type: ignore[attr-defined]
    thread.finished.connect(loop.quit)

    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    timer.start(timeout_ms)

    thread.start()
    loop.exec()
    timer.stop()

    if thread.isRunning():
        thread.quit()
        assert thread.wait(timeout_ms), f"Worker thread failed to exit within {timeout_ms}ms"


def wait_for_signal(
    signal: Any,
    timeout_ms: int = 5000,
) -> bool:
    """Block in a nested QEventLoop until `signal` emits or `timeout_ms` elapses."""
    fired = False
    loop = QEventLoop()

    def _on_signal(*_args: object) -> None:
        nonlocal fired
        fired = True
        loop.quit()

    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    signal.connect(_on_signal)
    timer.start(timeout_ms)
    loop.exec()
    timer.stop()
    try:
        signal.disconnect(_on_signal)
    except (RuntimeError, TypeError):
        pass
    return fired


def wait_for_qthread_finished(thread: QThread | None, timeout_ms: int = 5000) -> None:
    """Pump Qt events until `thread` has finished, tolerating already-finished or deleted threads.

    Unlike connecting to `QThread.finished` after an `isFinished()` check, this cannot miss a
    signal emitted (or a thread deleted via deleteLater) between the check and the connection.
    """
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while time.monotonic() < deadline:
        if thread is None or not shiboken6.isValid(thread) or thread.isFinished():
            QCoreApplication.processEvents()
            return
        QCoreApplication.processEvents()
        time.sleep(0.005)
    raise AssertionError(f"QThread did not finish within {timeout_ms}ms")


def wait_for_thread_completion(
    owner: object,
    thread_attrs: tuple[str, ...] = ("_worker_thread",),
    timeout_ms: int = 5000,
) -> None:
    """Pump Qt events until all tracked QThread attributes on `owner` have finished."""
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while time.monotonic() < deadline:
        any_running = False
        for attr in thread_attrs:
            thread = getattr(owner, attr, None)
            if (
                thread is not None
                and shiboken6.isValid(thread)
                and not thread.isFinished()
            ):
                any_running = True
                break
        if not any_running:
            QCoreApplication.processEvents()
            return
        QCoreApplication.processEvents()
        time.sleep(0.005)
    raise AssertionError(
        f"Threads {thread_attrs} on {type(owner).__name__} did not finish within {timeout_ms}ms"
    )
