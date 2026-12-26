# qt-worker-and-process-lifecycle Specification

## Purpose

Defines shared `SilentProcessRunner` and `BinaryLocator` dependency wiring across scanner and multi-engine recognition pipelines, isolated doctor process cancellation, and bounded graceful `QThread` shutdown on main window and dialog close.

## Requirements

### Requirement: Shared SilentProcessRunner and BinaryLocator Wiring Across Scanner Pipelines
`src/main.py`, `MainWindow`, `ScannerView`, and `MultiEngineMatcherService` SHALL propagate shared `SilentProcessRunner` and `BinaryLocator` instances to scanner adapters and `VariationSynthesizerService` while isolating `DependencyDoctorService` on a dedicated `SilentProcessRunner` and preserving optional test defaults.

#### Scenario: ScannerView wires shared runner and locator to all adapters and synthesizer
- **GIVEN** `MainWindow` constructed with a shared `process_runner` and `binary_locator` (defaulting to `doctor_service.binary_locator` if omitted) and a `LocalMatcherService`
- **WHEN** `ScannerView._get_active_matcher_service()` builds `MultiEngineMatcherService` with AcoustID and AudioTag keys configured
- **THEN** `AcoustIDAdapter`, `AudioTagAdapter`, `MultiEngineMatcherService`, and its `VariationSynthesizerService` SHALL all reference the exact same `process_runner` and `binary_locator` instances without overwriting an explicitly injected `binary_locator.bin_dir`.

#### Scenario: MultiEngineMatcherService and ScannerView ignore autospec MagicMock fallbacks on local_matcher
- **GIVEN** `MultiEngineMatcherService` or `ScannerView` constructed without explicit `runner`/`locator` arguments and given a `create_autospec(LocalMatcherService, instance=True)` double
- **WHEN** fallback resolution inspects `local_matcher.runner` and `local_matcher.locator`
- **THEN** it SHALL accept fallback attributes only when `isinstance(..., SilentProcessRunner)` / `isinstance(..., BinaryLocator)`, falling back to real `SilentProcessRunner()` / `BinaryLocator(bin_dir)` instances instead of unconfigured child mocks (while still accepting explicitly passed test doubles).

#### Scenario: Updating bin_dir in settings propagates across MainWindow, scanner services, and LocalMatcherService PATH
- **GIVEN** a running `MainWindow` where `on_settings_saved()` updates `bin_dir`
- **WHEN** `on_settings_saved()` executes and `LocalMatcherService.extract_hashes()` or scanner adapters next resolve binaries
- **THEN** `MainWindow.on_settings_saved()` SHALL update `self._binary_locator.bin_dir` (and `doctor_service.binary_locator.bin_dir` if distinct), and `LocalMatcherService.extract_hashes()` SHALL refresh `ffmpeg`'s directory in `PATH` using `os.environ.get("PATH", "").split(os.pathsep)`.

#### Scenario: DependencyDoctorService uses a dedicated process runner isolated from Harvester and Scanner
- **GIVEN** the application bootstrapped via `src/main.py:_bootstrap_with_resources()`
- **WHEN** `DependencyDoctorService` is constructed
- **THEN** it SHALL receive a dedicated `SilentProcessRunner` distinct from the Harvester/Scanner `process_runner` so closing `DependencyDoctorDialog` cannot kill unrelated Harvester/Scanner subprocesses, while `MainWindow.closeEvent()` terminates both runners if distinct.

### Requirement: Bounded Graceful QThread Shutdown on Window and Dialog Close
`MainWindow.closeEvent()`, `DependencyDoctorDialog`, `SilentProcessRunner.terminate_all()`, and all `QThread`-owning views (including `HarvesterView`, `DatabaseCatalogView`, `ScannerView`, and `SettingsView` via `src/ui/workers/lifecycle.py`) SHALL execute cooperative cancellation, lock-free bounded subprocess termination, and bounded `QThread` waiting within `WORKER_SHUTDOWN_TIMEOUT_MS` without hanging or PySide6 GC `SIGABRT`.

