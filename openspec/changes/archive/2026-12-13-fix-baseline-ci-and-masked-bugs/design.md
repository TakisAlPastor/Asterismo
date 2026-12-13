# Design

## Context

See `proposal.md` for motivation and scope, and `specs/reproducible-dev-and-ci-baseline/spec.md` and `specs/engine-quota-and-doctor-diagnostics/spec.md` for behavioral contracts.

Four project constraints shape this design:
1. `src/core` MUST remain strictly decoupled from `PySide6` and UI concerns.
2. All workflows, lockfile resolution, and tests MUST work cleanly across Windows, Linux, and macOS.
3. Vendored `audfprint` internals under `src/core/fingerprinter/audfprint/` MUST NOT be modified in this change.
4. This change MUST be self-contained and pass CI immediately on top of the current baseline while `fix-crossplatform-packaging-and-lifecycle` is still pending (so `asterismo.spec` and `BinaryLocator` production logic remain untouched here).

## Goals / Non-Goals

**Goals:**
- Establish `pyproject.toml` + universal cross-platform `uv.lock` as the canonical dependency baseline for development, testing, and CI.
- Add `.github/workflows/ci.yml` executing the full `pytest` suite on `ubuntu-latest` (headless Qt + FFmpeg) and `windows-latest` (FFmpeg) with frozen lockfile sync.
- Fix the AudioTag quota property mismatch in `ScannerView.refresh_credential_status()` and the missing probe exit-code check in `DependencyDoctorService.check_audfprint()`.
- Eliminate POSIX unit test failures, fix the masked integrity-marker test fixture in `test_dependency_doctor.py`, replace un-specced `MagicMock`s in `test_scanner_view.py` with `create_autospec`, add FFmpeg/FFprobe availability skip guards on external-binary integration tests, and strengthen AST-level baseline checks in `test_packaging_spec.py`.

**Non-Goals:**
- Modifying `asterismo.spec`, `BinaryLocator`, or frozen-mode `audfprint` dispatch (tracked in `fix-crossplatform-packaging-and-lifecycle`).
- Removing legacy runtime dependencies (`docopt`, `audioop-lts`) or modifying vendored `audfprint`.
- Introducing SQLite schema changes, UI i18n layers, or coverage gate thresholds.

## Decisions

### 1. PEP 621 `pyproject.toml` + Universal `uv.lock`
- **Decision**:
  - Create `pyproject.toml` at the repository root with:
    - `[project]`: `name = "asterismo"`, `version = "0.1.0"`, `requires-python = ">=3.12"`, and runtime `dependencies` mirroring `requirements.txt` runtime entries (`PySide6>=6.8.0`, `httpx>=0.28.0`, `shazamio>=0.9.0`, `yt-dlp>=2026.01.01`, `curl_cffi>=0.7.0`, `numpy>=2.0.0`, `scipy>=1.14.0`, `joblib>=1.4.0`, `docopt>=0.6.2`, `psutil>=6.0.0`, `audioop-lts>=0.2.1; python_version >= '3.13'`).
    - `[dependency-groups]`: `dev = ["pytest>=8.3.0", "pytest-cov>=7.1.0"]` and `packaging = ["pyinstaller>=6.10.0"]`.
    - `[tool.pytest.ini_options]`: `testpaths = ["tests"]` and `pythonpath = ["."]`.
    - `[tool.uv]`: `package = false` (Asterismo is a desktop application under `src/` packaged with PyInstaller rather than a published wheel, avoiding build-backend churn).
  - Generate and commit `uv.lock` as a universal cross-platform lockfile covering Windows, Linux, and macOS markers. On machines without a global `uv` binary, install `uv` isolated inside the project `.venv` (`.venv/bin/pip install uv`) and run `.venv/bin/uv lock` / `.venv/bin/uv lock --check` without installing system-wide tools.
  - Keep `requirements.txt` intact for legacy compatibility while establishing `pyproject.toml` + `uv.lock` as the canonical source of truth for CI and developer setup.
- **Alternatives considered**:
  - *`pip-tools` (`pip-compile`)*: Emits OS-specific lockfiles; locking on Linux drops or mis-resolves Windows-specific packages and breaks Windows CI.
  - *`pip freeze` / manual `requirements-lock.txt`*: Captures host OS wheel graphs and breaks cross-platform sync.
  - *Poetry*: Adds heavier build/packaging metadata overhead unnecessary for a PyInstaller desktop app.

