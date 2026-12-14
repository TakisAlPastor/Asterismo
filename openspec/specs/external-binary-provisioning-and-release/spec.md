# external-binary-provisioning-and-release Specification

## Purpose

Defines the declarative pinned manifest, verified cross-platform binary provisioning CLI, repository binary hygiene, and automated GitHub Actions release workflow for self-contained Windows and Linux distributions bundling `ffmpeg`, `ffprobe`, and `fpcalc`.

## Requirements

### Requirement: Declarative Pinned Binary Manifest and Repository Hygiene
The repository SHALL declare pinned external binary sources for `win-x64` and `linux-x64` in `packaging/binaries.json` (version, URL, SHA-256 checksum, archive member paths, and license/source attribution for `ffmpeg`, `ffprobe`, and `fpcalc`) and SHALL NOT commit OS binaries under `bin/`, ignoring binary artifacts via `.gitignore` while retaining `bin/.gitkeep`.

#### Scenario: Manifest declares complete pinned entries for Windows and Linux x64
- **GIVEN** the repository manifest `packaging/binaries.json`
- **WHEN** the manifest is parsed and validated for `win-x64` and `linux-x64`
- **THEN** each platform SHALL declare `ffmpeg`, `ffprobe`, and `fpcalc` with non-empty version strings, HTTPS download URLs, 64-character lowercase hex SHA-256 digests, expected archive member paths, and license/source attribution metadata.

#### Scenario: Unsupported platform or malformed manifest fails fast
- **GIVEN** a manifest missing required fields (such as `sha256` or `url`) or an invocation targeting an unsupported platform/architecture (such as `macos-x64` before it is declared)
- **WHEN** the binary provisioning CLI validates the manifest
- **THEN** it SHALL exit with a non-zero status and clear diagnostic message without creating or modifying files in `bin/`.

#### Scenario: Repository keeps bin directory clean of committed binaries
- **GIVEN** the repository `.gitignore` and tracked files under `bin/`
- **WHEN** repository hygiene is checked
- **THEN** `bin/fpcalc.exe` and other OS executables SHALL NOT be tracked in Git, `.gitignore` SHALL ignore `bin/*` while allowing `bin/.gitkeep`, and `bin/.gitkeep` SHALL exist.

### Requirement: Verified Cross-Platform Binary Provisioning and Smoke Verification CLI
A cross-platform CLI (`scripts/fetch_binaries.py`) SHALL download declared archives, verify SHA-256 digests before extraction, block zip-slip and tar path traversal, extract only declared target binaries atomically into `bin/` with POSIX `0o755` permissions, generate `THIRD_PARTY_LICENSES.txt`, and support `--verify` smoke checks including `ffmpeg` `rubberband` filter availability.

#### Scenario: Windows provisioning extracts verified executables without leftover staging files
- **GIVEN** a valid manifest and `win-x64` `.zip` archives matching their declared SHA-256 checksums
- **WHEN** `scripts/fetch_binaries.py --platform win-x64` runs
- **THEN** it SHALL verify each archive's SHA-256, extract only `ffmpeg.exe`, `ffprobe.exe`, and `fpcalc.exe` into `bin/`, write `packaging/THIRD_PARTY_LICENSES.txt`, and leave no partial staging files behind.

#### Scenario: Linux provisioning extracts static executables with executable permissions
- **GIVEN** a valid manifest and `linux-x64` `.tar.xz` / `.tar.gz` archives matching their declared SHA-256 checksums
- **WHEN** `scripts/fetch_binaries.py --platform linux-x64` runs
- **THEN** it SHALL verify each archive's SHA-256, extract only `ffmpeg`, `ffprobe`, and `fpcalc` into `bin/`, set POSIX mode `0o755` (`os.X_OK`), and write `packaging/THIRD_PARTY_LICENSES.txt`.

