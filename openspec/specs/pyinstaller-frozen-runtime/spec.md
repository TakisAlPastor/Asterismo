# pyinstaller-frozen-runtime Specification

## Purpose

Defines the complete cross-platform PyInstaller bundle specification, `_MEIPASS`-aware vendored `audfprint` resolution, and frozen-safe headless worker dispatch without recursive GUI launches.

## Requirements

### Requirement: Complete Cross-Platform PyInstaller Specification
`asterismo.spec` SHALL exclude `scipy` and unused `PySide6` submodules, declare explicit core `PySide6` and runtime hidden imports, deterministically prune unused Qt6 plugins, libraries, and translations across Windows and POSIX layouts while preserving required desktop, CI, IME, and SVG plugins, bundle `audfprint/*.py`, `yt_dlp_ejs` JS assets, and `packaging/binaries.json`, omit `bin/` OS binaries and `THIRD_PARTY_LICENSES.txt`, set `strip=sys.platform.startswith("linux")`, and set `upx=False`.

#### Scenario: Scientific and third-party runtime packages are included while test tools remain excluded
- **GIVEN** the repository `asterismo.spec`
- **WHEN** its AST and configuration are inspected
- **THEN** `"scipy"` and unused `PySide6` submodules (such as `PySide6.QtQml`, `PySide6.QtQuick`, `PySide6.QtNetwork`, `PySide6.QtSql`, `PySide6.QtPdf`, `PySide6.QtMultimedia`, `PySide6.QtWebEngineCore`, `PySide6.QtWebEngineWidgets`, `PySide6.QtVirtualKeyboard`) SHALL be in `excludes`, `"pytest"` SHALL remain in `excludes`, `hidden_imports` SHALL be deduplicated and include `PySide6.QtCore`, `PySide6.QtGui`, `PySide6.QtWidgets`, `PySide6.QtSvg`, `shiboken6`, `joblib`, `docopt`, `psutil`, `yt_dlp`, `yt_dlp.networking.impersonate`, `yt_dlp_ejs`, `yt_dlp_ejs.yt.solver`, `curl_cffi`, `numpy`, `numpy._core`, `numpy._core.multiarray`, `httpx`, `shazamio`, `sqlite3`, `wave` (and any other unconditional stdlib/third-party imports exclusive to vendored `audfprint/*.py` datas such as `glob`, `gzip`, `heapq`, and `struct`), and all internal `src.*` modules (including `src.core.process.js_runtime`, `src.core.process.binary_provisioner`, `src.core.process.env_utils`, `src.ui.strings`, `src.core.fingerprinter.audfprint_runtime`, `src.core.harvester.url_utils`, `src.core.harvester.ytdlp_adapter`, `src.ui.components.log_console`, and `src.ui.workers.lifecycle`), and `hidden_imports` SHALL NOT contain `"scipy"`, `"scipy.fft"`, `"scipy.signal"`, `"scipy.io.wavfile"`, or bare `"PySide6"`.

#### Scenario: Surgical Qt6 TOC filtering removes unused plugins, libraries, and locales while preserving desktop and CI essentials
- **GIVEN** `Analysis` 3-tuple TOC entries `(dest_name, src_path, typecode)` in `a.binaries` and `a.datas` containing mixed Windows (`PySide6/plugins/...`, `PySide6/translations/...`, `PySide6/Qt6*.dll`) or POSIX (`PySide6/Qt/plugins/...`, `PySide6/Qt/translations/...`, `PySide6/Qt/lib/libQt6*.so*`) Qt6 plugins, shared libraries, and translation files
- **WHEN** `asterismo.spec` filters `a.binaries` and `a.datas` prior to `COLLECT`
- **THEN** unused Qt6 plugins (`qtvirtualkeyboard`, `qpdf`, `qvnc`, `qeglfs`, `qlinuxfb`, `qminimalegl`, `qvkkhrdisplay`, `qtiff`, `qwebp`, `qtga`, `qwbmp`, `qicns`, `sqldrivers`, `qmltooling`, `vectorimageformats`, `generic`, `egldeviceintegrations`, `multimedia`, `designer`, `printsupport`, `webview`), unused transitive Qt6 libraries (`Qt6Qml*`, `Qt6Quick*`, `Qt6VirtualKeyboard*`, `Qt6Pdf*`, `Qt6Network*`, `Qt6WebEngine*`, `Qt6Sql*`, `Qt6Multimedia*`, `Qt6EglFS*`, `Qt6Lottie*`), and all `*.qm` translation files under `PySide6/translations/` or `PySide6/Qt/translations/` other than `qtbase_en.qm` and `qtbase_es.qm` SHALL be removed, while required runtime entries (`qwindows` on Windows; `qxcb`, `qwayland`, `wayland-shell-integration`, `wayland-graphics-integration-client`, `xcbglintegrations`, `qoffscreen`, `qgtk3`, `qxdgdesktopportal`, `compose`, `ibus`, `libQt6OpenGL`, and `libQt6DBus` on Linux; `qsvg`, `qsvgicon`, `qico`, `qjpeg`, and `qtbase_en.qm` / `qtbase_es.qm`) SHALL be preserved.

