# Design

## Context

See `proposal.md` for motivation and scope, and the delta specifications under `specs/` (`crossplatform-binary-lookup`, `pyinstaller-frozen-runtime`, `qt-worker-and-process-lifecycle`, and `reproducible-dev-and-ci-baseline`) for exact behavioral contracts.

Four project constraints shape this design:
1. `src/core` MUST remain strictly decoupled from `PySide6` and UI concerns.
2. All path resolution, binary lookup, subprocess execution, and PyInstaller bundling MUST work cleanly and practically across Windows, Linux, and macOS.
3. Vendored `audfprint` internals under `src/core/fingerprinter/audfprint/` MUST NOT be modified.
4. Existing contracts from archived specs (`engine-quota-and-doctor-diagnostics`, `pklz-deserialization-safety`, `sqlite-integrity-and-lifecycle`, and `reproducible-dev-and-ci-baseline`) MUST remain intact, including `bootstrap_application() -> (QApplication, MainWindow)` and deterministic `DatabaseManager.close()` on exit.

## Goals / Non-Goals

**Goals:**
- Normalize external binary names to extensionless constants across all callers and make `BinaryLocator` platform-aware and `_MEIPASS/bin`-aware.
- Make `asterismo.spec` produce complete, cross-platform frozen bundles including `scipy`, vendored `audfprint` source files, all required runtime/internal hidden imports, and OS-filtered binaries, verified by both AST and stub-executed spec tests.
- Replace frozen `[sys.executable, audfprint.py]` subprocess calls with an early top-of-file `__main__` worker gate (`--audfprint-worker`) in `src/main.py` before Qt or SQLite imports, preserving multi-part (`>= 16` tracks) parallelism and doctor probe isolation.
- Wire shared `SilentProcessRunner` and `BinaryLocator` instances across `MainWindow`, `ScannerView`, `MultiEngineMatcherService`, `AcoustIDAdapter`, `AudioTagAdapter`, and `VariationSynthesizerService`, while isolating `DependencyDoctorService` on a dedicated `SilentProcessRunner`.
- Enforce deterministic, lock-free, bounded graceful `QThread` and subprocess shutdown in `MainWindow.closeEvent()`, `DependencyDoctorDialog`, and shared `src/ui/workers/lifecycle.py` without PySide6 GC `SIGABRT`.

**Non-Goals:**
- Splitting `ScannerView` into smaller UI sub-components or introducing a UI i18n framework.
- Adding OS code signing, macOS notarization, or Linux AppImage/Flatpak installers.
- Modifying vendored `audfprint` internals or introducing SQLite schema changes.

## Decisions

### 1. Extensionless Binary Constants & Platform-Aware `BinaryLocator`
- **Decision**:
  - Update `BIN_NAME_FFMPEG`, `BIN_NAME_FFPROBE`, `BIN_NAME_FPCALC`, and `BIN_NAME_WINGET` in `src/core/config/constants.py` to extensionless canonical strings (`"ffmpeg"`, `"ffprobe"`, `"fpcalc"`, `"winget"`). Re-export new constants `AUDFPRINT_WORKER_FLAG` and `WORKER_SHUTDOWN_TIMEOUT_MS` in `src/core/config/__init__.py` (`__all__`).
  - Align all `BinaryLocator.locate()` callers to pass `BIN_NAME_*`: replace hardcoded `"*.exe"` literals in `src/ui/workers/doctor_worker.py`, replace `"ffmpeg"` in `src/core/synthesizer/variation_synthesizer.py`, and replace the 5 `DEP_KEY_FFMPEG` / `DEP_KEY_FFPROBE` calls in `src/core/fingerprinter/builder.py`, `src/core/harvester/audio_splitter.py`, and `src/core/matcher/local_matcher.py`.
  - In `BinaryLocator.locate(binary_name)`:
    - Trim whitespace and normalize per OS:
      - If empty or bare `".exe"` (case-insensitive), return `None` immediately.
      - On Windows (`sys.platform == "win32"`): if `binary_name.lower().endswith(".exe")`, try `[binary_name]`; otherwise try `[f"{binary_name}.exe", binary_name]`.
      - On POSIX (`sys.platform != "win32"`): if `binary_name.lower().endswith(".exe")`, strip the trailing 4 characters (`binary_name[:-4]`) and try ONLY `[stripped]`. Never search `.exe` on POSIX so committed Windows binaries (such as `bin/fpcalc.exe` on NTFS/WSL mounts where `os.X_OK` can be `True`) are never mistakenly selected.
    - Search order (deduplicating resolved directories):
      1. Configured `self._bin_dir` (allows workspace `bin/` directory overrides of bundled tools).
      2. Frozen bundle `Path(sys._MEIPASS) / BIN_DIRNAME` when `getattr(sys, "frozen", False)` and `getattr(sys, "_MEIPASS", None)` is set.
      3. CWD fallback `Path(BIN_DIRNAME).resolve()`.
      4. System `PATH` via `shutil.which`.
