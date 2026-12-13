# pyinstaller-frozen-runtime Specification

## Purpose

Defines the complete cross-platform PyInstaller bundle specification, `_MEIPASS`-aware vendored `audfprint` resolution, and frozen-safe headless worker dispatch without recursive GUI launches.

## Requirements

### Requirement: Complete Cross-Platform PyInstaller Specification
`asterismo.spec` SHALL bundle `scipy`, all required third-party and internal runtime hidden imports, vendored `src/core/fingerprinter/audfprint/*.py` data files (excluding `__pycache__`), and platform-filtered binaries from `bin/`, while continuing to exclude test and dev-only packages.

#### Scenario: Scientific and third-party runtime packages are included while test tools remain excluded
- **GIVEN** the repository `asterismo.spec`
- **WHEN** its AST and configuration are inspected
- **THEN** `"scipy"` SHALL NOT be in `excludes`, `hidden_imports` SHALL be deduplicated and include `scipy`, `scipy.signal`, `scipy.io.wavfile`, `joblib`, `docopt`, `psutil`, `yt_dlp`, `yt_dlp.networking.impersonate`, `curl_cffi`, `numpy._core`, and `numpy._core.multiarray` alongside `PySide6`, `numpy`, `httpx`, `shazamio`, `sqlite3`, and all internal `src.*` modules (including `src.core.fingerprinter.audfprint_runtime`, `src.core.harvester.url_utils`, `src.core.harvester.ytdlp_adapter`, `src.ui.components.log_console`, and `src.ui.workers.lifecycle`), and `"pytest"` SHALL remain in `excludes`.

#### Scenario: Vendored audfprint Python files are bundled as datas without bytecode caches
- **GIVEN** `src/core/fingerprinter/audfprint/` containing required `.py` files and optionally `__pycache__`
- **WHEN** `asterismo.spec` builds the `datas` list
- **THEN** all `*.py` files under `src/core/fingerprinter/audfprint` SHALL be collected into destination `"src/core/fingerprinter/audfprint"`, and `__pycache__` / `.pyc` entries SHALL NOT be bundled.

#### Scenario: External binary collection filters case-insensitively by target operating system
- **GIVEN** a workspace `bin/` directory containing Windows binaries (e.g., `fpcalc.exe`, `AVCODEC.DLL`), POSIX executables (e.g., `ffmpeg`, `fpcalc`), and versioned shared libraries (e.g., `libfoo.so.1.2`, `libbar.dylib`)
- **WHEN** `asterismo.spec` collects `binaries` on Windows versus Linux/macOS
- **THEN** on Windows (`sys.platform == "win32"`) it SHALL collect files whose lowercase suffix is `.exe` or `.dll` into `"bin"`, whereas on POSIX (`sys.platform != "win32"`) it SHALL exclude dotfiles and `.exe`/`.dll`/`.bat`/`.cmd` (case-insensitive) and collect executable files plus shared libraries matching `".so" in path.suffixes` or `.suffix.lower() == ".dylib"` into `"bin"`.

### Requirement: Frozen-Safe Vendored audfprint Directory Resolution and Command Construction
A centralized `audfprint` runtime helper (`src/core/fingerprinter/audfprint_runtime.py`) SHALL resolve the vendored `audfprint` directory under `sys._MEIPASS` when frozen and construct frozen-safe CLI commands for both `FingerprintBuilderService` and `DependencyDoctorService` without modifying vendored `audfprint` internals.

#### Scenario: Frozen runtime resolves audfprint directory inside _MEIPASS
- **GIVEN** a frozen runtime (`sys.frozen == True` with `sys._MEIPASS`)
- **WHEN** `resolve_audfprint_dir()` or `DependencyDoctorService()` resolves the default `audfprint` directory
- **THEN** it SHALL resolve `Path(sys._MEIPASS) / "src" / "core" / "fingerprinter" / "audfprint"`, and if those bundled files are absent, `DependencyDoctorService.check_audfprint()` SHALL report `DependencyState.MISSING`.

