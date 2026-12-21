# Spec Delta

## MODIFIED Requirements

### Requirement: Bounded Graceful QThread Shutdown on Window and Dialog Close
`MainWindow.closeEvent()`, `DependencyDoctorDialog`, `SilentProcessRunner.terminate_all()`, and all `QThread`-owning views (including `HarvesterView`, `DatabaseCatalogView`, `ScannerView`, and `SettingsView` via `src/ui/workers/lifecycle.py`) SHALL execute cooperative cancellation, lock-free bounded subprocess termination, and bounded `QThread` waiting within `WORKER_SHUTDOWN_TIMEOUT_MS` without hanging or PySide6 GC `SIGABRT`.

#### Scenario: MainWindow close stops active workers in deterministic cancel-terminate-wait order within shared deadline
- **GIVEN** a `MainWindow` with active background `QThread` workers in `HarvesterView`, `DatabaseCatalogView` (reconciliation and/or track-loader, including a queued pending track request), `ScannerView` (scan and/or candidate-reconciler), or `SettingsView` (webhook test worker) and multiple active subprocesses in `SilentProcessRunner`
- **WHEN** `MainWindow.closeEvent()` executes on Windows, Linux, or macOS
- **THEN** it SHALL start the `WORKER_SHUTDOWN_TIMEOUT_MS` monotonic deadline, first set `_shutting_down = True` / clear pending requests and request cooperative cancellation on ALL active workers across all views (blocking any late track-loader or webhook spawns), then invoke `terminate_all()` (which snapshots and clears `_active_processes` under `self._lock`, releases the lock, terminates all processes in pass 1, waits against a single shared grace period, and kills/reaps survivors), and wait boundedly on every running `QThread` within the remaining shared deadline so cooperative threads exit with `isRunning() == False` before accepting close.

#### Scenario: Unresponsive worker detaches safely into retention set without PySide6 SIGABRT on GC
- **GIVEN** a `MainWindow` or view with a background `QThread` (including a track-loader, candidate-reconciler, or webhook test worker) that does not exit within `WORKER_SHUTDOWN_TIMEOUT_MS`
- **WHEN** `shutdown_qthread()` times out and the closing view/window is garbage-collected
- **THEN** it SHALL log a warning, disconnect view-bound signals (with error handlers implemented as `@Slot` methods rather than lambdas), call `thread.setParent(None)`, and retain `(thread, worker)` in a module-level `_DETACHED_THREADS` set until `thread.finished` removes the entry and calls `deleteLater()`, avoiding `QThread.terminate()` and preventing `SIGABRT` (`QThread: Destroyed while thread is still running`).

#### Scenario: DependencyDoctorDialog shuts down DoctorWorker without spawning new threads or killing unrelated processes
- **GIVEN** an open `DependencyDoctorDialog` executing diagnostics or winget provisioning while an unrelated Harvester/Scanner subprocess runs on the app-wide `SilentProcessRunner`
- **WHEN** the user closes the dialog via the window close button (`closeEvent`) or Escape (`reject()` / `done()`)
- **THEN** `DependencyDoctorView` SHALL set `_shutting_down = True` (blocking late `on_provision_completed()` / `start_diagnostics()` / `start_winget_provision()` spawns), signal `DoctorWorker.cancel()` (honored in both `run_diagnostics()` and `run_winget_provision()`), terminate only doctor-owned subprocesses when a doctor worker is active, and stop the `QThread` boundedly and idempotently without affecting unrelated Harvester/Scanner subprocesses.

#### Scenario: Closing with idle views or already-deleted QThread wrappers is a safe no-op
- **GIVEN** a `MainWindow` or `DependencyDoctorDialog` with no active worker threads or where a `QThread` has already finished and been deleted
- **WHEN** `closeEvent()`, `done()`, or `shutdown_worker()` is called (including repeatedly)
- **THEN** `is_thread_running()` / `shutdown_qthread()` SHALL guard deleted C++ wrappers (`shiboken6.isValid` / `RuntimeError`) and return immediately without raising or blocking.

#### Scenario: Closing MainWindow during an active webhook test cancels and shuts down SettingsView worker cleanly
- **GIVEN** a `MainWindow` with an active `SettingsView` webhook test worker in flight and/or an active save-feedback auto-clear timer
- **WHEN** `MainWindow.closeEvent()` runs on Windows, Linux, or macOS
- **THEN** `SettingsView.request_cancel()` SHALL stop the save-feedback timer, set `_shutting_down = True`, and signal cooperative cancellation on the active webhook worker, and `SettingsView.shutdown_worker(remaining_ms)` SHALL disconnect worker signals and join or safely detach the `QThread` within the remaining shared deadline without `SIGABRT` or late UI updates.
