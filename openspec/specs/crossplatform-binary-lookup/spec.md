# crossplatform-binary-lookup Specification

## Purpose

Defines extensionless canonical external binary constants, cross-platform binary name normalization, and deterministic search priority (including PyInstaller `_MEIPASS/bin`) across Windows, Linux, and macOS.

## Requirements

### Requirement: Extensionless Canonical Binary Constants and Caller Alignment
Application binary constants (`BIN_NAME_FFMPEG`, `BIN_NAME_FFPROBE`, `BIN_NAME_FPCALC`, `BIN_NAME_WINGET`) SHALL use extensionless canonical names, and all `BinaryLocator.locate()` callers (`DoctorWorker`, `DependencyDoctorService`, `AcoustIDAdapter`, `AudioTagAdapter`, `VariationSynthesizerService`, `FingerprintBuilderService`, `AudioSplitterService`, `LocalMatcherService`) SHALL pass `BIN_NAME_*` constants rather than `DEP_KEY_*` or hardcoded `.exe` strings.

#### Scenario: Linux and macOS callers look up canonical extensionless binary names
- **GIVEN** an Asterismo runtime on Linux or macOS
- **WHEN** `DependencyDoctorService`, `DoctorWorker`, `AcoustIDAdapter`, `AudioTagAdapter`, `VariationSynthesizerService`, `FingerprintBuilderService`, `AudioSplitterService`, or `LocalMatcherService` resolves `ffmpeg`, `ffprobe`, `fpcalc`, or `winget`
- **THEN** each caller SHALL pass the canonical extensionless `BIN_NAME_*` constant to `BinaryLocator.locate()`.

#### Scenario: Windows callers resolve .exe transparently from extensionless constants
- **GIVEN** an Asterismo runtime on Windows (`sys.platform == "win32"`) with `ffmpeg.exe`, `ffprobe.exe`, or `fpcalc.exe` installed
- **WHEN** callers pass `BIN_NAME_FFMPEG`, `BIN_NAME_FFPROBE`, or `BIN_NAME_FPCALC`
- **THEN** `BinaryLocator.locate()` SHALL resolve the corresponding `.exe` binary without requiring `.exe` in the constant.

#### Scenario: Missing winget on Linux or macOS reports MISSING gracefully
- **GIVEN** a Linux or macOS environment where `winget` is not installed
- **WHEN** `DependencyDoctorService.check_binary(DEP_KEY_WINGET, BIN_NAME_WINGET, "--version")` or `DoctorWorker.run_diagnostics()` runs
- **THEN** it SHALL return `DependencyState.MISSING` without raising an exception.

### Requirement: Cross-Platform Binary Name Normalization in BinaryLocator
`BinaryLocator.locate()` SHALL normalize binary names per host OS: appending `.exe` as primary candidate on Windows, stripping trailing `.exe` (case-insensitive) and searching only extensionless names on POSIX, and returning `None` for empty or invalid names.

#### Scenario: Windows appends .exe first and falls back to exact name
- **GIVEN** `sys.platform == "win32"` and a local `bin_dir` containing `ffmpeg.exe`
- **WHEN** `BinaryLocator(bin_dir).locate("ffmpeg")` is called
- **THEN** it SHALL resolve `<bin_dir>/ffmpeg.exe`; if an input already ends with `.exe` (case-insensitive), it SHALL search that exact filename.

#### Scenario: POSIX strips .exe and never matches Windows PE binaries
- **GIVEN** `sys.platform != "win32"` (Linux or macOS) and a `bin_dir` containing `fpcalc.exe` (even with executable permissions set) and either a POSIX executable `fpcalc` or no `fpcalc`
- **WHEN** `BinaryLocator(bin_dir).locate("fpcalc.exe")` or `locate("fpcalc")` is called
- **THEN** it SHALL strip `.exe`, ignore `fpcalc.exe`, and return `<bin_dir>/fpcalc` if executable (or `None` / next tier if absent).

#### Scenario: Non-executable POSIX file is skipped
- **GIVEN** a Linux or macOS `bin_dir` containing a file named `ffmpeg` without the executable bit (`os.X_OK` is `False`)
- **WHEN** `BinaryLocator(bin_dir).locate("ffmpeg")` runs
- **THEN** that non-executable file SHALL be skipped and lookup SHALL continue to subsequent search tiers or return `None`.

#### Scenario: Empty, whitespace, or bare extension input returns None
- **GIVEN** any operating system (Windows, Linux, or macOS)
- **WHEN** `BinaryLocator.locate()` is called with `""`, `"   "`, or `".exe"`
- **THEN** it SHALL return `None` immediately without invoking filesystem lookups or raising an exception.

