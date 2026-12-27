# Design

## Context

See `proposal.md` for motivation and the four delta specs under `specs/` for normative requirements.

Key codebase constraints verified before designing:
- `yt_dlp.extractor.youtube._tab.YoutubeTabIE._real_extract` returns a flat video playlist when a channel has a single tab (or when `/videos` is requested explicitly), but returns a nested playlist-of-playlists (`entries` containing per-tab `_type: "playlist"` dicts sharing the same channel `id`) when a bare channel URL has multiple tabs (`Videos`, `Shorts`, `Streams`). `src/core/harvester/url_utils.py:95-105` currently matches `"youtube.com" in clean_host` and collapses `/@handle/videos` to `/@handle`, while `classify_url()` (`url_utils.py:125-131`) checks `path_lower.endswith("/")` before `_YOUTUBE_DOMAINS`, and `src/core/harvester/service.py:1189-1231` reads only one level of `info.get("entries")`.
- `yt_dlp.YoutubeDL.__init__` defaults `js_runtimes` to `{'deno': {}}` and dynamically executes `import yt_dlp_ejs.yt.solver` (`yt_dlp/extractor/youtube/jsc/_builtin/ejs.py:28`) to load offline YouTube `n`/`sig` challenge solver scripts. `yt-dlp[default]` pins the exact compatible `yt-dlp-ejs` version automatically (requiring `uv.lock` regeneration for `uv sync --frozen` in CI).
- `DependencyDoctorView.start_diagnostics()` runs `DoctorWorker.run_diagnostics()` (`src/ui/workers/doctor_worker.py:54-120`), which calls individual doctor check methods directly rather than `DependencyDoctorService.check_all()`, and `DependencyDoctorView` (`src/ui/views/dependency_doctor_view.py:292-296`) renders 3 cards in a 2x2 grid (`ffmpeg`, `ffprobe`, `fpcalc`), leaving cell `(1, 1)` open.
- `src/ui/views/harvester_view.py:141-142` creates `self._status_label` hidden (`setVisible(False)`) and detached from all layouts, connects `worker.status_changed` directly to `_status_label.setText` (skipping tooltips), keeps `_progress_bar` visible at 0% while idle, and never switches to indeterminate mode during discovery. `DatabaseManager` (`src/core/database/connection.py:133-153`) uses per-thread connections without a cross-thread write lock for file-backed SQLite. `ScannerView` (`src/ui/views/scanner_view.py:735-813`) already defines the canonical Operate-mode `QFrame[class="scan-status-bar"]` + borderless 4px `QProgressBar[class="slim-progress"]` pattern in `src/ui/theme.py`.

## Goals / Non-Goals

**Goals:**
- Ensure bare YouTube channel URLs reliably discover `/videos` by default (with safe fallback, legacy SQLite deduplication, and recursive nested-playlist flattening) for both newly queued and legacy persisted tasks.
- Enable offline YouTube JS challenge solving (`yt-dlp-ejs`) with multi-candidate local-then-PATH runtime detection (reusing any valid host runtime without downloading `deno`) and SHA-256-verified on-demand `deno` provisioning across Windows, Linux, and macOS.
- Bring `HarvesterView` live discovery and run progress to visual and behavioral parity with `ScannerView` using existing `DESIGN.md` / `theme.py` tokens, without SQLite schema changes or `src/core` UI coupling.

**Non-Goals:**
- No SQLite schema migration (`MIGRATION_V7` is unnecessary: `HarvestTaskStatus.RUNNING` stays unchanged in SQLite; `DISCOVERING` is transient UI state).
- No runtime downloading of remote EJS scripts (`remote_components` stays disabled).
- No bundling of `deno` or other OS binaries inside PyInstaller release archives.
- No unused `winget` constant additions (`WINGET_DENO_PACKAGE_ID` omitted as YAGNI).

## Decisions

