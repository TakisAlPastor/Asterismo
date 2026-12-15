# Spec Delta

## MODIFIED Requirements

### Requirement: Complete Cross-Platform PyInstaller Specification
`asterismo.spec` SHALL bundle `scipy`, required runtime hidden imports (including `src.core.process.binary_provisioner`, `src.core.process.env_utils`, and `src.ui.strings`), vendored `audfprint/*.py` datas (excluding `__pycache__`), and `packaging/binaries.json` under `"packaging"`, SHALL NOT collect `bin/` OS binaries or `packaging/THIRD_PARTY_LICENSES.txt`, SHALL set `upx=False` on `EXE` and `COLLECT`, and SHALL keep `PySide6` unpruned.

#### Scenario: Scientific and third-party runtime packages are included while test tools remain excluded
- **GIVEN** the repository `asterismo.spec`
- **WHEN** its AST and configuration are inspected
- **THEN** `"scipy"` SHALL NOT be in `excludes`, no `PySide6` submodule SHALL be added to `excludes`, `hidden_imports` SHALL be deduplicated and include `scipy`, `scipy.signal`, `scipy.io.wavfile`, `joblib`, `docopt`, `psutil`, `yt_dlp`, `yt_dlp.networking.impersonate`, `curl_cffi`, `numpy._core`, `numpy._core.multiarray`, `PySide6`, `numpy`, `httpx`, `shazamio`, `sqlite3`, and all internal `src.*` modules (including `src.core.process.binary_provisioner`, `src.core.process.env_utils`, `src.ui.strings`, `src.core.fingerprinter.audfprint_runtime`, `src.core.harvester.url_utils`, `src.core.harvester.ytdlp_adapter`, `src.ui.components.log_console`, and `src.ui.workers.lifecycle`), and `"pytest"` SHALL remain in `excludes`.

#### Scenario: Vendored audfprint Python files are bundled as datas without bytecode caches
- **GIVEN** `src/core/fingerprinter/audfprint/` containing required `.py` files and optionally `__pycache__`
- **WHEN** `asterismo.spec` builds the `datas` list
- **THEN** all `*.py` files under `src/core/fingerprinter/audfprint` SHALL be collected into destination `"src/core/fingerprinter/audfprint"`, and `__pycache__` / `.pyc` entries SHALL NOT be bundled.

#### Scenario: External binary collection filters case-insensitively by target operating system
- **GIVEN** a workspace where `bin/` contains local executables (such as `ffmpeg.exe`, `ffprobe.exe`, `fpcalc.exe`, `ffmpeg`, `ffprobe`, `fpcalc`, or shared libraries)
- **WHEN** `asterismo.spec` is evaluated on Windows, Linux, or macOS
- **THEN** `binaries` SHALL remain empty so no local OS executables or shared libraries from `bin/` are collected into the PyInstaller bundle.

#### Scenario: UPX is disabled on EXE and COLLECT and third-party license notice is bundled
- **GIVEN** `asterismo.spec` with `packaging/binaries.json` and optionally `packaging/THIRD_PARTY_LICENSES.txt` present in the spec root
- **WHEN** `asterismo.spec` is inspected via AST and executed with stubs
- **THEN** both `EXE(...)` and `COLLECT(...)` SHALL set `upx=False`, `packaging/binaries.json` SHALL be included in `datas` targeting `"packaging"`, and `packaging/THIRD_PARTY_LICENSES.txt` SHALL NOT be included in `datas` or `binaries`.

## ADDED Requirements

### Requirement: Frozen Worker FFmpeg Decoding Parity on Linux
Frozen Linux `--audfprint-worker` subprocesses and in-process `audfprint` invocations SHALL decode audio using host or provisioned `ffmpeg` without dynamic-linker `LD_LIBRARY_PATH` contamination from PyInstaller's `_internal` directory.

#### Scenario: Simulated frozen Linux runtime decodes audio and produces non-zero hashes
- **GIVEN** a Linux environment with operational `ffmpeg` where `sys.frozen` is `True`, `LD_LIBRARY_PATH` points to a mock `_internal` directory, and `LD_LIBRARY_PATH_ORIG` holds the host value (or is unset)
- **WHEN** `audio_read.audio_read()` or `FingerprintBuilderService` ingests a valid audio file in-process or via subprocess
- **THEN** `ffmpeg` SHALL execute with the restored host `LD_LIBRARY_PATH` and produce non-zero waveform samples and landmark hashes.
