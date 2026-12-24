"""Cross-service memory coordinator for heavy full-table .pklz operations."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

from src.core.config.constants import (
    MIN_POSITIVE_INT,
    STREAM_POLL_INTERVAL_SECONDS,
)

logger = logging.getLogger(__name__)

DEFAULT_MAX_CONCURRENT_HEAVY_LOADS: int = MIN_POSITIVE_INT


class HeavyLoadCancelledError(Exception):
    """Raised when waiting for a heavy .pklz memory slot is cancelled."""


class PklzMemoryCoordinator:
    """Pure-core, reentrant coordinator serializing heavy full-table .pklz operations.

    Ensures at most ``max_concurrent`` distinct worker threads hold a heavy
    ~424 MB HashTable slot at the same time while supporting same-thread
    reentrancy and cooperative polling of ``cancel_event``.
    """

    def __init__(
        self,
        max_concurrent: int = DEFAULT_MAX_CONCURRENT_HEAVY_LOADS,
        poll_interval: float = STREAM_POLL_INTERVAL_SECONDS,
    ) -> None:
        if max_concurrent < MIN_POSITIVE_INT:
            raise ValueError(
                f"max_concurrent must be at least {MIN_POSITIVE_INT}, got {max_concurrent}"
            )
        if poll_interval <= 0.0:
            raise ValueError(
                f"poll_interval must be positive, got {poll_interval}"
            )

        self._max_concurrent: int = max_concurrent
        self._poll_interval: float = poll_interval
        self._condition = threading.Condition(threading.Lock())
        self._active_holders: int = 0
        self._thread_local = threading.local()

    @property
    def max_concurrent(self) -> int:
        """Maximum number of distinct threads permitted to hold the heavy slot."""
        return self._max_concurrent

    @property
    def active_holders(self) -> int:
        """Current number of distinct threads holding a heavy slot."""
        with self._condition:
            return self._active_holders

    @contextmanager
    def acquire_heavy_load(
        self,
        cancel_event: threading.Event | None = None,
        owner: str = "",
        timeout: float | None = None,
    ) -> Iterator[None]:
        """Acquire a heavy full-table .pklz slot with cooperative cancellation.

        Args:
            cancel_event: Optional event polled while waiting for a free slot.
            owner: Diagnostic label identifying the calling service or phase.
            timeout: Optional maximum wait time in seconds before raising TimeoutError.

        Raises:
            ValueError: If ``timeout`` is negative.
            HeavyLoadCancelledError: If ``cancel_event`` is set before or during wait.
            TimeoutError: If ``timeout`` expires before a slot becomes available.
        """
        if timeout is not None and timeout < 0.0:
            raise ValueError(f"timeout must be non-negative, got {timeout}")

        if cancel_event is not None and cancel_event.is_set():
            raise HeavyLoadCancelledError(
                f"Heavy .pklz load cancelled before acquisition ({owner or 'unnamed'})"
            )

        current_depth = getattr(self._thread_local, "hold_depth", 0)
        if current_depth > 0:
            self._thread_local.hold_depth = current_depth + 1
            try:
                yield
            finally:
                self._thread_local.hold_depth -= 1
            return

        deadline = (time.monotonic() + timeout) if timeout is not None else None

        with self._condition:
            while self._active_holders >= self._max_concurrent:
                if cancel_event is not None and cancel_event.is_set():
                    raise HeavyLoadCancelledError(
                        f"Heavy .pklz load cancelled while waiting ({owner or 'unnamed'})"
                    )

                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0.0:
                        raise TimeoutError(
                            f"Timed out waiting for heavy .pklz memory slot ({owner or 'unnamed'})"
                        )
                    wait_seconds = min(self._poll_interval, remaining)
                else:
                    wait_seconds = self._poll_interval

                self._condition.wait(timeout=wait_seconds)

            if cancel_event is not None and cancel_event.is_set():
                # Forward wakeup to another waiter if a slot release coincided with cancellation.
                self._condition.notify()
                raise HeavyLoadCancelledError(
                    f"Heavy .pklz load cancelled before entering slot ({owner or 'unnamed'})"
                )

            self._active_holders += 1
            self._thread_local.hold_depth = 1
            logger.debug(
                "Acquired heavy .pklz slot for %s (%d/%d active)",
                owner or "unnamed",
                self._active_holders,
                self._max_concurrent,
            )

        try:
            yield
        finally:
            self._thread_local.hold_depth = 0
            with self._condition:
                self._active_holders -= 1
                logger.debug(
                    "Released heavy .pklz slot for %s (%d/%d active)",
                    owner or "unnamed",
                    self._active_holders,
                    self._max_concurrent,
                )
                self._condition.notify()


_DEFAULT_COORDINATOR_LOCK = threading.Lock()
_default_coordinator: PklzMemoryCoordinator | None = None


def get_default_pklz_memory_coordinator() -> PklzMemoryCoordinator:
    """Return the process-wide default PklzMemoryCoordinator singleton."""
    global _default_coordinator
    if _default_coordinator is None:
        with _DEFAULT_COORDINATOR_LOCK:
            if _default_coordinator is None:
                _default_coordinator = PklzMemoryCoordinator()
    return _default_coordinator
