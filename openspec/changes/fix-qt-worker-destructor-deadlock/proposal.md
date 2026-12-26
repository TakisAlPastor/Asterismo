# Proposal

## Why

Intermittent permanent hangs in `test_main_window_close_shuts_down_multi_worker_catalog_and_scanner_views_boundedly` (locally and on GitHub Actions CI) and latent production GUI freezes stem from an AB-BA deadlock in PySide6 6.12.1 + Qt 6. Connecting `worker.finished` to `worker.deleteLater` executes `QObject::~QObject()` on the background `QThread`, which holds Qt's global 131-bucket `signalSlotLock` mutex pool while invoking `QObjectWrapper::disconnectNotify() -> Sbk_GetPyOverride -> Shiboken::GilState::acquire() -> PyGILState_Ensure()`, deadlocking against the main thread holding the Python GIL inside Qt widget construction, text mutation, or signal connection calls (`QLineEdit()`, `setText()`, `connect()`) that hash to the same mutex bucket.

## What Changes

- Introduce a centralized `attach_worker_lifecycle()` helper in `src/ui/workers/lifecycle.py` that moves a parentless `QObject` worker onto its `QThread`, wires `thread.started -> start_slot`, wires `worker.finished -> thread.quit` via `Qt.ConnectionType.DirectConnection`, wires `thread.finished -> on_teardown`, and explicitly prohibits `worker.finished -> worker.deleteLater` so worker `QObject` destruction always runs synchronously on the main thread after `thread.wait()`.
- Migrate all 12 background `QThread` worker launch sites across all 5 views (`DatabaseCatalogView`, `ScannerView`, `HarvesterView`, `SettingsView`, `DependencyDoctorView`) to `attach_worker_lifecycle()`, using `self._*_thread is not None` slot-occupancy guards and stale-sender checks in teardown slots.
- Harden `shutdown_qthread()` (bounded `wait()` for post-`isRunning()` OS epilogues with `was_running` guard and zero double-blocking), `_cleanup_detached()` (finalize via `finalize_finished_qthread()` without `worker.deleteLater()`), and `finalize_finished_qthread()` (unparent timed-out `QThread` before detaching).
- Add TDD unit and concurrent stress/regression tests in `tests/unit/test_worker_lifecycle.py` and verify multi-iteration stability of `tests/unit/test_window_lifecycle.py`.

## Capabilities

### New Capabilities
<!-- None -->

### Modified Capabilities
- `qt-worker-and-process-lifecycle`: Add main-thread-only worker `QObject` destruction, centralized lifecycle wiring, and post-exit `QThread` join guarantees; update detached-worker cleanup so `worker.deleteLater()` is never scheduled on an exited worker thread.

## Impact

- Affected code: `src/ui/workers/lifecycle.py`, `src/ui/views/{database_catalog_view,scanner_view,harvester_view,settings_view,dependency_doctor_view}.py`, `tests/unit/test_worker_lifecycle.py`, and `tests/unit/test_window_lifecycle.py`.
- Unaffected: `src/core/` (remains decoupled from PySide6), SQLite schema, external binaries, and PyInstaller packaging.

## Non-Goals

- Changing or downgrading the pinned `PySide6` version.
- Modifying `SilentProcessRunner` subprocess management or `src/core/` concurrency.
- Refactoring unrelated UI layout, styling, or business logic in the 5 views.

## Key Risks

- **Delayed worker release via stale Python references**: Dropping `worker.deleteLater()` relies on main-thread reference release after `finalize_finished_qthread()`. Mitigated by explicit `self._*_worker = None` and `del worker` in every teardown slot plus `weakref` zero-leak tests.
- **Parented worker passed to `attach_worker_lifecycle()`**: Qt silently rejects `moveToThread()` on parented `QObject`s. Mitigated by failing fast with `ValueError` when `worker.parent() is not None`.
