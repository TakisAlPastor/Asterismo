# Design

## Context

See `proposal.md` (Why) for the root-cause analysis of the PySide6 6.12.1 + Qt 6 AB-BA deadlock (`QObject::~QObject()` holding Qt's 131-bucket `signalSlotLock` pool while acquiring the Python GIL via `QObjectWrapper::disconnectNotify() -> Sbk_GetPyOverride -> Shiboken::GilState::acquire()` concurrently with main-thread Qt calls holding the GIL).

Currently, `src/ui/workers/lifecycle.py` provides `is_thread_running()`, `shutdown_qthread()`, and `finalize_finished_qthread()`, while worker thread wiring is duplicated across 12 launch sites in 5 views:

- `src/ui/views/database_catalog_view.py` (`_start_track_loader`, `_start_sync_worker`, `start_copy_to_builtin`)
- `src/ui/views/scanner_view.py` (`start_candidate_verification`, `_start_candidate_ingest_worker`, `_start_catalog_sync_worker`, `start_scan`)
- `src/ui/views/harvester_view.py` (`start_queue_harvest`, `start_disk_build`)
- `src/ui/views/settings_view.py` (`test_discord_webhook`)
- `src/ui/views/dependency_doctor_view.py` (`start_diagnostics`, `start_verified_download`)

All 12 sites currently wire `worker.finished.connect(worker.deleteLater)`, which runs `QObject::~QObject()` on the background `QThread`. Additionally, `_cleanup_detached()` in `src/ui/workers/lifecycle.py` calls `worker.deleteLater()` after `thread.finished` (posting to a dead event loop) without joining via `finalize_finished_qthread()`, `finalize_finished_qthread()` retains a timed-out `QThread` without unparenting it, and `shutdown_qthread()` returns early when `isRunning()` is `False` without joining a potentially unwinding OS thread epilogue.

## Goals / Non-Goals

**Goals:**
- Guarantee that no background `QThread` ever executes `QObject::~QObject()` for UI workers.
- Provide a single composable helper in `src/ui/workers/lifecycle.py` that standardizes `QThread` + worker wiring across all 12 launch sites and prevents reintroducing `worker.deleteLater()`.
- Eliminate pre-teardown slot-hijack races across all 5 views when a worker thread exits before its queued `thread.finished` teardown runs on the main thread.
- Harden `shutdown_qthread()`, `_cleanup_detached()`, and `finalize_finished_qthread()` against Windows/POSIX post-`finished` OS thread epilogue races, double-blocking, parent-destruction `SIGABRT`, and dead-event-loop `deleteLater()` leaks.
- Establish clear TDD seams and regression tests covering the GIL/`signalSlotLock` collision window and `DependencyDoctorView` recheck handoff.

**Non-Goals:**
- Changing or downgrading `PySide6`.
- Introducing a base `QThread` subclass or inheritance hierarchy for workers (keep composition via `moveToThread()`).
- Altering `src/core/`, SQLite schema, or `SilentProcessRunner`.

## Decisions

### 1. Destroy parentless worker `QObject`s exclusively on the main thread after `thread.wait()`
- **Choice**: Remove `worker.finished.connect(worker.deleteLater)` everywhere. All workers are created with `parent=None`, giving Shiboken Python-side ownership. When a view's `_on_*_teardown()` or `shutdown_worker()` runs on the main thread, it joins the OS thread via `finalize_finished_qthread(thread, worker=worker)` / `shutdown_qthread()`, clears `self._*_worker = None`, and drops the local `worker` reference (`del worker`), executing `QObject::~QObject()` synchronously on the main thread.
- **Rationale**: On the main thread, the calling thread already holds the Python GIL, so `Shiboken::GilState::acquire()` inside `disconnectNotify()` is re-entrant and lock inversion with `signalSlotLock` is structurally impossible. Empirical verification confirmed zero Qt stderr warnings, zero `weakref` leaks, and 300/300 deadlock-free runs of the previously hanging lifecycle test.
- **Alternatives considered**:
  - *Deferring `DatabaseCatalogView.probe_availability_async()` via `QTimer.singleShot`*: Rejected; masks only startup timing while leaving all 12 worker sites vulnerable to production freezes whenever a worker finishes during active UI interaction.
  - *Downgrading/patching PySide6*: Rejected; fragile across platforms and forfeits PySide6 6.12 fixes.

### 2. Centralized `attach_worker_lifecycle()` helper + slot-occupancy and stale-sender guards
- **Signature**:
  ```python
  def attach_worker_lifecycle(
      thread: QThread,
      worker: QObject,
      *,
      start_slot: Callable[[], None],
      on_teardown: Callable[[], None],
  ) -> None:
  ```
- **Atomic validation & wiring order**:
  1. Validate `if worker.parent() is not None: raise ValueError(...)` **and** resolve `finished_signal = getattr(worker, "finished")` (raising `AttributeError` if absent) **before** mutating thread affinity or creating any connections.
  2. Call `worker.moveToThread(thread)`.
  3. Connect `thread.started.connect(start_slot)` (accommodating both standard `worker.run` and `DoctorWorker`'s `run_diagnostics` / `run_verified_download`).
  4. Connect `finished_signal.connect(thread.quit, Qt.ConnectionType.DirectConnection)`.
  5. Connect `thread.finished.connect(on_teardown)`.
  6. Deliberately do **not** connect `worker.deleteLater` and do **not** call `thread.start()`, allowing callers to wire view-specific progress/result/error signals before starting the thread.
- **Pre-teardown slot-occupancy & stale-sender guards across all 5 views**:
  - Because `DirectConnection` to `thread.quit` allows the OS worker thread to exit *before* queued completion slots (e.g., `DependencyDoctorView.on_provision_completed()`) execute on the main thread, `is_thread_running(self._*_thread)` can already return `False` while `self._*_thread` is still pending `_on_*_teardown()`.
  - Therefore, all launch, queue, and recheck guards across all 5 views (`DependencyDoctorView.on_provision_completed()`, `start_diagnostics()`, `start_verified_download()`; `DatabaseCatalogView._on_tree_selection_changed()`, `probe_availability_async()`, `_enqueue_or_start_sync()`, `start_copy_to_builtin()`; `ScannerView.ingest_candidate_paths()`, `start_candidate_verification()`, `_enqueue_or_start_catalog_sync()`, `start_scan()`; `HarvesterView.start_queue_harvest()`, `start_disk_build()`; `SettingsView.test_discord_webhook()`) treat `self._*_thread is not None` as busy until teardown or `shutdown_worker()` clears it.
  - Additionally, every `_on_*_teardown()` slot checks `sender = self.sender()`; if `sender is not None and sender is not self._*_thread`, it finalizes the stale `QThread` (`if isinstance(sender, QThread): finalize_finished_qthread(sender)`) and returns without touching the newer active slot. Checking `sender is not None` preserves direct unit-test calls to teardown slots.
- **Rationale**: Keeps `DirectConnection` fast thread exit (zero idle worker threads waiting on main-thread event pumping), eliminates the `on_provision_completed -> start_diagnostics` thread-hijack race deterministically, and avoids YAGNI parameters (`finished_signal`) since all 9 worker classes define `finished = Signal()`.
- **Alternatives considered**:
  - *Keeping `AutoConnection` for `worker.finished -> thread.quit`*: Leaves finished worker threads idling in `QThread::exec()` until the main thread pumps events, and does not eliminate the latent pre-teardown window if the event loop processes a signal after `quit()`.
  - *Subclassing `QThread` or adding a `ManagedWorker` base class*: Rejected in favor of composition and minimal churn across existing worker classes.

### 3. Harden `shutdown_qthread()`, `_cleanup_detached()`, and `finalize_finished_qthread()`
- **`shutdown_qthread()`**:
  - Return `True` immediately only when `thread is None` or `not shiboken6.isValid(thread)`.
  - Record `was_running = bool(thread.isRunning())` before waiting.
  - If `was_running`, call `thread.quit()`.
  - Always call `thread.wait(max(0, int(timeout_ms)))` before returning `True` (O(1) for already-joined or never-started threads; finishes joining a Windows OS epilogue that just flipped `isRunning() == False`).
  - If `wait()` returns `False`:
    - Log warning, invoke `disconnect_signals()`, call `thread.setParent(None)`, and add `entry = (thread, worker)` to `_DETACHED_THREADS`.
    - If `not was_running`: return `False` immediately without connecting `thread.finished` (already emitted) or calling `_cleanup_detached()` (preventing double-blocking and false `True` returns).
    - If `was_running`: connect `thread.finished.connect(_cleanup_detached)` and in the post-connect race guard (`if not is_thread_running(thread):`), call `_cleanup_detached(timeout_ms=0)` and return its actual `bool` result (never hardcoded `True`, never double-blocking beyond the caller's `timeout_ms`).
- **`_cleanup_detached(timeout_ms: int = WORKER_SHUTDOWN_TIMEOUT_MS) -> bool`**:
  - Disconnect `thread.finished` from `_cleanup_detached` first, catching `(RuntimeError, TypeError)` (PySide6 raises `TypeError` for an already-disconnected/invalidated Python callable).
  - Call `finalized = finalize_finished_qthread(thread, worker=worker, timeout_ms=timeout_ms)` (joins OS thread + schedules `thread.deleteLater()`, never calling `worker.deleteLater()` on a dead `QThread` event loop).
  - If `finalized` is `True`, discard `entry` from `_DETACHED_THREADS` (so parentless `worker` is destroyed synchronously on the main thread when `_cleanup_detached()` returns) and return `True`; otherwise keep `entry` retained and return `False`.
- **`finalize_finished_qthread()`**:
  - On `thread.wait(max(0, int(timeout_ms)))` returning `False`: call `thread.setParent(None)` (guarded for `RuntimeError`) before adding `(thread, worker)` to `_DETACHED_THREADS`, ensuring later view/window destruction cannot destroy a still-unwinding child `QThread` and trigger `SIGABRT`.

### 4. Qt Worker/Threading Boundaries & Packaging Impact
- **Threading boundary**: Main thread owns `QThread` (parented to view) and executes all widget creation, signal wiring, and worker `QObject` destruction. Background `QThread` executes worker computation and emits queued signals only; it never runs `QObject::~QObject()`.
- **Cross-platform (Windows / Linux / macOS)**: On Windows, `QThread.finished` can be delivered while the OS thread epilogue is still unwinding; joining via `finalize_finished_qthread()` in all teardown paths (normal and detached), unparenting on timeout, and the `was_running`-guarded `wait()` in `shutdown_qthread()` protect all three platforms identically.
- **PyInstaller packaging impact**: None. Changes are confined to existing modules under `src/ui/`; no new hidden imports, binaries, or data files are introduced.

### 5. TDD Testing Seams
- **Seam 1 (`src/ui/workers/lifecycle.py` public helpers)** in `tests/unit/test_worker_lifecycle.py`:
  - `attach_worker_lifecycle()` behavior (affinity, atomic `ValueError` for parented worker and `AttributeError` for missing `finished`, `DirectConnection` fast exit, no `worker.deleteLater()`, zero `weakref` leak after teardown).
  - `shutdown_qthread()` `was_running` handling (valid already-stopped `QThread` joins via `wait()`, returns `False` without double-blocking on timeout, post-connect race guard uses `timeout_ms=0` and returns actual `bool`), `_cleanup_detached()` catching `(RuntimeError, TypeError)` without `worker.deleteLater()`, and `finalize_finished_qthread()` calling `thread.setParent(None)` on timeout.
  - Bounded concurrent stress/regression test finishing background workers while the main thread constructs `QLineEdit`s, sets text, and connects signals.
- **Seam 2 (5 UI views & `MainWindow` close)** across `tests/unit/test_view_worker_lifecycle.py` (including a new `DependencyDoctorView.start_verified_download -> on_provision_completed -> start_diagnostics` handoff regression test), `tests/unit/test_window_lifecycle.py`, `tests/unit/test_database_catalog_view.py`, `tests/unit/test_scanner_view.py`, `tests/unit/test_harvester_view.py`, `tests/unit/test_settings_view.py`, `tests/unit/test_dependency_doctor.py`, and `tests/unit/test_doctor_worker.py`, plus 50-iteration soak verification of `test_main_window_close_shuts_down_multi_worker_catalog_and_scanner_views_boundedly`.

## Risks / Trade-offs

- [Stale reference cycle keeps a worker alive after teardown] -> Mitigation: All view slots use `@Slot` methods (no lambdas capturing `worker`), teardown slots explicitly clear `self._*_worker = None` and `del worker` (including `SettingsView._on_webhook_test_teardown`), and unit tests verify `weakref.ref(worker)() is None`.
- [Mocked `QThread.wait()` in existing unit tests behaves differently when `shutdown_qthread()` calls `wait()` for `isRunning() == False`] -> Mitigation: Keep `shiboken6.isValid(thread)` guard first, verify all existing tests in `tests/unit/test_worker_lifecycle.py`, `tests/unit/test_view_worker_lifecycle.py`, and `tests/unit/test_window_lifecycle.py` pass unchanged.
- [`DirectConnection` to `thread.quit` exits the worker thread before queued main-thread completion slots execute] -> Mitigation: All 5 views guard launch/queue/recheck paths with `self._*_thread is not None` and guard teardown slots with `self.sender()` checks, verified by a dedicated `DependencyDoctorView` handoff regression test.

## Migration Plan

- Pure internal UI refactor under `src/ui/workers/lifecycle.py` and the 5 views; no database migration or user-visible configuration changes.
- Rollback is a single git revert with zero persistent state impact.
