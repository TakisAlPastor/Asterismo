# Goldfish Review

## Findings

### Blocker
1. **`DirectConnection` on `worker.finished -> thread.quit` introduces a pre-teardown thread-hijack race** (`design.md:55-58`, `specs/qt-worker-and-process-lifecycle/spec.md:46`, `src/ui/workers/doctor_worker.py:182,193`, `src/ui/views/dependency_doctor_view.py:426-443,543-556`, and `is_thread_running(...)` launch/queue guards in `database_catalog_view.py`, `scanner_view.py`, `harvester_view.py`, `settings_view.py`): exiting the worker thread before queued completion slots (such as `DependencyDoctorView.on_provision_completed()`) execute makes `is_thread_running()` return `False`, allowing a new `QThread` to overwrite `self._worker_thread` before the old thread's queued `thread.finished` runs `_on_worker_teardown()`.
2. **`shutdown_qthread()` post-`isRunning()` wait timeout collides with the post-connect `not is_thread_running(thread)` guard** (`design.md:64-70`, `specs/qt-worker-and-process-lifecycle/spec.md:16,24-26`, `src/ui/workers/lifecycle.py:43-52,75-100`): falling through to detach when `isRunning()` is already `False` triggers `_cleanup_detached()` synchronously with default `WORKER_SHUTDOWN_TIMEOUT_MS` (double-blocking beyond `timeout_ms`) and returns hardcoded `True` on timeout.

### Major
1. **`finalize_finished_qthread()` retains timed-out `(thread, worker)` without calling `thread.setParent(None)`** (`specs/qt-worker-and-process-lifecycle/spec.md:53-56`, `design.md:69-70`, `src/ui/workers/lifecycle.py:121-129`): leaving a view-parented `QThread` attached risks `SIGABRT` when the parent view is later destroyed.
2. **`_cleanup_detached()` signal disconnect guard omits `TypeError`** (`design.md:68`; compare `src/ui/views/settings_view.py:717,723`): PySide6 can raise `TypeError` when disconnecting an already-disconnected or invalidated Python callable, leaking `(thread, worker)` in `_DETACHED_THREADS`.

### Nit
1. **`finished_signal: SignalInstance | None = None` in `attach_worker_lifecycle()` is YAGNI and validates after partial mutation** (`design.md:48,52-55`): all 9 worker classes define `finished = Signal()`, and resolving `worker.finished` after `moveToThread(thread)` and `started.connect()` leaves partial state on `AttributeError`.

## Decisions & Applied Updates

- **Blocker #1 (Approved — Option A)**: Kept `Qt.ConnectionType.DirectConnection` on `worker.finished -> thread.quit`, updated `design.md` (Decisions 2, 5, Risks), `proposal.md`, and `specs/qt-worker-and-process-lifecycle/spec.md` (added pre-teardown completion handoff & stale-sender scenario) to require `self._*_thread is not None` slot-occupancy guards across all 5 views (including `DependencyDoctorView.on_provision_completed()`) plus `self.sender()` stale-thread guards in every `_on_*_teardown()` slot, paired with a dedicated `DependencyDoctorView` regression test.
- **Blocker #2 (Approved)**: Updated `design.md` (Decision 3, 5) and `specs/qt-worker-and-process-lifecycle/spec.md` (MODIFIED scenarios) so `shutdown_qthread()` records `was_running = bool(thread.isRunning())`, returns `False` directly after detaching when `not was_running` and `wait()` times out (no `thread.finished.connect` or `_cleanup_detached()`), and passes `timeout_ms=0` into `_cleanup_detached()` / `finalize_finished_qthread()` in the `was_running == True` post-connect race guard, returning its actual `bool` result.
- **Major #1 (Approved)**: Updated `design.md` (Decision 3) and `specs/qt-worker-and-process-lifecycle/spec.md` (ADDED timeout scenario) to require `thread.setParent(None)` (guarded for `RuntimeError`) before retaining `(thread, worker)` in `_DETACHED_THREADS` inside `finalize_finished_qthread()`.
- **Major #2 (Approved)**: Updated `design.md` (Decision 3) and `specs/qt-worker-and-process-lifecycle/spec.md` (MODIFIED detached-cleanup scenario) to catch `(RuntimeError, TypeError)` around `thread.finished.disconnect(_cleanup_detached)`.
- **Nit #1 (Approved)**: Removed `finished_signal` from `attach_worker_lifecycle()` in `design.md` (Decision 2) and updated `specs/qt-worker-and-process-lifecycle/spec.md` (ADDED invalid-worker scenario) so both `worker.parent() is None` (`ValueError`) and `getattr(worker, "finished")` (`AttributeError`) are validated atomically before `worker.moveToThread(thread)`.