### Requirement: Deterministic Search Priority Including Frozen _MEIPASS Binaries
`BinaryLocator.locate()` SHALL search executable directories in deterministic priority order: (1) configured `bin_dir`, (2) `Path(sys._MEIPASS) / BIN_DIRNAME` when frozen, (3) CWD fallback `Path(BIN_DIRNAME).resolve()` (deduplicated), and (4) system `PATH` via `shutil.which`.

#### Scenario: Configured workspace bin_dir overrides bundled _MEIPASS/bin
- **GIVEN** a frozen runtime (`sys.frozen == True` with `sys._MEIPASS`) where both configured `bin_dir` and `Path(sys._MEIPASS) / "bin"` contain a valid executable for `ffmpeg`
- **WHEN** `BinaryLocator(bin_dir).locate("ffmpeg")` is called
- **THEN** it SHALL return the executable from the configured `bin_dir`.

#### Scenario: Frozen runtime resolves bundled _MEIPASS/bin when workspace bin_dir lacks the tool
- **GIVEN** a frozen runtime (`sys.frozen == True` with `sys._MEIPASS`) where `bin_dir` does not contain `fpcalc` but `Path(sys._MEIPASS) / "bin"` contains an executable `fpcalc` (or `fpcalc.exe` on Windows)
- **WHEN** `BinaryLocator(bin_dir).locate("fpcalc")` is called
- **THEN** it SHALL return the resolved executable from `Path(sys._MEIPASS) / "bin"` before falling back to CWD `bin/` or system `PATH`.

#### Scenario: Non-frozen runtime ignores _MEIPASS and falls back through CWD bin and PATH
- **GIVEN** a non-frozen runtime (`sys.frozen` absent or `False`) where `bin_dir` does not contain `ffmpeg`
- **WHEN** `BinaryLocator(bin_dir).locate("ffmpeg")` is called
- **THEN** it SHALL skip `_MEIPASS`, check CWD `bin/` if distinct from `bin_dir`, and fall back to `shutil.which`, returning `None` if absent everywhere.

### Requirement: Bundled FFmpeg Location Propagation to yt-dlp
`YtDlpAdapter` SHALL accept an optional `ffmpeg_location: Path | None = None` parameter and pass `ffmpeg_location` in `YoutubeDL` options when provided, and `HarvesterService` SHALL propagate the `BinaryLocator`-resolved `BIN_NAME_FFMPEG` parent directory to `YtDlpAdapter` so bundled FFmpeg works without system `PATH`.

#### Scenario: YtDlpAdapter configures ffmpeg_location when provided
- **GIVEN** a `YtDlpAdapter` constructed with `ffmpeg_location=Path("/bundle/_internal/bin")` (or a Windows path such as `Path("C:/Asterismo/_internal/bin")`)
- **WHEN** `YtDlpAdapter` builds `YoutubeDL` options
- **THEN** the options dictionary SHALL include `"ffmpeg_location": str(ffmpeg_location)`.

#### Scenario: YtDlpAdapter omits ffmpeg_location when absent
- **GIVEN** a `YtDlpAdapter` constructed with `ffmpeg_location=None` (default)
- **WHEN** `YtDlpAdapter` builds `YoutubeDL` options
- **THEN** `"ffmpeg_location"` SHALL NOT be added to the options dictionary (unless explicitly supplied in `extra_opts`), preserving backwards-compatible default `yt-dlp` discovery.

#### Scenario: HarvesterService propagates BinaryLocator ffmpeg directory on Windows and Linux
- **GIVEN** a `HarvesterService` whose splitter's `BinaryLocator` resolves `BIN_NAME_FFMPEG` to a bundled executable path on Windows or Linux
- **WHEN** `HarvesterService` constructs its default `YtDlpAdapter`
- **THEN** it SHALL pass the resolved FFmpeg executable's parent directory as `ffmpeg_location`, and if `BinaryLocator.locate(BIN_NAME_FFMPEG)` returns `None`, it SHALL pass `None` without raising an error.

### Requirement: Frozen External Subprocess Environment Sanitization
All external binary launches from a frozen PyInstaller runtime (`SilentProcessRunner`, `binary_provisioner.verify_binaries()`, and `audfprint/audio_read.py`) SHALL sanitize dynamic-linker paths via `src/core/process/env_utils.py`—restoring `LD_LIBRARY_PATH_ORIG` on Linux and `DYLD_LIBRARY_PATH_ORIG` on macOS (or removing them if unset) and setting `PYINSTALLER_RESET_ENVIRONMENT="1"`—while preserving them for self-executable spawns (`--audfprint-worker`).

