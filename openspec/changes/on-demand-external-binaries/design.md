# Design

## Context

See `proposal.md` for motivation and scope. Asterismo currently resolves external CLI tools (`ffmpeg`, `ffprobe`, `fpcalc`) via `BinaryLocator` in deterministic order (`bin_dir` -> `_MEIPASS/bin` -> CWD `bin/` -> system `PATH`), persists workspace paths (including `paths.bin_dir`) in SQLite, and resolves writable runtime roots via `resolve_runtime_base_dir()` (`$XDG_DATA_HOME/Asterismo` for Linux AppImage, `<exe_dir>` for portable builds, repo root for source). `scripts/fetch_binaries.py` already implements stdlib-only SHA-256 verification, zip-slip/tar traversal protection, and atomic binary extraction using `packaging/binaries.json`.

## Goals / Non-Goals

**Goals:**
- Decouple verified binary downloading from release build time by moving the stdlib provisioning engine into `src/core/process/binary_provisioner.py`.
- Keep PyInstaller releases free of third-party OS binaries and `THIRD_PARTY_LICENSES.txt` while shipping `packaging/binaries.json` as read-only metadata.
- Provide a responsive, cancellable hybrid setup flow in `DependencyDoctorView` / `DoctorWorker` plus a non-blocking startup banner in `MainWindow`.
- Ensure system-installed `ffmpeg` builds lacking `librubberband` degrade gracefully to `asetrate + atempo + aresample`.

**Non-Goals:**
- Pruning `PySide6` submodules or changing existing `excludes` in `asterismo.spec`.
- Introducing new third-party HTTP/archive dependencies (keep provisioning stdlib-only).
- Automating privileged package managers (`sudo apt`/`dnf`/`pacman`).
- Modifying vendored `audfprint` internals or SQLite schema.

## Architecture Overview

```text
+-------------------------------------------------------------------------+
|                           MainWindow (GUI)                              |
|  Startup check: BinaryLocator.locate(ffmpeg/ffprobe) [no subprocesses]  |
|  Missing? --> Dismissible Banner --> opens DependencyDoctorDialog       |
+-----------------------------------+-------------------------------------+
                                    |
                                    v
+-------------------------------------------------------------------------+
|                    DependencyDoctorView (PySide6)                       |
|  Strings from src/ui/strings.py                                         |
|  Actions: [Download Missing Binaries] [Cancel] [winget (Win)] [CopyCmd] |
+-----------------------------------+-------------------------------------+
                                    | Qt Signals / Slots
                                    v
+-------------------------------------------------------------------------+
|                    DoctorWorker (background QThread)                    |
|  cancel_event (threading.Event) + progress_updated(done, total, stage)  |
+-----------------------------------+-------------------------------------+
                                    | pure Python calls
                                    v
+-------------------------------------------------------------------------+
|               DependencyDoctorService (src/core/process)                |
|  - check_binary() (+ rubberband capability note for ffmpeg)             |
|  - provision_verified_binaries() --> BinaryProvisioner                  |
+-----------------------------------+-------------------------------------+
                                    |
        +---------------------------+---------------------------+
        v                                                       v
+-----------------------------------+   +---------------------------------+
| binary_provisioner.py (stdlib)    |   | VariationSynthesizerService     |
| - reads packaging/binaries.json   |   | - cached ffmpeg -filters probe  |
|   (frozen _MEIPASS or repo root)  |   |   keyed by (path, mtime_ns)     |
| - HTTPS stream + cancel checks    |   | - rubberband -> fallback        |
| - SHA-256 + zip-slip guard        |   |   (asetrate+atempo+aresample)   |
| - atomic install -> writable      |   +---------------------------------+
|   app_settings.paths.bin_dir      |
+-----------------------------------+
        ^
        | thin CLI wrapper
+-----------------------------------+
| scripts/fetch_binaries.py         |
+-----------------------------------+
```

## Decisions

