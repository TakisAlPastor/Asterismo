# Design

## Context

See `proposal.md` for motivation and problem summary. Currently, `SilentProcessRunner._sanitize_frozen_linux_env()` strips PyInstaller's `_internal` `LD_LIBRARY_PATH` when spawning external binaries, but vendored `audfprint/audio_read.py` and `binary_provisioner.verify_binaries()` invoke `subprocess` directly. Meanwhile, `audfprint_analyze.ingest()` stores empty track entries on decoding failures, `audfprint.py` divides by `soundfiletotaldur` without guarding zero, and `FingerprintBuilderService` writes and catalogs 0-hash `.pklz` files when all tracks fail.

## Goals / Non-Goals

**Goals:**
- Centralize frozen external-subprocess environment sanitization (Linux `LD_LIBRARY_PATH_ORIG`, macOS `DYLD_LIBRARY_PATH_ORIG`, `PYINSTALLER_RESET_ENVIRONMENT="1"`) in a stdlib-only module reusable across `SilentProcessRunner`, `binary_provisioner`, and `audio_read`.
- Guarantee `FingerprintBuilderService` and `LocalMatcherService` pass the exact `BinaryLocator`-resolved `ffmpeg` executable and cleanly prepended `PATH` to `audio_read`.
- Fail fast instead of writing or cataloging 0-hash `.pklz` databases, while isolating unreadable tracks in partial batches.
- Normalize cross-OS track names, harden FFmpeg stderr parsing against POSIX `:` paths/tags, fix `audfprint_match.process_info()` on POSIX, and align Scanner/Harvester audio discovery.

**Non-Goals:**
- Rewriting `audio_read.py` to use `SilentProcessRunner` (it streams binary PCM via dedicated `QueueReaderThread`s).
- Patching `yt-dlp`: verified `yt_dlp.utils.Popen._fix_pyinstaller_issues()` already restores `LD_LIBRARY_PATH_ORIG` and `DYLD_LIBRARY_PATH_ORIG` and sets `PYINSTALLER_RESET_ENVIRONMENT="1"`.
- Pipeline performance refactors (loop inversion, gzip tuning, async UI loading — tracked in a separate change).

## Decisions

### 1. Stdlib-Only `src/core/process/env_utils.py`
- **Choice**: Create `src/core/process/env_utils.py` using only Python stdlib (`os`, `re`, `sys`, `pathlib`) exporting:
  - `sanitize_frozen_external_env(env: dict[str, str], *, is_self_executable: bool = False) -> dict[str, str]`
  - `prepend_path_dir(env: dict[str, str], directory: Path) -> dict[str, str]`
  - `extract_crossplatform_filename(raw_name: str) -> str`
- **Rationale**: `src/core/process/binary_provisioner.py` and `scripts/fetch_binaries.py` MUST remain stdlib-only and `src/core` strictly decoupled from PySide6. Keeping environment and path helpers in a dedicated stdlib module avoids circular imports and lets `SilentProcessRunner`, `binary_provisioner`, `builder`, `local_matcher`, `scanner_view`, and `matcher_worker` share one canonical implementation.
- **Alternative Considered**: Exporting helpers from `runner.py`. Rejected because `binary_provisioner.py` is designed to be stdlib-only and independent of `SilentProcessRunner`.

### 2. Minimal, Justified Patches to Vendored `audfprint`
Modifying `src/core/fingerprinter/audfprint/` is restricted unless strictly justified. Each of the four targeted edits addresses a concrete cross-platform bug that cannot be fixed cleanly from callers alone:
1. **`audio_read.py`**:
   - Import `sanitize_frozen_external_env` with an inline stdlib fallback (so standalone `python audfprint.py` CLI execution without repo root on `sys.path` still works) and pass the sanitized `env` to `subprocess.Popen`.
   - Resolve the FFmpeg executable from `os.environ.get("ASTERISMO_FFMPEG_BIN") or "ffmpeg"` so `BinaryLocator` selection is deterministic.
   - Replace bare `'audio:' in line` in `_get_info()` with a stream-header match (`re.search(r"stream\s+#\d+:\d+.*audio:", line)`) and accumulate a bounded stderr tail so EOF raises `ValueError` with the actual FFmpeg/linker error message.
   - Preserve the `"-vn"` integrity marker (`AUDFPRINT_INTEGRITY_MARKERS["audio_read.py"]`).
2. **`audfprint_analyze.py`**:
   - In `Analyzer.ingest(hashtable, filename)`, only call `hashtable.store(filename, hashes)` when `len(hashes) > 0`. Otherwise return `(self.soundfiledur, 0)` without mutating `hashtable.names`.
