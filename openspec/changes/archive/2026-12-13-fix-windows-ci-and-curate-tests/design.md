# Design

## Context

See `proposal.md` for motivation and scope. Asterismo runs automated tests on `ubuntu-latest` (headless Qt via `QT_QPA_PLATFORM=offscreen`) and `windows-latest` via `.github/workflows/ci.yml`. Three Windows-only CI failures and heavy UI-presentation coupling across `tests/` share a common root: blurred testing boundaries between OS internals, production behavior, and Qt widget presentation.

No SQLite schema changes are involved in this change; database persistence remains untouched.

## Goals / Non-Goals

**Goals:**
- Ensure child Python processes spawned by `SilentProcessRunner` emit UTF-8 reliably on Windows, Linux, and macOS regardless of host ANSI codepage.
- Eliminate partial OS-boundary mocking in POSIX executable-bit unit tests without degrading real POSIX executable detection.
- Align UI and integration tests strictly to critical behavioral seams (TDD seams) while preserving 100% of existing OpenSpec capability guarantees.

**Non-Goals:**
- Changing production binary discovery in `BinaryLocator` or PyInstaller binary collection in `asterismo.spec`.
- Refactoring `src/ui/` widget code or introducing new UI abstraction layers.
- Rewriting core unit tests under `src/core/` beyond targeted cross-platform boundary fixes.

## Decisions

### 1. Keep `os.access(..., os.X_OK)` in `BinaryLocator` and `asterismo.spec`
- **Decision**: Retain `os.access(path, os.X_OK)` unchanged in `src/core/process/binary_locator.py` and `asterismo.spec`.
- **Rationale**: On Windows NTFS, CPython's `Path.chmod(0o755)` only toggles `FILE_ATTRIBUTE_READONLY` and never sets POSIX execute bits (`stat.S_IXUSR` / `0o111`). Under MSVC `_wstat`, extensionless files (`ffmpeg`, `fpcalc`) always report `st_mode = 0o100666` even after `chmod(0o755)`. Switching production code to `stat.S_IX*` would therefore reject valid simulated POSIX executables on Windows CI and lose real POSIX ACL / `noexec` mount fidelity on Linux/macOS.
- **Alternative Considered**: Checking `st_mode & 0o111` in production code. Rejected because it breaks extensionless binaries on Windows and weakens POSIX semantics.

### 2. Force UTF-8 Environment in `SilentProcessRunner._spawn_subprocess()`
- **Decision**: Define named constants in `src/core/config/constants.py` (`ENV_PYTHONUTF8 = "PYTHONUTF8"`, `ENV_PYTHONIOENCODING = "PYTHONIOENCODING"`, `ENV_PYTHONUTF8_ENABLED = "1"`). In `SilentProcessRunner._spawn_subprocess()`, copy `os.environ`, assign `run_env[ENV_PYTHONUTF8] = ENV_PYTHONUTF8_ENABLED` and `run_env[ENV_PYTHONIOENCODING] = UTF8_ENCODING`, and **then** apply `if env: run_env.update(env)`.
- **Rationale**: `SilentProcessRunner` owns the parent pipe decoder (`encoding=UTF8_ENCODING`). Setting these keys unconditionally before merging caller `env` prevents inherited host locale variables (e.g., `PYTHONIOENCODING=cp1252`) from corrupting UTF-8 pipes, while still honoring explicit caller-supplied `env` overrides.
- **Alternative Considered**: Using `run_env.setdefault(...)` after `os.environ.copy()`. Rejected because an inherited non-UTF-8 `PYTHONIOENCODING` in the host environment would silently win over the runner's UTF-8 pipe contract.

### 3. Complete OS-Boundary Testing for Simulated POSIX Permissions
- **Decision**:
  - In `tests/unit/test_dependency_doctor.py`: Split POSIX executable testing cleanly into (a) a cross-platform simulated-boundary test that patches both `sys.platform = "linux"` and `os.access` consistently on Windows hosts (verifying `.exe` stripping, PE rejection, and non-executable skipping on both Windows and Linux), and (b) a real-filesystem POSIX permission test decorated with `@pytest.mark.skipif(sys.platform == "win32", ...)` that exercises real `chmod(0o644)`/`chmod(0o755)` with real `os.access` on Linux/macOS CI.
  - In `tests/unit/test_packaging_spec.py`: In `test_asterismo_spec_execution_posix_bundles_audfprint_and_posix_binaries`, keep real `os.access` on POSIX hosts; when executing on a `win32` host, patch `os.access` to match the fixture's intended executable set (`ffmpeg`, `fpcalc.exe`, `helper.BAT`, `.hidden_exec`) and non-executable set (`README.txt`, `AVCODEC.DLL`, `libfoo.so.1.2`, `libbar.dylib`). Remove the brittle `assert len(internal_modules) >= 25` check while preserving deduplication and module-file resolution checks.
