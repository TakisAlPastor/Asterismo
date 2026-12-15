# external-binary-provisioning-and-release Specification

## Purpose

Defines the declarative pinned manifest, verified cross-platform binary provisioning CLI, repository binary hygiene, and automated GitHub Actions release workflow for self-contained Windows and Linux distributions bundling `ffmpeg`, `ffprobe`, and `fpcalc`.

## Requirements

### Requirement: Declarative Pinned Binary Manifest and Repository Hygiene
The repository SHALL declare pinned external binary sources for `win-x64` and `linux-x64` in `packaging/binaries.json` (version, URL, SHA-256 checksum, archive member paths, and license/source attribution for `ffmpeg`, `ffprobe`, and `fpcalc`) as metadata for on-demand user-initiated provisioning and local development, and SHALL NOT commit OS binaries under `bin/`, ignoring binary artifacts via `.gitignore` while retaining `bin/.gitkeep`.

#### Scenario: Manifest declares complete pinned entries for Windows and Linux x64
- **GIVEN** the repository manifest `packaging/binaries.json`
- **WHEN** the manifest is parsed and validated for `win-x64` and `linux-x64`
- **THEN** each platform SHALL declare `ffmpeg`, `ffprobe`, and `fpcalc` with non-empty version strings, HTTPS download URLs, 64-character lowercase hex SHA-256 digests, expected archive member paths, and license/source attribution metadata.

#### Scenario: Unsupported platform or malformed manifest fails fast
- **GIVEN** a manifest missing required fields (such as `sha256` or `url`) or an invocation targeting an unsupported platform/architecture (such as `macos-x64` before it is declared)
- **WHEN** the binary provisioner validates the manifest
- **THEN** it SHALL fail with a clear diagnostic error without creating or modifying files in `bin/`.

#### Scenario: Repository keeps bin directory clean of committed binaries
- **GIVEN** the repository `.gitignore` and tracked files under `bin/`
- **WHEN** repository hygiene is checked
- **THEN** `bin/fpcalc.exe` and other OS executables SHALL NOT be tracked in Git, `.gitignore` SHALL ignore `bin/*` while allowing `bin/.gitkeep`, and `bin/.gitkeep` SHALL exist.

### Requirement: Verified Cross-Platform Binary Provisioning and Smoke Verification CLI
A stdlib-only core provisioner (`src/core/process/binary_provisioner.py`) and thin CLI wrapper (`scripts/fetch_binaries.py`) SHALL download declared archives (all or selected components), verify SHA-256 digests before extraction, block zip-slip/tar traversal, support streaming progress and cooperative cancellation with staging cleanup, install targets atomically into `bin_dir` with POSIX `0o755`, and support `--verify` smoke checks without generating bundled release license files.

#### Scenario: Windows provisioning extracts verified executables without leftover staging files
- **GIVEN** a valid manifest and `win-x64` `.zip` archives matching their declared SHA-256 checksums
- **WHEN** `scripts/fetch_binaries.py --platform win-x64` or the core provisioner runs
- **THEN** it SHALL verify each archive's SHA-256, extract only `ffmpeg.exe`, `ffprobe.exe`, and `fpcalc.exe` into the target `bin_dir`, and leave no partial staging files behind.

#### Scenario: Linux provisioning extracts static executables with executable permissions
- **GIVEN** a valid manifest and `linux-x64` `.tar.xz` / `.tar.gz` archives matching their declared SHA-256 checksums
- **WHEN** `scripts/fetch_binaries.py --platform linux-x64` or the core provisioner runs
- **THEN** it SHALL verify each archive's SHA-256, extract only `ffmpeg`, `ffprobe`, and `fpcalc` into the target `bin_dir`, and set POSIX mode `0o755` (`os.X_OK`).

#### Scenario: Selective component provisioning downloads only requested archives
- **GIVEN** a valid manifest declaring separate `ffmpeg` and `fpcalc` archives
- **WHEN** the core provisioner is invoked with `components=["fpcalc"]`
- **THEN** it SHALL download, verify, and install only `fpcalc` without downloading the `ffmpeg` archive.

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
- **THEN** it SHALL execute `ffmpeg -version`, `ffmpeg -filters` (asserting `rubberband` is present), `ffprobe -version`, and `fpcalc -v`, succeeding with exit code `0` only if all checks pass and exiting non-zero if any binary or `rubberband` filter is missing or broken.

#### Scenario: Idempotent reuse and forced re-provisioning
- **GIVEN** valid binaries already present in `bin_dir`
- **WHEN** provisioning runs without `force` versus with `force=True`
- **THEN** without `force` it SHALL reuse existing non-empty binaries without redundant downloads, whereas with `force=True` it SHALL re-download and atomically replace fresh binaries from verified archives.

### Requirement: Automated Multi-Platform Self-Contained Release Workflow
`.github/workflows/release.yml` (triggered on `v*` tags and `workflow_dispatch`) SHALL build, smoke-test, and package lean Windows `.zip` (`windows-latest`) and Linux `.tar.gz` plus `.AppImage` (`ubuntu-22.04`) distributions bundling `packaging/binaries.json` without external OS binaries (`ffmpeg`, `ffprobe`, `fpcalc`) or `THIRD_PARTY_LICENSES.txt`, publishing artifacts and `SHA256SUMS.txt` on tag pushes with least-privilege permissions.

#### Scenario: Windows release job builds and smoke-tests portable zip
- **GIVEN** a `v*` tag push or manual `workflow_dispatch` trigger
- **WHEN** the Windows release job executes on `windows-latest`
- **THEN** it SHALL NOT invoke `scripts/fetch_binaries.py`, SHALL sync dependencies with `uv sync --frozen --group packaging`, build `asterismo.spec` via PyInstaller, verify `Asterismo.exe --audfprint-worker --version` and bundled `_internal/packaging/binaries.json`, assert `_internal/bin/ffmpeg.exe`, `_internal/bin/ffprobe.exe`, `_internal/bin/fpcalc.exe`, and `_internal/THIRD_PARTY_LICENSES.txt` are absent, and package `Asterismo-<version>-windows-x64-portable.zip`.

#### Scenario: Linux release job builds glibc-portable tar.gz and AppImage
- **GIVEN** a `v*` tag push or manual `workflow_dispatch` trigger
- **WHEN** the Linux release job executes on `ubuntu-22.04`
- **THEN** it SHALL NOT invoke `scripts/fetch_binaries.py` and SHALL NOT install `ffmpeg` or `chromaprint` via `apt-get`, SHALL sync `uv sync --frozen --group packaging`, build `asterismo.spec`, verify `Asterismo --audfprint-worker --version` and bundled `_internal/packaging/binaries.json`, assert `_internal/bin/ffmpeg`, `_internal/bin/ffprobe`, `_internal/bin/fpcalc`, and `_internal/THIRD_PARTY_LICENSES.txt` are absent, and produce both `Asterismo-<version>-linux-x86_64.tar.gz` and `Asterismo-<version>-x86_64.AppImage`.

#### Scenario: Tag push publishes GitHub Release with checksums while manual dispatch stays dry-run
- **GIVEN** completed Windows and Linux release build jobs
- **WHEN** the workflow was triggered by a `v*` tag push versus `workflow_dispatch`
- **THEN** on a `v*` tag push the publish job (scoped with `contents: write`, while build jobs keep `contents: read`) SHALL generate `SHA256SUMS.txt` and publish all release archives to a GitHub Release, whereas on `workflow_dispatch` it SHALL upload workflow artifacts without creating or modifying a GitHub Release.