### 1. YouTube Channel Canonicalization, Classification, Legacy Dedup & Recursive Flattening (`url_utils.py`, `service.py`)
- **Decision**:
  - In `src/core/harvester/url_utils.py`:
    - Replace substring `"youtube.com" in clean_host` checks with exact host membership against `_YOUTUBE_STANDARD_HOSTS = frozenset({"youtube.com", "m.youtube.com"})` for channel `/videos` rewriting (excluding `music.youtube.com` and unrelated hosts such as `notyoutube.com`), and `_YOUTUBE_DOMAINS` for YouTube classification.
    - In `normalize_url()`: canonicalize bare standard YouTube channel paths (`^/(?:@[^/?#]+|channel/UC[\w-]+|c/[^/?#]+|user/[^/?#]+)/?$`) to `.../videos`; strip trailing `/` from explicit YouTube tab paths (`/videos/`, `/shorts/`, `/streams/`, `/live/`, `/playlists/`, `/releases/`, `/podcasts/`, `/featured/`) while preserving the tab name.
    - In `classify_url()`: evaluate `host_no_www in _YOUTUBE_DOMAINS` **before** `path_lower.endswith("/")` so YouTube URLs are never misclassified as `WEB_DIRECTORY`.
    - Expose pure helpers `canonicalize_youtube_channel_videos_url(url: str) -> str` and `youtube_channel_root_url(url: str) -> str | None`.
  - In `src/core/harvester/service.py`:
    - In `add_links()`: before enqueuing a normalized `.../videos` YouTube URL, check existing queue tasks for its equivalent legacy bare-channel `youtube_channel_root_url(norm_url)` so re-adding `@handle` deduplicates cleanly against pre-existing SQLite rows without a migration.
    - In `_discover_items()`: resolve `discovery_url = canonicalize_youtube_channel_videos_url(task.normalized_url)` so legacy SQLite rows saved without `/videos` also target `/videos`.
    - If `ytdlp.extract_info(discovery_url)` raises `YtDlpError` matching missing videos tab (`r"does not have a videos tab"`, case-insensitive) and `root_url := youtube_channel_root_url(discovery_url)` differs from `discovery_url`, switch `discovery_url` to `root_url` and re-enter the transient-network retry loop with the remaining retry budget (at most one tab-fallback transition).
    - Add `_flatten_ytdlp_entries(info: dict[str, Any], *, max_depth: int = 5)` to recursively flatten nested playlists (`_type in ("playlist", "multi_video")` or `isinstance(entry.get("entries"), (list, tuple))`) with a visited-URL set for cycle protection, skipping unresolved channel-tab stubs (`_type in ("url", "url_transparent")` with `ie_key == "YoutubeTab"`), and deduplicating leaf items by `item_key` in discovery order.
- **Alternatives considered**:
  - *Flatten all tabs on bare `@handle` without `/videos` default*: rejected because lostwave archiving targets full-length uploads by default and opts into `/shorts` or `/streams` explicitly.
  - *SQLite migration rewriting `normalized_url`*: rejected as unnecessary (`add_links()` legacy dedup + `_discover_items()` canonicalization handle existing rows cleanly).

### 2. Shared Multi-Candidate JS Runtime Detector (`src/core/process/js_runtime.py`)
- **Decision**:
  - Introduce a PySide6-free module `src/core/process/js_runtime.py` used by `DependencyDoctorService`, `DoctorWorker`, and `HarvesterService` / `YtDlpAdapter`.
  - Priority order and minimum supported versions matching `yt_dlp.utils._jsruntime`:
    1. `deno` (`deno --version`, `>= (2, 3, 0)`)
    2. `node` (`node --version`, `>= (22, 0, 0)`)
    3. `bun` (`bun --version`, `>= (1, 2, 11)`)
    4. `quickjs` (`qjs --help`, non-zero exit allowed per `yt-dlp`, `QuickJS-ng` `> (0,)` or classic QuickJS `>= (2023, 12, 9)`)
  - **Multi-candidate probing**: Instead of stopping at `BinaryLocator.locate(exe_name)`'s first hit, add a helper `BinaryLocator.locate_all(binary_name: str) -> list[Path]` (returning deduplicated resolved executables across `bin_dir`, `_MEIPASS/bin`, CWD `bin`, and `PATH`) so an outdated or broken local `bin_dir/deno` falls through to a valid `PATH` `deno` or subsequent supported runtime (`node`/`bun`/`qjs`).
  - Probe each candidate via `SilentProcessRunner.run(..., timeout=5.0)` and return a frozen `JsRuntimeProbeResult` containing the first supported `DetectedJsRuntime` (`runtime_key`, `display_name`, `path`, `version`) or `None`, plus `rejected_details: tuple[str, ...]` for Doctor diagnostics.
  - Provide `build_ytdlp_js_runtimes_opt(detected) -> dict[str, dict[str, str]]` returning `{detected.runtime_key: {"path": str(detected.path)}}` (or `{}`).
