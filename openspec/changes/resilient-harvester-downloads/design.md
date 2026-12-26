# Design

## Context

See `proposal.md` for motivation and `specs/harvester-download-resilience/spec.md` for normative behavior.

Key constraints in the current codebase:
- `yt-dlp 2026.12.12` invoked via `yt_dlp.YoutubeDL(opts)` does not populate CLI retry defaults (`retries=None` / `fragment_retries=None` → `0` retries in `RetryManager`; `DEFAULT_TIMEOUT = 20s`). `FileDownloader.report_retry()` emits retry messages via `to_screen()` → `logger.debug()`, and `sleep_interval_requests` calls blocking `time.sleep()`.
- `YtDlpAdapter` (`src/core/harvester/ytdlp_adapter.py`) suppresses warnings, wraps `extract_info` exceptions without re-raising `YtDlpCancelledError`, and falls back to `output_dir.glob("*")` sorted by `mtime` (unsafe under concurrent workers sharing one folder).
- `AudioSplitterService.process_directory()` (`src/core/harvester/audio_splitter.py`) deletes originals after splitting and returns only a flat `resulting_files` tuple without source attribution.
- `FingerprintBuilderService.build_batches()` (`src/core/fingerprinter/builder.py:1048-1053`) hardcodes `overwrite=True` when calling `resolve_unique_pklz_path()`, which would overwrite prior `.pklz` databases on `PARTIAL` retries.
- `HarvesterService` (`src/core/harvester/service.py`) marks all `discovered_items` as `FINGERPRINTED`, leaves tasks `RUNNING` (or marks cancelled split/build as `FAILED`) on `Stop`, uses `with ThreadPoolExecutor(...)` (blocking `wait=True` on exit), keys staging by `prefix_label`, and deletes staging unconditionally in `finally`.
- `WebDirectoryCrawler` (`src/core/harvester/web_crawler.py`) is instantiated once in `HarvesterService.__init__` before settings load, swallows root crawl exceptions with `continue`, uses a flat `30s` timeout with zero retries, and unlinks `.part` on cancellation.
- SQLite schema is at `MIGRATION_V5` (`src/core/database/migrations.py`). `src/core` is decoupled from PySide6. `DESIGN.md` defines the Operate-mode workbench aesthetic.

## Goals / Non-Goals

**Goals:**
- Make transient network/timeout failures self-healing without stalling batch throughput or exceeding `WORKER_SHUTDOWN_TIMEOUT_MS` (`5000ms`) on cancellation.
- Guarantee exact per-track attribution through splitting and multi-batch `.pklz` compilation so failed or unreadable tracks are never marked `FINGERPRINTED` and `PARTIAL` retries never overwrite earlier `.pklz` files.
- Preserve resumable per-item staging across manual stops (mid-download or mid-split) without cross-worker or subfolder filename collisions.
- Maintain `src/core` UI decoupling, `qt-worker-and-process-lifecycle` guarantees, `settings-inline-feedback` dirty-tracking parity, and Light/Dark design parity.

**Non-Goals:**
- Overriding YouTube's automatic per-format `http_chunk_size` globally (which can break non-Range servers).
- Adding a free-form CLI flags input in Settings or modifying PyInstaller `yt_dlp.networking.impersonate` / `curl_cffi` bundling.

## Decisions

### 1. Typed Resilience Configuration & Cleanup (`src/core/config/`)
- Add a frozen `DownloadResilienceConfig` dataclass and validated fields on `AppSettings`:
  - `max_concurrent_downloads: int = 2` (lowered from `4`; validated `>= 1`)
  - `download_socket_timeout_seconds: int = 30` (validated `5..300`)
  - `download_max_retries: int = 5` (validated `0..20`)
  - `download_force_ipv4: bool = True`
  - `download_request_delay_seconds: float = 0.5` (validated `0.0..30.0`)
- Remove `AppSettings.extra_ytdlp_args` completely (`AppSettings.from_dict()` ignores unknown keys cleanly).
- Update domain records:
  - `HarvestTaskStatus.PARTIAL = "partial"`
  - `HarvestTask.failed_items: int = 0` (validated `>= 0`)
  - `HarvestItemRecord.error_message: str = ""` and `local_path: str = ""`
  - `HarvestRunSummary.tasks_partial: int = 0`

