# Spec Delta

## MODIFIED Requirements

### Requirement: Cross-Platform Portable Unit Tests and External-Binary Skip Guards
Unit tests SHALL run portably across Windows, Linux, and macOS without Windows-only filesystem paths, NTFS POSIX execute-bit assumptions, unpatched Windows-only `subprocess` attributes, or locale-dependent child Python encoding failures, and external-binary integration tests SHALL skip cleanly when FFmpeg or FFprobe is unavailable.

#### Scenario: Binary lookup unit tests pass on POSIX and Windows
- **GIVEN** temporary executable files created with platform-appropriate filenames and POSIX executable permissions
- **WHEN** binary discovery priority and `PATH` fallback unit tests execute on Linux, macOS, or Windows
- **THEN** both tests SHALL resolve the expected temporary executable without referencing hardcoded Windows paths such as `C:\Windows\System32`.

#### Scenario: Simulated POSIX execute-bit tests mock the full OS boundary on Windows while POSIX runs real permissions
- **GIVEN** unit tests exercising POSIX non-executable rejection in `BinaryLocator` or POSIX binary filtering in `asterismo.spec`
- **WHEN** those tests execute on Windows (where NTFS ignores POSIX `chmod` execute bits and `os.access(..., os.X_OK)` returns `True` for any regular file)
- **THEN** simulated POSIX tests SHALL simulate the `os.access` boundary consistently alongside `sys.platform` rather than relying on NTFS `chmod`, while POSIX hosts (Linux and macOS) SHALL also verify real filesystem `chmod(0o644)`/`chmod(0o755)` behavior against real `os.access`.

#### Scenario: SilentProcessRunner forces UTF-8 for child Python processes across platforms
- **GIVEN** `SilentProcessRunner` spawning a child Python process on Windows, Linux, or macOS (even when the host environment uses a non-UTF-8 locale or codepage such as `cp1252`)
- **WHEN** the child process receives Unicode arguments and writes Unicode text to `stdout` or `stderr`
- **THEN** `SilentProcessRunner` SHALL inject `PYTHONUTF8="1"` and `PYTHONIOENCODING="utf-8"` into the subprocess environment before applying explicit caller `env` overrides, so Unicode I/O succeeds with exit code `0` while explicit caller overrides remain honored.

#### Scenario: Win32 stealth-flag subprocess test runs on POSIX hosts
- **GIVEN** a Linux or macOS host where Windows-only `subprocess.STARTUPINFO` and `STARTF_USESHOWWINDOW` attributes do not exist
- **WHEN** the Win32 stealth-flag unit test simulates `sys.platform == "win32"`
- **THEN** the test SHALL supply portable mock Win32 attributes and verify stealth flags without raising `AttributeError`.

#### Scenario: FFmpeg-dependent integration tests skip cleanly when binaries are absent
- **GIVEN** a local environment where `ffmpeg` or `ffprobe` is absent from local `bin/` and system `PATH`
- **WHEN** integration tests that require audio splitting or `audfprint` FFmpeg decoding execute
- **THEN** those tests SHALL report `SKIPPED` with an explicit missing-binary reason instead of failing with `FileNotFoundError` or subprocess errors.

#### Scenario: FFmpeg-dependent integration tests execute normally when binaries are present
- **GIVEN** an environment with `ffmpeg` and `ffprobe` installed (such as CI or a configured developer workstation)
- **WHEN** the same integration tests execute
- **THEN** they SHALL run to completion and pass without skipping.

### Requirement: Strict Interface-Checked UI Test Doubles and Cross-Platform Packaging Spec Validation
UI-layer tests SHALL focus on critical behavioral seams using strict interface-checked test doubles (`create_autospec` or concrete instances) while excluding purely visual/presentation assertions, and packaging spec tests SHALL validate both AST invariants and executed cross-platform `datas`/`binaries` collection for `asterismo.spec`.

#### Scenario: UI-layer tests target critical behavioral seams instead of visual presentation
- **GIVEN** the automated test suite covering `src/ui/` and integration vertical slices
- **WHEN** UI-layer tests are authored or maintained
- **THEN** they SHALL verify critical behavioral seams (`QThread` lifecycle and bounded shutdown, worker signal/cancellation/teardown contracts, shared runner/locator propagation, scan/quota guards, cross-view wiring, and end-to-end persistence/pipeline flows) and SHALL NOT assert purely visual presentation details such as QSS hex color tokens, exact localized button labels, or private table/card layout indices.

#### Scenario: Misspelled collaborator attribute fails immediately under strict autospec
- **GIVEN** a scanner view unit test mocking a cloud recognition adapter via `create_autospec`
- **WHEN** test setup or production code accesses a non-existent attribute such as `quota_exhausted` instead of `is_quota_exhausted`
- **THEN** Python SHALL raise `AttributeError` immediately rather than silently creating a mock attribute.

#### Scenario: Packaging spec AST validation checks structural and runtime invariants
- **GIVEN** the repository's `asterismo.spec` file
- **WHEN** packaging spec unit tests parse the spec AST
- **THEN** they SHALL verify that the `Analysis` entry script resolves to `src/main.py`, all `src.*` entries in `hidden_imports` are deduplicated and resolve to existing modules or packages, core runtime packages (`PySide6`, `numpy`, `scipy`, `joblib`, `docopt`, `psutil`, `httpx`, `shazamio`, `yt_dlp`, `curl_cffi`, `sqlite3`) are included and not in `excludes`, `pytest` is in `excludes`, and `PYZ`, `EXE` (`console=False`, `name="Asterismo"`), and `COLLECT` targets are present, without asserting arbitrary internal module count thresholds.

#### Scenario: Packaging spec execution tests verify vendored audfprint bundling and OS-specific binary filtering
- **GIVEN** `asterismo.spec` executed with stub `Analysis`/`PYZ`/`EXE`/`COLLECT` globals against temporary `SPECPATH` fixtures containing `src/core/fingerprinter/audfprint/` (with `.py` files and `__pycache__`) and `bin/` (with Windows `.exe`/`.DLL`, POSIX executables, and versioned `libfoo.so.1.2`/`.dylib` files)
- **WHEN** packaging spec unit tests run simulating both `win32` and POSIX platforms on either Linux or Windows runners
- **THEN** they SHALL verify that vendored `audfprint` `.py` files are bundled into `datas` without `__pycache__`, Windows collects `.exe`/`.dll` case-insensitively, and POSIX excludes `.exe`/`.dll`/`.bat`/`.cmd` and non-executable files (such as `README.txt`) while collecting executable tools and `.so*`/`.dylib` libraries.
