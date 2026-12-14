# Spec Delta

## ADDED Requirements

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

## MODIFIED Requirements

### Requirement: Complete Cross-Platform PyInstaller Specification
`asterismo.spec` SHALL bundle `scipy`, all required third-party and internal runtime hidden imports, vendored `src/core/fingerprinter/audfprint/*.py` data files (excluding `__pycache__`), `packaging/THIRD_PARTY_LICENSES.txt` when present, and platform-filtered binaries from `bin/`, disable UPX compression (`upx=False`) on both `EXE` and `COLLECT` to prevent antivirus false positives on bundled native binaries, and continue excluding test and dev-only packages.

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

#### Scenario: UPX is disabled on EXE and COLLECT and third-party license notice is bundled
- **GIVEN** `asterismo.spec` with `packaging/THIRD_PARTY_LICENSES.txt` present in the spec root
- **WHEN** `asterismo.spec` is inspected via AST and executed with stubs
- **THEN** both `EXE(...)` and `COLLECT(...)` SHALL set `upx=False`, and `packaging/THIRD_PARTY_LICENSES.txt` SHALL be included in `datas` targeting `"."` without polluting the `binaries` list.