### 2. `YtDlpAdapter` Resilience, Cooperative Backoff & Redacted Logger (`src/core/harvester/ytdlp_adapter.py`)
- Accept `resilience: DownloadResilienceConfig | None = None` and `on_log: Callable[[str], None] | None = None` in `YtDlpAdapter.__init__` (preserving optional `cookie_source`, `impersonate_target`, `extra_opts`, `ffmpeg_location`).
- Populate `YoutubeDL` options explicitly:
  - `socket_timeout`: `resilience.socket_timeout_seconds`
  - `retries`: `resilience.max_retries`
  - `fragment_retries`: `max(resilience.max_retries * 2, 10)` if `max_retries > 0` else `0`
  - `extractor_retries`: `min(max(resilience.max_retries, 1), 3)` if `max_retries > 0` else `0`
  - `file_access_retries`: `max(resilience.max_retries, 5)` if `max_retries > 0` else `0`
  - `continuedl`: `True`
  - `source_address`: `"0.0.0.0"` when `resilience.force_ipv4` is `True` (omitted when `False`)
  - Do **not** pass `sleep_interval_requests` to `yt-dlp` (which calls uninterruptible `time.sleep` up to 30s); perform cooperative pacing via `cancel_event.wait(request_delay_seconds)` in `HarvesterService` / `WebDirectoryCrawler`.
- **Cooperative `retry_sleep_functions`**: Supply callables for `http`, `fragment`, `extractor`, and `file_access` that compute capped exponential backoff with jitter (`min(20.0, 2 ** n) + jitter`), wait via `cancel_event.wait(delay)` (raising `YtDlpCancelledError` immediately if set), and return `0` so `yt-dlp` never executes blocking `time.sleep()`.
- **Redacted custom logger**: Pass a lightweight `logger` to `YoutubeDL` that inspects `debug(msg)` (where `FileDownloader.report_retry()` sends retry notices via `to_screen()`), `warning(msg)`, and `error(msg)`, forwarding retry/timeout/error messages to `on_log` after redacting `user:pass@host` URL credentials and sensitive query params (`token`, `key`, `auth`, `sig`, `cookie`, `password`, `secret`).
- **`extract_info` cancellation**: Catch and re-raise `YtDlpCancelledError` before `except Exception`.
- **Safe output lookup**: Because each track downloads into its own isolated directory (`.staging_task_{id}/{item_hash}/`), fallback globbing inside `output_dir` can never pick up a sibling worker's file.

### 3. `WebDirectoryCrawler` Resilience & HTTP `Range` Resume (`src/core/harvester/web_crawler.py`)
- Accept `resilience: DownloadResilienceConfig | None = None` in `WebDirectoryCrawler.__init__`, configuring the owned `httpx.Client` with:
  - `httpx.Timeout(connect=min(15.0, socket_timeout), read=socket_timeout, write=socket_timeout, pool=15.0)`
  - `httpx.HTTPTransport(local_address="0.0.0.0")` when `force_ipv4=True` (omitted when `False`).
- **`crawl()` root-error propagation**: Retry transient network/timeout errors on the root `start_url` (and apply cooperative `request_delay_seconds` pacing). If the root URL fails after retries, raise `WebCrawlerError` (so the task becomes `FAILED` instead of `COMPLETED` with 0 tracks). Individual non-root subfolder errors remain non-fatal.
- **`download_file()` Range resume & safe progress**:
  - Apply cooperative `request_delay_seconds` pacing before attempts.
  - Check existing `part_path` size; if `> 0`, send `Range: bytes=<offset>-`.
  - On `206 Partial Content`: open `"ab"`, parse `Content-Length` defensively (treating missing/non-numeric as `0`), start `downloaded_bytes = offset`, and compute `total_bytes = offset + content_length` when `content_length > 0`.
  - On `200 OK`: open `"wb"` and write from byte 0. On `416 Range Not Satisfiable`: unlink `part_path` and retry once from byte 0 without `Range`.
  - Close the file handle explicitly before `part_path.replace(target_path)` (prevents Windows sharing violations).
  - On transient `httpx.TimeoutException` / `httpx.NetworkError` / `httpx.RemoteProtocolError` / HTTP `5xx`, keep `part_path` intact, sleep cooperatively via `cancel_event.wait(delay)` (honoring `Retry-After` if present on 429/503, capped at 120s), and retry up to `max_retries`.
  - On `WebCrawlerCancelledError`, preserve `part_path` on disk for future resume.

