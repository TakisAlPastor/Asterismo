# Design

## Context

See `proposal.md` for motivation and scope. Asterismo already resolves external binaries (`ffmpeg`, `ffprobe`, `fpcalc`) via `BinaryLocator` (`src/core/process/binary_locator.py`) in deterministic order (`bin_dir` -> `sys._MEIPASS/bin` -> CWD `bin/` -> `PATH`) and collects platform-filtered `bin/` files in `asterismo.spec`. However:

- `bin/fpcalc.exe` is currently committed directly in Git, while `ffmpeg`, `ffprobe`, and Linux binaries are absent.
- `VariationSynthesizerService` uses the FFmpeg `rubberband` filter by default (`use_rubberband=True`), requiring FFmpeg builds compiled with `--enable-librubberband`.
- `src/main.py` resolves `base_dir = Path(sys.executable).resolve().parent` when frozen, which crashes inside a Linux AppImage because SquashFS mounts (`/tmp/.mount_*`) are read-only.
- `asterismo.spec` sets `upx=True` on `EXE` and `COLLECT`, which risks Windows Defender false positives on bundled `ffmpeg.exe`/`ffprobe.exe`/`fpcalc.exe`.
- `YtDlpAdapter` does not receive `ffmpeg_location`, leaving `yt-dlp` dependent on system `PATH`.
- No `.github/workflows/release.yml` exists yet.

## Goals / Non-Goals

**Goals:**
- Provide a single, deterministic, stdlib-only provisioning workflow (`packaging/binaries.json` + `scripts/fetch_binaries.py`) shared by local developers and CI.
- Guarantee offline-ready, self-contained Windows portable `.zip` and Linux `.AppImage` + `.tar.gz` releases with verified `ffmpeg` (including `librubberband`), `ffprobe`, and `fpcalc`.
- Ensure Linux AppImage launches write runtime state (`.state/`, `.secrets.json`, workspace directories) to a writable XDG data directory rather than the read-only mount.
- Ensure Linux binaries and PyInstaller bundles are portable across mainstream distributions (`glibc >= 2.35`).

**Non-Goals:**
- macOS packaging/notarization, Windows installers/code signing, or an in-app auto-updater.
- Replacing `DependencyDoctorService` diagnostics or `winget` repair for source installs.
- Modifying vendored `audfprint` internals.

## Decisions

### 1. Pinned Manifest (`packaging/binaries.json`) & Upstream Binary Sources
- **Decision**: Store pinned release metadata in `packaging/binaries.json` keyed by `<os>-<arch>` (`win-x64`, `linux-x64`) with per-archive `url`, `sha256`, `format` (`zip`, `tar.xz`, `tar.gz`), `extract` mapping (`{archive_member_suffix: target_filename}`), `version`, and `license`/`source_url` metadata.
- **Upstream sources**:
  - `ffmpeg` + `ffprobe`: `BtbN/FFmpeg-Builds` (`win64-gpl` and `linux64-gpl`). Both include `--enable-librubberband`, and `linux64-gpl` is statically linked (`glibc >= 2.23`). Pin a **month-end autobuild tag** (BtbN retains month-end builds for 2 years, unlike 14-day daily builds).
  - `fpcalc`: Official `acoustid/chromaprint` GitHub Releases (`chromaprint-fpcalc-<ver>-windows-x86_64.zip` and `chromaprint-fpcalc-<ver>-linux-x86_64.tar.gz`), which are permanent versioned assets.
- **Alternatives considered**:
  - *Committing binaries to Git / Git LFS*: Rejected due to permanent repo bloat, LFS bandwidth quotas, and poor auditability.
  - *Bundling `apt`-installed FFmpeg/fpcalc on Ubuntu*: Rejected because dynamically linked `.so` dependencies break on non-Ubuntu or older/newer Linux distributions.
  - *Runtime download on first launch*: Rejected because releases must work offline and downloading raw `.exe` files at runtime triggers Windows antivirus heuristics.

