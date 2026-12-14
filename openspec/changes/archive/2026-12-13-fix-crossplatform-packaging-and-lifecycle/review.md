# Goldfish Review

## Findings

### Blocker
1. **PySide6 `QThread.setParent(None)` on shutdown timeout triggers `SIGABRT` (`qFatal`) on GC** (`design.md:106`, `specs/qt-worker-and-process-lifecycle/spec.md:43`, `src/ui/views/harvester_view.py:463-517`, `src/ui/views/database_catalog_view.py:383-399`, `src/ui/views/scanner_view.py:998`, `src/ui/views/dependency_doctor_view.py:217-241`): Calling `setParent(None)` transfers C++ ownership back to Python/Shiboken, so GC destroys the running `QThread` and aborts with exit code `134`; error lambdas also stay connected after widget teardown.
2. **`DependencyDoctorDialog` teardown calling `terminate_all()` on the app-wide shared `SilentProcessRunner` kills unrelated Harvester/Scanner subprocesses** (`design.md:109`, `specs/qt-worker-and-process-lifecycle/spec.md:48`, `src/main.py:67-72`, `src/core/process/runner.py:258-266`): `DependencyDoctorService` shared the same runner as Harvester and Scanner, so closing the doctor modal could terminate active harvesting/scanning subprocesses.
3. **Top-level `PySide6`/`MainWindow`/`DatabaseManager` imports in `src/main.py` execute before `main(argv)` intercepts `--audfprint-worker`** (`design.md:79-81`, `specs/pyinstaller-frozen-runtime/spec.md:46-52`, `src/main.py:7-36`, `tests/unit/test_main_shutdown.py:26-61`): Intercepting only in `main(argv)` loads the entire Qt6/UI/DB stack in every spawned frozen worker, while moving imports inside `_bootstrap_with_resources()` would break `test_main_shutdown.py` monkeypatches.

### Major
1. **`bin_dir` propagation gaps in `MainWindow.on_settings_saved()`, `LocalMatcherService`, and `ScannerView`** (`src/ui/main_window.py:276-288`, `src/ui/views/scanner_view.py:541-549`, `src/core/matcher/local_matcher.py:58-66`): `on_settings_saved()` only updated `doctor_service.binary_locator.bin_dir`, `LocalMatcherService._ensure_environment()` ran only once in `__init__()` with a substring check, and `ScannerView` risked overwriting an explicitly injected `binary_locator.bin_dir`.
2. **Fallback `getattr(local_matcher, "locator"|"runner", None)` fails under `create_autospec(LocalMatcherService, instance=True)`** (`design.md:90-91`, `tests/unit/test_scanner_view.py:47`): Autospec child attributes return truthy `MagicMock` instances instead of `None`.
3. **`SilentProcessRunner.terminate_all()` holds `self._lock` while waiting sequentially up to `1.0s` per PID** (`src/core/process/runner.py:247-266`): Sequentially waiting per PID under `self._lock` blocks worker `finally:` cleanup and exceeds `WORKER_SHUTDOWN_TIMEOUT_MS` when multiple workers are active.
4. **`DependencyDoctorView.on_provision_completed()` can spawn a new `QThread` after dialog shutdown begins** (`src/ui/views/dependency_doctor_view.py:245-280`): `DoctorWorker.cancel()` was not checked in `run_winget_provision()`, no `_shutting_down` guard blocked late `on_provision_completed()` restarts, and the lambda captured mutable `self._worker`.
5. **Contradictory scenario title in `specs/reproducible-dev-and-ci-baseline/spec.md` and AST-only testing gap for `asterismo.spec` filtering** (`specs/reproducible-dev-and-ci-baseline/spec.md:18-21`, `tests/unit/test_packaging_spec.py:8-55`): The scenario title still stated deferred assertions while asserting active enforcement, and pure AST inspection cannot verify case-insensitive `.exe`/`.DLL`, versioned `libfoo.so.1.2` (`Path.suffix == ".2"`), or `__pycache__` exclusion.