### 4. Attribution & Non-Overwriting Builds (`audio_splitter.py` & `builder.py`)
- **`AudioSplitterService.process_directory()`**: Add `source_map: dict[Path, tuple[Path, ...]] = field(default_factory=dict)` to `AudioSplitDirectorySummary` mapping each input audio file path to its resulting piece path(s) (or `(path,)` when unsplit).
- **`FingerprintBuilderService.build_batches()`**:
  - Add `overwrite: bool = True` parameter (default preserves existing callers/tests) and forward it to `resolve_unique_pklz_path(..., overwrite=overwrite)`. `HarvesterService.run_queue()` passes `overwrite=False` so `PARTIAL` retries generate `<prefix>-1_2.pklz` instead of overwriting `<prefix>-1.pklz`.
  - Add `compiled_files: tuple[Path, ...] = ()` to `FingerprintBatchResult` listing the readable files actually compiled into that batch (excluding `unreadable_files`) so multi-batch builds map each `item_key` to its exact `pklz_filename` and exclude unreadable tracks from `FINGERPRINTED`.

### 5. `HarvesterService` Orchestration, Cancellation & Persistence (`src/core/harvester/service.py`, `harvest_repository.py`)
- **Factory contracts**:
  - `ytdlp_factory: Callable[[BrowserCookieSource, DownloadResilienceConfig, Callable[[str], None] | None], YtDlpAdapter] | None = None`
  - `crawler_factory: Callable[[DownloadResilienceConfig], WebDirectoryCrawler] | None = None` (keeping optional `crawler: WebDirectoryCrawler | None = None` override for tests; when `crawler` is not injected, `HarvesterService` builds a run-scoped crawler from current `AppSettings` and a deferred-pass crawler with expanded timeout, closing them in `finally`).
- **Combined cancellation event**: Create a per-task `_task_cancel_event` signaled whenever `self._stop_event` OR `self._skip_event` is set, and pass it to `YtDlpAdapter`, `WebDirectoryCrawler`, `AudioSplitterService`, and `FingerprintBuilderService`.
- **Non-blocking executor teardown**: Manage `ThreadPoolExecutor(max_workers=max_workers)` with explicit `try / finally` rather than `with` context manager: on normal completion call `pool.shutdown(wait=True)`; on stop/skip call `pool.shutdown(wait=False, cancel_futures=True)` so a socket blocked in `recv()` never stalls `HarvesterView.shutdown_worker()` past `WORKER_SHUTDOWN_TIMEOUT_MS` (`5000ms`).
- **Explicit cancellation handling**: Catch `YtDlpCancelledError`, `WebCrawlerCancelledError`, `AudioSplitterCancelledError`, and `FingerprintBuilderCancelledError` before `except Exception`. On `self._stop_event.is_set()`, persist `HarvestTaskStatus.STOPPED` with current progress counts (never leaving `RUNNING` or marking `FAILED`) and preserve `.staging_task_{id}`. Include stale `RUNNING` tasks in `run_queue()` recovery alongside `PENDING`, `PAUSED`, `STOPPED`, `FAILED`, and `PARTIAL`.
- **Anchored regex error classification (`DownloadErrorCategory`)**: Strip any embedded URL prefix before matching anchored HTTP status / error regexes (`\bhttp(?: error)?\s*429\b`, `\bhttp(?: error)?\s*403\b`, `\bhttp(?: error)?\s*(?:404|410)\b`, `\b(?:timed out|read timeout|connect timeout|connection reset|incomplete read|unexpected eof|remoteprotocolerror)\b`, `\bhttp(?: error)?\s*50[234]\b`, `\b(?:too many requests|rate[- ]limited|cloudflare|confirm you(?:'re| are) not a bot)\b`, `\b(?:private video|video unavailable|has been removed|unsupported url)\b`) to eliminate false positives on URLs or IDs.
- **Discovery & two-phase download**:
  - Discovery retries `TRANSIENT_NETWORK` up to `download_max_retries` with cooperative backoff; falls back to `WebDirectoryCrawler.crawl()` **only** on unsupported-URL extraction failures.
  - Primary pass (`max_concurrent_downloads`, default `2`):
    - `TRANSIENT_NETWORK` → queued in `deferred_items`.
    - `RATE_LIMIT` → global backoff capped at `3` cycles per track, ceiling `120.0s` (honoring parsed delta-seconds or RFC 9110 HTTP-date `Retry-After` capped at `120.0s` when HTTP headers are available on `WebDirectoryCrawler`, and bounded exponential backoff for `yt-dlp`). After 3 cycles, mark track `FAILED` for the run (do **not** defer).
    - `FORBIDDEN` (`403`) → bounded per-track retry (`max_attempts = 2`, short per-track cooperative sleep) without extending global `_backoff_until`.
    - `PERMANENT` → immediately mark `FAILED`.
  - Deferred retry pass: runs sequentially (`max_workers = 1`) over `deferred_items` with expanded timeout `min(120, socket_timeout * 2)`, emitting inline banner notice (`Retrying N timed-out track(s)...`).
