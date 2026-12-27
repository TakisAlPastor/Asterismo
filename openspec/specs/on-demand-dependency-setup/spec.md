# on-demand-dependency-setup Specification

## Purpose

Provides hybrid on-demand external binary setup (system-first discovery, verified in-app upstream downloads, and native package-manager guidance), non-blocking startup diagnostics, and automatic FFmpeg `rubberband` capability fallback.

## Requirements

### Requirement: Hybrid In-App Verified Binary Provisioning
The dependency doctor SHALL resolve `packaging/binaries.json` across source and frozen runtimes, allow supported platforms to download missing binaries (`ffmpeg`, `ffprobe`, `fpcalc`, and `deno` when no compatible JS runtime is operational) into writable `bin_dir` with progress and cancellation, retain Windows `winget` actions, and display copyable package-manager commands on Linux/macOS using centralized strings.

#### Scenario: Supported platform downloads missing binaries into writable bin_dir with progress
- **GIVEN** a Windows or Linux x64 host (source, portable, or AppImage where `bin_dir` resolves under `$XDG_DATA_HOME/Asterismo/bin`) where one or more external binaries are missing
- **WHEN** the user triggers the in-app verified download action in `DependencyDoctorView`
- **THEN** `DoctorWorker` SHALL run the download on a background `QThread` without blocking the GUI, emit progress and log updates, verify SHA-256 checksums before atomic extraction into `bin_dir`, and re-run diagnostics so cards update to `OK`.

#### Scenario: User cancels an in-progress binary download cleanly
- **GIVEN** an active in-app binary download running in `DoctorWorker`
- **WHEN** the user clicks Cancel or closes `DependencyDoctorDialog`
- **THEN** the worker SHALL observe cooperative cancellation promptly, clean up temporary staging files without corrupting `bin_dir`, shut down the `QThread` safely, and re-enable actions if the view remains open.

#### Scenario: Network error or SHA-256 mismatch reports failure without altering existing binaries
- **GIVEN** an offline environment, unreachable upstream URL, or corrupted archive failing SHA-256 verification
- **WHEN** the user triggers the in-app verified download action
- **THEN** the operation SHALL fail cleanly with an actionable diagnostic message in the log/status area, leave `bin_dir` unchanged, and allow retrying or using system package managers.

#### Scenario: Windows retains winget option while Linux and macOS show copyable system commands
- **GIVEN** `DependencyDoctorView` after completing a diagnostic sweep
- **WHEN** running on Windows with `winget` available versus Linux or macOS
- **THEN** Windows SHALL keep `winget` install buttons enabled for missing binaries alongside the verified download button, whereas Linux and macOS SHALL display a non-blocking copyable system package-manager command (`apt`/`dnf`/`pacman` or `brew`) without invoking `sudo`.

#### Scenario: Unsupported manifest platform disables direct download gracefully
- **GIVEN** a host platform/architecture not declared in `packaging/binaries.json` (such as macOS)
- **WHEN** `DependencyDoctorView` initializes and completes diagnostics
- **THEN** the direct verified download button SHALL be disabled with an explanatory tooltip, while system-PATH detection and copyable native installation instructions remain available.

#### Scenario: Dependency Doctor displays a fourth JavaScript Runtime card with multi-candidate detection
- **GIVEN** `DependencyDoctorView` running diagnostics via `DoctorWorker` on Windows, Linux, or macOS
- **WHEN** any supported JavaScript runtime (`deno >= 2.3`, `node >= 22`, `bun >= 1.2.11`, or `qjs >= 2023-12-09`) is operational in local `bin_dir` or system `PATH` (even if an outdated or broken local `bin_dir/deno` exists alongside a valid `PATH` runtime)
- **THEN** `DoctorWorker` SHALL emit the JavaScript runtime diagnostic result, the `JavaScript Runtime (YouTube)` card in the 2x2 grid SHALL report `OK` with the detected runtime name, path, and version, and `Download Missing Binaries` SHALL NOT request downloading `deno`.

