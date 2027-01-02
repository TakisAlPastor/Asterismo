# reproducible-dev-and-ci-baseline Specification

## Purpose

Defines the reproducible Python dependency baseline (`pyproject.toml` and universal `uv.lock`), automated cross-platform GitHub Actions CI, portable test suite behavior across Windows, Linux, and macOS, strict UI test doubles, and baseline packaging spec checks.

## Requirements

### Requirement: Declarative Project Metadata and Dependency Groups
The repository root SHALL provide a `pyproject.toml` file declaring Python `>=3.12` compatibility, lean runtime dependencies using `PySide6-Essentials>=6.8.0` and omitting `scipy` (matched by `REQUIRED_PYTHON_PACKAGES` in `src/core/config/constants.py`), separate `dev` and `packaging` dependency groups, and default pytest discovery settings.

#### Scenario: Clean environment installs runtime and test dependencies reproducibly
- **GIVEN** a clean Python `>=3.12` environment with `pyproject.toml` and the committed lockfile
- **WHEN** dependencies are synced in frozen mode with the `dev` group enabled
- **THEN** `PySide6-Essentials` and all runtime/test dependencies SHALL install cleanly without `scipy`, `PySide6-Addons`, `PySide6-WebEngine`, or `PySide6-Pdf` and without modifying the lockfile, `DependencyDoctorService.check_python_packages()` SHALL pass without `scipy`, and `pytest` SHALL discover tests under `tests/` without extra CLI path flags.

#### Scenario: Packaging dependencies remain isolated from default installs
- **GIVEN** `pyproject.toml` with separate `dev` and `packaging` dependency groups
- **WHEN** only runtime and `dev` dependencies are synced
- **THEN** packaging-only tools such as PyInstaller SHALL NOT be installed unless the `packaging` group is explicitly requested.

#### Scenario: Unsupported Python version is rejected
- **GIVEN** an environment running Python `< 3.12`
- **WHEN** dependency resolution or installation evaluates `pyproject.toml`
- **THEN** the installer SHALL reject the environment based on the `requires-python = ">=3.12"` constraint.

### Requirement: Universal Cross-Platform Lockfile
The repository SHALL commit a universal `uv.lock` file resolving runtime, `dev`, and `packaging` dependencies across Windows, Linux, and macOS, preserving conditional environment markers and failing frozen sync on drift.

#### Scenario: Frozen sync succeeds across Windows, Linux, and macOS
- **GIVEN** a clean runner on Windows, Linux, or macOS with Python `>=3.12`
- **WHEN** frozen dependency sync runs against `pyproject.toml` and `uv.lock`
- **THEN** dependency resolution SHALL succeed identically across operating systems without re-locking or failing on OS-specific markers.

#### Scenario: Lockfile drift fails frozen verification
- **GIVEN** `pyproject.toml` declares a dependency specifier incompatible with `uv.lock`
- **WHEN** frozen sync or lockfile verification runs in CI or locally
- **THEN** the command SHALL exit with a non-zero status before executing the test suite.

#### Scenario: Python 3.13+ conditional dependency marker is preserved
- **GIVEN** `pyproject.toml` and `uv.lock` evaluated on Python 3.12 versus Python 3.13+
- **WHEN** environment markers are resolved
- **THEN** `audioop-lts` SHALL only be activated on Python `>=3.13` and SHALL be skipped on Python 3.12.

### Requirement: Cross-Platform Automated CI Verification
The repository SHALL provide a GitHub Actions workflow (`.github/workflows/ci.yml`) with least-privilege `contents: read` permissions that runs the full `pytest` suite on `ubuntu-latest` (headless Qt) and `windows-latest` using frozen lockfile sync and available FFmpeg/FFprobe binaries.

#### Scenario: Push, pull request, or manual dispatch triggers Linux and Windows matrix jobs
- **GIVEN** a push to `main`, a pull request targeting `main`, or a manual `workflow_dispatch` trigger
- **WHEN** `.github/workflows/ci.yml` executes on GitHub Actions
- **THEN** both `ubuntu-latest` (configured with `QT_QPA_PLATFORM=offscreen`, required EGL/GL/XCB Qt runtime libraries, and FFmpeg) and `windows-latest` (with FFmpeg) SHALL run frozen dependency sync and execute the full `pytest` suite.

#### Scenario: Test failure or stale lockfile fails CI
- **GIVEN** any failing unit or integration test or a `pyproject.toml`/`uv.lock` mismatch on either Linux or Windows
- **WHEN** `.github/workflows/ci.yml` runs
- **THEN** the failing OS job SHALL exit non-zero and mark the CI check as failed.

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
UI-layer tests SHALL focus on critical behavioral seams using strict interface-checked test doubles (`create_autospec` or concrete instances) while excluding purely visual/presentation assertions, and packaging spec tests SHALL validate executed cross-platform `datas`/`binaries` collection, Qt6 TOC pruning, and platform-specific `strip`/`upx` invariants for `asterismo.spec`.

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
- **WHEN** packaging spec unit tests inspect its configuration
- **THEN** they SHALL verify that the `Analysis` entry script resolves to `src/main.py`, all `src.*` entries in `hidden_imports` are deduplicated and resolve to existing modules or packages, `"scipy"` and unused `PySide6.*` modules are in `excludes`, explicit `PySide6.{QtCore,QtGui,QtWidgets,QtSvg}` and `shiboken6` plus core runtime packages (`numpy`, `joblib`, `docopt`, `psutil`, `httpx`, `shazamio`, `yt_dlp`, `yt_dlp_ejs`, `curl_cffi`, `sqlite3`) are included, `pytest` is in `excludes`, and `PYZ`, `EXE` (`console=False`, `name="Asterismo"`), and `COLLECT` targets are present.

#### Scenario: Packaging spec execution tests verify vendored audfprint bundling and OS-specific binary filtering
- **GIVEN** `asterismo.spec` executed with stub `Analysis`/`PYZ`/`EXE`/`COLLECT` globals (enforcing PyInstaller's 3-tuple `(dest, src, typecode)` TOC contract) against temporary `SPECPATH` fixtures containing `src/core/fingerprinter/audfprint/` (with `.py` files and `__pycache__`), `packaging/binaries.json`, `packaging/THIRD_PARTY_LICENSES.txt`, and synthetic Windows (`PySide6/...`) and POSIX (`PySide6/Qt/...`) Qt6 binary/data TOC entries
- **WHEN** packaging spec unit tests run simulating `win32`, `linux`, and `darwin` platforms
- **THEN** they SHALL verify that vendored `audfprint` `.py` files and `packaging/binaries.json` are bundled without `__pycache__` or `THIRD_PARTY_LICENSES.txt`, `binaries` remains empty, pruned Qt6 plugins/libs/translations are filtered out while required desktop/CI/IME/SVG plugins and `qtbase_{en,es}.qm` are retained, `strip` is `True` on `linux` and `False` on `win32` and `darwin`, and `upx` is `False` everywhere.