### 2. Provisioning & Smoke-Verification CLI (`scripts/fetch_binaries.py`)
- **Decision**: Implement `scripts/fetch_binaries.py` using only the Python standard library (`urllib.request`, `hashlib`, `zipfile`, `tarfile`, `subprocess`, `tempfile`, `shutil`, `json`, `argparse`) so it runs in both dev environments and minimal CI steps before dependency sync if needed.
- **Security & Atomicity**:
  - Download into a temporary staging directory, compute SHA-256 over the full file, and abort before extraction on mismatch.
  - Validate every archive member path before extraction to reject absolute paths, drive letters, and `..` traversal (zip-slip / tar-traversal protection).
  - Extract only the explicitly declared executable members into staging, apply `0o755` on POSIX, and move atomically (`os.replace`) into `bin/`.
  - Reuse existing binaries when present unless `--force` is passed.
  - Generate/refresh `packaging/THIRD_PARTY_LICENSES.txt` from manifest attribution metadata so license notices always match the pinned versions.
  - `--verify` executes `ffmpeg -version`, `ffmpeg -filters` (verifying `rubberband` appears in output), `ffprobe -version`, and `fpcalc -v` directly from `bin/`, exiting non-zero on any failure.

### 3. AppImage-Safe Writable Runtime Base Directory (`src/main.py`)
- **Decision**: Add `resolve_runtime_base_dir()` in `src/main.py` and call it in `_bootstrap_with_resources()` when `base_dir is None`:
  1. If `getattr(sys, "frozen", False)` is `False`: return `Path(__file__).resolve().parent.parent` (repo root).
  2. If `sys.platform != "win32"` and `os.environ.get("APPIMAGE", "").strip()` is non-empty: resolve `xdg = os.environ.get("XDG_DATA_HOME", "").strip()`; return `(Path(xdg) / APP_NAME).resolve()` if `xdg` else `(Path.home() / ".local" / "share" / APP_NAME).resolve()`.
  3. Otherwise (frozen Windows portable `.zip` or frozen Linux portable `.tar.gz`): return `Path(sys.executable).resolve().parent`.
- **Rationale**: Inside an AppImage, `sys._MEIPASS/bin` and `sys._MEIPASS/src/core/fingerprinter/audfprint` stay inside the read-only SquashFS mount (read-only access works fine), `sys.executable` launches headless `--audfprint-worker` subprocesses cleanly while mounted, and all writable state (`.state/asterismo_state.db`, `.secrets.json`, `input/`, `archive/`, `databases/`, `output/`, `logs/`, and optional user `bin/` overrides) lives in the user's XDG data directory.
- **Alternatives considered**:
  - *Writing next to the `.AppImage` file (`Path(os.environ["APPIMAGE"]).parent`)*: Rejected because users typically place AppImages in `~/Applications/` or `~/.local/bin/` and do not want workspace directories polluting those folders.

### 4. PyInstaller & Linux AppImage Packaging Impact
- **`asterismo.spec`**:
  - Set `upx=False` in both `EXE(...)` and `COLLECT(...)` to eliminate UPX-induced Windows Defender false positives and startup overhead on bundled native binaries.
  - Add `packaging/THIRD_PARTY_LICENSES.txt` to `datas` targeting `"."` when the file exists, leaving `bin/` OS-filtered binary collection unchanged.
- **Linux AppDir assets (`packaging/linux/`)**:
  - Add minimal `asterismo.desktop`, `AppRun` (invoking `"$HERE/usr/bin/Asterismo" "$@"`), and an SVG/PNG icon so `appimagetool` builds a spec-compliant `AppDir` around PyInstaller's `dist/Asterismo/` output.
- **Linux glibc & FUSE portability**:
  - Run the Linux release job on `ubuntu-22.04` (`glibc 2.35`) rather than `ubuntu-latest` (Ubuntu 24.04, `glibc 2.39`) so the PyInstaller bootloader, Python, and PySide6 wheels run on Debian 12, Ubuntu 22.04+, Fedora, and Arch.
  - Build both `Asterismo-<version>-linux-x86_64.tar.gz` and `Asterismo-<version>-x86_64.AppImage` (using modern `appimagetool` with type2-runtime) from the same verified `dist/Asterismo/` directory so users without FUSE still have a portable archive.

