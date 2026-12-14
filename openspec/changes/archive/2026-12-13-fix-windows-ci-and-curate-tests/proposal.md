# Proposal

## Why

The Windows GitHub Actions CI job (`windows-latest`) currently fails on 3 of 379 tests while Linux passes:
1. `SilentProcessRunner` decodes subprocess pipes as UTF-8, but child Python processes on Windows default to the local ANSI codepage (`cp1252`), crashing on Unicode output (`test_silent_runner.py`).
2. `test_dependency_doctor.py` and `test_packaging_spec.py` monkeypatch `sys.platform = "linux"` on Windows NTFS while still invoking `Path.chmod()` and real `os.access(..., os.X_OK)`—a partial OS-boundary mock that fails because NTFS ignores POSIX execute bits.

At the same time, the test suite has grown to 37 files (~13,300 lines) with 314 private-attribute (`._*`) accesses heavily concentrated in brittle UI presentation tests (e.g., `test_scanner_view.py` at 1,156 lines, plus pure visual tests like `test_theme.py` and `test_log_console.py`). Fixing Windows CI and curating the suite now restores green cross-platform CI and shifts testing effort to high-signal, refactor-resilient seams.

## What Changes

- **Force UTF-8 in `SilentProcessRunner`**: Inject `PYTHONUTF8="1"` and `PYTHONIOENCODING="utf-8"` (via named constants) into child subprocess environments before applying explicit caller `env` overrides.
- **Fix POSIX executable-bit test boundaries**: Simulate `os.access` consistently when testing simulated POSIX branches on Windows hosts, and guard real-filesystem `chmod` permission tests to run on POSIX hosts (Linux/macOS CI).
- **Curate UI and integration tests to critical seams**:
  - Delete pure presentation tests (`test_theme.py`, `test_log_console.py`, `test_settings_view.py`).
  - Extract `CatalogWorker` tests to `test_catalog_worker.py`, move cross-view signal wiring to `test_window_lifecycle.py`, and remove `test_database_catalog_view.py`.
  - Prune `test_scanner_view.py`, `test_harvester_view_lifecycle.py`, `test_m1_vertical_slice.py`, and `test_m2_vertical_slice.py` to keep only critical seams (`QThread` lifecycle/shutdown, worker contracts, shared runner/locator propagation, quota/scan guards, and vertical persistence/pipeline flows).
  - Remove arbitrary module-count assertions in `test_packaging_spec.py`.

## Capabilities

### New Capabilities
*(None)*

### Modified Capabilities
- `reproducible-dev-and-ci-baseline`: Require child Python UTF-8 environment propagation in `SilentProcessRunner`, complete OS-boundary simulation for POSIX executable-bit tests on Windows hosts, and a seam-focused UI testing policy excluding purely visual/presentation assertions.

## Non-Goals

- Do **not** replace `os.access(..., os.X_OK)` with `stat.S_IX*` in `BinaryLocator` or `asterismo.spec` (Windows NTFS `chmod(0o755)` never sets `S_IXUSR` on extensionless files such as `ffmpeg` or `fpcalc`, which would break simulated POSIX tests on Windows and degrade POSIX ACL/`noexec` fidelity).
- Do **not** refactor `src/ui/` production widgets or extract new ViewModels.
- Do **not** modify vendored `audfprint` internals or unrelated `src/core/` behavior.

## Key Risks

- **Accidental loss of spec-backed regression coverage**: Mitigated by mapping every kept, moved, or deleted test against `openspec/specs/` (especially `qt-worker-and-process-lifecycle`, `crossplatform-binary-lookup`, `pyinstaller-frozen-runtime`, and `reproducible-dev-and-ci-baseline`).
- **Breaking explicit caller `env` overrides in `SilentProcessRunner`**: Mitigated by applying UTF-8 defaults before merging caller-provided `env`.

## Impact

- Production code: `src/core/config/constants.py`, `src/core/process/runner.py`.
- Test suite: edits/removals across `tests/unit/` and `tests/integration/`; new `tests/unit/test_catalog_worker.py`.
- No changes to `asterismo.spec`, `pyproject.toml`, `uv.lock`, or `.github/workflows/ci.yml`.
