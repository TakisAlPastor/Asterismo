# Proposal

## Why

Bundling static GPL `ffmpeg`/`ffprobe` and `fpcalc` executables inside PyInstaller release archives inflates distributions to ~300 MB on Windows and ~500 MB on Linux while introducing GPLv3 binary redistribution compliance and codec patent obligations. Switching to on-demand, user-initiated binary provisioning eliminates third-party binary redistribution from Asterismo releases while preserving a smooth first-run experience for non-technical users.

## What Changes

- **BREAKING**: Stop bundling `ffmpeg`, `ffprobe`, `fpcalc`, and `THIRD_PARTY_LICENSES.txt` inside PyInstaller builds (`asterismo.spec`) and automated release artifacts (`.github/workflows/release.yml`). Ship only the lightweight pinned SHA-256 manifest (`packaging/binaries.json`) as bundled data.
- Extract the stdlib-only verified binary provisioning engine from `scripts/fetch_binaries.py` into `src/core/process/binary_provisioner.py` with streaming progress callbacks and cooperative cancellation, keeping `scripts/fetch_binaries.py` as a thin developer CLI wrapper.
- Upgrade `DependencyDoctorService`, `DoctorWorker`, and `DependencyDoctorView` to a hybrid setup flow: prefer existing local/system binaries, provide a one-click SHA-256-verified upstream download into Asterismo's writable `bin_dir` (no admin/sudo required) on supported platforms, retain Windows `winget` buttons, and display copyable native package-manager commands (`apt`/`dnf`/`pacman`/`brew`) on Linux and macOS. Route new and updated UI copy through `src/ui/strings.py`.
- Display a non-blocking, dismissible startup notice banner in `MainWindow` when `ffmpeg` or `ffprobe` is missing, linking directly to `DependencyDoctorDialog`.
- Add cached `ffmpeg -filters` `rubberband` capability detection in `VariationSynthesizerService` with automatic fallback to `asetrate + atempo + aresample` (and capability reporting in `DependencyDoctorService`) so system-provided FFmpeg builds without `librubberband` still support Long Scan.

## Capabilities

### New Capabilities
- `on-demand-dependency-setup`: Hybrid in-app verified binary provisioning, non-blocking startup missing-binary notice, and automatic FFmpeg `rubberband` detection with graceful fallback.

### Modified Capabilities
- `external-binary-provisioning-and-release`: Move verified provisioning core into `src/core/process/binary_provisioner.py` with streaming progress and cancellation, and update release builds to ship lean archives containing `packaging/binaries.json` without bundled OS binaries or `THIRD_PARTY_LICENSES.txt`.
- `pyinstaller-frozen-runtime`: Update `asterismo.spec` to exclude `bin/` binaries and `THIRD_PARTY_LICENSES.txt`, bundle `packaging/binaries.json`, and register new hidden imports without pruning `PySide6`.

## Non-Goals

- Pruning or excluding `PySide6` submodules in `asterismo.spec`.
- Replacing FFmpeg with pure-Python audio decoding or modifying vendored `audfprint`.
- Running privileged package managers (`sudo apt`, `dnf`, `pacman`) from the GUI.

## Key Risks

- **Upstream URL rotation**: Pinned upstream release URLs in `packaging/binaries.json` may eventually change; mitigated by system `PATH` fallback, `winget`/native instructions, and clear diagnostic errors.
- **Offline first-run users**: Users without internet access cannot download binaries in-app; mitigated by supporting system-installed tools and manual placement in `bin_dir`.
- **Windows antivirus heuristics**: Runtime binary downloads can trigger false positives; mitigated by HTTPS + SHA-256 verification, atomic staging, and retaining `winget` as an official alternative.

## Impact

- `src/core/process/binary_provisioner.py` (new), `scripts/fetch_binaries.py`
- `src/core/process/dependency_doctor.py`, `src/core/synthesizer/variation_synthesizer.py`
- `src/ui/strings.py` (new), `src/ui/workers/doctor_worker.py`, `src/ui/views/dependency_doctor_view.py`, `src/ui/main_window.py`
- `asterismo.spec`, `.github/workflows/release.yml`, `README.md`, and corresponding unit tests
