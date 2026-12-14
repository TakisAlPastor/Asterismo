# Tasks

## 1. Core Verified Binary Provisioner & Developer CLI

- [x] 1.1 Write failing unit tests in `tests/unit/test_binary_provisioner.py` covering `resolve_manifest_path()` (source vs frozen `_MEIPASS`), `detect_platform()`, manifest validation, selective component provisioning (`ffmpeg` vs `fpcalc`), streaming progress callbacks, cooperative `threading.Event` cancellation with staging cleanup, SHA-256 mismatch, zip-slip/tar traversal rejection, and atomic installation with POSIX `0o755` permissions; verify tests fail before implementation (`uv run pytest tests/unit/test_binary_provisioner.py`).
- [x] 1.2 Implement `src/core/process/binary_provisioner.py` (stdlib-only, zero PySide6 imports) to satisfy all tests in `tests/unit/test_binary_provisioner.py` and verify `uv run pytest tests/unit/test_binary_provisioner.py` passes.
- [x] 1.3 Refactor `scripts/fetch_binaries.py` into a thin CLI wrapper delegating to `src/core/process/binary_provisioner.py` (removing bundled release `THIRD_PARTY_LICENSES.txt` generation while preserving `--platform`, `--bin-dir`, `--manifest`, `--force`, and `--verify`), update `tests/unit/test_fetch_binaries.py`, and verify `uv run pytest tests/unit/test_fetch_binaries.py` passes.

## 2. Automatic FFmpeg Rubberband Detection & Graceful Fallback

- [x] 2.1 Write failing unit tests in `tests/unit/test_variation_synthesizer.py` covering `has_rubberband_filter()` probing and `(path, mtime_ns)` caching, automatic fallback from `rubberband` to `asetrate + atempo + aresample` when `rubberband` is absent, and probe bypass when `use_rubberband=False`; verify new tests fail before implementation.
- [x] 2.2 Implement cached `rubberband` filter detection and automatic fallback in `src/core/synthesizer/variation_synthesizer.py` and verify `uv run pytest tests/unit/test_variation_synthesizer.py` passes.
- [x] 2.3 Add unit tests in `tests/unit/test_dependency_doctor.py` and update `DependencyDoctorService.check_binary()` in `src/core/process/dependency_doctor.py` so operational `ffmpeg` reports `DependencyState.OK` with `rubberband` capability details (supported vs fallback mode); verify `uv run pytest tests/unit/test_dependency_doctor.py` passes.

## 3. Hybrid In-App Dependency Doctor Provisioning

- [x] 3.1 Create `src/ui/strings.py` centralizing user-facing strings for Dependency Doctor (download button, progress stages, cancellation, error states, Windows `winget`, Linux/macOS copyable package-manager commands, unsupported-platform tooltip) and the `MainWindow` missing-binary banner; verify clean import and zero PySide6 imports in `src/core`.
- [x] 3.2 Write failing unit tests in `tests/unit/test_dependency_doctor.py` and `tests/unit/test_doctor_worker.py` covering `DependencyDoctorService.provision_verified_binaries()` / supported-platform checks and `DoctorWorker.run_verified_download()` progress emissions, cooperative cancellation, error handling, and clean `QThread` teardown; verify new tests fail before implementation.
- [x] 3.3 Implement `DependencyDoctorService` verified-download delegation and `DoctorWorker.run_verified_download()` (with `progress_updated` signal and `cancel_event` propagation) and verify `uv run pytest tests/unit/test_dependency_doctor.py tests/unit/test_doctor_worker.py` passes.
- [x] 3.4 Update `src/ui/views/dependency_doctor_view.py` to add the primary "Download Missing Binaries" action, progress bar, and Cancel button on supported platforms, keep Windows `winget` buttons, display copyable non-privileged system commands (`apt`/`dnf`/`pacman`/`brew`) on Linux/macOS, and disable direct download gracefully on unsupported platforms; add/update UI tests in `tests/unit/test_dependency_doctor.py` and verify `uv run pytest tests/unit/test_dependency_doctor.py` passes.

## 4. Non-Blocking Startup Missing-Binary Notice

- [x] 4.1 Write failing unit tests in `tests/unit/test_startup_dependency_banner.py` verifying that `MainWindow` shows a dismissible banner when `BinaryLocator.locate()` misses `ffmpeg` or `ffprobe` (without spawning subprocesses), hides the banner when both are present, opens `DependencyDoctorDialog` from the banner action, and hides automatically after missing binaries are resolved; verify tests fail before implementation.
- [x] 4.2 Implement the non-blocking startup missing-binary banner in `src/ui/main_window.py` using strings from `src/ui/strings.py` and verify `uv run pytest tests/unit/test_startup_dependency_banner.py tests/unit/test_window_lifecycle.py` passes.

## 5. Lean Packaging, Release Workflow & Documentation

- [x] 5.1 Update `tests/unit/test_packaging_spec.py` to assert `asterismo.spec` keeps `binaries` empty even when `bin/` has local executables, omits `THIRD_PARTY_LICENSES.txt`, bundles `packaging/binaries.json` under `"packaging"`, includes `src.core.process.binary_provisioner` and `src.ui.strings` in `hidden_imports`, keeps `upx=False`, and does NOT prune `PySide6`; update `asterismo.spec` and verify `uv run pytest tests/unit/test_packaging_spec.py` passes.
- [x] 5.2 Update `tests/unit/test_release_workflow.py` and `.github/workflows/release.yml` to remove build-time `fetch_binaries.py` invocations, assert `_internal/packaging/binaries.json` is present while `_internal/bin/{ffmpeg,ffprobe,fpcalc}` (`.exe` on Windows) and `_internal/THIRD_PARTY_LICENSES.txt` are absent in Windows and Linux smoke tests, and preserve `SHA256SUMS.txt` and least-privilege permissions; verify `uv run pytest tests/unit/test_release_workflow.py` passes.
- [x] 5.3 Update `README.md` to document lean release distributions, system-first binary discovery, and in-app SHA-256-verified binary setup; verify documented commands and paths match the codebase.

## 6. Full Suite Verification

- [x] 6.1 Run the full test suite (`uv run pytest`) and confirm all unit and integration tests pass with zero regressions.