#### Scenario: Frozen Linux external binary restores LD_LIBRARY_PATH_ORIG
- **GIVEN** a frozen Linux runtime (`sys.frozen == True`, `sys.platform.startswith("linux")`) with `LD_LIBRARY_PATH="/tmp/_MEI/internal"` and `LD_LIBRARY_PATH_ORIG="/usr/lib/custom"`
- **WHEN** `SilentProcessRunner`, `binary_provisioner.verify_binaries()`, or `audio_read.FFmpegAudioFile` spawns an external binary such as `/usr/bin/ffmpeg`
- **THEN** the child environment SHALL set `LD_LIBRARY_PATH="/usr/lib/custom"` and `PYINSTALLER_RESET_ENVIRONMENT="1"` without mutating the parent process `os.environ`.

#### Scenario: Frozen Linux external binary removes LD_LIBRARY_PATH when LD_LIBRARY_PATH_ORIG is absent
- **GIVEN** a frozen Linux runtime with `LD_LIBRARY_PATH="/tmp/_MEI/internal"` and `LD_LIBRARY_PATH_ORIG` unset
- **WHEN** an external binary is spawned via `SilentProcessRunner`, `verify_binaries()`, or `audio_read.FFmpegAudioFile`
- **THEN** `LD_LIBRARY_PATH` SHALL be absent from the child environment and `PYINSTALLER_RESET_ENVIRONMENT` SHALL be `"1"`.

#### Scenario: Frozen macOS external binary restores DYLD_LIBRARY_PATH_ORIG
- **GIVEN** a frozen macOS runtime (`sys.frozen == True`, `sys.platform == "darwin"`) with `DYLD_LIBRARY_PATH="/bundle/_internal"` and `DYLD_LIBRARY_PATH_ORIG` set or unset
- **WHEN** an external binary is spawned via the shared environment sanitizer
- **THEN** `DYLD_LIBRARY_PATH` SHALL be restored to `DYLD_LIBRARY_PATH_ORIG` (or removed if unset) and `PYINSTALLER_RESET_ENVIRONMENT` SHALL be `"1"`.

#### Scenario: Frozen self-executable preserves loader path while child audio_read sanitizes it
- **GIVEN** a frozen Linux runtime launching `[sys.executable, "--audfprint-worker", ...]`
- **WHEN** `SilentProcessRunner` spawns the worker and the worker's `audio_read.FFmpegAudioFile` subsequently spawns `/usr/bin/ffmpeg`
- **THEN** the `--audfprint-worker` process SHALL retain PyInstaller's `LD_LIBRARY_PATH` to boot Python, whereas its child `ffmpeg` process SHALL receive the sanitized host `LD_LIBRARY_PATH`.

#### Scenario: Smoke verification hides console windows on Windows
- **GIVEN** a Windows host (`sys.platform == "win32"`) running `binary_provisioner.verify_binaries()`
- **WHEN** verification executes `ffmpeg`, `ffprobe`, and `fpcalc`
- **THEN** it SHALL pass Win32 `CREATE_NO_WINDOW` / `SW_HIDE` flags alongside the sanitized environment so no transient console window flashes.

### Requirement: Exact PATH Prepending and Explicit FFmpeg Propagation to audfprint
`FingerprintBuilderService` and `LocalMatcherService` SHALL prepend the `BinaryLocator`-resolved `ffmpeg` parent directory to `PATH` using `os.pathsep`-delimited deduplication (never substring matching) and SHALL propagate the resolved executable path via `ASTERISMO_FFMPEG_BIN` so `audio_read.FFmpegAudioFile` invokes the exact located FFmpeg binary across Windows, Linux, and macOS.

#### Scenario: PATH entry substring collision still prepends bin_dir at index zero
- **GIVEN** an environment where `PATH` contains `/home/user/bin_extra:/usr/bin` and `BinaryLocator.locate(BIN_NAME_FFMPEG)` resolves `/home/user/bin/ffmpeg`
- **WHEN** `FingerprintBuilderService` or `LocalMatcherService` prepares the environment for `audfprint`
- **THEN** `/home/user/bin` SHALL be placed at position 0 of `PATH` (split on `os.pathsep`) without duplicates, taking precedence over `/usr/bin`.

#### Scenario: audio_read honors ASTERISMO_FFMPEG_BIN when set and falls back to ffmpeg
- **GIVEN** `ASTERISMO_FFMPEG_BIN` set to an explicit executable path (such as `/opt/asterismo/bin/ffmpeg` or `C:\Asterismo\bin\ffmpeg.exe`) versus unset
- **WHEN** `audio_read.FFmpegAudioFile` constructs its `subprocess.Popen` command
- **THEN** it SHALL use the `ASTERISMO_FFMPEG_BIN` executable when set and non-empty, and fall back to `"ffmpeg"` when unset.