### 5. `yt-dlp` FFmpeg Location Propagation
- **Decision**: Add optional `ffmpeg_location: Path | None = None` to `YtDlpAdapter.__init__()`; when not `None`, set `opts["ffmpeg_location"] = str(self._ffmpeg_location)` before `opts.update(self._extra_opts)` (so explicit `extra_opts` can still override).
- In `HarvesterService.__init__()`, resolve `ffmpeg_path = self._splitter.locator.locate(BIN_NAME_FFMPEG)` inside the default `ytdlp_factory` (only when a custom `ytdlp_factory` is not injected) and pass `ffmpeg_location=ffmpeg_path.parent if ffmpeg_path else None`.
- **Rationale**: Keeps `YtDlpAdapter` and `HarvesterService` constructors 100% backwards-compatible with existing callers and unit tests while ensuring bundled `_MEIPASS/bin/ffmpeg` is visible to `yt-dlp`.

### 6. Automated Release Workflow (`.github/workflows/release.yml`)
- **Triggers**: `push: tags: ["v*"]` and `workflow_dispatch`.
- **Permissions**: Top-level `contents: read`; only the `publish` job (gated on `startsWith(github.ref, 'refs/tags/v')`) requests `contents: write`.
- **Jobs**:
  1. `build-windows` (`windows-latest`): `fetch_binaries.py --platform win-x64 --verify` -> `uv sync --frozen --group packaging` -> `uv run --frozen --no-sync pyinstaller asterismo.spec --clean --noconfirm` -> smoke test `dist/Asterismo/Asterismo.exe --audfprint-worker --version` and assert `_internal/bin/{ffmpeg,ffprobe,fpcalc}.exe` + `THIRD_PARTY_LICENSES.txt` -> zip into `Asterismo-<version>-windows-x64-portable.zip` -> upload artifact.
  2. `build-linux` (`ubuntu-22.04`): install headless Qt XCB/GL system libs for PyInstaller/smoke checks (never bundling `apt` FFmpeg/fpcalc) -> `fetch_binaries.py --platform linux-x64 --verify` -> `uv sync --frozen --group packaging` -> PyInstaller build -> smoke test `dist/Asterismo/Asterismo --audfprint-worker --version` and assert executable `_internal/bin/{ffmpeg,ffprobe,fpcalc}` + `THIRD_PARTY_LICENSES.txt` -> create `Asterismo-<version>-linux-x86_64.tar.gz` and build `Asterismo-<version>-x86_64.AppImage` via `appimagetool` -> upload artifacts.
  3. `publish` (`ubuntu-latest`, `needs: [build-windows, build-linux]`, `if: startsWith(github.ref, 'refs/tags/v')`): download artifacts, generate `SHA256SUMS.txt`, and publish GitHub Release.

### 7. SQLite & Qt Threading Impact
- **SQLite schema migrations**: None. No database tables, columns, or pragmas are added or altered; backwards compatibility and rollback are unaffected.
- **Qt worker/threading boundaries**: None. `resolve_runtime_base_dir()` runs synchronously during startup before `QApplication` initialization, and `YtDlpAdapter` runs on the existing harvester worker thread without changing Qt signals or lifecycle teardown.

## Risks / Trade-offs

- **[Risk] BtbN month-end FFmpeg build eventually expires after 2 years** -> **Mitigation**: Document manifest refresh procedure; bump the pinned month-end tag + SHA-256 periodically (or mirror into a dedicated release tag if long-term archival of older builds is needed).
- **[Risk] Redistributing GPL FFmpeg builds inside MIT-licensed Asterismo archives** -> **Mitigation**: Asterismo invokes `ffmpeg`/`ffprobe`/`fpcalc` strictly as external CLI subprocesses (separate programs) and bundles `THIRD_PARTY_LICENSES.txt` with exact license texts and upstream source URLs.
- **[Risk] AppImage `appimagetool` download or FUSE unavailability on runner** -> **Mitigation**: Run `appimagetool` with `APPIMAGE_EXTRACT_AND_RUN=1` in CI (no FUSE required on GitHub runners) and verify `appimagetool` download cleanly.
- **[Risk] Larger release archive size (~100–130 MB per platform)** -> **Mitigation**: Acceptable trade-off for guaranteed offline, zero-config execution; GitHub Releases supports assets up to 2 GB.

## Migration Plan

1. During implementation, remove `bin/fpcalc.exe` from the working tree, add `bin/.gitkeep`, and update `.gitignore` so future local binary downloads are never accidentally committed.
2. Developers cloning the repo run `uv run python scripts/fetch_binaries.py --verify` to populate local `bin/` (or continue relying on system `PATH`).
3. Verify `.github/workflows/release.yml` via `workflow_dispatch` dry-run before tagging the first `v*` release.
