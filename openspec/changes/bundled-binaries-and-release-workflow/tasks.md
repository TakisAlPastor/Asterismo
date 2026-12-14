# Tasks

## 1. Binary Manifest & Provisioning CLI (TDD)

- [x] 1.1 Write unit tests in `tests/unit/test_fetch_binaries.py` covering manifest schema validation (valid `win-x64`/`linux-x64`, missing required fields, unsupported platform), SHA-256 verification and mismatch abort, zip-slip and tar path-traversal rejection, atomic extraction with POSIX `0o755` mode, idempotent reuse vs `--force`, `THIRD_PARTY_LICENSES.txt` generation, and `--verify` smoke checks (including `rubberband` filter presence/absence); confirm tests fail before implementation (`uv run pytest tests/unit/test_fetch_binaries.py`).
- [x] 1.2 Create `packaging/binaries.json` with verified pinned `win-x64` and `linux-x64` entries for `ffmpeg`/`ffprobe` (`BtbN/FFmpeg-Builds` month-end GPL static builds with `librubberband`) and `fpcalc` (`acoustid/chromaprint` official GitHub Releases), including exact SHA-256 checksums, member mappings, and license/source attribution metadata; validate JSON structure via test suite.
- [x] 1.3 Implement stdlib-only `scripts/fetch_binaries.py` supporting `--platform`, `--bin-dir`, `--manifest`, `--force`, and `--verify`, and confirm all tests in `tests/unit/test_fetch_binaries.py` pass (`uv run pytest tests/unit/test_fetch_binaries.py`).

## 2. AppImage-Safe Writable Runtime Base Directory (TDD)

- [x] 2.1 Add unit tests in `tests/unit/test_main_shutdown.py` (or `tests/unit/test_runtime_base_dir.py`) verifying `resolve_runtime_base_dir()` for frozen Linux AppImage (`XDG_DATA_HOME` set vs unset/empty), frozen Windows portable (even with `APPIMAGE` set), frozen non-AppImage Linux portable `.tar.gz`, unfrozen source mode (even with `APPIMAGE` set), and explicit `base_dir` override in `_bootstrap_with_resources()`; confirm tests fail before implementation.
- [x] 2.2 Implement `resolve_runtime_base_dir()` in `src/main.py` and wire `_bootstrap_with_resources()` to use it when `base_dir is None`; verify tests pass (`uv run pytest tests/unit/test_main_shutdown.py`).

## 3. Bundled FFmpeg Location Propagation to yt-dlp (TDD)

- [x] 3.1 Add unit tests in `tests/unit/test_ytdlp_and_crawler.py` and `tests/unit/test_harvester_service.py` verifying `YtDlpAdapter` emits `ffmpeg_location` when provided, omits it when `None`, allows `extra_opts` override, and receives the `BinaryLocator`-resolved FFmpeg parent directory from `HarvesterService` (or `None` when absent); confirm tests fail before implementation.
- [x] 3.2 Update `YtDlpAdapter.__init__()` / `_build_opts()` in `src/core/harvester/ytdlp_adapter.py` and default `ytdlp_factory` in `src/core/harvester/service.py`; verify tests pass (`uv run pytest tests/unit/test_ytdlp_and_crawler.py tests/unit/test_harvester_service.py`).

## 4. PyInstaller Spec & Packaging Assets (TDD)

- [x] 4.1 Extend `tests/unit/test_packaging_spec.py` to assert `upx=False` on both `EXE` and `COLLECT` and verify `packaging/THIRD_PARTY_LICENSES.txt` is collected into `datas` targeting `"."` when present without entering `binaries`; confirm new assertions fail before updating `asterismo.spec`.
- [x] 4.2 Update `asterismo.spec` (`upx=False` on `EXE` and `COLLECT`, conditional `packaging/THIRD_PARTY_LICENSES.txt` entry in `datas`), generate `packaging/THIRD_PARTY_LICENSES.txt`, and add Linux AppDir assets under `packaging/linux/` (`asterismo.desktop`, executable `AppRun`, and application icon); verify `uv run pytest tests/unit/test_packaging_spec.py` passes.

## 5. Repository Hygiene & Developer Documentation

- [x] 5.1 Update `.gitignore` to ignore `bin/*` while preserving `!bin/.gitkeep`, create `bin/.gitkeep`, and remove `bin/fpcalc.exe` from the working tree (without creating any Git commit); verify `git status` shows no tracked binaries under `bin/` except removal of `bin/fpcalc.exe` and addition of `bin/.gitkeep`.
- [x] 5.2 Document local external binary provisioning (`uv run python scripts/fetch_binaries.py --verify`) and supported release formats in `README.md`, and verify the documented command syntax matches `scripts/fetch_binaries.py --help`.

## 6. Automated Multi-Platform Release Workflow & Integration Verification

- [x] 6.1 Add unit test `tests/unit/test_release_workflow.py` validating `.github/workflows/release.yml` invariants (triggers `v*` tag + `workflow_dispatch`, least-privilege permissions with `contents: write` scoped to `publish`, `windows-latest` portable `.zip` job, `ubuntu-22.04` `.tar.gz` + `.AppImage` job, pre-build `--verify` and post-build `--audfprint-worker --version` smoke checks, and `SHA256SUMS.txt` generation); confirm test fails before creating the workflow.
- [x] 6.2 Create `.github/workflows/release.yml` implementing `build-windows`, `build-linux`, and `publish` jobs per `design.md` and `specs/external-binary-provisioning-and-release/spec.md`; verify `uv run pytest tests/unit/test_release_workflow.py` passes.
- [x] 6.3 Run the full test suite (`uv run pytest`) and verify all unit and integration tests pass with zero regressions.

## Workflow follow-up

- Test `.github/workflows/release.yml` via manual `workflow_dispatch` dry-run on GitHub Actions before tagging the first `v*` release.
- Archive the change with `/openspec-archive-change` after implementation and review are complete.
