# Proposal

## Why

Frozen Linux builds (AppImage and `.tar.gz`, compiled on `ubuntu-22.04`) set PyInstaller's `LD_LIBRARY_PATH` to `_internal/`. Although `SilentProcessRunner` restores `LD_LIBRARY_PATH_ORIG` for external tools (so Dependency Doctor reports `/usr/bin/ffmpeg` as `OK`), vendored `audfprint/audio_read.py` spawns `ffmpeg` directly without sanitizing `LD_LIBRARY_PATH`, causing `/usr/bin/ffmpeg` to fail on newer Linux distributions with `libstdc++`/`GLIBCXX` mismatches. Because `audfprint` swallows errors under `fail_on_error=False`/`-C` and still inserts empty track entries, Asterismo silently writes and catalogs broken `.pklz` databases with `0` hashes (or crashes with `ZeroDivisionError` in subprocess mode). Additional Windows/Linux parity bugs also affect `PATH` prepending, cross-OS track name sanitization, POSIX `:` paths in FFmpeg header parsing, `binary_provisioner` smoke checks, `audfprint_match.process_info()`, and Scanner/Harvester audio discovery.

## What Changes

- Add a stdlib-only `src/core/process/env_utils.py` module providing `sanitize_frozen_external_env()` (restoring `LD_LIBRARY_PATH_ORIG` on Linux and `DYLD_LIBRARY_PATH_ORIG` on macOS, plus `PYINSTALLER_RESET_ENVIRONMENT="1"`), `os.pathsep`-aware `prepend_path_dir()`, and `extract_crossplatform_filename()` (handling both `/` and `\`).
- Wire `sanitize_frozen_external_env()` into `SilentProcessRunner`, `binary_provisioner.verify_binaries()` (plus Win32 `CREATE_NO_WINDOW`), and vendored `audio_read.py` (with standalone stdlib fallback). Propagate `ASTERISMO_FFMPEG_BIN` and exact `PATH` prepending from `FingerprintBuilderService` and `LocalMatcherService` to `audio_read.py`.
- Apply strictly justified minimal patches to vendored `audfprint` (preserving all `AUDFPRINT_INTEGRITY_MARKERS`):
  - `audio_read.py`: frozen env sanitization, `ASTERISMO_FFMPEG_BIN` override, stricter `Stream #... Audio:` header parsing (safe for Linux `:` paths/tags), and stderr preview on EOF.
  - `audfprint_analyze.py`: skip `hashtable.store()` when `len(hashes) == 0` to prevent phantom 0-hash tracks.
  - `audfprint.py`: guard `soundfiletotaldur <= 0.0` against `ZeroDivisionError`.
  - `audfprint_match.py`: use `psutil.Process.memory_info()` and `cpu_times()` on all platforms.
- Reject 0-hash `.pklz` builds in `FingerprintBuilderService` (in-process and subprocess) with `FingerprintBuilderError` instead of saving/cataloging empty archives; fix `.pklz.pklz.tmp` double suffix; log per-batch stats and unreadable counts in `HarvesterService.run_local_disk_folder()`.
- Normalize track display names with `extract_crossplatform_filename()` in `builder.py`, `scanner_view.py`, and `matcher_worker.py`; align `AUDIO_EXTENSIONS_SUPPORTED` with `SUPPORTED_AUDIO_EXTENSIONS` (adding `.mp4`, `.webm`) and skip hidden/staging directories (`.staging_task_*`) in `CandidateReconciler`.
- Add `src.core.process.env_utils` to `asterismo.spec` `hidden_imports` and add cross-platform unit/integration tests covering frozen `LD_LIBRARY_PATH` sanitization.

## Capabilities

### New Capabilities
- `pklz-build-integrity-and-parity`: Rejects zero-hash `.pklz` outputs, prevents phantom tracks and `ZeroDivisionError`, normalizes cross-OS track names, hardens FFmpeg stderr parsing and `psutil` stats, and aligns Scanner/Harvester audio discovery.

### Modified Capabilities
- `crossplatform-binary-lookup`: Centralizes frozen external-subprocess env sanitization across `SilentProcessRunner`, `binary_provisioner`, and `audio_read`, and enforces exact `PATH` prepending plus explicit `ASTERISMO_FFMPEG_BIN` propagation.
- `pyinstaller-frozen-runtime`: Registers `src.core.process.env_utils` in `asterismo.spec` and guarantees frozen `--audfprint-worker` subprocesses sanitize `LD_LIBRARY_PATH` when spawning external `ffmpeg`.

## Non-Goals

- Performance optimizations (scanner loop inversion, gzip tuning, UI async refactors — tracked separately).
- Modifying `yt-dlp` internals (`yt_dlp.utils.Popen._fix_pyinstaller_issues` already restores `LD_LIBRARY_PATH_ORIG` and `DYLD_LIBRARY_PATH_ORIG`).
- Changing the `.pklz` binary format or introducing SQLite schema migrations.

## Key Risks

- **Vendored `audfprint` patches**: Could regress standalone subprocess invocation or integrity markers; mitigated by keeping edits minimal, preserving `AUDFPRINT_INTEGRITY_MARKERS`, adding a stdlib fallback in `audio_read.py`, and testing both modes.
- **Surfacing previously hidden decoding failures**: Rejecting 0-hash `.pklz` outputs fails fast where silent empty files were previously written; mitigated by actionable stderr diagnostics and allowing partial batches with `> 0` hashes.

## Impact

- `src/core/process/env_utils.py` (new), `runner.py`, `binary_provisioner.py`
- `src/core/fingerprinter/builder.py`, `audfprint/{audio_read,audfprint_analyze,audfprint,audfprint_match}.py`
- `src/core/matcher/{local_matcher,candidate_reconciler}.py`, `src/core/harvester/service.py`, `src/core/config/constants.py`
- `src/ui/views/scanner_view.py`, `src/ui/workers/matcher_worker.py`, `asterismo.spec`, and `tests/`