### 1. Core Provisioner Extraction & Manifest Resolution
- **Decision**: Move manifest parsing, HTTPS streaming download, SHA-256 verification, zip-slip/tar traversal checks, and atomic installation from `scripts/fetch_binaries.py` into `src/core/process/binary_provisioner.py` (stdlib-only, zero PySide6 imports). Convert `scripts/fetch_binaries.py` into a thin CLI wrapper delegating to `src/core/process/binary_provisioner.py`.
- **Manifest location helper**: `resolve_manifest_path()` returns `Path(sys._MEIPASS) / "packaging" / "binaries.json"` when `sys.frozen` is `True`, and `<repo_root>/packaging/binaries.json` otherwise.
- **Selective component provisioning**: Accept `components: Sequence[str] | None = None` (matching archive `name` values such as `"ffmpeg"` or `"fpcalc"`). Passing `None` provisions all archives for the detected platform; passing missing component names avoids re-downloading archives whose binaries already exist.
- **Alternative considered**: Keeping `fetch_binaries.py` separate and shelling out to it from the app. Rejected because frozen builds cannot execute arbitrary `.py` scripts cleanly and would complicate progress reporting and cancellation.

### 2. Qt Worker & Threading Boundaries
- **Decision**: Keep `src/core/process/binary_provisioner.py` strictly decoupled from Qt. Pass a plain `cancel_event: threading.Event | None` and `progress_callback: Callable[[int, int | None, str], None] | None` into `provision_binaries()`.
- **Responsive cancellation**: The streaming download loop reads fixed-size chunks (e.g., 256 KiB–1 MiB) and checks `cancel_event.is_set()` on every chunk and before extraction/atomic install, raising `ProvisioningCancelledError`. Because downloads occur inside a `tempfile.TemporaryDirectory(dir=bin_dir)`, cancellation or any error removes partial files automatically without mutating `bin_dir`.
- **`DoctorWorker` integration**: Add `progress_updated = Signal(int, int, str)` (using `-1` for unknown total bytes) and `@Slot(object)` / `@Slot(list)` `run_verified_download(components)`. `DependencyDoctorDialog._shutdown_active_worker()` already sets `_cancel_event`, terminates doctor subprocesses, and calls `shutdown_qthread(..., WORKER_SHUTDOWN_TIMEOUT_MS)`, which naturally stops in-flight downloads cleanly.
- **UI thread safety on startup**: `MainWindow` checks missing required binaries (`ffmpeg`, `ffprobe`) using `BinaryLocator.locate()` only (pure filesystem/`shutil.which` checks—no subprocess spawning on the GUI thread).

### 3. PyInstaller Packaging & AppImage Runtime Impact
- **Decision**: Update `asterismo.spec` to:
  - Set `binaries = []` (remove `bin/` scanning completely so local developer binaries in `bin/` can never leak into a release build).
  - Remove `packaging/THIRD_PARTY_LICENSES.txt` from `datas`.
  - Add `(str(spec_root / "packaging" / "binaries.json"), "packaging")` to `datas`.
  - Add `"src.core.process.binary_provisioner"` and `"src.ui.strings"` to `hidden_imports`.
  - Leave `excludes` unchanged (explicitly **not** pruning `PySide6`).
  - Preserve `upx=False` on both `EXE` and `COLLECT`.
- **Writable install destination**: Frozen AppImage mounts `_MEIPASS` read-only, while `resolve_runtime_base_dir()` already resolves `$XDG_DATA_HOME/Asterismo` (or `~/.local/share/Asterismo`). `app_settings.paths.bin_dir` defaults to `<base_dir>/bin`, which is writable on Windows portable, Linux `.tar.gz`, Linux `.AppImage`, and source runs, and is priority #1 in `BinaryLocator`.
- **Release workflow (`.github/workflows/release.yml`)**: Remove build-time `fetch_binaries.py` invocations. Smoke tests assert `--audfprint-worker --version` succeeds, `_internal/packaging/binaries.json` exists, and `_internal/bin/{ffmpeg,ffprobe,fpcalc}` (plus `.exe` on Windows) and `_internal/THIRD_PARTY_LICENSES.txt` are absent.