- **Wiring into `YtDlpAdapter` & `HarvesterService` (preserving 3-arg factory contract)**:
  - Add optional `js_runtimes: dict[str, dict[str, str]] | None = None` to `YtDlpAdapter.__init__`. When non-empty, set `opts["js_runtimes"] = dict(self._js_runtimes)`. Never set `remote_components`.
  - Keep `HarvesterService`'s 3-argument `ytdlp_factory(cookies, resilience, on_log)` contract unchanged: cache `self._active_js_runtimes` on `HarvesterService` at the start of `run_queue()` (cleared in `finally`) and read it inside `_default_ytdlp_factory()`. When a run processes a YouTube URL with no supported JS runtime detected, emit a single actionable warning via `cb.on_log` directing the user to Dependency Doctor.
- **Alternatives considered**:
  - *Passing a 4th `js_runtimes` parameter to `self._ytdlp_factory(...)`*: rejected because existing custom factories and tests pass 3-arg callables.
  - *Passing `{"deno": {}, "node": {}, "bun": {}, "quickjs": {}}` blindly to `yt-dlp`*: rejected because `yt-dlp` does not search Asterismo's local `bin_dir` (`$XDG_DATA_HOME/Asterismo/bin` in AppImage).

### 3. Offline `yt-dlp-ejs` Packaging, `DoctorWorker`, & On-Demand `deno` Provisioning
- **Decision**:
  - `pyproject.toml` & `uv.lock`: update `"yt-dlp>=2026.01.01"` to `"yt-dlp[default]>=2026.01.01"` and regenerate `uv.lock` via `uv lock` so `uv sync --frozen --group packaging` succeeds in CI. Add `"yt_dlp_ejs"` to `REQUIRED_PYTHON_PACKAGES` in `src/core/config/constants.py`.
  - `asterismo.spec`: collect `yt_dlp_ejs` solver `.js` files into `datas` via `PyInstaller.utils.hooks.collect_data_files("yt_dlp_ejs")` (with clean stubbing in `tests/unit/test_packaging_spec.py`) and add `"yt_dlp_ejs"`, `"yt_dlp_ejs.yt.solver"`, and `"src.core.process.js_runtime"` to `hidden_imports`. Keep `binaries = []`.
  - `packaging/binaries.json`: add pinned `deno` archive for `win-x64` (`deno-x86_64-pc-windows-msvc.zip` → `deno.exe`) and `linux-x64` (`deno-x86_64-unknown-linux-gnu.zip` → `deno`) using real official `denoland/deno` GitHub release URLs and verified SHA-256 digests fetched during implementation.
  - `src/core/process/binary_provisioner.py`, `scripts/fetch_binaries.py`, `.github/workflows/release.yml`:
    - Add `deno.exe` (`win-x64`) and `deno` (`linux-x64`) to `REQUIRED_BINARIES_BY_PLATFORM` and `("deno --version", [str(deno_path), "--version"], None)` to `verify_binaries()`.
    - In `.github/workflows/release.yml`, assert `_internal/bin/deno.exe` (Windows) and `_internal/bin/deno` (Linux) are absent **and** assert `_internal/yt_dlp_ejs` solver `.js` assets are present in both frozen smoke-test steps.
  - `src/core/process/dependency_doctor.py`, `src/ui/workers/doctor_worker.py`, `src/ui/views/dependency_doctor_view.py`, `src/ui/strings.py`:
    - Add `DEP_KEY_JS_RUNTIME = "js_runtime"` and `BIN_NAME_DENO = "deno"` in `constants.py`.
    - Add `DependencyDoctorService.check_js_runtime()` (also called in `check_all()`). Returns `OK` for any operational compatible runtime (local or `PATH`), `MISSING` when none meets minimum version (including outdated/rejected diagnostics in `details`), and `BROKEN` only if an explicitly installed local `bin_dir/deno` fails execution with no working fallback.
    - Update `DoctorWorker.run_diagnostics()` (`src/ui/workers/doctor_worker.py`) to call `self._doctor.check_js_runtime()`, log its status, and include `results[DEP_KEY_JS_RUNTIME]` in `check_completed`.
    - Add 4th card `(1, 1)` `JavaScript Runtime (YouTube)` in `DependencyDoctorView`. `_missing_components_for_download()` appends `"deno"` only when `DEP_KEY_JS_RUNTIME` is not `OK`.
    - Update centralized copy in `src/ui/strings.py` (`DOCTOR_CARD_JS_RUNTIME_TITLE`, `DOCTOR_UNSUPPORTED_PLATFORM_TOOLTIP`, `DOCTOR_CMD_LINUX_*`, `DOCTOR_CMD_MACOS_BREW`, `SETTINGS_DIAG_DESCRIPTION`) for JS runtime / `deno`.
    - Keep `MainWindow.refresh_missing_binary_banner()` strictly checking `ffmpeg` and `ffprobe` only.