### Nit
1. **Five remaining `DEP_KEY_*` calls to `BinaryLocator.locate()`** (`src/core/fingerprinter/builder.py:279,363`, `src/core/harvester/audio_splitter.py:129,195`, `src/core/matcher/local_matcher.py:61`).
2. **Duplicated `QThread` lifecycle/deleted-wrapper logic across 4 views** (`src/ui/views/harvester_view.py:442`, `database_catalog_view.py:365`, `scanner_view.py:933`, `dependency_doctor_view.py:196`).
3. **Import order and exception safety for `reconfigure()`/`flush()` in `run_audfprint_worker()`** (`design.md:70-76`, `src/core/fingerprinter/audfprint/audfprint.py:38-42`).
4. **Inaccurate Settings UI `bin_dir` rationale in `design.md:45` and missing re-exports in `src/core/config/__init__.py`**.
5. **Trailing `os.pathsep` in `PYTHONPATH` in `src/core/fingerprinter/builder.py:362`** (and unnecessary `PYTHONPATH` in frozen mode).

## Decisions & Applied Updates

- **User decision**: Approved all 13 findings (`Blocker 1–3`, `Major 1–5`, `Nit 1–5`). Zero Blockers remain.
- **Applied to `proposal.md`**: Updated `Impact` to include `src/core/config/__init__.py`, `src/core/process/runner.py`, `src/core/harvester/audio_splitter.py`, and `src/ui/workers/lifecycle.py`.
- **Applied to `specs/` & `design.md` & `tasks.md`**:
  - Added shared `src/ui/workers/lifecycle.py` with `is_thread_running()`, `shutdown_qthread()`, signal disconnection, `@Slot` error handlers on `HarvesterView`/`DatabaseCatalogView`, and module-level `_DETACHED_THREADS` retention until `thread.finished` (`Blocker 1`, `Nit 2`).
  - Assigned a dedicated `SilentProcessRunner` to `DependencyDoctorService` in `src/main.py` (also terminated by `MainWindow.closeEvent()` if distinct) and gated doctor `terminate_all()` on active doctor workers (`Blocker 2`).
  - Added top-of-file `if __name__ == "__main__":` early worker gate before `PySide6`/UI/DB imports in `src/main.py` while keeping `main(argv=None)` check and top-level symbols below the gate (`Blocker 3`), plus post-import `reconfigure()`/`flush()` guards (`Nit 3`).
  - Updated `MainWindow.on_settings_saved()`, `LocalMatcherService.extract_hashes()` `PATH` refresh via `split(os.pathsep)`, `ScannerView` preserving injected `binary_locator.bin_dir`, and `isinstance` fallback checks for `create_autospec` safety (`Major 1`, `Major 2`).
  - Specified lock-free snapshot, two-phase shared grace period, and zombie reaping in `SilentProcessRunner.terminate_all()`, starting `MainWindow.closeEvent()`'s deadline before `terminate_all()` (`Major 3`).
  - Added `_cancel_event` checks in `DoctorWorker.run_winget_provision()` and `run_diagnostics()`, `_shutting_down` guard in `DependencyDoctorView`, and local `worker` lambda binding (`Major 4`).
  - Replaced the baseline requirement in `specs/reproducible-dev-and-ci-baseline/spec.md` (`REMOVED` + `ADDED`) with non-contradictory scenario titles, added case-insensitive `.suffix.lower()` and `".so" in path.suffixes`/`.dylib` filtering in `asterismo.spec`, and added stub-executed spec tests for `win32` and POSIX (`Major 5`).
  - Updated all 5 `DEP_KEY_*` `locate()` calls to `BIN_NAME_*`, re-exported new constants in `src/core/config/__init__.py`, corrected `design.md` workspace `bin/` rationale, and cleaned up `PYTHONPATH` in `builder.py` (`Nit 1`, `Nit 4`, `Nit 5`).
