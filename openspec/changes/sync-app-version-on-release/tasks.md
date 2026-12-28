# Tasks

## 1. Release Validation Parity (TDD Vertical Slices)

- [x] 1.1 Write failing unit tests in `tests/unit/test_validate_release.py` for `load_app_version()` covering annotated assignment (`APP_VERSION: str = "0.2.1"`), plain assignment (`APP_VERSION = "0.2.1"`), missing file, invalid Python syntax, missing `APP_VERSION`, and non-string/blank values; then implement stdlib `ast`-based `load_app_version(constants_path: Path = DEFAULT_CONSTANTS_PATH) -> str` in `scripts/validate_release.py` (with explicit UTF-8 reading) and verify `uv run pytest tests/unit/test_validate_release.py` passes.
- [x] 1.2 Write failing unit tests in `tests/unit/test_validate_release.py` for `validate_release_ref(..., constants_path=...)` and `main(["--pyproject", ..., "--constants", ...])` covering matching versions (stable, prerelease, and `workflow_dispatch`) and divergent `APP_VERSION` failures on both tag pushes and `workflow_dispatch`; update existing `test_validate_release.py` fixtures to pass a matching `tmp_path` constants file; then wire `constants_path` / `--constants` parity enforcement into `scripts/validate_release.py` and verify `uv run pytest tests/unit/test_validate_release.py` passes.

## 2. Repository Version Sync & Release-Please Configuration

- [x] 2.1 Write a failing live repository parity test in `tests/unit/test_validate_release.py` asserting `load_pyproject_version() == load_app_version() == APP_VERSION`; then update `APP_VERSION` in `src/core/config/constants.py` from `"0.1.0"` to `"0.2.1"` with the `# x-release-please-version` inline marker and verify `uv run pytest tests/unit/test_validate_release.py` turns green.
- [x] 2.2 Add `{"type": "generic", "path": "src/core/config/constants.py"}` to `extra-files` in `release-please-config.json` and manually verify valid JSON syntax (`python -m json.tool release-please-config.json`) plus alignment with the `# x-release-please-version` marker.

## 3. End-to-End Verification

- [x] 3.1 Verify `scripts/validate_release.py` runs cleanly in stdlib-only mode (`uv run --no-project --python 3.12 python scripts/validate_release.py` with simulated `GITHUB_REF=refs/tags/v0.2.1`, `GITHUB_REF_NAME=v0.2.1`, `GITHUB_SHA=abcdef1234567890`) and run the full test suite (`uv run pytest`) to confirm zero regressions.
