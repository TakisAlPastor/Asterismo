# Spec Delta

## MODIFIED Requirements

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
