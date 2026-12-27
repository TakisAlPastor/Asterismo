# Spec Delta

## MODIFIED Requirements

### Requirement: Complete Cross-Platform PyInstaller Specification
`asterismo.spec` SHALL bundle `scipy`, required runtime hidden imports (including `yt_dlp_ejs`, `yt_dlp_ejs.yt.solver`, and `src.core.process.js_runtime`), `yt_dlp_ejs` JS solver datas, vendored `audfprint/*.py` datas (excluding `__pycache__`), and `packaging/binaries.json`, SHALL exclude `bin/` OS binaries and `THIRD_PARTY_LICENSES.txt`, SHALL set `upx=False`, and SHALL keep `PySide6` unpruned.

#### Scenario: Scientific and third-party runtime packages are included while test tools remain excluded
- **GIVEN** the repository `asterismo.spec`
- **WHEN** its AST and configuration are inspected
- **THEN** `"scipy"` SHALL NOT be in `excludes`, no `PySide6` submodule SHALL be added to `excludes`, `hidden_imports` SHALL be deduplicated and include `scipy`, `scipy.signal`, `scipy.io.wavfile`, `joblib`, `docopt`, `psutil`, `yt_dlp`, `yt_dlp.networking.impersonate`, `yt_dlp_ejs`, `yt_dlp_ejs.yt.solver`, `curl_cffi`, `numpy._core`, `numpy._core.multiarray`, `PySide6`, `numpy`, `httpx`, `shazamio`, `sqlite3`, and all internal `src.*` modules (including `src.core.process.js_runtime`, `src.core.process.binary_provisioner`, `src.core.process.env_utils`, `src.ui.strings`, `src.core.fingerprinter.audfprint_runtime`, `src.core.harvester.url_utils`, `src.core.harvester.ytdlp_adapter`, `src.ui.components.log_console`, and `src.ui.workers.lifecycle`), and `"pytest"` SHALL remain in `excludes`.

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
- **GIVEN** `asterismo.spec` with `packaging/binaries.json` and optionally `packaging/THIRD_PARTY_LICENSES.txt` present in the spec root
- **WHEN** `asterismo.spec` is inspected via AST and executed with stubs
- **THEN** both `EXE(...)` and `COLLECT(...)` SHALL set `upx=False`, `packaging/binaries.json` SHALL be included in `datas` targeting `"packaging"`, and `packaging/THIRD_PARTY_LICENSES.txt` SHALL NOT be included in `datas` or `binaries`.
