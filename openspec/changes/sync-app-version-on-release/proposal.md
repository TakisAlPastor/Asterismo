# Proposal

## Why

The application version displayed in the window title and sidebar header (`APP_VERSION` in `src/core/config/constants.py`) is still hardcoded at `0.1.0`, while automated releases via `release-please` have already advanced `pyproject.toml`, `.release-please-manifest.json`, and `uv.lock` to `0.2.1`. Users running packaged releases see an outdated version string because `APP_VERSION` is neither updated by `release-please` nor checked by `scripts/validate_release.py`.

## What Changes

- Update `APP_VERSION` in `src/core/config/constants.py` to match the current release version (`0.2.1`) and annotate it with `# x-release-please-version`.
- Register `src/core/config/constants.py` as a `generic` extra file in `release-please-config.json` so every automated release PR updates `APP_VERSION` alongside `pyproject.toml` and `uv.lock`.
- Extend `scripts/validate_release.py` to parse `APP_VERSION` from `src/core/config/constants.py` using stdlib `ast` and fail release validation if it diverges from `pyproject.toml` `[project].version` (on both tag pushes and `workflow_dispatch` runs).
- Add unit tests in `tests/unit/test_validate_release.py` covering `APP_VERSION` extraction, mismatch errors, missing/malformed constants, and live repository parity between `pyproject.toml` and `src/core/config/constants.py`.

## Capabilities

### New Capabilities
- `release-version-synchronization`: Automated release version synchronization for `APP_VERSION` via `release-please` and release-time / CI parity enforcement between `pyproject.toml`, `src/core/config/constants.py`, and release tags.

### Modified Capabilities

## Non-Goals

- Injecting dynamic commit SHAs (e.g., `dev-<sha>`) into the desktop UI during manual `workflow_dispatch` builds.
- Changing `pyproject.toml` `[tool.uv] package = false`, adding a Python build backend, or bundling `pyproject.toml` into PyInstaller `datas`.
- Modifying `src/ui/main_window.py` version rendering or adding an About dialog.

## Key Risks

- **Marker drift**: If someone removes `# x-release-please-version` from `src/core/config/constants.py`, `release-please` will stop bumping `APP_VERSION`. Mitigated by the parity check in `scripts/validate_release.py` and the repository parity unit test, which immediately fail CI/release on any version divergence.
- **Prerelease format differences**: `pyproject.toml` may use PEP 440 prerelease notation (e.g., `0.2.0b1`) while SemVer tags use `v0.2.0-beta.1`. Enforcing exact parity between `APP_VERSION` and `pyproject.toml` keeps both files consistent without duplicating prerelease normalization rules.

## Impact

- Affected files: `src/core/config/constants.py`, `release-please-config.json`, `scripts/validate_release.py`, `tests/unit/test_validate_release.py`.
- No changes to PyInstaller packaging (`asterismo.spec`), `.github/workflows/release.yml`, UI layout, or runtime dependencies.
