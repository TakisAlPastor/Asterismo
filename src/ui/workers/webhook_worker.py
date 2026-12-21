"""Background QObject worker for non-blocking Discord webhook verification."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
import threading

from PySide6.QtCore import QObject, Signal, Slot

from src.core.notifications.discord_webhook import (
    DiscordWebhookService,
    redact_webhook_url,
)

logger = logging.getLogger(__name__)


class WebhookTestWorker(QObject):
    """QThread worker executing DiscordWebhookService.send_test_notification off the main thread."""

    test_completed = Signal(bool, str)
    finished = Signal()

    def __init__(
        self,
        webhook_url: str,
        service_factory: Callable[[str], DiscordWebhookService] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._webhook_url = webhook_url.strip()
        self._service_factory = service_factory or DiscordWebhookService
        self._cancel_event = threading.Event()
        self._state_lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task[tuple[bool, str]] | None = None

    def cancel(self) -> None:
        """Signal cooperative cancellation and abort any active async webhook request."""
        self._cancel_event.set()
        with self._state_lock:
            loop = self._loop
            task = self._task
            if (
                loop is not None
                and not loop.is_closed()
                and task is not None
                and not task.done()
            ):
                try:
                    loop.call_soon_threadsafe(task.cancel)
                except RuntimeError:
                    pass

    @Slot()
    def run(self) -> None:
        """Execute Discord webhook verification on the dedicated background thread."""
        loop: asyncio.AbstractEventLoop | None = None
        try:
            if self._cancel_event.is_set():
                return

            service = self._service_factory(self._webhook_url)
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)

            async def _execute() -> tuple[bool, str]:
                task = asyncio.create_task(service.send_test_notification())
                with self._state_lock:
                    self._loop = loop
                    self._task = task
                    if self._cancel_event.is_set():
                        task.cancel()
                return await task

            ok, message = loop.run_until_complete(_execute())
            if not self._cancel_event.is_set():
                safe_message = redact_webhook_url(message, self._webhook_url)
                self.test_completed.emit(ok, safe_message)
        except asyncio.CancelledError:
            logger.info("WebhookTestWorker cancelled.")
        except Exception as exc:
            safe_error = redact_webhook_url(str(exc), self._webhook_url)
            logger.warning("Unexpected error in WebhookTestWorker: %s", safe_error)
            if not self._cancel_event.is_set():
                self.test_completed.emit(False, safe_error)
        finally:
            with self._state_lock:
                self._task = None
                self._loop = None
            if loop is not None:
                try:
                    loop.close()
                finally:
                    asyncio.set_event_loop(None)
            self.finished.emit()