### 4. Harvester Live Discovery & Progress UX (`/impeccable` Operate Mode & Qt Threading)
- **Decision**:
  - **Core → Worker → View signal seam**:
    - Extend `HarvesterCallbacks` with:
      - `on_phase_changed: Callable[[int, str, str, int, int], None] | None = None` carrying `(task_id, phase, detail, task_index, total_tasks)` for `"discovering"`, `"downloading"`, `"splitting"`, `"building"`, and `"idle"` (with `task_id=0, task_index=1, total_tasks=1` for local disk builds).
      - `on_task_progress: Callable[[int, int, int, int], None] | None = None` carrying `(task_id, completed_items, total_items, failed_items)` so `HarvesterView` updates the active row's Progress cell in-place without rebuilding the entire `QTableWidget` and every status-pill `QWidget` on every track.
    - In `HarvesterService`:
      - Pass `already_fingerprinted_count=len(already_fingerprinted)` into `_download_task_items()` and track `succeeded_count` separately from `failed_count` (never conflating failed tracks into `completed_items`).
      - Guard SQLite `update_task_progress()` calls inside `_download_task_items()` under `state_lock` (before releasing the lock) using cumulative `completed_items = already_fingerprinted_count + succeeded_count` and `failed_items = len(failed_items)`, eliminating out-of-order commits across `ThreadPoolExecutor` workers and preserving prior fingerprinted totals on `PARTIAL` retries.
      - Emit `on_phase_changed(task.id, "discovering", task.prefix_label, task_idx, total_tasks)` before `_discover_items()`, emit `on_task_updated(task.id)` immediately after `update_task_metadata()`, emit `"downloading"` / `"splitting"` / `"building"` phases with `task_idx`/`total_tasks`, and emit `"splitting"` / `"building"` phases in `run_local_disk_folder()` as well.
    - Extend `HarvesterWorker` (`src/ui/workers/harvester_worker.py`) with `phase_changed = Signal(int, str, str, int, int)` and `task_progress_updated = Signal(int, int, int, int)` wired to `HarvesterCallbacks` and explicitly disconnected in `HarvesterView.shutdown_worker()`.
  - **UI layout & state machine (`HarvesterView`)**:
    - Reuse existing `theme.py` classes (`slim-progress`, `scan-status-bar`, `pill-accent`, `pill-warn`, `muted`, `mono`) — zero new QSS classes required.
    - Place `_progress_bar` (borderless 4px `slim-progress`, `setVisible(False)` when idle) directly above `_harvest_status_bar` (`QFrame[class="scan-status-bar"]`, `setVisible(False)` when idle), matching `ScannerView._init_scan_status_strip()`.
    - Inside `_harvest_status_bar`: left elided `_status_label` (`class="muted"`, `minimumWidth=0`, `QSizePolicy.Ignored`, `wordWrap=False`, full-text `toolTip`); middle-right compact `_backoff_banner` (`class="pill-warn"`, hidden unless active); far-right `_progress_metric_label` (`class="mono"`, `AlignRight | AlignVCenter`, `QSizePolicy.Minimum`).
    - Route `worker.status_changed` to a dedicated slot `_on_worker_status_changed(text)` (instead of raw `_status_label.setText`) so every update sets both text and `toolTip` and never clobbers an active formatted discovery label.
    - Discovery state (`phase == "discovering"`): track `_active_phase = "discovering"` and `_discovering_task_id`, set `_progress_bar.setRange(0, 0)` (indeterminate), show rail + strip, set left label `Discovering videos: <detail>...` (with tooltip) and right metric `Task i/N · Discovering`; while `_active_phase == "discovering"`, `on_worker_progress` (such as `WEB_DIRECTORY` crawling) keeps `_progress_bar` indeterminate `(0, 0)` and updates the right `mono` metric with crawl counts instead of jumping to 100%. Active queue row renders `pill-accent` `DISCOVERING`, Progress `...`, Details `Discovering videos...`.
    - Active `RUNNING` rows use `pill-accent`. `on_worker_task_progress` updates the active row's Progress cell in-place (`completed/total` or `completed/total · failed failed`) without rebuilding the table.
    - `start_disk_build()` shows `_progress_bar` and `_harvest_status_bar` and connects `phase_changed` (disconnected in `shutdown_worker()`).
    - `on_worker_retry_banner(msg, True)` and `on_worker_backoff(...)` ensure `_harvest_status_bar.setVisible(True)` alongside `_backoff_banner.setVisible(True)` so standalone banner emissions always display visibly.
    - On queue/disk finish, stop, error, or worker teardown: reset `_active_phase` / `_discovering_task_id` and hide `_progress_bar`, `_harvest_status_bar`, and `_backoff_banner`.