### 2. Cross-Platform GitHub Actions CI (`.github/workflows/ci.yml`)
- **Decision**:
  - Trigger on `push` to `main`, `pull_request` targeting `main`, and `workflow_dispatch`.
  - Enforce least-privilege workflow permissions: `permissions: contents: read`.
  - Matrix over `os: [ubuntu-latest, windows-latest]` with Python `3.12` via `astral-sh/setup-uv@v5` (`enable-cache: true`).
  - On `ubuntu-latest`, install FFmpeg and headless PySide6 EGL/GL/XCB runtime libraries via `apt-get` (`ffmpeg`, `libegl1`, `libgl1`, `libxkbcommon0`, `libdbus-1-3`, `libxcb-cursor0`, `libxcb-icccm4`, `libxcb-image0`, `libxcb-keysyms1`, `libxcb-randr0`, `libxcb-render-util0`, `libxcb-shape0`, `libxcb-xinerama0`, `libxcb-xkb1`).
  - On `windows-latest`, install FFmpeg via Chocolatey (`choco install ffmpeg --no-progress`).
  - Sync dependencies strictly with `uv sync --frozen --group dev` and execute `uv run --frozen --no-sync pytest` with `QT_QPA_PLATFORM: offscreen` set in the test step environment so headless Qt tests run deterministically without display servers or window focus flakes.
- **Alternatives considered**:
  - *Skipping FFmpeg in CI*: Would leave M2 audio-splitting and `.pklz` integration tests unexecuted in CI; installing FFmpeg in CI while keeping `pytest.skip` guards ensures CI tests the real pipeline and local minimal environments still skip cleanly.

### 3. AudioTag Quota Circuit-Breaker Fix (`src/ui/views/scanner_view.py`)
- **Decision**:
  - In `ScannerView.refresh_credential_status()` (`src/ui/views/scanner_view.py:458`), replace `getattr(adapter, "quota_exhausted", False)` with `bool(getattr(adapter, "is_quota_exhausted", False))`, matching `AudioTagAdapter.is_quota_exhausted` (`src/core/matcher/adapters/audiotag_adapter.py:87`).
- **Qt Worker & Threading Boundaries**:
  - `refresh_credential_status()` executes exclusively on the Qt main thread (during `__init__`, `showEvent`, and `_on_worker_teardown` connected to `QThread.finished`).
  - Reading `adapter.is_quota_exhausted` in `_on_worker_teardown` happens strictly after the worker thread has finished, avoiding cross-thread UI mutation or race conditions.

### 4. Audfprint Probe Exit-Code Diagnostics (`src/core/process/dependency_doctor.py`)
- **Decision**:
  - In `DependencyDoctorService.check_audfprint()` (`src/core/process/dependency_doctor.py:160-175`), mirror `check_binary()`'s contract by checking `if result.is_success or result.returncode == 0:` before returning `DependencyState.OK`.
  - On any non-zero `returncode`, return `DependencyStatus(name=DEP_KEY_AUDFPRINT, state=DependencyState.BROKEN, path=self._audfprint_dir, details=f"Probe exited with code {result.returncode}: {err_detail}")`, where `err_detail = (result.stderr or result.stdout).strip() or "no error output"`.
  - Root cause that masked this defect: `tests/unit/test_dependency_doctor.py:431-432` called `"\n".join(markers)` on a `str` value from `AUDFPRINT_INTEGRITY_MARKERS`, splitting the marker character-by-character so step 2 failed with `BROKEN` before step 3 (`runner.run`) was ever called.