- **Alternatives considered**:
  - *Trying both `name` and `name.exe` on POSIX*: Rejected because the repository ships `bin/fpcalc.exe`, which could falsely match on WSL/NTFS mounts with permissive execute bits.
  - *Prioritizing `_MEIPASS/bin` over `self._bin_dir`*: Rejected because workspace `bin/` overrides let users drop in newer or custom external tools without rebuilding the bundle.

### 2. Complete Cross-Platform PyInstaller Specification (`asterismo.spec`)
- **Decision**:
  - Remove `"scipy"` from `excludes` while keeping dev/test exclusions (`tkinter`, `matplotlib`, `pandas`, `IPython`, `notebook`, `pytest`).
  - Expand `hidden_imports` (deduplicated) to include:
    - Third-party runtime dependencies: `scipy`, `scipy.signal`, `scipy.io.wavfile`, `joblib`, `docopt`, `psutil`, `yt_dlp`, `yt_dlp.networking.impersonate`, `curl_cffi`, `numpy._core`, `numpy._core.multiarray`.
    - Missing internal modules: `src.core.fingerprinter.audfprint_runtime`, `src.core.harvester.url_utils`, `src.core.harvester.ytdlp_adapter`, `src.ui.components.log_console`, `src.ui.workers.lifecycle`.
  - Bundle vendored `audfprint` Python source files into `datas` by collecting `*.py` files from `spec_root / "src" / "core" / "fingerprinter" / "audfprint"` into destination `"src/core/fingerprinter/audfprint"`, explicitly skipping `__pycache__` and `.pyc` files.
  - Replace `bin_dir.glob("*.exe")` with platform-aware, case-insensitive filtering:
    - On `sys.platform == "win32"`: collect regular files in `bin_dir` whose `file.suffix.lower() in {".exe", ".dll"}` into `"bin"`.
    - On POSIX (`sys.platform != "win32"`): skip dotfiles and files whose `file.suffix.lower() in {".exe", ".dll", ".bat", ".cmd"}`, and collect regular files that either have `os.X_OK` or match shared libraries (`".so" in [s.lower() for s in file.suffixes]` or `file.suffix.lower() == ".dylib"`, covering versioned `libfoo.so.1.2`), into `"bin"`.
  - Verify `asterismo.spec` in `tests/unit/test_packaging_spec.py` using both AST inspection AND stubbed spec execution (`exec` with mock `Analysis`/`PYZ`/`EXE`/`COLLECT` and `SPECPATH=tmp_path`) under simulated `win32` and POSIX platforms.
- **Alternatives considered**:
  - *Pure AST-only spec testing*: Rejected because AST inspection alone cannot catch runtime filtering bugs such as versioned `libfoo.so.1.2` (`Path.suffix == ".2"`), case-sensitivity on `.DLL`, or `__pycache__` leakage.
  - *Bundling the entire `audfprint/` directory tree*: Rejected because local `__pycache__/*.pyc` caches bloat bundles and introduce stale bytecode.