### 5. Pre-Agreed TDD Seams

| Seam | Public Interface Under Test | What It Catches | What It Misses |
| :--- | :--- | :--- | :--- |
| URL Normalization | `normalize_url()`, `classify_url()`, `canonicalize_youtube_channel_videos_url()`, `youtube_channel_root_url()` | Bare channel → `/videos`, trailing `/` on explicit tabs, exact `_YOUTUBE_DOMAINS` matching, `music.youtube.com` exclusion | Live YouTube URL redirects |
| JS Runtime Probe | `BinaryLocator.locate_all()`, `detect_js_runtime()`, `build_ytdlp_js_runtimes_opt()` | Multi-candidate local→PATH fallback when local `deno` is broken/outdated, priority order, min-version checks, `qjs --help` & `QuickJS-ng` parsing | Host binary quirks |
| `YtDlpAdapter` | `extract_info()`, `download_track()` with `YoutubeDL` stub | Explicit `js_runtimes` wiring, omission when unset, absence of `remote_components` | Live YouTube player JS |
| `HarvesterService` | `add_links()`, `run_queue()`, `run_local_disk_folder()` with stubbed `YtDlpAdapter` + real in-memory SQLite | Legacy bare-channel dedup, nested multi-tab flattening, cycle/depth guard, missing-videos-tab fallback + retry budget, 3-arg `ytdlp_factory` compatibility, once-per-run YouTube JS warning, `PARTIAL`-safe cumulative progress & serialized SQLite writes, `on_phase_changed(id, phase, detail, i, N)` | Qt thread marshaling |
| Provisioner & Doctor | `load_and_validate_manifest()`, `provision_binaries(components=["deno"])`, `verify_binaries()`, `DependencyDoctorService.check_js_runtime()`, `DoctorWorker.run_diagnostics()` | `deno` manifest validation, selective download, `deno --version` smoke check, multi-candidate `OK` vs `MISSING`, `DoctorWorker` emitting `DEP_KEY_JS_RUNTIME` | Upstream GitHub CDN uptime |
| UI & Packaging Seams | `HarvesterWorker`, `HarvesterView`, `DependencyDoctorView`, `asterismo.spec` stub execution | Signal wiring & disconnect on shutdown, idle-hidden rail/strip, indeterminate discovery (including `WEB_DIRECTORY` crawl), `disk` build strip visibility, `retry_banner` unhiding strip, in-place row progress & `pill-accent`, 4th Doctor card, `yt_dlp_ejs.yt.solver` + `.js` datas & `binaries == []` | Visual pixel polish (manual check at `1120x740` Light/Dark) |

## PyInstaller & Cross-Platform Impact

- **Windows**: `deno.exe` provisioned on demand into writable `bin_dir`, verified with stealth `CREATE_NO_WINDOW` flags in `verify_binaries()` and `SilentProcessRunner`; `asterismo.spec` excludes `bin/deno.exe` and bundles `yt_dlp_ejs` (`yt_dlp_ejs.yt.solver` + `.js` assets), asserted in `release.yml`.
- **Linux**: `deno` installed atomically with `0o755`; `SilentProcessRunner` and `verify_binaries()` preserve `LD_LIBRARY_PATH` sanitization when frozen; `release.yml` asserts `_internal/bin/deno` is absent and `_internal/yt_dlp_ejs` `.js` assets exist.
- **macOS**: Unsupported manifest platform keeps direct download button disabled gracefully while multi-candidate local/PATH detection (`brew install ffmpeg chromaprint deno`, or existing `node`/`deno`/`bun`/`qjs`) marks Doctor `OK` and wires `YtDlpAdapter`.

## Risks / Trade-offs

- **Serialized `update_task_progress()` under `state_lock` during concurrent downloads** → Single-row SQLite `UPDATE` in WAL mode takes sub-millisecond and guarantees monotonic cumulative counts without out-of-order commits; in-place row updates via `on_task_progress` avoid rebuilding `QTableWidget` widgets per track.
- **PyInstaller `collect_data_files("yt_dlp_ejs")` during unit tests without PyInstaller installed** → Guarded import/helper in `asterismo.spec` plus CI frozen smoke-test assertions in `.github/workflows/release.yml` guarantee silent empty collections cannot ship.
- **Deno manifest pinning requires real upstream SHA-256** → Official `denoland/deno` release asset hashes are fetched directly during implementation (`openspec-apply`); never hardcode unverified checksums.
