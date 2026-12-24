"""Unit tests for cross-service PklzMemoryCoordinator."""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from src.core.fingerprinter import (
    HeavyLoadCancelledError,
    PklzMemoryCoordinator,
    get_default_pklz_memory_coordinator,
)


def test_mutual_exclusion_allows_at_most_one_active_holder() -> None:
    """Concurrent worker threads serialize so at most one thread holds the heavy slot."""
    coordinator = PklzMemoryCoordinator(max_concurrent=1, poll_interval=0.01)
    observer_lock = threading.Lock()
    current_active = 0
    max_observed_active = 0
    completed_runs = 0
    worker_count = 4
    iterations_per_worker = 4

    def _worker(worker_id: int) -> None:
        nonlocal current_active, max_observed_active, completed_runs
        for iteration in range(iterations_per_worker):
            with coordinator.acquire_heavy_load(owner=f"worker-{worker_id}-{iteration}"):
                with observer_lock:
                    current_active += 1
                    if current_active > max_observed_active:
                        max_observed_active = current_active
                time.sleep(0.015)
                with observer_lock:
                    current_active -= 1
                    completed_runs += 1

    threads = [
        threading.Thread(target=_worker, args=(idx,))
        for idx in range(worker_count)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5.0)
        assert not thread.is_alive()

    assert max_observed_active == 1
    assert completed_runs == worker_count * iterations_per_worker
    assert coordinator.active_holders == 0


def test_cooperative_cancel_event_wakes_waiting_thread_promptly() -> None:
    """Setting cancel_event wakes a waiting worker within poll interval without deadlocking."""
    poll_interval = 0.02
    coordinator = PklzMemoryCoordinator(max_concurrent=1, poll_interval=poll_interval)
    holder_entered = threading.Event()
    release_holder = threading.Event()
    waiter_started = threading.Event()
    cancel_event = threading.Event()
    waiter_result: dict[str, object] = {}

    def _holder() -> None:
        with coordinator.acquire_heavy_load(owner="holder"):
            holder_entered.set()
            assert release_holder.wait(timeout=5.0)

    def _waiter() -> None:
        waiter_started.set()
        try:
            with coordinator.acquire_heavy_load(
                cancel_event=cancel_event,
                owner="waiter",
            ):
                waiter_result["acquired"] = True
        except Exception as exc:  # noqa: BLE001
            waiter_result["error"] = exc

    holder_thread = threading.Thread(target=_holder)
    waiter_thread = threading.Thread(target=_waiter)
    holder_thread.start()
    assert holder_entered.wait(timeout=2.0)

    waiter_thread.start()
    assert waiter_started.wait(timeout=2.0)
    time.sleep(poll_interval * 2)

    cancel_started_at = time.monotonic()
    cancel_event.set()
    waiter_thread.join(timeout=2.0)
    elapsed = time.monotonic() - cancel_started_at

    assert not waiter_thread.is_alive()
    assert isinstance(waiter_result.get("error"), HeavyLoadCancelledError)
    assert "acquired" not in waiter_result
    assert elapsed < 0.5

    # Holder remains unblocked and releases cleanly so subsequent callers proceed.
    release_holder.set()
    holder_thread.join(timeout=2.0)
    assert not holder_thread.is_alive()
    assert coordinator.active_holders == 0

    with coordinator.acquire_heavy_load(owner="post-cancel-check"):
        assert coordinator.active_holders == 1
    assert coordinator.active_holders == 0


def test_preset_cancel_event_aborts_immediately_without_acquiring() -> None:
    """A pre-set cancel_event aborts immediately even when the slot is free."""
    coordinator = PklzMemoryCoordinator(max_concurrent=1, poll_interval=0.02)
    cancel_event = threading.Event()
    cancel_event.set()

    entered = False
    with pytest.raises(HeavyLoadCancelledError):
        with coordinator.acquire_heavy_load(
            cancel_event=cancel_event,
            owner="pre-cancelled",
        ):
            entered = True

    assert not entered
    assert coordinator.active_holders == 0


def test_same_thread_reentrant_acquisition_and_outermost_release() -> None:
    """Same thread can re-enter without deadlocking and releases only on outermost exit."""
    coordinator = PklzMemoryCoordinator(max_concurrent=1, poll_interval=0.01)

    with coordinator.acquire_heavy_load(owner="outer"):
        assert coordinator.active_holders == 1
        with coordinator.acquire_heavy_load(owner="inner"):
            assert coordinator.active_holders == 1

        # After inner exit, the outer scope must still hold the slot exclusively.
        assert coordinator.active_holders == 1
        other_errors: list[Exception] = []

        def _probe_other_thread() -> None:
            try:
                with coordinator.acquire_heavy_load(owner="other", timeout=0.04):
                    pass
            except Exception as exc:  # noqa: BLE001
                other_errors.append(exc)

        probe_thread = threading.Thread(target=_probe_other_thread)
        probe_thread.start()
        probe_thread.join(timeout=2.0)
        assert not probe_thread.is_alive()
        assert len(other_errors) == 1
        assert isinstance(other_errors[0], TimeoutError)

    assert coordinator.active_holders == 0

    # Now another thread can acquire cleanly.
    acquired_after_release = threading.Event()

    def _acquire_after() -> None:
        with coordinator.acquire_heavy_load(owner="after-release", timeout=1.0):
            acquired_after_release.set()

    after_thread = threading.Thread(target=_acquire_after)
    after_thread.start()
    after_thread.join(timeout=2.0)
    assert acquired_after_release.is_set()
    assert coordinator.active_holders == 0