#### Scenario: Missing or outdated JavaScript runtime enables on-demand Deno download without triggering startup banner
- **GIVEN** a host where `ffmpeg` and `ffprobe` are operational, no supported JavaScript runtime meets minimum version requirements (or none is installed), and `DependencyDoctorView` runs diagnostics
- **WHEN** diagnostics complete and `MainWindow` initializes
- **THEN** the `JavaScript Runtime (YouTube)` card SHALL report `MISSING` (with version diagnostic details if only outdated runtimes were found), `Download Missing Binaries` SHALL include `deno` on supported platforms (`win-x64` / `linux-x64`), and `MainWindow`'s startup missing-binary banner SHALL remain hidden because the startup banner stays scoped to `ffmpeg` and `ffprobe`.

### Requirement: Non-Blocking Startup Missing-Binary Notice
On main window initialization, the application SHALL inspect local `bin_dir` and system `PATH` for `ffmpeg` and `ffprobe` without spawning blocking subprocesses on the UI thread, and SHALL display a dismissible notice banner linking to the dependency doctor whenever either required binary is missing.

#### Scenario: Missing ffmpeg or ffprobe displays dismissible setup banner on startup
- **GIVEN** a launch where `BinaryLocator.locate()` cannot find `ffmpeg` or `ffprobe`
- **WHEN** `MainWindow` initializes
- **THEN** a non-blocking banner SHALL appear with a button that opens `DependencyDoctorDialog` and a dismiss button that hides the banner without preventing normal window interaction.

#### Scenario: Present ffmpeg and ffprobe keep startup banner hidden
- **GIVEN** a launch where `BinaryLocator.locate()` resolves both `ffmpeg` and `ffprobe` (from local `bin_dir` or system `PATH`)
- **WHEN** `MainWindow` initializes
- **THEN** the missing-binary banner SHALL remain hidden.

#### Scenario: Resolving missing binaries via Dependency Doctor hides the startup banner
- **GIVEN** the missing-binary startup banner is visible in `MainWindow`
- **WHEN** the user opens `DependencyDoctorDialog`, provisions the missing binaries, and closes the dialog
- **THEN** `MainWindow` SHALL re-check `BinaryLocator.locate()` and hide the banner automatically once both `ffmpeg` and `ffprobe` are present.

### Requirement: Automatic FFmpeg Rubberband Detection and Graceful Fallback
`VariationSynthesizerService` SHALL probe and cache `rubberband` filter availability for the resolved `ffmpeg` executable and automatically fall back to `asetrate + atempo + aresample` when `rubberband` is unavailable, while `DependencyDoctorService` SHALL report `rubberband` availability in FFmpeg diagnostic details without marking a working non-rubberband FFmpeg as `BROKEN`.

#### Scenario: FFmpeg without rubberband automatically uses fallback pitch-shift filter
- **GIVEN** a resolved system `ffmpeg` binary whose `ffmpeg -filters` output does not include `rubberband`
- **WHEN** `VariationSynthesizerService.synthesize_variation()` runs a `semitone_pitch` variation with default `use_rubberband=True`
- **THEN** it SHALL log a warning and construct the filtergraph using `asetrate`, `atempo`, and `aresample` instead of failing with an unknown filter error.

#### Scenario: FFmpeg with rubberband uses rubberband filter and caches probe result
- **GIVEN** a resolved `ffmpeg` binary whose `ffmpeg -filters` output includes `rubberband`
- **WHEN** `VariationSynthesizerService.synthesize_variation()` runs multiple `semitone_pitch` variations using the same executable
- **THEN** it SHALL probe `ffmpeg -filters` once (cached per resolved executable path and mtime) and use the `rubberband` filtergraph for all variations.

#### Scenario: Explicit use_rubberband=False bypasses capability probe
- **GIVEN** any resolved `ffmpeg` binary
- **WHEN** `VariationSynthesizerService.synthesize_variation()` is called with `use_rubberband=False`
- **THEN** it SHALL construct the `asetrate + atempo + aresample` filtergraph directly without invoking `ffmpeg -filters`.

#### Scenario: DependencyDoctorService annotates rubberband support on operational FFmpeg
- **GIVEN** an operational `ffmpeg` executable whose `ffmpeg -version` succeeds
- **WHEN** `DependencyDoctorService.check_binary(DEP_KEY_FFMPEG, ...)` runs with `rubberband` present versus absent
- **THEN** it SHALL return `DependencyState.OK` in both cases, noting `rubberband` support when present or fallback pitch-shifting mode when absent.