- **Isolated staging & `STOPPED` resume**:
  - Staging root: `archive_dir / f".staging_task_{task.id}"`. Each item downloads into `staging_dir / hashlib.sha1(item_key.encode()).hexdigest()[:16]` (1:1 isolation eliminates `mtime` glob races and `WEB_DIRECTORY` subfolder basename collisions).
  - After an item downloads, persist `HarvestItemStatus.DOWNLOADED` + `local_path` in SQLite. On resume after `STOPPED`, if an item's subdirectory already contains intact non-`.part` audio files (original or already-split pieces), reuse them directly without re-downloading or re-splitting; `.part` files resume via `continuedl=True` / HTTP `Range`.
  - Clean `.staging_task_{id}` on `COMPLETED`, `PARTIAL` (post-compilation), `SKIPPED`, and `remove_task()`.
- **Cumulative `PARTIAL` accounting & repository updates**:
  - `retry_failed_only=True` runs and `PARTIAL` task retries ALWAYS skip already-`FINGERPRINTED` items regardless of `settings.skip_already_fingerprinted`.
  - Final task status uses cumulative counts: `total_fingerprinted = len(already_fingerprinted) + len(newly_fingerprinted)` and `remaining_failed = len(failed_items_this_run)`:
    - `remaining_failed == 0` → `COMPLETED`
    - `total_fingerprinted >= 1 and remaining_failed >= 1` → `PARTIAL`
    - `total_fingerprinted == 0 and remaining_failed >= 1` → `FAILED`
  - Repository methods in `HarvestRepository`:
    - `update_task_progress(task_id, completed_items, skipped_items, failed_items=0)`
    - `mark_items_downloaded(item_paths: Mapping[str, str])` (by `item_key`)
    - `mark_items_failed(failures: Mapping[str, str])` (by `item_key`, solving `UNIQUE(item_key)` cross-task sharing cleanly)
    - `mark_items_fingerprinted(item_keys, pklz_filename)` clears `error_message = ''` and `local_path = ''`
    - `reset_task_to_pending(task_id)` resets `failed_items = 0`, `error_message = ''`, and resets `FAILED` items of that task back to `PENDING` with `error_message = ''`.
  - `clear_completed_tasks()` deletes only `COMPLETED` and `SKIPPED` (protects `PARTIAL`).
  - Targeted execution: `run_queue(callbacks=..., task_ids=None, retry_failed_only=False)`.

### 6. Qt Worker, Threading & UI Design (`src/ui/`)
- **`HarvesterWorker`**: Accepts `retry_failed_only: bool = False` and `task_ids: tuple[int, ...] | None = None`; adds `retry_banner_changed = Signal(str, bool)` (disconnected explicitly in `HarvesterView.shutdown_worker()` per `qt-worker-and-process-lifecycle`).
- **`HarvesterView`**:
  - Status column renders semantic `QLabel` pills (`pill-ok` `COMPLETED`, `pill-warn` `PARTIAL`, `pill-error` `FAILED`, `pill-neutral` for other states) with explicit text labels.
  - Progress column uses `MONO_FONT_STACK` (`f"{completed}/{total}"` or `f"{completed}/{total} · {failed} failed"`).
  - Queue header adds `Retry Failed` button (enabled only when idle and `>= 1` `FAILED`/`PARTIAL` task exists; drops accent when disabled).
  - `_set_controls_running(True)` disables `_retry_failed_btn`, `_remove_btn`, `_clear_done_btn`, and destructive/retry context-menu actions to prevent deleting active `.staging_task_{id}` directories mid-run.
  - Row context menu (`CustomContextMenu`): `Retry Failed Tracks`, `Reset to Pending`, `Remove`.
  - All new and touched copy routed through `src/ui/strings.py`.
- **`SettingsView` & `theme.py`**:
  - Add flat `Download Resilience` panel (`class="panel"`, `1px` border) containing `Max Concurrent Downloads` (moved from General), `Socket Timeout (s)`, `Max Retries`, `Request Delay (s)` (`QDoubleSpinBox`), and `Force IPv4` (`QCheckBox`).
  - Extend `_SettingsFormSnapshot` and `reset_defaults()` cleanly, preserving all `settings-inline-feedback` requirements without altering its spec.
  - Add `QDoubleSpinBox:disabled` to `src/ui/theme.py` for *Accent Drop* parity.