3. **`audfprint.py`**:
   - Guard `tothashes / float(analyzer.soundfiletotaldur)` when `analyzer.soundfiletotaldur <= 0.0` (report `0.0 hashes/sec`) to eliminate `ZeroDivisionError` under `-C`.
   - Preserve the `'reconfigure(encoding="utf-8")'` integrity marker (`AUDFPRINT_INTEGRITY_MARKERS["audfprint.py"]`).
4. **`audfprint_match.py`**:
   - Unify `process_info()` to call `p.memory_info()[0]` and `p.cpu_times()[0]` across all operating systems, removing the broken pre-psutil-2.0 `get_memory_info()` / `get_cpu_times()` POSIX branch.

### 3. Zero-Hash `.pklz` Rejection & Temp Filename Fix
- **Choice**:
  - Compute temporary build path cleanly without duplicating `.pklz` (e.g., `output_pklz.with_name(f"{output_pklz.stem}{PKLZ_TEMP_SUFFIX}")` when `output_pklz.suffix == PKLZ_EXTENSION`, else `output_pklz.with_name(f"{output_pklz.name}.tmp")`).
  - In `build_batch_inprocess()`: after the file loop, check `int(np.sum(ht.counts)) == 0`; if zero, raise `FingerprintBuilderError` before saving.
  - In `build_batch_subprocess()`: after single-part or `newmerge` produces `tmp_pklz`, inspect `tmp_pklz` (or verify `total_hashes > 0` during sanitization); if zero, unlink `tmp_pklz` and raise `FingerprintBuilderError` before `os.replace()`.
  - In `HarvesterService.run_local_disk_folder()`: emit per-batch log lines (`pklz_path.name`, `track_count`, `total_hashes`, and `unreadable_files` count if non-empty), matching `run_queue()`.
- **Alternative Considered**: Allowing empty `.pklz` files with a UI warning. Rejected because a 0-hash `.pklz` can never match anything and misleads users into thinking their library is indexed.

### 4. Cross-Platform Filenames, Extensions & Staging Isolation
- **Choice**:
  - `extract_crossplatform_filename(raw_name)` splits on both `/` and `\` and returns the last non-empty segment (falling back to `raw_name`), used in `builder._sanitize_hashtable_names()`, `ScannerView`, and `MatcherWorker`.
  - Add `.mp4` and `.webm` to `AUDIO_EXTENSIONS_SUPPORTED` in `src/core/config/constants.py` so Scanner and Harvester recognize identical formats.
  - In `CandidateReconciler.reconcile_directory()`, skip any file whose path relative to `resolved_root` has a parent directory part starting with `.` (ignoring `.staging_task_*` and hidden VCS/system directories).

### 5. SQLite Schema Migrations
- **No SQLite schema migration is required.** No tables, columns, or indexes change. Any pre-existing 0-hash entries in a user's `pklz_catalog` remain backwards-compatible and can be removed via "Clean Missing" or overwritten by rebuilding the `.pklz`.

### 6. Qt Worker & Threading Boundaries
- Environment sanitization builds a fresh per-subprocess `env` copy rather than mutating parent `os.environ["LD_LIBRARY_PATH"]`, preserving thread safety when concurrent threads launch external tools alongside `--audfprint-worker` subprocesses.
- `HarvesterWorker`, `MatcherWorker`, `CatalogWorker`, and `DoctorWorker` QThread lifecycles, cooperative cancellation (`threading.Event`), and `WORKER_SHUTDOWN_TIMEOUT_MS` teardown contracts remain unchanged.

### 7. PyInstaller Packaging Impact
- Add `"src.core.process.env_utils"` to `hidden_imports` in `asterismo.spec` and assert its presence in `tests/unit/test_packaging_spec.py`.
- Lean release packaging (`binaries = []`, `packaging/binaries.json` bundled, no `ffmpeg`/`ffprobe`/`fpcalc` bundled) remains unchanged.
- Verify frozen Linux `LD_LIBRARY_PATH` sanitization against real `ffmpeg` inside `pytest` (run on `ubuntu-latest` and `windows-latest` in `.github/workflows/ci.yml`).

## Risks / Trade-offs

- **[Risk] Standalone `audfprint.py` invocation without repo root on `PYTHONPATH`** -> Mitigated by inline stdlib fallback inside `audio_read.py` if `src.core.process.env_utils` cannot be imported.
- **[Risk] Stricter FFmpeg stderr regex misses unusual FFmpeg builds** -> Mitigated by matching case-insensitive `r"stream\s+#\d+:\d+.*audio:"` (stable across FFmpeg 4.x–9.x) and surfacing captured stderr preview if EOF is reached.
- **[Risk] Failing fast on 0-hash batches breaks tests expecting silent empty `.pklz`** -> Mitigated by auditing existing unit/integration tests and updating expectations explicitly via TDD.

## Migration Plan

No data migration is needed. Rollback is a standard git revert; `.pklz` and SQLite formats are unchanged.