#### Scenario: MainWindow close stops active workers in deterministic cancel-terminate-wait order within shared deadline
- **GIVEN** a `MainWindow` with active background `QThread` workers in `HarvesterView`, `DatabaseCatalogView` (reconciliation and/or track-loader, including a queued pending track request), `ScannerView` (scan and/or candidate-reconciler), or `SettingsView` (webhook test worker) and multiple active subprocesses in `SilentProcessRunner`
- **WHEN** `MainWindow.closeEvent()` executes on Windows, Linux, or macOS
- **THEN** it SHALL start the `WORKER_SHUTDOWN_TIMEOUT_MS` monotonic deadline, first set `_shutting_down = True` / clear pending requests and request cooperative cancellation on ALL active workers across all views (blocking any late track-loader or webhook spawns), then invoke `terminate_all()` (which snapshots and clears `_active_processes` under `self._lock`, releases the lock, terminates all processes in pass 1, waits against a single shared grace period, and kills/reaps survivors), and wait boundedly on every running `QThread` within the remaining shared deadline so cooperative threads exit with `isRunning() == False` before accepting close.

#### Scenario: Unresponsive worker detaches safely into retention set without PySide6 SIGABRT on GC
- **GIVEN** a `MainWindow` or view with a background `QThread` (including a track-loader, candidate-reconciler, or webhook test worker) that does not exit within `WORKER_SHUTDOWN_TIMEOUT_MS`
- **WHEN** `shutdown_qthread()` times out and the closing view/window is garbage-collected, and later `thread.finished` fires on the main thread
- **THEN** `shutdown_qthread()` SHALL log a warning, disconnect view-bound signals (with error handlers implemented as `@Slot` methods rather than lambdas), call `thread.setParent(None)`, and retain `(thread, worker)` in a module-level `_DETACHED_THREADS` set; if a previously running thread flips to `isRunning() == False` between `wait()` and `thread.finished.connect()`, the post-connect race guard SHALL run detached cleanup with `timeout_ms=0` (avoiding double-blocking beyond the caller's budget) and return its actual completion boolean; when `thread.finished` later fires on the main thread, detached cleanup SHALL disconnect `thread.finished` (guarding `RuntimeError` and `TypeError`), call `finalize_finished_qthread(thread, worker=worker)` to join OS thread teardown and schedule `thread.deleteLater()`, and release `(thread, worker)` from `_DETACHED_THREADS` on the main thread without invoking `worker.deleteLater()` on the exited worker thread, avoiding `QThread.terminate()` and preventing `SIGABRT` (`QThread: Destroyed while thread is still running`).

#### Scenario: DependencyDoctorDialog shuts down DoctorWorker without spawning new threads or killing unrelated processes
- **GIVEN** an open `DependencyDoctorDialog` executing diagnostics or winget provisioning while an unrelated Harvester/Scanner subprocess runs on the app-wide `SilentProcessRunner`
- **WHEN** the user closes the dialog via the window close button (`closeEvent`) or Escape (`reject()` / `done()`)
- **THEN** `DependencyDoctorView` SHALL set `_shutting_down = True` (blocking late `on_provision_completed()` / `start_diagnostics()` / `start_winget_provision()` spawns), signal `DoctorWorker.cancel()` (honored in both `run_diagnostics()` and `run_winget_provision()`), terminate only doctor-owned subprocesses when a doctor worker is active, and stop the `QThread` boundedly and idempotently without affecting unrelated Harvester/Scanner subprocesses.

#### Scenario: Closing with idle views or already-deleted QThread wrappers is a safe no-op
- **GIVEN** a `MainWindow` or `DependencyDoctorDialog` with no active worker threads, where a `QThread` has already been deleted, or where a valid `QThread` has just flipped `isRunning() == False` during OS thread epilogue unwinding (such as on Windows)
- **WHEN** `closeEvent()`, `done()`, or `shutdown_worker()` is called (including repeatedly)
- **THEN** `is_thread_running()` / `shutdown_qthread()` SHALL guard `None` and deleted C++ wrappers (`shiboken6.isValid` / `RuntimeError`) immediately without raising or blocking; for a valid `QThread` whose `was_running` state is already `False`, `shutdown_qthread()` SHALL still perform a bounded `thread.wait(timeout_ms)` and, if that wait times out, SHALL disconnect view-bound signals, call `thread.setParent(None)`, retain `(thread, worker)` in `_DETACHED_THREADS`, and return `False` immediately without connecting `thread.finished` or double-blocking.

#### Scenario: Closing MainWindow during an active webhook test cancels and shuts down SettingsView worker cleanly
- **GIVEN** a `MainWindow` with an active `SettingsView` webhook test worker in flight and/or an active save-feedback auto-clear timer
- **WHEN** `MainWindow.closeEvent()` runs on Windows, Linux, or macOS
- **THEN** `SettingsView.request_cancel()` SHALL stop the save-feedback timer, set `_shutting_down = True`, and signal cooperative cancellation on the active webhook worker, and `SettingsView.shutdown_worker(remaining_ms)` SHALL disconnect worker signals and join or safely detach the `QThread` within the remaining shared deadline without `SIGABRT` or late UI updates.

### Requirement: Main-Thread-Only Worker QObject Destruction and Centralized Lifecycle Wiring
All UI background `QThread` workers SHALL wire thread affinity, thread exit, and teardown through a centralized lifecycle helper and SHALL destroy parentless worker `QObject`s exclusively on the Qt main thread after OS thread join, preventing PySide6 GIL-versus-`signalSlotLock` deadlocks across Windows, Linux, and macOS.

#### Scenario: Background worker exits concurrently with main-thread Qt UI operations without deadlocking
- **GIVEN** any `QThread`-owning view (`DatabaseCatalogView`, `ScannerView`, `HarvesterView`, `SettingsView`, or `DependencyDoctorView`) launching a background worker while the Qt main thread concurrently constructs widgets, mutates text controls, or connects Qt signals on Windows, Linux, or macOS
- **WHEN** the background worker completes and emits its `finished` signal
- **THEN** the worker `QObject` SHALL NOT schedule `worker.deleteLater()` on the background `QThread`, so `QObject::~QObject()` never runs concurrently off the main thread and no AB-BA deadlock occurs between Qt's `signalSlotLock` pool and the Python GIL.

#### Scenario: Centralized lifecycle helper wires worker thread affinity, direct quit, and main-thread release
- **GIVEN** a parentless `QObject` worker exposing a `finished` signal and a view-owned `QThread`
- **WHEN** `attach_worker_lifecycle()` binds the worker to the thread with an explicit `start_slot` and `on_teardown` callback and the thread is started
- **THEN** it SHALL move the worker to the `QThread`, connect `thread.started` to `start_slot`, connect `worker.finished` to `thread.quit` using `Qt.ConnectionType.DirectConnection` (so fast workers finishing before `QThread.exec()` still exit immediately without waiting for main-thread event pumping), connect `thread.finished` to `on_teardown`, and release the worker with zero lingering references on the main thread after `finalize_finished_qthread()` completes.

#### Scenario: Invalid worker passed to lifecycle wiring fails fast atomically
- **GIVEN** a `QObject` worker constructed with a non-`None` Qt parent or missing a `finished` signal attribute
- **WHEN** `attach_worker_lifecycle()` is called with that worker
- **THEN** it SHALL raise `ValueError` (for a parented worker) or `AttributeError` (for a missing `finished` signal) before mutating thread affinity or creating any signal connections.

#### Scenario: Pre-teardown completion handoff and stale finished signals cannot hijack a newer worker slot
- **GIVEN** a view whose background `QThread` has already exited via `DirectConnection` to `thread.quit` while its queued completion signal (such as `DependencyDoctorView.on_provision_completed()`) runs on the main thread before its queued `thread.finished` teardown slot executes
- **WHEN** a completion handler or user action checks whether the worker slot is busy, or when a stale `thread.finished` signal arrives after a newer thread was started
- **THEN** launch, queue, and recheck guards SHALL treat `self._*_thread is not None` as busy so follow-up work (such as diagnostics recheck) defers until teardown clears the slot, and teardown slots SHALL verify `sender := self.sender()` is either `None` or the current `self._*_thread` (finalizing any stale `QThread` sender without clearing or joining the active slot).

#### Scenario: Teardown wait timeout unparents and retains worker safely without premature destruction
- **GIVEN** a finishing background `QThread` parented to a view whose `thread.wait()` times out during normal teardown or detached cleanup on Windows, Linux, or macOS
- **WHEN** `finalize_finished_qthread(thread, worker=worker)` returns `False`
- **THEN** it SHALL call `thread.setParent(None)` (guarded for `RuntimeError`) before retaining `(thread, worker)` in `_DETACHED_THREADS`, without scheduling `deleteLater()` or releasing the worker on the main thread prematurely, preventing `SIGABRT` on subsequent view destruction.