### 5. Test Portability, Strict Autospec Mocks, Skip Guards & Baseline Packaging Spec Checks
- **Decision**:
  - `tests/unit/test_dependency_doctor.py`:
    - `test_local_bin_has_priority_over_system_path`: create `"ffmpeg.exe"` on `win32` or `"ffmpeg"` on POSIX under `tmp_path / "bin"` and apply `chmod(0o755)` on POSIX so `os.access(..., os.X_OK)` passes without modifying `BinaryLocator`.
    - `test_falls_back_to_shutil_which_when_not_in_bin_dir`: create a real temporary executable under `tmp_path / "sysbin"` (with `chmod(0o755)` on POSIX) and return its path from patched `shutil.which` instead of hardcoded `C:\Windows\System32\cmd.exe`.
    - `test_check_audfprint_missing_corrupt_markers_and_probe_failure`: write each `AUDFPRINT_INTEGRITY_MARKERS` value verbatim, assert `mock_run.assert_called_once()`, and cover non-zero exit with stderr, non-zero exit with stdout/empty-stderr fallback, zero exit -> `OK`, and runner exception -> `BROKEN`.
  - `tests/unit/test_silent_runner.py`:
    - `test_run_applies_win32_stealth_flags`: patch `subprocess.STARTUPINFO` (stub class exposing `dwFlags = 0` and `wShowWindow = 0`) and `subprocess.STARTF_USESHOWWINDOW` (`create=True`) alongside `sys.platform = "win32"` so stealth-flag assertions run identically on Linux, macOS, and Windows.
  - `tests/unit/test_scanner_view.py`:
    - Replace un-specced `MagicMock()` calls (`mock_adapter`, `mock_secrets_store`, `mock_doctor_service`, `mock_runner`, `settings`, and helper mocks) with `create_autospec(..., instance=True)` (including `create_autospec(AudioTagAdapter, instance=True)` with `is_quota_exhausted = True`) and concrete `AppSettings` objects.
    - Add a concrete `AudioTagAdapter` test case tripping the quota circuit breaker and verifying `ScannerView.refresh_credential_status()` reflects `"Quota Exhausted"` end-to-end.
  - External-binary FFmpeg skip guards:
    - Add a shared helper/fixture (e.g., `require_ffmpeg` in `tests/conftest.py` or a test helper module) checking `BinaryLocator().locate(DEP_KEY_FFMPEG)` (and `DEP_KEY_FFPROBE` when required) and invoking `pytest.skip(...)` when unavailable.
    - Apply it to FFmpeg-dependent integration tests in `tests/integration/test_m2_pklz_pipeline.py` (`test_real_fingerprint_builder_inprocess_and_catalog`, `test_real_fingerprint_builder_multipart_subprocess`) and `tests/integration/test_m2_vertical_slice.py` (`test_m2_harvester_view_end_to_end_queue_run`, `test_m2_harvester_view_disk_folder_compilation`, `test_m2_harvester_worker_qthread_execution`), plus add a focused unit test verifying the guard triggers `pytest.skip` when binaries are missing.
  - `tests/unit/test_packaging_spec.py`:
    - Strengthen AST inspection against the current baseline `asterismo.spec` contract: verify the `Analysis` first positional argument resolves to `src/main.py`, `hidden_imports` has no duplicates and all `src.*` entries resolve to existing `.py`/`__init__.py` paths, core baseline runtime packages (`PySide6`, `numpy`, `httpx`, `shazamio`, `sqlite3`) are not in `excludes`, `pytest` is in `excludes`, and `PYZ`, `EXE` (`console=False`, `name="Asterismo"`), and `COLLECT` calls exist in the AST.
    - Explicitly document in comments that `scipy` inclusion and vendored `audfprint` bundling checks belong to `fix-crossplatform-packaging-and-lifecycle`.

### 6. SQLite Schema Migrations & PyInstaller Packaging Impact
- **SQLite Schema Migrations & Rollback**: No SQLite schema versions, tables, indexes, or migrations are modified. Existing `asterismo_state.db` files remain 100% compatible, and rolling back this change requires only reverting the code commits.
- **PyInstaller Packaging Impact**: `asterismo.spec` and frozen-runtime behavior are intentionally unchanged in this change (deferred to `fix-crossplatform-packaging-and-lifecycle`). Adding `pyproject.toml`, `uv.lock`, and `.github/workflows/ci.yml` has zero runtime impact on frozen bundles, while `pyinstaller` is cleanly isolated in `[dependency-groups].packaging`.

## Risks / Trade-offs

- **Headless PySide6 CI failures on Linux due to missing EGL/XCB libraries** → Explicitly install `libegl1`, `libgl1`, `libxkbcommon0`, `libdbus-1-3`, and `libxcb-*` packages in `.github/workflows/ci.yml` and set `QT_QPA_PLATFORM=offscreen`.
- **Windows CI FFmpeg installation flakiness via Chocolatey** → Use `--no-progress` in `choco install ffmpeg` and keep `pytest.skip` guards for local environments without FFmpeg.
- **Deferred packaging assertions could be overlooked later** → Document the exact boundary in `tests/unit/test_packaging_spec.py` comments and keep `scipy`/vendored `audfprint` checks tracked in `fix-crossplatform-packaging-and-lifecycle`.
- **Potential drift between `requirements.txt` and `pyproject.toml`** → Treat `pyproject.toml` + `uv.lock` as the canonical CI/dev source of truth and verify lockfile sync via `uv lock --check` / `uv sync --frozen`.
