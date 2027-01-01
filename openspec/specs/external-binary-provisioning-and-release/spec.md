# external-binary-provisioning-and-release Specification

## Purpose

Defines the declarative pinned manifest, verified cross-platform binary provisioning CLI, repository binary hygiene, and automated GitHub Actions release workflow for self-contained Windows and Linux distributions bundling `ffmpeg`, `ffprobe`, and `fpcalc`.

## Requirements

### Requirement: Declarative Pinned Binary Manifest and Repository Hygiene
The repository SHALL declare pinned external binary sources for `win-x64` and `linux-x64` in `packaging/binaries.json` (version, URL, SHA-256 checksum, archive member paths, and license/source attribution for `ffmpeg`, `ffprobe`, `fpcalc`, and `deno`) as metadata for on-demand user-initiated provisioning and local development, and SHALL NOT commit OS binaries under `bin/`, ignoring binary artifacts via `.gitignore` while retaining `bin/.gitkeep`.

#### Scenario: Manifest declares complete pinned entries for Windows and Linux x64
- **GIVEN** the repository manifest `packaging/binaries.json`
- **WHEN** the manifest is parsed and validated for `win-x64` and `linux-x64`
- **THEN** each platform SHALL declare `ffmpeg`, `ffprobe`, `fpcalc`, and `deno` (`deno.exe` on `win-x64`, `deno` on `linux-x64`) with non-empty version strings, HTTPS download URLs, 64-character lowercase hex SHA-256 digests, expected archive member paths, and license/source attribution metadata.

#### Scenario: Unsupported platform or malformed manifest fails fast
- **GIVEN** a manifest missing required fields (such as `sha256` or `url`) or an invocation targeting an unsupported platform/architecture (such as `macos-x64` before it is declared)
- **WHEN** the binary provisioner validates the manifest
- **THEN** it SHALL fail with a clear diagnostic error without creating or modifying files in `bin/`.

#### Scenario: Repository keeps bin directory clean of committed binaries
- **GIVEN** the repository `.gitignore` and tracked files under `bin/`
- **WHEN** repository hygiene is checked
- **THEN** `bin/fpcalc.exe`, `bin/deno`, `bin/deno.exe`, and other OS executables SHALL NOT be tracked in Git, `.gitignore` SHALL ignore `bin/*` while allowing `bin/.gitkeep`, and `bin/.gitkeep` SHALL exist.

### Requirement: Verified Cross-Platform Binary Provisioning and Smoke Verification CLI
A stdlib-only provisioner (`src/core/process/binary_provisioner.py`) and CLI (`scripts/fetch_binaries.py`) SHALL download declared archives (all or selected), verify SHA-256 before extraction, block archive traversal, support progress and cooperative cancellation, install atomically with POSIX `0o755`, and run `--verify` smoke checks (including `deno --version`) without bundling release licenses.

#### Scenario: Windows provisioning extracts verified executables without leftover staging files
- **GIVEN** a valid manifest and `win-x64` `.zip` archives matching their declared SHA-256 checksums
- **WHEN** `scripts/fetch_binaries.py --platform win-x64` or the core provisioner runs
- **THEN** it SHALL verify each archive's SHA-256, extract only `ffmpeg.exe`, `ffprobe.exe`, `fpcalc.exe`, and `deno.exe` into the target `bin_dir`, and leave no partial staging files behind.

#### Scenario: Linux provisioning extracts static executables with executable permissions
- **GIVEN** a valid manifest and `linux-x64` `.tar.xz` / `.tar.gz` / `.zip` archives matching their declared SHA-256 checksums
- **WHEN** `scripts/fetch_binaries.py --platform linux-x64` or the core provisioner runs
- **THEN** it SHALL verify each archive's SHA-256, extract only `ffmpeg`, `ffprobe`, `fpcalc`, and `deno` into the target `bin_dir`, and set POSIX mode `0o755` (`os.X_OK`).

#### Scenario: Selective component provisioning downloads only requested archives
- **GIVEN** a valid manifest declaring separate `ffmpeg`, `fpcalc`, and `deno` archives
- **WHEN** the core provisioner is invoked with `components=["fpcalc"]` or `components=["deno"]`
- **THEN** it SHALL download, verify, and install only the requested component without downloading unselected archives.

#### Scenario: Cooperative cancellation aborts download cleanly without modifying bin_dir
- **GIVEN** an active streaming download with a `threading.Event` cancel token
- **WHEN** the cancel token is set mid-download
- **THEN** the provisioner SHALL abort promptly, remove temporary staging directories, and leave existing files in `bin_dir` untouched.

#### Scenario: Checksum mismatch aborts before extraction
- **GIVEN** a downloaded archive whose computed SHA-256 does not match `packaging/binaries.json`
- **WHEN** the provisioner verifies the archive
- **THEN** it SHALL abort with a SHA-256 mismatch error (and non-zero CLI exit code) without extracting or overwriting any file in `bin_dir`.

#### Scenario: Path traversal entry in archive is rejected
- **GIVEN** a `.zip` or `.tar.*` archive containing a member with `..` traversal or an absolute path
- **WHEN** the provisioner inspects and extracts the archive
- **THEN** it SHALL reject the archive with a security error (and non-zero CLI exit code) without writing outside the staging directory.

