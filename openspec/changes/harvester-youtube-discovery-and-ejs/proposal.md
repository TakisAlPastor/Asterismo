# Proposal

## Why

Real-world YouTube harvesting exposed three reliability and UX defects: (1) bare multi-tab channels (such as `@manuelortunder`) return nested tab playlists (`Videos` + `Shorts`) that `HarvesterService._discover_items()` inspects only one level deep, colliding on channel ID in SQLite and passing tab URLs to single-track download; (2) `yt-dlp 2026.x` defaults `js_runtimes` to `deno`-only and lacks `yt-dlp-ejs`, ignoring installed `node`/`bun`/`qjs` runtimes and degrading YouTube format extraction; and (3) `HarvesterView` hides its status label, leaves the progress bar static at 0% during discovery, and never refreshes queue progress mid-run, making channel discovery appear frozen.

## What Changes

- Canonicalize bare YouTube channel URLs (`@handle`, `/channel/UC...`, `/c/...`, `/user/...`) to `.../videos` in `url_utils.normalize_url()` while preserving explicit tabs (`/shorts`, `/streams`, `/playlists`, `/releases`, `/podcasts`); apply the same bare-channel `/videos` resolution to legacy persisted tasks in `HarvesterService._discover_items()`, fall back automatically to the root channel URL when a channel lacks a `/videos` tab, and recursively flatten nested playlists with cycle protection and `item_key` deduplication.
- Switch `pyproject.toml` to `yt-dlp[default]>=2026.01.01` (offline version-pinned `yt-dlp-ejs`, no remote JS downloads), bundle `yt_dlp_ejs` data files and hidden imports in `asterismo.spec`, add system-first multi-runtime JS detection (`deno >= 2.3`, `node >= 22`, `bun >= 1.2.11`, `qjs >= 2023-12-09`) shared by `YtDlpAdapter` and `DependencyDoctorService`, add pinned `deno` (`win-x64` / `linux-x64`) to `packaging/binaries.json`, `binary_provisioner.py`, and `.github/workflows/release.yml`, and add the 4th card (`JavaScript Runtime (YouTube)`) in `DependencyDoctorView`'s 2x2 grid.
- Upgrade `HarvesterView` live discovery and progress feedback to Operate-mode parity with `ScannerView`: hide the borderless 4px `slim-progress` rail and `scan-status-bar` strip when idle; show indeterminate progress (`0..0`), elided phase text with tooltip, and tabular monospace metrics during discovery (and determinate progress during download/split/build); display `pill-accent` (`DISCOVERING`/`RUNNING`) on the active queue row with neutral `...` discovery progress and live row refreshes; integrate `pill-warn` backoff/deferred-retry badges without crowding the `1120x740` topbar.

## Capabilities

### New Capabilities
- None.

### Modified Capabilities
- `harvester-download-resilience`: Add offline `yt-dlp-ejs` + system-first multi-runtime JS wiring and YouTube warning, add YouTube channel tab normalization and recursive nested-playlist discovery, and upgrade Harvester live discovery/progress UI visibility.
- `on-demand-dependency-setup`: Extend Dependency Doctor and verified binary provisioning with system-first JS runtime detection and on-demand `deno` download while keeping the startup banner scoped to `ffmpeg`/`ffprobe`.
- `external-binary-provisioning-and-release`: Add pinned `deno` archives (`win-x64`, `linux-x64`), `--verify` smoke checks, and lean-release absence assertions.
- `pyinstaller-frozen-runtime`: Bundle `yt_dlp_ejs` hidden import and solver JS data files while keeping `deno` excluded from frozen `binaries`.

## Non-Goals

- Enabling `remote_components={'ejs:github'}` to download remote JS scripts at runtime.
- Bundling OS binaries (`deno`, `ffmpeg`, `ffprobe`, `fpcalc`) inside PyInstaller releases.
- Introducing a SQLite schema migration (`HarvestTaskStatus.RUNNING` stays unchanged; `DISCOVERING` is transient UI state).
- Triggering `MainWindow`'s startup missing-binary banner for missing JS runtimes.

## Key Risks

- **Channels without a `/videos` tab** (Shorts-only or Music Topic channels): mitigated by automatic fallback to the root channel URL and recursive playlist flattening.
- **Deno download size (~40 MB) and Linux glibc portability**: mitigated by system-first detection (zero download when `deno`/`node`/`bun`/`qjs` is already operational) and pinning `x86_64-unknown-linux-gnu` compatible with `ubuntu-22.04`+.
- **Frozen PyInstaller builds missing `yt_dlp_ejs` JS assets**: mitigated by `collect_data_files("yt_dlp_ejs")` in `asterismo.spec` and behavioral spec tests.

## Impact

- `src/core/harvester/{url_utils,ytdlp_adapter,service}.py`, `src/core/process/{js_runtime,binary_provisioner,dependency_doctor}.py`, `src/core/config/constants.py`
- `src/ui/{strings.py,workers/{harvester_worker,doctor_worker}.py,views/{harvester_view,dependency_doctor_view}.py}`
- `pyproject.toml`, `uv.lock`, `packaging/binaries.json`, `asterismo.spec`, `scripts/fetch_binaries.py`, `.github/workflows/release.yml`, and unit/integration test suites.
