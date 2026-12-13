# Proposal

## Why

The repository lacks `pyproject.toml`, a reproducible lockfile, and CI (`.github/workflows/`), leaving `pytest` unexecuted across operating systems and allowing two confirmed defects—`ScannerView` reading `quota_exhausted` instead of `AudioTagAdapter.is_quota_exhausted`, and `DependencyDoctorService.check_audfprint()` ignoring non-zero `returncode`—plus POSIX-failing unit tests and weak mock/packaging assertions to pass undetected.

## What Changes

- Add `pyproject.toml` (separating runtime, dev/test, and packaging dependencies) with a reproducible lockfile and a GitHub Actions CI workflow running `pytest` on Linux (headless Qt) and Windows.
- Fix `ScannerView` to read `AudioTagAdapter.is_quota_exhausted` so the AudioTag quota circuit-breaker badge and disablement activate properly.
- Fix `DependencyDoctorService.check_audfprint()` to inspect `result.returncode` and report `DependencyState.BROKEN` on failed probes.
- Fix POSIX test portability in `test_dependency_doctor.py` and `test_silent_runner.py`, add FFmpeg availability skip guards on external-binary tests, replace un-specced `MagicMock`s in `test_scanner_view.py` with `create_autospec`, and strengthen `test_packaging_spec.py` checks.

## Capabilities

### New Capabilities
- `reproducible-dev-and-ci-baseline`: Standard `pyproject.toml`, lockfile, cross-platform GitHub Actions CI, and portable/specced test suite guards.
- `engine-quota-and-doctor-diagnostics`: Accurate AudioTag quota circuit-breaker UI state and reliable `audfprint` probe exit-code diagnostics.

### Modified Capabilities
<!-- None — openspec/specs/ has no existing capability specs. -->

## Non-Goals

- Backfilling full M3/M4 end-to-end matching integration suites or enforcing strict coverage thresholds.
- Fixing PyInstaller bundle configuration or POSIX `BinaryLocator` behavior (covered by `fix-crossplatform-packaging-and-lifecycle`).
- Removing legacy dependencies (`docopt`, `audioop-lts`) unless safely verified without breaking `audfprint`.
- Introducing a centralized UI i18n layer.

## Key Risks

- **Headless PySide6 CI failures on Linux**: Qt widgets may abort without `QT_QPA_PLATFORM=offscreen` and required `libEGL`/`libGL` packages; mitigated by configuring headless env vars and system libraries in CI.
- **Ordering coupling with `fix-crossplatform-packaging-and-lifecycle`**: Strengthened `test_packaging_spec.py` checks (e.g., `scipy` exclusion) or Linux `BinaryLocator` tests may fail until `fix-crossplatform-packaging-and-lifecycle` lands; apply after that change or scope assertions to the current baseline contract.

## Impact

- Affected code: `pyproject.toml`, lockfile, `.github/workflows/ci.yml`, `src/ui/views/scanner_view.py`, `src/core/process/dependency_doctor.py`, and tests under `tests/unit/` and `tests/integration/`.
- No SQLite schema changes and no breaking changes to public service APIs.