### 4. Automatic `rubberband` Detection & Graceful Fallback
- **Decision**: Add `has_rubberband_filter(ffmpeg_bin: Path) -> bool` on `VariationSynthesizerService`, running `[str(ffmpeg_bin), "-filters"]` via `SilentProcessRunner` and caching the boolean result keyed by `(ffmpeg_bin.resolve(), stat_mtime_ns)` (falling back to `(ffmpeg_bin.resolve(), None)` if `stat()` raises `OSError`).
- When `synthesize_variation(..., variation_type="semitone_pitch", use_rubberband=True)` executes and `has_rubberband_filter(ffmpeg_bin)` is `False`, log a warning and call `build_semitone_filter(parameter_value, use_rubberband=False)`. When `use_rubberband=False` is passed explicitly, skip the probe.
- In `DependencyDoctorService.check_binary(DEP_KEY_FFMPEG, ...)`, after `ffmpeg -version` succeeds, run a lightweight `-filters` check to append `"Operational (rubberband supported)"` or `"Operational (fallback pitch-shift: rubberband not available)"` while keeping state `DependencyState.OK`.

### 5. Centralized UI Strings & Hybrid Doctor UX
- **Decision**: Create `src/ui/strings.py` containing structured string constants/templates for Dependency Doctor views, progress messages, platform package-manager hints, and the `MainWindow` missing-binary banner (ready for future i18n without touching unrelated views).
- Platform guidance in `DependencyDoctorView`:
  - Primary action on supported manifest platforms (`win-x64`, `linux-x64`): `"Download Missing Binaries"` + progress bar + `"Cancel"` button.
  - Windows secondary actions: keep existing `"Install FFmpeg (winget)"` and `"Install Chromaprint (winget)"` buttons enabled when `winget` is available.
  - Linux/macOS secondary hint: non-blocking read-only command bar with `"Copy Command"` button showing distro-appropriate or macOS commands (`sudo apt install ffmpeg libchromaprint-tools`, `sudo dnf install ffmpeg chromaprint-tools`, `sudo pacman -S ffmpeg chromaprint`, or `brew install ffmpeg chromaprint`).

### 6. Database / Schema Impact
- **No SQLite schema migrations required**: `paths.bin_dir` is already stored and loaded by `SettingsRepository` and initialized from `resolve_runtime_base_dir()`. Backwards compatibility with existing `asterismo_state.db` files is 100% preserved.

## Risks / Trade-offs

- **[Upstream URL drift]** → Pinned URLs in `packaging/binaries.json` can break over time; mitigated by system `PATH` discovery, `winget`/copyable native commands, and actionable error messages in Dependency Doctor.
- **[Large download over slow connection]** → FFmpeg archives are ~80–130 MB; mitigated by streaming progress feedback, cooperative cancellation, and checking local/system binaries first so users who already have FFmpeg download nothing.
- **[Antivirus false positives on Windows runtime downloads]** → Mitigated by HTTPS-only pinned SHA-256 verification, atomic `os.replace` installation, and retaining Microsoft `winget` as a first-class alternative.
- **[Existing `BinaryLocator` `_MEIPASS/bin` tier]** → Retained as a harmless, backwards-compatible lookup tier (skipped when `_MEIPASS/bin` does not exist) so `crossplatform-binary-lookup` behavior remains intact.

## Migration Plan

- **Deployment**: Release builds immediately stop bundling external binaries once `asterismo.spec` and `.github/workflows/release.yml` are updated. Existing users upgrading with binaries already in `<base_dir>/bin` or system `PATH` continue working seamlessly with zero re-download.
- **Rollback**: Because `packaging/binaries.json` schema v1 and `BinaryLocator`'s `_MEIPASS/bin` tier remain intact, reverting `asterismo.spec` and `.github/workflows/release.yml` restores build-time bundling cleanly if ever required.