### 7. Pre-Agreed TDD Seams

| Seam | Public Interface Under Test | What It Catches | What It Misses |
| :--- | :--- | :--- | :--- |
| Config & Migration | `AppSettings`, `MigrationManager.apply_all()`/`rollback_to()`, `HarvestRepository` | Validation bounds, legacy `extra_ytdlp_args` tolerance, V5→V6 upgrade/rollback, `failed_items`/`error_message`/`local_path` persistence | Real network/UI |
| `YtDlpAdapter` | `extract_info()`, `download_track()` with `YoutubeDL` stub | Retry/timeout/IPv4 opts, cooperative sleep cancel, `extract_info` cancel re-raise, redacted `debug`/`warning` retry logger | Live CDN behavior |
| `WebDirectoryCrawler` | `crawl()`, `download_file()` with `httpx.MockTransport` | Root crawl retry/raise, `206` cumulative progress & append, `200`/`416` recovery, `.part` preservation on cancel, closed handles before rename | OS TCP stack |
| Splitter & Builder | `AudioSplitterService.process_directory()`, `FingerprintBuilderService.build_batches(overwrite=False)` | `source_map` attribution, non-overwriting `.pklz` naming on retries, `compiled_files` excluding unreadable tracks | Live FFmpeg/audfprint binaries |
| `HarvesterService` | `run_queue()` (normal, `retry_failed_only`, `task_ids`), `clear_completed_tasks()`, `remove_task()`, `reset_task_to_pending()` | Regex classification, deferred pass, bounded 429/403, cumulative `PARTIAL`/`FAILED`, `STOPPED` staging resume, non-blocking cancel shutdown | Qt signal marshaling |
| UI Behavioral Seams | `HarvesterWorker`, `HarvesterView`, `SettingsView` | Signal wiring & disconnect, active-run mutation locks, `Retry Failed` & context menu, Settings dirty-state & Reset | Visual pixel polish (manual check) |

## Migration Plan (`MIGRATION_V6`)

- **Version / Name**: `MIGRATION_V6_VERSION = 6`, `MIGRATION_V6_NAME = "006_harvester_resilience_tracking"`.
- **`up_sql`** (executed atomically via `MigrationManager` inside `DatabaseManager.transaction()`):
  ```sql
  ALTER TABLE harvest_queue ADD COLUMN failed_items INTEGER NOT NULL DEFAULT 0;
  ALTER TABLE harvest_items ADD COLUMN error_message TEXT NOT NULL DEFAULT '';
  ALTER TABLE harvest_items ADD COLUMN local_path TEXT NOT NULL DEFAULT '';
  ```
- **Backwards-Compatibility**: Additive `NOT NULL DEFAULT` columns preserve all V1–V5 rows without backfill. `HarvestTaskStatus.PARTIAL` needs no constraint change.
- **Rollback (`down_sql`)**:
  ```sql
  ALTER TABLE harvest_items DROP COLUMN local_path;
  ALTER TABLE harvest_items DROP COLUMN error_message;
  ALTER TABLE harvest_queue DROP COLUMN failed_items;
  ```
  Supported natively by Python 3.12's bundled SQLite (>= 3.35) since none of these columns are indexed or constrained.

## PyInstaller & Cross-Platform Impact

- `asterismo.spec` keeps `yt_dlp`, `yt_dlp.networking.impersonate`, and `curl_cffi` intact in `hidden_imports` (`pyinstaller-frozen-runtime` parity).
- Windows file handles: `.part` streams close explicitly before `Path.replace()`, and active-run UI locks prevent `remove_task()` from deleting `.staging_task_{id}` while worker file handles are open.

## Risks / Trade-offs

- **IPv4-only binding on IPv6-only networks** → Mitigated by the `Force IPv4` toggle in `Settings -> Download Resilience`.
- **Non-blocking `pool.shutdown(wait=False)` on cancel may leave a daemon socket thread unwinding briefly until `socket_timeout`** → Mitigated by keeping default `socket_timeout = 30s`, using cooperative `cancel_event.wait()` on all sleeps, and preventing UI/QThread shutdown hangs beyond `WORKER_SHUTDOWN_TIMEOUT_MS`.
- **Preserved `.staging_task_{id}` directories consume disk space while `STOPPED`** → Mitigated by cleaning staging on `COMPLETED`, `PARTIAL` (post-compilation), `SKIPPED`, and `remove_task()`.