#### Scenario: Checksum mismatch aborts before extraction
- **GIVEN** a downloaded archive whose computed SHA-256 does not match `packaging/binaries.json`
- **WHEN** `scripts/fetch_binaries.py` verifies the archive
- **THEN** it SHALL abort with a non-zero exit code and SHA-256 mismatch error without extracting or overwriting any file in `bin/`.

#### Scenario: Path traversal entry in archive is rejected
- **GIVEN** a `.zip` or `.tar.*` archive containing a member with `..` traversal or an absolute path
- **WHEN** `scripts/fetch_binaries.py` inspects and extracts the archive
- **THEN** it SHALL reject the archive with a security error and non-zero exit code without writing outside the staging directory.

#### Scenario: Smoke verification validates versions and rubberband filter support
- **GIVEN** provisioned binaries in `bin/`
- **WHEN** `scripts/fetch_binaries.py --verify` runs
- **THEN** it SHALL execute `ffmpeg -version`, `ffmpeg -filters` (asserting `rubberband` is present), `ffprobe -version`, and `fpcalc -v`, succeeding with exit code `0` only if all checks pass and exiting non-zero if any binary or `rubberband` filter is missing or broken.

#### Scenario: Idempotent reuse and forced re-provisioning
- **GIVEN** valid binaries already present in `bin/`
- **WHEN** `scripts/fetch_binaries.py` runs without `--force` versus with `--force`
- **THEN** without `--force` it SHALL reuse existing verified binaries without redundant overwrites, whereas with `--force` it SHALL re-extract fresh binaries from verified archives.

### Requirement: Automated Multi-Platform Self-Contained Release Workflow
The repository SHALL provide `.github/workflows/release.yml` triggered on `v*` tag pushes and `workflow_dispatch` to build, smoke-test, and package self-contained Windows portable `.zip` (`windows-latest`) and Linux `.tar.gz` plus `.AppImage` (`ubuntu-22.04`) distributions, publishing artifacts and `SHA256SUMS.txt` on tag pushes with least-privilege permissions.

#### Scenario: Windows release job builds and smoke-tests portable zip
- **GIVEN** a `v*` tag push or manual `workflow_dispatch` trigger
- **WHEN** the Windows release job executes on `windows-latest`
- **THEN** it SHALL run `scripts/fetch_binaries.py --platform win-x64 --verify`, sync dependencies with `uv sync --frozen --group packaging`, build `asterismo.spec` via PyInstaller, verify `Asterismo.exe --audfprint-worker --version` and bundled `_internal/bin/{ffmpeg,ffprobe,fpcalc}.exe` plus `THIRD_PARTY_LICENSES.txt`, and package `Asterismo-<version>-windows-x64-portable.zip`.

#### Scenario: Linux release job builds glibc-portable tar.gz and AppImage
- **GIVEN** a `v*` tag push or manual `workflow_dispatch` trigger
- **WHEN** the Linux release job executes on `ubuntu-22.04`
- **THEN** it SHALL fetch static `linux-x64` binaries via `scripts/fetch_binaries.py --platform linux-x64 --verify` (without bundling `apt`-installed FFmpeg/fpcalc), sync `uv sync --frozen --group packaging`, build `asterismo.spec`, verify `Asterismo --audfprint-worker --version` and executable `_internal/bin/{ffmpeg,ffprobe,fpcalc}` plus `THIRD_PARTY_LICENSES.txt`, and produce both `Asterismo-<version>-linux-x86_64.tar.gz` and `Asterismo-<version>-x86_64.AppImage`.

#### Scenario: Tag push publishes GitHub Release with checksums while manual dispatch stays dry-run
- **GIVEN** completed Windows and Linux release build jobs
- **WHEN** the workflow was triggered by a `v*` tag push versus `workflow_dispatch`
- **THEN** on a `v*` tag push the publish job (scoped with `contents: write`, while build jobs keep `contents: read`) SHALL generate `SHA256SUMS.txt` and publish all release archives to a GitHub Release, whereas on `workflow_dispatch` it SHALL upload workflow artifacts without creating or modifying a GitHub Release.
