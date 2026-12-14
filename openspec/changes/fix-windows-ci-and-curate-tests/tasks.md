# Tasks

## 1. Fix Windows CI UTF-8 Subprocess Propagation

- [x] 1.1 Write failing unit tests in `tests/unit/test_silent_runner.py` verifying `SilentProcessRunner._spawn_subprocess()` injects `PYTHONUTF8="1"` and `PYTHONIOENCODING="utf-8"` (overriding inherited host locale env vars while still honoring explicit caller `env` overrides), and confirm red with `uv run --frozen --no-sync pytest tests/unit/test_silent_runner.py`.
- [x] 1.2 Add named constants (`ENV_PYTHONUTF8`, `ENV_PYTHONIOENCODING`, `ENV_PYTHONUTF8_ENABLED`) in `src/core/config/constants.py` and inject them in `SilentProcessRunner._spawn_subprocess()` in `src/core/process/runner.py` before merging caller `env`; verify green with `uv run --frozen --no-sync pytest tests/unit/test_silent_runner.py`.

## 2. Fix Cross-Platform POSIX Executable-Bit Test Boundaries

- [x] 2.1 Refactor `test_posix_strips_exe_and_refuses_windows_exe_files` in `tests/unit/test_dependency_doctor.py` to simulate `os.access` consistently alongside `sys.platform = "linux"` on Windows hosts, and add a real-filesystem POSIX permission test guarded by `@pytest.mark.skipif(sys.platform == "win32", ...)` exercising real `chmod(0o644)`/`chmod(0o755)` + real `os.access`; verify with `uv run --frozen --no-sync pytest tests/unit/test_dependency_doctor.py`.
- [x] 2.2 Update `tests/unit/test_packaging_spec.py` so `test_asterismo_spec_execution_posix_bundles_audfprint_and_posix_binaries` simulates `os.access` consistently for the fixture's executable set when running on `win32` (while running real `os.access` on POSIX hosts) and remove the brittle `assert len(internal_modules) >= 25` assertion; verify with `uv run --frozen --no-sync pytest tests/unit/test_packaging_spec.py`.

## 3. Remove Pure Presentation Tests and Migrate Worker/Wiring Seams

- [x] 3.1 Delete `tests/unit/test_theme.py`, `tests/unit/test_log_console.py`, and `tests/unit/test_settings_view.py`, and verify `uv run --frozen --no-sync pytest tests/unit/test_sqlite_settings.py tests/unit/test_config_and_secrets.py tests/unit/test_discord_webhook.py` passes.
- [x] 3.2 Extract `CatalogWorker` tests from `tests/unit/test_database_catalog_view.py` into a new `tests/unit/test_catalog_worker.py`, migrate `test_main_window_cross_view_signal_wiring` into `tests/unit/test_window_lifecycle.py` (removing brittle `_dir_input` assertions if replaceable by public/service behavior), and delete `tests/unit/test_database_catalog_view.py`; verify with `QT_QPA_PLATFORM=offscreen uv run --frozen --no-sync pytest tests/unit/test_catalog_worker.py tests/unit/test_window_lifecycle.py`.

## 4. Prune UI View and Vertical-Slice Tests to Critical Seams

- [x] 4.1 Prune `tests/unit/test_scanner_view.py` to retain only the critical seams (`test_scanner_view_propagates_shared_runner_locator_and_guards_autospec`, `test_scanner_view_start_scan_guards`, `test_scanner_view_start_scan_omitted_when_long_without_cloud_permission_and_no_local`, `test_scanner_view_variation_progress_does_not_cancel_worker`) while removing presentation/column/badge tests and duplicate `LocalMatcherWorker` tests; verify with `QT_QPA_PLATFORM=offscreen uv run --frozen --no-sync pytest tests/unit/test_scanner_view.py tests/unit/test_matcher_worker.py`.
- [x] 4.2 Prune `tests/unit/test_harvester_view_lifecycle.py` to retain only the 4 `QThread` teardown/re-entrancy lifecycle tests (removing `test_harvester_view_queue_management_and_split_settings`); verify with `QT_QPA_PLATFORM=offscreen uv run --frozen --no-sync pytest tests/unit/test_harvester_view_lifecycle.py`.
- [x] 4.3 Trim purely visual/presentation assertions and redundant UI-only tests in `tests/integration/test_m1_vertical_slice.py` and `tests/integration/test_m2_vertical_slice.py` (keeping bootstrap, custom-paths non-recreation, settings roundtrip, doctor modal execution, end-to-end M2 queue pipeline, disk compilation, and `HarvesterWorker` QThread SQLite thread-safety); verify with `QT_QPA_PLATFORM=offscreen uv run --frozen --no-sync pytest tests/integration/`.

## 5. Full Suite Verification

- [x] 5.1 Run the full test suite (`QT_QPA_PLATFORM=offscreen uv run --frozen --no-sync pytest`) and confirm all tests pass cleanly with zero unexpected failures or warnings.
- [x] 5.2 Verify `src/core/process/binary_locator.py` and `asterismo.spec` remain unchanged and confirm all existing OpenSpec capabilities (`crossplatform-binary-lookup`, `pyinstaller-frozen-runtime`, `qt-worker-and-process-lifecycle`, `reproducible-dev-and-ci-baseline`) remain fully covered by the curated suite.