### 3. Frozen-Safe `audfprint` Dispatch & Early Headless Worker Gate
- **Decision**:
  - Add `AUDFPRINT_WORKER_FLAG: str = "--audfprint-worker"` in `src/core/config/constants.py` (re-exported in `src/core/config/__init__.py`).
  - Introduce a focused, Qt-free module `src/core/fingerprinter/audfprint_runtime.py` providing:
    - `resolve_audfprint_dir() -> Path`: returns `(Path(sys._MEIPASS) / "src" / "core" / "fingerprinter" / "audfprint").resolve()` when `getattr(sys, "frozen", False)` and `sys._MEIPASS` is set; otherwise returns `(Path(__file__).resolve().parent / "audfprint").resolve()`.
    - `ensure_audfprint_importable() -> Path`: inserts `str(resolve_audfprint_dir())` onto `sys.path` if absent and returns it (re-exported from `src/core/fingerprinter/builder.py` for full backwards compatibility).
    - `build_audfprint_command(args: Sequence[str], *, audfprint_dir: Path | None = None, unbuffered: bool = False) -> list[str]`:
      - When frozen (`getattr(sys, "frozen", False)`): returns `[sys.executable, AUDFPRINT_WORKER_FLAG, *args]` (no `-u`, no `audfprint.py`).
      - When not frozen: resolves `script_path = (audfprint_dir or resolve_audfprint_dir()) / "audfprint.py"` and returns `[sys.executable, "-u", str(script_path), *args]` (if `unbuffered=True`) or `[sys.executable, str(script_path), *args]`.
    - `run_audfprint_worker(worker_args: Sequence[str]) -> int`:
      - Calls `ensure_audfprint_importable()` and imports `audfprint` FIRST (so `audfprint.py`'s `win32` import-time `reconfigure(encoding="utf-8")` runs before our configuration).
      - Applies `reconfigure(encoding="utf-8", line_buffering=True)` on non-`None` `sys.stdout`/`sys.stderr` inside `try/except (OSError, ValueError, AttributeError)`.
      - Invokes `audfprint.main(["audfprint.py", *worker_args])`.
      - Handles `SystemExit`: maps `None` or `0` to `0`; integer codes to `int(exc.code)`; non-integer messages written to `sys.stderr` and mapped to `1`.
      - Catches unexpected `Exception`, writes diagnostic message to non-`None` `sys.stderr`, and returns `1`.
      - Flushes non-`None` `sys.stdout` and `sys.stderr` in `finally` inside `try/except (OSError, ValueError, AttributeError)`.
  - Wire `DependencyDoctorService` to default `self._audfprint_dir` to `resolve_audfprint_dir()` and invoke `build_audfprint_command(["--version"], audfprint_dir=self._audfprint_dir)`.
  - Wire `FingerprintBuilderService.build_batch_subprocess()` to use `build_audfprint_command(..., unbuffered=True)` for single-part, multi-part (`>= 16` tracks), and `newmerge` invocations, set `env["PYTHONUNBUFFERED"] = "1"`, omit `PYTHONPATH` in frozen mode, and in source mode only append `f"{os.pathsep}{existing}"` when `PYTHONPATH` is non-empty.
  - In `src/main.py`:
    - Place an early `if __name__ == "__main__":` gate at the VERY TOP of the file (right after `from __future__ import annotations`, `import multiprocessing`, `import sys`, and `from src.core.config.constants import AUDFPRINT_WORKER_FLAG`, BEFORE importing `PySide6`, `src.ui.*`, or `src.core.database.*`): call `multiprocessing.freeze_support()`, and if `len(sys.argv) > 1 and sys.argv[1] == AUDFPRINT_WORKER_FLAG`, import only `run_audfprint_worker` and `sys.exit(run_audfprint_worker(sys.argv[2:]))`.
    - Keep the top-level imports (`PySide6`, `DatabaseManager`, `MainWindow`, etc.) below the early gate so PyInstaller static analysis discovers all GUI/core modules and `tests/unit/test_main_shutdown.py` monkeypatches on `main_module.DatabaseManager` and `main_module.MainWindow` stay intact.
    - Also keep the `AUDFPRINT_WORKER_FLAG` check at the start of `main(argv: Sequence[str] | None = None) -> int` for direct programmatic/unit-test calls.
- **Alternatives considered**:
  - *Intercepting `--audfprint-worker` only inside `main(argv)`*: Rejected because module top-level imports load `PySide6` and all UI/DB modules in every spawned worker subprocess, inflating memory/startup overhead and risking `ImportError` on headless Linux.
  - *Moving all imports inside `_bootstrap_with_resources()`*: Rejected because it breaks existing `test_main_shutdown.py` monkeypatches on `main_module.DatabaseManager` and `main_module.MainWindow`.
  - *Falling back to single-threaded in-process builds when frozen*: Rejected because it loses multi-part parallelism (`>= 16` tracks) and subprocess isolation for `check_audfprint()`.

### 4. Shared `SilentProcessRunner` & `BinaryLocator` Wiring + Isolated Doctor Runner
- **Decision**:
  - Expose read-only `runner` and `locator` properties on `LocalMatcherService` and `VariationSynthesizerService`.
  - In `src/main.py:_bootstrap_with_resources()`, instantiate a dedicated `doctor_process_runner = SilentProcessRunner()` for `DependencyDoctorService` (sharing the single `binary_locator`), separate from the app-wide `process_runner` used by Harvester and Scanner services. Pass `binary_locator=binary_locator` to `MainWindow(...)`.
  - Extend `MultiEngineMatcherService.__init__` with optional `runner: SilentProcessRunner | None = None` and `locator: BinaryLocator | None = None`. When `synthesizer is None`, resolve fallbacks from `local_matcher` ONLY when `isinstance(cand_runner, SilentProcessRunner)` / `isinstance(cand_locator, BinaryLocator)` (so `create_autospec(LocalMatcherService, instance=True)` child mocks are never mistakenly selected, while explicitly passed `runner=`/`locator=` test doubles are always accepted), and pass them to `VariationSynthesizerService`.
  - Extend `ScannerView.__init__` with optional `process_runner: SilentProcessRunner | None = None` and `binary_locator: BinaryLocator | None = None`. In `_get_active_matcher_service()`, reuse `self._binary_locator` without overwriting its `bin_dir` (apply `settings.paths.bin_dir` only when constructing a fallback `BinaryLocator`), reuse `self._process_runner` (with the same `isinstance` guard on `self._matcher_service` fallbacks), and inject both into `AcoustIDAdapter`, `AudioTagAdapter`, and `MultiEngineMatcherService`.
  - Extend `MainWindow.__init__` with optional `binary_locator: BinaryLocator | None = None` (defaulting to `doctor_service.binary_locator`), pass `process_runner=self._process_runner` and `binary_locator=self._binary_locator` into `ScannerView(...)`, and update `MainWindow.on_settings_saved()` to set `self._binary_locator.bin_dir = settings.paths.bin_dir` (and `self._doctor_service.binary_locator.bin_dir` if distinct).
  - In `LocalMatcherService`: update `_ensure_environment()` to check `os.environ.get("PATH", "").split(os.pathsep)` instead of substring matching and invoke it inside `extract_hashes()` so runtime `bin_dir` updates or mid-session FFmpeg provisioning take effect immediately for vendored `audio_read.py`.
- **Alternatives considered**:
  - *Sharing one `SilentProcessRunner` between `DependencyDoctorService` and Harvester/Scanner*: Rejected because closing `DependencyDoctorDialog` while Harvester or Scanner is running would kill unrelated active subprocesses.

### 5. Qt Worker / Threading Boundaries & Bounded Graceful Shutdown
- **Decision**:
  - Add `WORKER_SHUTDOWN_TIMEOUT_MS: int = 5000` in `src/core/config/constants.py` (re-exported in `src/core/config/__init__.py`).
  - Create a shared Qt lifecycle helper module `src/ui/workers/lifecycle.py` used by all 4 `QThread`-owning views (`HarvesterView`, `DatabaseCatalogView`, `ScannerView`, `DependencyDoctorView`):
    - `is_thread_running(thread: QThread | None) -> bool`: guards deleted C++ wrappers via `shiboken6.isValid(thread)` / `RuntimeError`.
    - `shutdown_qthread(thread: QThread | None, worker: QObject | None, timeout_ms: int, disconnect_signals: Callable[[], None] | None = None) -> bool`: calls `thread.quit()` and `thread.wait(max(0, timeout_ms))`. If the thread is still running after timeout, logs a warning, invokes `disconnect_signals()` (to prevent late emissions hitting destroyed widgets), calls `thread.setParent(None)`, and stores `(thread, worker)` in a module-level `_DETACHED_THREADS` set with `thread.finished` connected to discard the entry and call `deleteLater()` — preventing PySide6 GC `SIGABRT` (`QThread: Destroyed while thread is still running`) while avoiding unsafe `QThread.terminate()`.
  - Replace error lambdas in `HarvesterView` (`error_occurred`) and `DatabaseCatalogView` (`error_occurred`) with bound `@Slot(str)` methods so Qt auto-disconnects and explicit disconnects are safe.
  - Upgrade `SilentProcessRunner.terminate_all(grace_timeout: float = 1.0)`:
    1. Under `self._lock`, snapshot active processes and clear `self._active_processes`, then release `self._lock` so exiting worker `finally:` blocks never deadlock or stall on the lock.
    2. Pass 1: call `proc.terminate()` on all alive processes.
    3. Wait boundedly against a single shared monotonic grace deadline (`grace_timeout`) across surviving processes.
    4. Pass 2: call `proc.kill()` + brief `proc.wait(timeout=0.5)` on any survivors to reap zombies.
  - In `MainWindow.closeEvent(event: QCloseEvent)`:
    1. Start a single shared monotonic deadline (`time.monotonic() + WORKER_SHUTDOWN_TIMEOUT_MS / 1000.0`) BEFORE terminating subprocesses.
    2. Request cooperative cancellation on all active views (`_harvester_view`, `_catalog_view`, `_scanner_view`) FIRST so worker loops do not spawn new subprocesses.
    3. Terminate active subprocesses on `self._process_runner.terminate_all()`, and also `self._doctor_service.process_runner.terminate_all()` if it is a distinct runner instance.
    4. Call `shutdown_worker(remaining_ms)` on each view using the remaining time budget.
    5. Accept the close event.
  - In `DoctorWorker` and `DependencyDoctorView` / `DependencyDoctorDialog`:
    - Add `DoctorWorker.cancel()` setting `self._cancel_event`, checked between probes and before emitting `check_completed` in `run_diagnostics()`, AND before launching winget and before emitting `provision_completed` in `run_winget_provision()`.
    - Add `self._shutting_down: bool = False` in `DependencyDoctorView`, set `True` in `shutdown_worker()` and checked in `start_diagnostics()`, `start_winget_provision()`, and `on_provision_completed()` so queued `provision_completed` signals cannot spawn a new `QThread` during close. Bind the local `worker` variable (not mutable `self._worker`) in `start_winget_provision()`.
    - In `DependencyDoctorDialog`, implement idempotent `_shutdown_active_worker()` invoked from BOTH `closeEvent()` and `done(result: int)`: cancel `DoctorWorker`, call `self._doctor_service.process_runner.terminate_all()` only when a doctor worker is running, and call `self._view.shutdown_worker(WORKER_SHUTDOWN_TIMEOUT_MS)`.
- **Qt Threading Boundaries**:
  - `threading.Event` flags and `SilentProcessRunner.terminate_all()` are thread-safe from the Qt main thread while workers run on background `QThread`s.
  - `QThread.quit()`, `QThread.wait()`, signal disconnection, and `setParent(None)` execute exclusively on the Qt main thread.
  - All `QThread`s complete (or safely detach into `_DETACHED_THREADS`) during `MainWindow.closeEvent()`, strictly before `app.aboutToQuit` triggers `DatabaseManager.close()`.
- **Alternatives considered**:
  - *Calling `thread.setParent(None)` without module-level retention*: Rejected because PySide6 transfers C++ ownership back to Python, causing immediate `SIGABRT` (`qFatal`) when GC destroys the wrapper while the thread is still running.
  - *Calling `QThread.terminate()` on timeout*: Rejected because Qt documents `terminate()` as unsafe (can deadlock C++ mutexes or corrupt the Python GIL).

### 6. SQLite Schema Migrations & PyInstaller Packaging Impact
- **SQLite Schema Migrations & Rollback**: No SQLite schema versions, tables, indexes, or migrations are modified. Existing `asterismo_state.db` files remain 100% backwards-compatible with V1–V3, and rollback requires only reverting code commits.
- **PyInstaller Packaging Impact**:
  - Bundle size increases due to including `scipy` and vendored `audfprint`, which is required for local acoustic fingerprinting in frozen builds.
  - The top-of-file `__main__` worker gate in `src/main.py` prevents frozen worker subprocesses from importing `PySide6`, initializing `QApplication`, or opening `asterismo_state.db`, eliminating recursive GUI launches, Qt DLL overhead, and SQLite WAL lock contention during multi-part fingerprinting.

## Risks / Trade-offs

- **Larger frozen distribution size** → Including `scipy` and vendored `audfprint` increases bundle size, but local fingerprinting cannot run without `scipy.signal` and `scipy.io.wavfile`; dev/test packages (`pytest`, `matplotlib`, `pandas`, `tkinter`) remain excluded.
- **Pipe buffering and stream errors on Windows `console=False` frozen workers** → Mitigated by setting `PYTHONUNBUFFERED="1"` in `FingerprintBuilderService`, reconfiguring streams after importing `audfprint`, and guarding `reconfigure()`/`flush()` against `None` and `(OSError, ValueError, AttributeError)`.
- **Unresponsive workers during window/dialog close** → Mitigated by cancel-first signaling, lock-free two-phase `terminate_all()`, a shared monotonic `WORKER_SHUTDOWN_TIMEOUT_MS` budget, signal disconnection, and `_DETACHED_THREADS` retention until `thread.finished` prevents PySide6 GC `SIGABRT`.
- **Stray Windows `.exe` files in developer `bin/` folders on POSIX** → Mitigated in both `BinaryLocator` (strips `.exe` and refuses `.exe` matches on POSIX) and `asterismo.spec` (case-insensitive platform-aware `binaries` filter excluding `.exe`/`.dll`/`.bat`/`.cmd` on POSIX, verified via stub-executed spec tests).
