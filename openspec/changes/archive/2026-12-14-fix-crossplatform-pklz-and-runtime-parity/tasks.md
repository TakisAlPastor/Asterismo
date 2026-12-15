# Tasks

## 1. Centralized Frozen Subprocess & Path Helpers

- [x] 1.1 Write failing unit tests in `tests/unit/test_env_utils.py` covering `sanitize_frozen_external_env()` (frozen Linux with `LD_LIBRARY_PATH_ORIG` set vs unset, frozen macOS with `DYLD_LIBRARY_PATH_ORIG` set vs unset, `PYINSTALLER_RESET_ENVIRONMENT="1"`, self-executable preservation, and unfrozen no-op), `prepend_path_dir()` (`os.pathsep`-delimited deduplication and substring-collision handling), and `extract_crossplatform_filename()` (Windows `\` paths, POSIX `/` paths, mixed separators, bare names); verify tests fail before implementation (`uv run pytest tests/unit/test_env_utils.py`).
- [x] 1.2 Implement stdlib-only `src/core/process/env_utils.py` (zero third-party or PySide6 imports) and add `ENV_ASTERISMO_FFMPEG_BIN`, `ENV_DYLD_LIBRARY_PATH`, `ENV_DYLD_LIBRARY_PATH_ORIG`, and `ENV_PYINSTALLER_RESET_ENVIRONMENT` constants in `src/core/config/constants.py`; verify `uv run pytest tests/unit/test_env_utils.py` passes.
- [x] 1.3 Refactor `SilentProcessRunner._sanitize_frozen_linux_env()` in `src/core/process/runner.py` and `verify_binaries()` in `src/core/process/binary_provisioner.py` (adding sanitized env and Win32 `CREATE_NO_WINDOW`/`SW_HIDE` flags) to use `sanitize_frozen_external_env()`; add/update unit tests in `tests/unit/test_silent_runner.py` and `tests/unit/test_binary_provisioner.py` and verify `uv run pytest tests/unit/test_silent_runner.py tests/unit/test_binary_provisioner.py` passes.

## 2. Vendored audfprint Cross-Platform & Integrity Patches

- [x] 2.1 Write failing unit/integration tests in `tests/unit/test_frozen_audfprint_runtime.py` and `tests/integration/test_m2_pklz_pipeline.py` covering: (a) `audio_read.FFmpegAudioFile` sanitizing `LD_LIBRARY_PATH` under simulated frozen Linux against real `ffmpeg` and honoring `ASTERISMO_FFMPEG_BIN`, (b) `audio_read._get_info()` handling paths/metadata containing `"audio:"` and surfacing stderr preview on EOF, (c) `audfprint_analyze.Analyzer.ingest()` skipping `hashtable.store()` when zero hashes are extracted, (d) `audfprint.py` handling `soundfiletotaldur == 0.0` without `ZeroDivisionError`, and (e) `audfprint_match.process_info()` working on POSIX (`psutil.Process.memory_info()` / `cpu_times()`); verify new tests fail before implementation.
- [x] 2.2 Apply minimal targeted patches to `src/core/fingerprinter/audfprint/audio_read.py` (frozen env sanitization with inline stdlib fallback, `ASTERISMO_FFMPEG_BIN` override, `Stream #... Audio:` regex header matching, stderr preview on EOF), `audfprint_analyze.py` (skip empty `store()`), `audfprint.py` (zero-duration guard), and `audfprint_match.py` (portable `process_info()`) while preserving all `AUDFPRINT_INTEGRITY_MARKERS`; verify `uv run pytest tests/unit/test_frozen_audfprint_runtime.py tests/unit/test_dependency_doctor.py tests/integration/test_m2_pklz_pipeline.py` passes.

## 3. `.pklz` Zero-Hash Rejection, FFmpeg Propagation & Harvester Logging

- [x] 3.1 Write failing unit tests in `tests/unit/test_splitter_and_builder.py`, `tests/unit/test_local_matcher.py`, and `tests/unit/test_harvester_service.py` covering: (a) rejecting 0-hash batches with `FingerprintBuilderError` (both in-process and subprocess) without writing `.pklz`/`.tmp` files or cataloging, (b) partial batches excluding unreadable tracks from `ht.names` and using a single `.pklz.tmp` suffix, (c) `ASTERISMO_FFMPEG_BIN` and `prepend_path_dir()` propagation in `FingerprintBuilderService` and `LocalMatcherService`, (d) Windows-style path sanitization in `_sanitize_hashtable_names()`, and (e) per-batch track/hash/unreadable logging in `HarvesterService.run_local_disk_folder()`; verify new tests fail before implementation.
- [x] 3.2 Implement the builder, local matcher, and harvester updates in `src/core/fingerprinter/builder.py`, `src/core/matcher/local_matcher.py`, and `src/core/harvester/service.py`; verify `uv run pytest tests/unit/test_splitter_and_builder.py tests/unit/test_local_matcher.py tests/unit/test_harvester_service.py` passes.

## 4. Cross-Platform Track Display & Audio Discovery Parity

- [x] 4.1 Write failing unit tests in `tests/unit/test_candidate_reconciler.py`, `tests/unit/test_scanner_view.py`, and `tests/unit/test_matcher_worker.py` covering: (a) `CandidateReconciler` discovering `.mp4` and `.webm` files and ignoring hidden `.staging_task_*` subdirectories, and (b) `ScannerView` and `MatcherWorker` extracting bare filenames from Windows-authored `C:\...` track strings on POSIX; verify new tests fail before implementation.
- [x] 4.2 Update `AUDIO_EXTENSIONS_SUPPORTED` in `src/core/config/constants.py`, skip hidden `.`-prefixed directories in `src/core/matcher/candidate_reconciler.py`, and use `extract_crossplatform_filename()` in `src/ui/views/scanner_view.py` and `src/ui/workers/matcher_worker.py`; verify `uv run pytest tests/unit/test_candidate_reconciler.py tests/unit/test_scanner_view.py tests/unit/test_matcher_worker.py` passes.

## 5. PyInstaller Spec & Full Suite Verification

- [x] 5.1 Add `"src.core.process.env_utils"` to `hidden_imports` in `asterismo.spec`, update `tests/unit/test_packaging_spec.py` to assert its inclusion, and verify `uv run pytest tests/unit/test_packaging_spec.py` passes.
- [x] 5.2 Run the complete test suite (`uv run pytest`) and confirm all unit and integration tests pass with zero regressions.
