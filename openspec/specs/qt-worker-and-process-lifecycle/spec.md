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
