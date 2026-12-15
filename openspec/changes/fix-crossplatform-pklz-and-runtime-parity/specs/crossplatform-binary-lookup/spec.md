# Spec Delta

## ADDED Requirements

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