- **Rationale**: Avoids mock drift by running real OS permission checks on Linux CI while keeping deterministic cross-platform coverage on Windows CI.

### 4. Seam-Focused UI & Test Suite Curation (Qt Worker/Threading Boundaries)
All kept UI tests target behavioral seams defined in `qt-worker-and-process-lifecycle` and `reproducible-dev-and-ci-baseline` without coupling to visual styling or widget internals:

| Seam Category | Files / Tests Kept or Migrated | Files / Tests Removed |
| :--- | :--- | :--- |
| **Pure visual / presentation** | *(None)* | Delete `tests/unit/test_theme.py`, `tests/unit/test_log_console.py`, `tests/unit/test_settings_view.py` |
| **Worker contracts (Qt signals, cancel, error, teardown)** | Keep `test_matcher_worker.py`, `test_harvester_worker.py`, `test_doctor_worker.py`; extract `CatalogWorker` tests into new `tests/unit/test_catalog_worker.py` | Delete duplicate `LocalMatcherWorker` tests in `test_scanner_view.py`; delete `test_database_catalog_view.py` after migration |
| **`QThread` lifecycle & bounded shutdown** | Keep `test_window_lifecycle.py` (+ migrated `test_main_window_cross_view_signal_wiring`), `test_main_shutdown.py`, and the 4 re-entrancy/teardown tests in `test_harvester_view_lifecycle.py` | Delete `test_harvester_view_queue_management_and_split_settings` (UI spinbox/button manipulation) |
| **Scanner critical seams** | Keep in `test_scanner_view.py`: `test_scanner_view_propagates_shared_runner_locator_and_guards_autospec`, `test_scanner_view_start_scan_guards`, `test_scanner_view_start_scan_omitted_when_long_without_cloud_permission_and_no_local`, `test_scanner_view_variation_progress_does_not_cancel_worker` | Delete 12 presentation/column/badge/shortcut/dialog tests in `test_scanner_view.py` (~950 lines removed) |
| **Vertical integration slices** | Keep in `test_m1_vertical_slice.py`: bootstrap, settings roundtrip persistence, custom-paths non-recreation, doctor modal worker execution (trim visual banner/badge prose). Keep in `test_m2_vertical_slice.py`: end-to-end queue pipeline, disk compilation, `HarvesterWorker` QThread SQLite thread-safety (trim column-count checks) | Delete redundant UI-only `test_m2_bootstrap_and_harvester_view_mounting` and `test_m2_harvester_view_queue_crud` |
| **Core logic & packaging** | Keep all `src/core/` unit tests and `tests/integration/test_m2_pklz_pipeline.py` intact | Remove arbitrary `len(internal_modules) >= 25` assertion in `test_packaging_spec.py` |

### 5. PyInstaller Packaging Impact
`asterismo.spec` is not modified. `tests/unit/test_packaging_spec.py` continues to verify entry-point resolution (`src/main.py`), deduplicated and existing `src.*` hidden imports, required third-party modules, `excludes` invariants, `PYZ`/`EXE`/`COLLECT` targets, vendored `audfprint` bundling without `__pycache__`, and OS-specific `bin/` filtering across both Windows and Linux CI runners.

## Risks / Trade-offs

- **[Risk] Losing coverage of a subtle UI regression when removing view tests** → **Mitigation**: Every business rule (settings persistence, secret handling, webhook validation, catalog pruning, candidate matching, URL normalization, quota exhaustion) remains covered in `src/core/` unit tests and the trimmed vertical integration slices; Qt threading/shutdown and cross-view wiring remain covered in lifecycle/worker tests.
- **[Risk] Simulated `os.access` on Windows could drift from real POSIX behavior** → **Mitigation**: Linux CI (`ubuntu-latest`) runs the real `chmod` + real `os.access` paths unmocked on every push and PR.
- **[Risk] Setting `PYTHONUTF8=1` affects all child Python processes launched by `SilentProcessRunner`** → **Mitigation**: Asterismo's runner already decodes all pipes as UTF-8, and callers can explicitly override via the `env` parameter if a non-UTF-8 child is ever needed.