#### Scenario: Smoke verification validates versions and rubberband filter support
- **GIVEN** provisioned binaries in `bin/`
- **WHEN** `scripts/fetch_binaries.py --verify` runs
- **THEN** it SHALL execute `ffmpeg -version`, `ffmpeg -filters` (asserting `rubberband` is present), `ffprobe -version`, `fpcalc -v`, and `deno --version`, succeeding with exit code `0` only if all checks pass and exiting non-zero if any binary or `rubberband` filter is missing or broken.

#### Scenario: Idempotent reuse and forced re-provisioning
- **GIVEN** valid binaries already present in `bin_dir`
- **WHEN** provisioning runs without `force` versus with `force=True`
- **THEN** without `force` it SHALL reuse existing non-empty binaries without redundant downloads, whereas with `force=True` it SHALL re-download and atomically replace fresh binaries from verified archives.

### Requirement: Automated Multi-Platform Self-Contained Release Workflow
`.github/workflows/release.yml` (triggered on `v*` tags and `workflow_dispatch`) SHALL build, smoke-test, and package lean Windows `.zip` (`7z a -tzip -mx=9`) and Linux `.tar.xz` (`xz -T0 -6`) plus `.AppImage` (`--comp zstd`) distributions bundling `packaging/binaries.json` without `scipy`, pruned Qt6 libraries, external OS binaries, or `THIRD_PARTY_LICENSES.txt`, publishing artifacts and `SHA256SUMS.txt` on tag pushes with least-privilege permissions.

#### Scenario: Windows release job builds and smoke-tests portable zip
- **GIVEN** a `v*` tag push or manual `workflow_dispatch` trigger
- **WHEN** the Windows release job executes on `windows-latest`
- **THEN** it SHALL NOT invoke `scripts/fetch_binaries.py`, SHALL sync dependencies with `uv sync --frozen --group packaging`, build `asterismo.spec` via PyInstaller, verify `Asterismo.exe --audfprint-worker --version` succeeds without `scipy`, verify bundled `_internal/packaging/binaries.json`, `_internal/yt_dlp_ejs` solver `.js` assets, and required Qt6 plugins (`qwindows.dll`, `qsvg.dll`, `qsvgicon.dll`), assert `_internal/scipy`, pruned Qt6 DLLs (`Qt6Qml*`, `Qt6Quick*`, `Qt6Pdf*`, `Qt6VirtualKeyboard*`, `Qt6Network*`, `Qt6WebEngine*`, `Qt6EglFS*`, `Qt6Lottie*`), `_internal/bin/{ffmpeg,ffprobe,fpcalc,deno}.exe`, and `_internal/THIRD_PARTY_LICENSES.txt` are absent, and package `Asterismo-<version>-windows-x64-portable.zip` (preserving top-level `Asterismo/` folder structure) using `7z a -tzip -mx=9`.

#### Scenario: Linux release job builds glibc-portable tar.gz and AppImage
- **GIVEN** a `v*` tag push or manual `workflow_dispatch` trigger
- **WHEN** the Linux release job executes on `ubuntu-22.04`
- **THEN** it SHALL NOT invoke `scripts/fetch_binaries.py` and SHALL NOT install `ffmpeg`, `chromaprint`, or `deno` via `apt-get`, SHALL install required Qt XCB/Wayland/OpenGL runtime libraries (including `libwayland-client0`, `libwayland-cursor0`, and `libxkbcommon-x11-0`), SHALL sync `uv sync --frozen --group packaging`, build `asterismo.spec`, verify `Asterismo --audfprint-worker --version` succeeds without `scipy`, verify bundled `_internal/packaging/binaries.json`, `_internal/yt_dlp_ejs` solver `.js` assets, and required Qt6 plugins (`libqxcb.so`, `libqwayland.so`, `libqoffscreen.so`, `libqsvg.so`, `libqsvgicon.so`, `libqt-plugin-wayland-egl.so`), assert `_internal/scipy`, pruned Qt6 shared libraries (`libQt6Qml*`, `libQt6Quick*`, `libQt6Pdf*`, `libQt6VirtualKeyboard*`, `libQt6Network*`, `libQt6WebEngine*`, `libQt6EglFS*`, `libQt6Lottie*`), `_internal/bin/{ffmpeg,ffprobe,fpcalc,deno}`, and `_internal/THIRD_PARTY_LICENSES.txt` are absent, verify via `ldd` against `_internal` (including `_internal/PySide6`, `_internal/PySide6/Qt/lib`, and `_internal/shiboken6`) that core PySide6 modules and retained Qt plugins (including `libqt-plugin-wayland-egl.so`) have zero `"not found"` shared library dependencies, and produce both `Asterismo-<version>-linux-x86_64.tar.xz` (via `xz -T0 -6`) and `Asterismo-<version>-x86_64.AppImage` (via `appimagetool --comp zstd`).

#### Scenario: Tag push publishes GitHub Release with checksums while manual dispatch stays dry-run
- **GIVEN** completed Windows and Linux release build jobs
- **WHEN** the workflow was triggered by a `v*` tag push versus `workflow_dispatch`
- **THEN** on a `v*` tag push the publish job (scoped with `contents: write`, while build jobs keep `contents: read`) SHALL generate `SHA256SUMS.txt` and publish all release archives (`.zip`, `.tar.xz`, `.AppImage`) to a GitHub Release, whereas on `workflow_dispatch` it SHALL upload workflow artifacts without creating or modifying a GitHub Release.