#### Scenario: Vendored audfprint Python files are bundled as datas without bytecode caches
- **GIVEN** `src/core/fingerprinter/audfprint/` containing required `.py` files and optionally `__pycache__`
- **WHEN** `asterismo.spec` builds the `datas` list
- **THEN** all `*.py` files under `src/core/fingerprinter/audfprint` SHALL be collected into destination `"src/core/fingerprinter/audfprint"`, and `__pycache__` / `.pyc` entries SHALL NOT be bundled.

#### Scenario: yt_dlp_ejs solver JavaScript assets are bundled as datas
- **GIVEN** an environment with `yt_dlp_ejs` installed
- **WHEN** `asterismo.spec` builds the `datas` list
- **THEN** `yt_dlp_ejs` solver JavaScript data files SHALL be collected into `datas` without bundling `__pycache__` or `.pyc` files.

#### Scenario: External binary collection filters case-insensitively by target operating system
- **GIVEN** a workspace where `bin/` contains local executables (such as `ffmpeg.exe`, `ffprobe.exe`, `fpcalc.exe`, `deno.exe`, `ffmpeg`, `ffprobe`, `fpcalc`, `deno`, or shared libraries)
- **WHEN** `asterismo.spec` is evaluated on Windows, Linux, or macOS
- **THEN** `binaries` SHALL remain empty so no local OS executables or shared libraries from `bin/` are collected into the PyInstaller bundle.

#### Scenario: UPX is disabled on EXE and COLLECT and third-party license notice is bundled
- **GIVEN** `asterismo.spec` evaluated under `sys.platform == "linux"` versus `"win32"` and `"darwin"` with `packaging/binaries.json` and optionally `packaging/THIRD_PARTY_LICENSES.txt` present in the spec root
- **WHEN** `asterismo.spec` is inspected via AST and executed with stubs
- **THEN** both `EXE(...)` and `COLLECT(...)` SHALL set `upx=False` on all platforms, SHALL set `strip=True` on `"linux"` and `strip=False` on `"win32"` and `"darwin"` (avoiding MSVC strip issues on Windows and Mach-O signature invalidation on macOS), `packaging/binaries.json` SHALL be included in `datas` targeting `"packaging"`, and `packaging/THIRD_PARTY_LICENSES.txt` SHALL NOT be included in `datas` or `binaries`.

### Requirement: Frozen-Safe Vendored audfprint Directory Resolution and Command Construction
A centralized `audfprint` runtime helper (`src/core/fingerprinter/audfprint_runtime.py`) SHALL resolve the vendored `audfprint` directory under `sys._MEIPASS` when frozen and construct frozen-safe CLI commands for both `FingerprintBuilderService` (single-part `new`, multi-part `extract` + `assemble`, and `merge`/`newmerge`) and `DependencyDoctorService`.

#### Scenario: Frozen runtime resolves audfprint directory inside _MEIPASS
- **GIVEN** a frozen runtime (`sys.frozen == True` with `sys._MEIPASS`)
- **WHEN** `resolve_audfprint_dir()` or `DependencyDoctorService()` resolves the default `audfprint` directory
- **THEN** it SHALL resolve `Path(sys._MEIPASS) / "src" / "core" / "fingerprinter" / "audfprint"`, and if those bundled files are absent, `DependencyDoctorService.check_audfprint()` SHALL report `DependencyState.MISSING`.

