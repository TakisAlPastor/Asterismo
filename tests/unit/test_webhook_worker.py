"""Unit tests for WebhookTestWorker async execution, redaction, and cancellation."""
from __future__ import annotations

import asyncio
import threading
import time

from PySide6.QtCore import QEventLoop, QThread, QTimer
from PySide6.QtWidgets import QApplication

from src.core.config.constants import REDACTED_SECRET_PLACEHOLDER
from src.ui.workers import WebhookTestWorker
from tests.helpers.qt_helpers import run_worker_in_qthread


def test_webhook_worker_emits_success_off_main_thread(qapp: QApplication) -> None:
    """Verify WebhookTestWorker executes off the Qt main thread and emits success + finished."""
    secret_url = "https://discord.com/api/webhooks/123456/success_token"
    received_urls: list[str] = []
    worker_threads: list[QThread] = []

    class _FakeSuccessService:
        def __init__(self, url: str) -> None:
            received_urls.append(url)

        async def send_test_notification(self) -> tuple[bool, str]:
            worker_threads.append(QThread.currentThread())
            await asyncio.sleep(0)
            return True, "Webhook test delivered successfully."

    worker = WebhookTestWorker(
        webhook_url=secret_url,
        service_factory=_FakeSuccessService,
    )

    completed: list[tuple[bool, str]] = []
    finished: list[bool] = []
    worker.test_completed.connect(lambda ok, msg: completed.append((ok, msg)))
    worker.finished.connect(lambda: finished.append(True))

    run_worker_in_qthread(worker)
    qapp.processEvents()

    assert received_urls == [secret_url]
    assert worker_threads and all(t is not qapp.thread() for t in worker_threads)
    assert completed == [(True, "Webhook test delivered successfully.")]
    assert finished == [True]


def test_webhook_worker_redacts_failure_return_and_unexpected_exception(
    qapp: QApplication,
) -> None:
    """Verify failure details and unexpected exceptions scrub webhook URLs before emitting."""
    discord_url = "https://discord.com/api/webhooks/987654/leaked_secret_tok"
    custom_url = "https://relay.internal/hooks/custom_secret_tok"

    class _FakeFailureService:
        def __init__(self, url: str) -> None:
            self._url = url

        async def send_test_notification(self) -> tuple[bool, str]:
            return False, f"Gateway error forwarding {self._url}"

    worker_fail = WebhookTestWorker(
        webhook_url=discord_url,
        service_factory=_FakeFailureService,
    )
    completed_fail: list[tuple[bool, str]] = []
    finished_fail: list[bool] = []
    worker_fail.test_completed.connect(lambda ok, msg: completed_fail.append((ok, msg)))
    worker_fail.finished.connect(lambda: finished_fail.append(True))

    run_worker_in_qthread(worker_fail)
    qapp.processEvents()

    assert len(completed_fail) == 1
    ok, msg = completed_fail[0]
    assert ok is False
    assert discord_url not in msg
    assert "leaked_secret_tok" not in msg
    assert REDACTED_SECRET_PLACEHOLDER in msg
    assert finished_fail == [True]

    class _FakeRaisingService:
        def __init__(self, url: str) -> None:
            self._url = url

        async def send_test_notification(self) -> tuple[bool, str]:
            raise RuntimeError(
                f"Unexpected proxy error for {self._url} and {discord_url}"
            )

    worker_err = WebhookTestWorker(
        webhook_url=custom_url,
        service_factory=_FakeRaisingService,
    )
    completed_err: list[tuple[bool, str]] = []
    finished_err: list[bool] = []
    worker_err.test_completed.connect(lambda ok, msg: completed_err.append((ok, msg)))
    worker_err.finished.connect(lambda: finished_err.append(True))

    run_worker_in_qthread(worker_err)
    qapp.processEvents()

    assert len(completed_err) == 1
    ok_err, msg_err = completed_err[0]
    assert ok_err is False
    assert custom_url not in msg_err
    assert "custom_secret_tok" not in msg_err
    assert "leaked_secret_tok" not in msg_err
    assert msg_err.count(REDACTED_SECRET_PLACEHOLDER) == 2
    assert finished_err == [True]


def test_webhook_worker_pre_cancelled_skips_service_and_emits_only_finished(
    qapp: QApplication,
) -> None:
    """Verify cancelling before start skips network execution and emits only finished."""
    factory_called = False

    def _never_called_factory(url: str) -> object:
        nonlocal factory_called
        factory_called = True
        raise AssertionError(f"service_factory should not be called for {url}")

    worker = WebhookTestWorker(
        webhook_url="https://discord.com/api/webhooks/111/pre_cancel",
        service_factory=_never_called_factory,  # type: ignore[arg-type]
    )
    worker.cancel()

    completed: list[tuple[bool, str]] = []
    finished: list[bool] = []
    worker.test_completed.connect(lambda ok, msg: completed.append((ok, msg)))
    worker.finished.connect(lambda: finished.append(True))

    run_worker_in_qthread(worker)
    qapp.processEvents()

    assert factory_called is False
    assert completed == []
    assert finished == [True]


def test_webhook_worker_mid_flight_cancel_interrupts_async_sleep(
    qapp: QApplication,
) -> None:
    """Verify mid-flight cancel() aborts an in-flight async wait rapidly without emitting test_completed."""
    started_event = threading.Event()
    cleanup_event = threading.Event()

    class _FakeHangingService:
        def __init__(self, _url: str) -> None:
            pass

        async def send_test_notification(self) -> tuple[bool, str]:
            started_event.set()
            try:
                await asyncio.sleep(30.0)
                return True, "Should not complete"
            finally:
                cleanup_event.set()

    worker = WebhookTestWorker(
        webhook_url="https://discord.com/api/webhooks/222/mid_cancel",
        service_factory=_FakeHangingService,
    )

    completed: list[tuple[bool, str]] = []
    finished: list[bool] = []
    worker.test_completed.connect(lambda ok, msg: completed.append((ok, msg)))
    worker.finished.connect(lambda: finished.append(True))

    thread = QThread()
    worker.moveToThread(thread)
    loop = QEventLoop()
    thread.started.connect(worker.run)
    worker.finished.connect(thread.quit)
    thread.finished.connect(loop.quit)

    timeout_timer = QTimer()
    timeout_timer.setSingleShot(True)
    timeout_timer.timeout.connect(loop.quit)
    timeout_timer.start(3000)

    def _cancel_once_started() -> None:
        if started_event.wait(timeout=2.0):
            worker.cancel()

    canceller = threading.Thread(target=_cancel_once_started, daemon=True)
    start_monotonic = time.monotonic()
    thread.start()
    canceller.start()
    loop.exec()
    elapsed = time.monotonic() - start_monotonic
    timeout_timer.stop()
    canceller.join(timeout=2.0)

    if thread.isRunning():
        thread.quit()
        assert thread.wait(2000), "WebhookTestWorker thread did not exit after cancel()"
    qapp.processEvents()

    assert started_event.is_set()
    assert cleanup_event.is_set()
    assert elapsed < 2.0, f"Cooperative cancel took too long: {elapsed:.2f}s"
    assert completed == []
    assert finished == [True]
