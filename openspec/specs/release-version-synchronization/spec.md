# release-version-synchronization Specification

## Purpose

Ensures the desktop application's displayed version (`APP_VERSION` in `src/core/config/constants.py`) stays automatically synchronized with `pyproject.toml` across every `release-please` release and prevents silent version drift through release-time and automated test validation.

## Requirements

### Requirement: Automated Release Version Synchronization
The repository SHALL keep `APP_VERSION` in `src/core/config/constants.py` synchronized with `[project].version` in `pyproject.toml` on every automated release managed by `release-please`, without requiring runtime filesystem reads or PyInstaller packaging changes across Windows, Linux, and macOS.

#### Scenario: Automated release PR bumps application version
- **GIVEN** `release-please-config.json` includes `src/core/config/constants.py` in `extra-files` as a `generic` updater
- **AND** `APP_VERSION` in `src/core/config/constants.py` is annotated with `# x-release-please-version`
- **WHEN** `release-please` prepares a release PR for a new version (for example `0.3.0`)
- **THEN** `pyproject.toml`, `uv.lock`, and `src/core/config/constants.py` are all updated to `0.3.0` in the same release PR
- **AND** the application displays `v0.3.0` in the window title and sidebar header both when running from source and when running as a frozen PyInstaller bundle on Windows, Linux, or macOS

#### Scenario: Repository baseline version parity
- **GIVEN** the current repository checkout on any supported OS (Windows, Linux, or macOS)
- **WHEN** the version declared in `pyproject.toml` `[project].version` is compared with `APP_VERSION` in `src/core/config/constants.py`
- **THEN** both values are identical non-empty version strings

### Requirement: Release Validation Enforces Application Version Parity
Release metadata validation (`scripts/validate_release.py`) SHALL verify that `APP_VERSION` in `src/core/config/constants.py` matches `[project].version` in `pyproject.toml` on both tag-triggered releases and non-tag `workflow_dispatch` runs, using only the Python standard library and explicit UTF-8 file decoding for cross-platform portability.

#### Scenario: Matching tag, pyproject.toml, and APP_VERSION succeeds
- **GIVEN** a SemVer tag `refs/tags/v0.2.1`
- **AND** `pyproject.toml` declares `version = "0.2.1"`
- **AND** `src/core/config/constants.py` declares `APP_VERSION: str = "0.2.1"`
- **WHEN** release validation runs
- **THEN** validation succeeds and emits `release_version=v0.2.1`, `is_prerelease=false`, `is_tag_release=true`

#### Scenario: Matching prerelease version in pyproject.toml and APP_VERSION succeeds
- **GIVEN** a prerelease SemVer tag `refs/tags/v0.2.0-beta.1`
- **AND** `pyproject.toml` declares `version = "0.2.0b1"` (or `"0.2.0-beta.1"`)
- **AND** `src/core/config/constants.py` declares the exact same `APP_VERSION` string as `pyproject.toml`
- **WHEN** release validation runs
- **THEN** validation succeeds and emits `release_version=v0.2.0-beta.1`, `is_prerelease=true`, `is_tag_release=true`

#### Scenario: Non-tag workflow_dispatch run validates version parity
- **GIVEN** a non-tag ref `refs/heads/main` with a valid commit SHA
- **AND** `pyproject.toml` and `src/core/config/constants.py` declare the same version
- **WHEN** release validation runs
- **THEN** validation succeeds and emits `release_version=dev-<short-sha>`, `is_prerelease=false`, `is_tag_release=false`

#### Scenario: Divergent APP_VERSION fails validation on tag push and workflow_dispatch
- **GIVEN** `pyproject.toml` declares `version = "0.2.1"`
- **AND** `src/core/config/constants.py` declares `APP_VERSION: str = "0.1.0"`
- **WHEN** release validation runs for either `refs/tags/v0.2.1` or `refs/heads/main`
- **THEN** validation fails with a `ReleaseValidationError` naming both version values and exits non-zero from the CLI

#### Scenario: Missing or malformed constants file or APP_VERSION fails validation
- **GIVEN** the constants file does not exist, has invalid Python syntax, omits `APP_VERSION`, or assigns `APP_VERSION` to a non-string or blank value
- **WHEN** release validation runs
- **THEN** validation fails with a descriptive `ReleaseValidationError` and exits non-zero from the CLI