#### Scenario: Source mode preserves python script command construction and clean PYTHONPATH
- **GIVEN** a non-frozen source/dev runtime (`sys.frozen` absent or `False`)
- **WHEN** `build_audfprint_command(args, audfprint_dir=..., unbuffered=...)` or `FingerprintBuilderService.build_batch_subprocess()` constructs commands and env
- **THEN** it SHALL return `[sys.executable, str(audfprint_dir / "audfprint.py"), *args]` (with `"-u"` inserted after `sys.executable` when `unbuffered=True`), and `PYTHONPATH` SHALL omit any trailing `os.pathsep` when existing `PYTHONPATH` is empty.

#### Scenario: Frozen mode emits worker flag command for single-part, multi-part, merge, and doctor probes
- **GIVEN** a frozen runtime (`sys.frozen == True`)
- **WHEN** `DependencyDoctorService.check_audfprint()` or `FingerprintBuilderService.build_batch_subprocess()` (single-part, multi-part `>= 16` tracks, and `newmerge`) builds subprocess commands
- **THEN** every command SHALL be `[sys.executable, "--audfprint-worker", *args]` with NO `"-u"` flag and NO `audfprint.py` path argument, and `FingerprintBuilderService` subprocess environments SHALL set `PYTHONUNBUFFERED="1"` and omit setting `PYTHONPATH`.

### Requirement: Early Headless Worker Entrypoint in src/main.py Without Recursive GUI Launch
`src/main.py` SHALL intercept `--audfprint-worker` via an early `__main__` gate (and `multiprocessing.freeze_support()`) BEFORE importing `PySide6`, `src.ui.*`, or `src.core.database.*`, while also supporting `main(argv)` dispatch and preserving top-level symbols below the gate for PyInstaller and tests.

#### Scenario: Early __main__ worker gate runs headlessly without importing PySide6 or SQLite
- **GIVEN** `src/main.py` is executed directly as a subprocess with `["--audfprint-worker", "--version"]` on Windows, Linux, or macOS
- **WHEN** the early `__main__` gate runs
- **THEN** it SHALL dispatch to `run_audfprint_worker(["--version"])`, print the `audfprint` version to stdout, exit with code `0`, and SHALL NOT import `PySide6`, instantiate `QApplication`/`MainWindow`, or open `DatabaseManager`.

#### Scenario: Programmatic main(argv) worker invocation executes headlessly and guards stream errors
- **GIVEN** `run_audfprint_worker(worker_args)` or `src/main.py:main(["--audfprint-worker", ...])` is invoked with valid subcommand arguments, including when `sys.stdout` is `None` or raises `OSError`/`ValueError`/`AttributeError` on `reconfigure()` or `flush()`
- **WHEN** execution completes
- **THEN** `run_audfprint_worker()` SHALL import `audfprint` before applying `reconfigure(encoding="utf-8", line_buffering=True)`, guard `reconfigure()` and `flush()` against `(OSError, ValueError, AttributeError)`, invoke `audfprint.main(["audfprint.py", *worker_args])`, flush streams in `finally`, and return `0` on clean exit or `SystemExit(0|None)`.

#### Scenario: Worker flag reports errors on stderr with non-zero exit code
- **GIVEN** `run_audfprint_worker(worker_args)` receives invalid arguments or encounters an unhandled exception or non-zero `SystemExit`
- **WHEN** it executes
- **THEN** it SHALL write diagnostic error details to `sys.stderr` (when not `None`), flush streams safely, and return the non-zero integer exit code (or `1` for non-integer `SystemExit` / exceptions) without launching the GUI.

#### Scenario: Normal GUI invocation without worker flag preserves existing bootstrap and shutdown contract
- **GIVEN** `src/main.py:main()` is invoked without `--audfprint-worker`
- **WHEN** the entrypoint executes
- **THEN** top-level `DatabaseManager` and `MainWindow` symbols SHALL remain patchable on `src.main`, and `_bootstrap_with_resources()`, `bootstrap_application()`, GUI launch, and deterministic `DatabaseManager.close()` behavior SHALL remain unchanged.