def test_deterministic_slot_release_on_exception() -> None:
    """Unhandled exceptions inside the critical section release the slot for waiting threads."""
    coordinator = PklzMemoryCoordinator(max_concurrent=1, poll_interval=0.01)
    holder_entered = threading.Event()
    trigger_error = threading.Event()
    waiter_acquired = threading.Event()
    holder_errors: list[Exception] = []

    class _SimulatedHeavyLoadFailure(RuntimeError):
        pass

    def _failing_holder() -> None:
        try:
            with coordinator.acquire_heavy_load(owner="failing-outer"):
                with coordinator.acquire_heavy_load(owner="failing-inner"):
                    holder_entered.set()
                    assert trigger_error.wait(timeout=2.0)
                    raise _SimulatedHeavyLoadFailure("simulated failure")
        except _SimulatedHeavyLoadFailure as exc:
            holder_errors.append(exc)

    def _waiting_worker() -> None:
        with coordinator.acquire_heavy_load(owner="waiting-after-error", timeout=2.0):
            waiter_acquired.set()

    holder_thread = threading.Thread(target=_failing_holder)
    waiter_thread = threading.Thread(target=_waiting_worker)
    holder_thread.start()
    assert holder_entered.wait(timeout=2.0)

    waiter_thread.start()
    time.sleep(0.03)
    trigger_error.set()

    holder_thread.join(timeout=2.0)
    waiter_thread.join(timeout=2.0)

    assert not holder_thread.is_alive()
    assert not waiter_thread.is_alive()
    assert len(holder_errors) == 1
    assert waiter_acquired.is_set()
    assert coordinator.active_holders == 0


def test_timeout_expiration_raises_timeout_error() -> None:
    """Waiting past the configured timeout raises TimeoutError without acquiring the slot."""
    coordinator = PklzMemoryCoordinator(max_concurrent=1, poll_interval=0.01)
    holder_entered = threading.Event()
    release_holder = threading.Event()
    waiter_errors: list[Exception] = []

    def _holder() -> None:
        with coordinator.acquire_heavy_load(owner="holder"):
            holder_entered.set()
            assert release_holder.wait(timeout=2.0)

    def _waiter(timeout_value: float) -> None:
        try:
            with coordinator.acquire_heavy_load(owner="timed-waiter", timeout=timeout_value):
                pass
        except Exception as exc:  # noqa: BLE001
            waiter_errors.append(exc)

    holder_thread = threading.Thread(target=_holder)
    holder_thread.start()
    assert holder_entered.wait(timeout=2.0)

    start = time.monotonic()
    waiter_thread = threading.Thread(target=_waiter, args=(0.05,))
    waiter_thread.start()
    waiter_thread.join(timeout=2.0)
    elapsed = time.monotonic() - start

    assert not waiter_thread.is_alive()
    assert len(waiter_errors) == 1
    assert isinstance(waiter_errors[0], TimeoutError)
    assert elapsed >= 0.04
    assert elapsed < 1.0

    # Zero timeout while held also expires immediately.
    zero_timeout_thread = threading.Thread(target=_waiter, args=(0.0,))
    zero_timeout_thread.start()
    zero_timeout_thread.join(timeout=2.0)
    assert len(waiter_errors) == 2
    assert isinstance(waiter_errors[1], TimeoutError)

    release_holder.set()
    holder_thread.join(timeout=2.0)
    assert coordinator.active_holders == 0

    # Zero timeout succeeds when slot is free.
    with coordinator.acquire_heavy_load(owner="zero-timeout-free", timeout=0.0):
        assert coordinator.active_holders == 1
    assert coordinator.active_holders == 0


def test_invalid_configuration_and_negative_timeout_raise_value_error() -> None:
    """Invalid coordinator bounds and negative timeouts raise ValueError."""
    with pytest.raises(ValueError):
        PklzMemoryCoordinator(max_concurrent=0)

    with pytest.raises(ValueError):
        PklzMemoryCoordinator(poll_interval=0.0)

    coordinator = PklzMemoryCoordinator()
    with pytest.raises(ValueError):
        with coordinator.acquire_heavy_load(timeout=-0.1):
            pass


def test_default_singleton_identity_across_threads() -> None:
    """get_default_pklz_memory_coordinator returns the exact same singleton instance."""
    first = get_default_pklz_memory_coordinator()
    second = get_default_pklz_memory_coordinator()
    assert isinstance(first, PklzMemoryCoordinator)
    assert first is second

    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(
            executor.map(lambda _: get_default_pklz_memory_coordinator(), range(8))
        )

    assert all(instance is first for instance in results)


def test_memory_coordinator_module_is_pure_core_without_pyside6() -> None:
    """Importing memory_coordinator in a fresh interpreter must not load PySide6."""
    probe = (
        "import sys; "
        "import src.core.fingerprinter.memory_coordinator; "
        "assert not any(m == 'PySide6' or m.startswith('PySide6.') for m in sys.modules)"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        check=False,
        timeout=10.0,
    )
    assert result.returncode == 0, result.stderr
