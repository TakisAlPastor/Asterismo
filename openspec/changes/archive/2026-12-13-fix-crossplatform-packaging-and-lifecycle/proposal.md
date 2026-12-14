# Proposal

## Why

Packaged PyInstaller builds fail at runtime because `asterismo.spec` excludes `scipy`, omits vendored `audfprint` and dynamic modules, ignores `sys._MEIPASS / "bin"`, and spawns `[sys.executable, audfprint.py]` (recursively launching the GUI in frozen mode). Simultaneously, hardcoded `.exe` binary names break `AcoustIDAdapter`, `AudioTagAdapter`, and `DependencyDoctor` on Linux/macOS, and window teardown risks Qt fatal aborts and orphaned subprocesses because active `QThread`s are not stopped and `ScannerView` / `MultiEngineMatcherService` create untracked private runners and locators.

## What Changes

- Normalize extensionless binary constants and cross-platform resolution in `BinaryLocator` (append `.exe` on Windows, strip `.exe` on POSIX, and search `sys._MEIPASS / "bin"` when frozen).
- Fix `asterismo.spec` to include `scipy`, vendored `audfprint`, missing internal/third-party hidden imports and data files, and cross-platform binary collection.
- Replace frozen `[sys.executable, audfprint.py]` subprocess launches in `FingerprintBuilderService` and `DependencyDoctorService` with frozen-safe dispatch.
- Inject shared `SilentProcessRunner` and `BinaryLocator` instances into `ScannerView` and `MultiEngineMatcherService`, and enforce bounded graceful `QThread` cancellation/wait in `MainWindow.closeEvent` and `DependencyDoctorDialog`.

## Capabilities

### New Capabilities
- `crossplatform-binary-lookup`: Cross-platform binary name normalization and workspace/`_MEIPASS`/`PATH` lookup across Windows, Linux, and macOS.
- `pyinstaller-frozen-runtime`: Complete PyInstaller bundle specification and frozen-safe `audfprint` invocation without recursive GUI launches.
- `qt-worker-and-process-lifecycle`: Shared process runner/locator wiring and bounded graceful `QThread` shutdown on window and dialog close.

### Modified Capabilities
- `reproducible-dev-and-ci-baseline`: Upgrade packaging spec AST validation to assert `scipy` inclusion, vendored `audfprint` data bundling, complete runtime/internal hidden imports, and cross-platform binary collection now that this change implements them.

## Non-Goals

- Splitting `ScannerView` into smaller UI sub-components.
- Adding OS code signing, macOS notarization, or Linux AppImage/Flatpak installers.
- Migrating away from PyInstaller or introducing UI i18n.

## Key Risks

- **Larger bundle size**: Including `scipy` and `audfprint` increases frozen distribution size, which is required for local matching to work.
- **Frozen multi-part fingerprinting regressions**: Dispatching multi-part builds (`>= 16` tracks) under `sys.frozen` requires careful CLI/worker separation and dedicated frozen-mode tests.
- **Shutdown stall on unresponsive workers**: Waiting indefinitely on `QThread.wait()` could hang app exit; mitigated by combining cooperative cancellation, `process_runner.terminate_all()`, and a bounded wait timeout.

## Impact

- Affected code: `asterismo.spec`, `src/main.py`, `src/core/config/__init__.py`, `src/core/config/constants.py`, `src/core/process/binary_locator.py`, `src/core/process/dependency_doctor.py`, `src/core/process/runner.py`, `src/core/harvester/audio_splitter.py`, `src/core/fingerprinter/audfprint_runtime.py` (new), `src/core/fingerprinter/builder.py`, `src/core/matcher/local_matcher.py`, `src/core/matcher/multi_matcher.py`, `src/core/synthesizer/variation_synthesizer.py`, `src/ui/main_window.py`, `src/ui/views/harvester_view.py`, `src/ui/views/database_catalog_view.py`, `src/ui/views/scanner_view.py`, `src/ui/views/dependency_doctor_view.py`, `src/ui/workers/doctor_worker.py`, `src/ui/workers/lifecycle.py` (new), and related unit/packaging tests.