#### Scenario: Source mode preserves python script command construction and clean PYTHONPATH
- **GIVEN** a non-frozen source/dev runtime (`sys.frozen` absent or `False`)
- **WHEN** `build_audfprint_command(args, audfprint_dir=..., unbuffered=...)` or `FingerprintBuilderService.build_batch_subprocess()` constructs commands and env
- **THEN** it SHALL return `[sys.executable, str(audfprint_dir / "audfprint.py"), *args]` (with `"-u"` inserted after `sys.executable` when `unbuffered=True`), and `PYTHONPATH` SHALL omit any trailing `os.pathsep` when existing `PYTHONPATH` is empty.

#### Scenario: Frozen mode emits worker flag command for single-part, multi-part, merge, and doctor probes
- **GIVEN** a frozen runtime (`sys.frozen == True`) on Windows, Linux, or macOS
- **WHEN** `DependencyDoctorService.check_audfprint()` or `FingerprintBuilderService.build_batch_subprocess()` (single-part `new`, multi-part `>= 16` tracks `extract` + `assemble`, and `merge`/`newmerge`) builds subprocess commands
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

### Requirement: AppImage-Safe Writable Runtime Base Directory Resolution
`src/main.py` SHALL expose a `resolve_runtime_base_dir()` helper that resolves a writable runtime base directory: using `$XDG_DATA_HOME/Asterismo` (or `~/.local/share/Asterismo` when `XDG_DATA_HOME` is unset or empty) for frozen POSIX AppImage launches (`APPIMAGE` env var set), `Path(sys.executable).resolve().parent` for frozen Windows and non-AppImage POSIX portable launches, and the repository root for unfrozen source launches.

#### Scenario: Frozen Linux AppImage resolves writable XDG data directory
- **GIVEN** a frozen POSIX runtime (`sys.frozen == True`, `sys.platform != "win32"`) with `APPIMAGE` set to a non-empty path
- **WHEN** `resolve_runtime_base_dir()` runs with `XDG_DATA_HOME` set versus unset/empty
- **THEN** it SHALL return `(Path(XDG_DATA_HOME) / "Asterismo").resolve()` when `XDG_DATA_HOME` is non-empty, or `(Path.home() / ".local" / "share" / "Asterismo").resolve()` when unset/empty, never pointing inside the read-only AppImage mount.

#### Scenario: Frozen Windows and non-AppImage POSIX portable builds resolve executable directory
- **GIVEN** a frozen runtime (`sys.frozen == True`) on Windows (`sys.platform == "win32"`, regardless of `APPIMAGE`) or on Linux/macOS with `APPIMAGE` unset or empty (e.g., portable `.tar.gz`)
- **WHEN** `resolve_runtime_base_dir()` runs
- **THEN** it SHALL return `Path(sys.executable).resolve().parent`.

#### Scenario: Unfrozen source runtime resolves repository root even if APPIMAGE is set
- **GIVEN** an unfrozen development/source runtime (`sys.frozen` absent or `False`), even when `APPIMAGE` is present in the environment
- **WHEN** `resolve_runtime_base_dir()` runs
- **THEN** it SHALL return the repository root directory (`Path(__file__).resolve().parent.parent`).

#### Scenario: Explicit base_dir overrides automatic resolution
- **GIVEN** any runtime mode (frozen AppImage, frozen portable, or source)
- **WHEN** `_bootstrap_with_resources(base_dir=custom_dir)` or `bootstrap_application(base_dir=custom_dir)` is called with an explicit `base_dir`
- **THEN** it SHALL use `custom_dir` without calling automatic resolution.

### Requirement: Frozen Worker FFmpeg Decoding Parity on Linux
Frozen Linux `--audfprint-worker` subprocesses and in-process `audfprint` invocations SHALL decode audio using host or provisioned `ffmpeg` without dynamic-linker `LD_LIBRARY_PATH` contamination from PyInstaller's `_internal` directory.

#### Scenario: Simulated frozen Linux runtime decodes audio and produces non-zero hashes
- **GIVEN** a Linux environment with operational `ffmpeg` where `sys.frozen` is `True`, `LD_LIBRARY_PATH` points to a mock `_internal` directory, and `LD_LIBRARY_PATH_ORIG` holds the host value (or is unset)
- **WHEN** `audio_read.audio_read()` or `FingerprintBuilderService` ingests a valid audio file in-process or via subprocess
- **THEN** `ffmpeg` SHALL execute with the restored host `LD_LIBRARY_PATH` and produce non-zero waveform samples and landmark hashes.
