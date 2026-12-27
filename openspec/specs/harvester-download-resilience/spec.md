# harvester-download-resilience Specification

## Purpose

Defines resilient media and direct web directory downloads in Media Harvester with explicit retry and timeout controls, cooperative cancellation, automatic deferred batch recovery, accurate partial-task persistence, non-overwriting `.pklz` retries, resumable staging, and dedicated recovery and settings UX across Windows, Linux, and macOS.

## Requirements

### Requirement: Resilient Media Downloader Network Configuration and Cooperative Retries
The media harvester downloader SHALL configure explicit socket timeouts, HTTP/fragment/extractor/file-access retry budgets, partial-file continuation, optional IPv4 binding, cooperative inter-request pacing, secret-redacted retry diagnostics, system-first multi-runtime JavaScript challenge solver configuration using offline `yt-dlp-ejs`, and cooperative cancellation across both Stop and Skip signals.

#### Scenario: Default download options enforce explicit retries, timeout, IPv4, and redacted retry logs
- **GIVEN** default application settings on Windows, Linux, or macOS
- **WHEN** Media Harvester prepares a media download or metadata extraction
- **THEN** the downloader SHALL configure a 30-second socket timeout, 5 HTTP retries, fragment/extractor/file-access retries, partial-file continuation, and IPv4 source binding, apply a cooperative 0.5-second inter-request delay, and forward retry diagnostics to the Activity Log with URL credentials (`user:pass@host`) and sensitive query tokens redacted.

#### Scenario: Cooperative cancellation interrupts retry backoff and request pacing promptly
- **GIVEN** an active media download or metadata extraction waiting in retry backoff or inter-request pacing
- **WHEN** the user triggers Stop, Skip Link, or closes the application window on Windows, Linux, or macOS
- **THEN** the wait SHALL abort immediately without waiting out the full delay, propagate cancellation cleanly rather than wrapping it as a download error, and allow worker shutdown to complete within the bounded shutdown window.

#### Scenario: Disabling Force IPv4 allows IPv6-only networks
- **GIVEN** a host on an IPv6-only network where the user has disabled Force IPv4 in Settings
- **WHEN** Media Harvester starts a media download
- **THEN** the downloader SHALL omit IPv4-only source address binding so the OS network stack can route over IPv6.

#### Scenario: System-first JavaScript runtime is wired explicitly without remote challenge script downloads
- **GIVEN** a host on Windows, Linux, or macOS where a compatible JavaScript runtime (`deno >= 2.3`, `node >= 22`, `bun >= 1.2.11`, or `qjs >= 2023-12-09`) is present in local `bin_dir` or system `PATH` (including when an outdated or broken local `bin_dir/deno` exists alongside a valid `PATH` `deno` or another supported runtime)
- **WHEN** Media Harvester prepares a media extraction or download
- **THEN** the downloader SHALL probe all unique local and `PATH` candidates in priority order (`deno`, `node`, `bun`, `quickjs`), pass the first operational compatible runtime and executable path explicitly via `js_runtimes`, rely on the offline bundled `yt-dlp-ejs` package, and SHALL NOT enable `remote_components` to download remote JavaScript code at runtime.

#### Scenario: Missing JavaScript runtime logs a single actionable warning for YouTube tasks
- **GIVEN** a host with no compatible JavaScript runtime available in local `bin_dir` or system `PATH`
- **WHEN** Media Harvester runs a queue containing one or more YouTube tasks
- **THEN** Media Harvester SHALL omit `js_runtimes` overrides, continue execution without crashing, and emit a single actionable Activity Log warning per run directing the user to Dependency Doctor to install a JavaScript runtime.

### Requirement: Resilient Direct Web Directory Downloads with Partial Resume
Direct HTTP crawling and downloads from open web directories SHALL enforce granular timeouts, optional IPv4 transport binding, cooperative request pacing, bounded cooperative retries on transient network errors (including root directory URLs), and HTTP `Range` resumption over `.part` files without file-handle corruption across platforms.

#### Scenario: Transient timeout resumes partial download via HTTP Range with accurate cumulative progress
- **GIVEN** a direct web directory audio download interrupted mid-stream by a read timeout or connection reset with bytes already written to a `.part` file
- **WHEN** the downloader retries after cooperative exponential backoff and the server responds with HTTP `206 Partial Content`
- **THEN** the downloader SHALL request only the remaining byte range, append to the existing `.part` file, report cumulative progress safely even when `Content-Length` is missing or non-numeric, and atomically rename the completed file after closing the file handle.

#### Scenario: Server without Range support or invalid range recovers cleanly
- **GIVEN** an existing `.part` file from an interrupted direct web download
- **WHEN** the retry request receives HTTP `200 OK` (ignoring `Range`) or HTTP `416 Range Not Satisfiable`
- **THEN** the downloader SHALL discard the stale partial content and download the full file from byte 0 cleanly without appending duplicate data.

#### Scenario: Root open-directory timeout retries and fails cleanly instead of completing with zero tracks
- **GIVEN** a web directory task whose root start URL fails with a transient timeout or network error
- **WHEN** the crawler executes discovery
- **THEN** it SHALL retry the root URL up to the configured retry budget and, if all retries fail, raise a failure so the task is marked `FAILED` rather than `COMPLETED` with 0 tracks; individual subfolder errors SHALL remain non-fatal.

#### Scenario: Cancellation preserves partial file without orphaned locks
- **GIVEN** an in-progress direct web directory download on Windows, Linux, or macOS
- **WHEN** the user triggers Stop before the download finishes
- **THEN** the file stream SHALL close cleanly before exit and preserve the `.part` file on disk so a subsequent resume can continue from the downloaded bytes without Windows sharing violations.

### Requirement: Error Classification, Bounded Backoff, and Automatic Deferred Retry Pass
Batch harvesting SHALL classify failures via anchored HTTP/error patterns (immune to embedded URLs/IDs) into transient network errors, rate limits, forbidden responses, and permanent errors; bound global and per-track backoff; retry discovery timeouts without erroneous web-crawler fallbacks; and run an automatic end-of-batch deferred retry pass for transient failures.

#### Scenario: Transient track timeouts defer to an automatic end-of-batch retry pass
- **GIVEN** a batch harvest task with multiple tracks where one track exhausts inline retries due to a socket timeout or connection reset
- **WHEN** the primary download pass runs at the configured concurrency
- **THEN** the remaining tracks SHALL continue downloading without blocking, and once the primary pass finishes, the harvester SHALL automatically run a deferred retry pass over transient failures at concurrency 1 with an expanded socket timeout (up to 120 seconds) while displaying an inline deferred-retry banner.

#### Scenario: Discovery timeout retries without falling back to web directory crawl on known media hosts
- **GIVEN** a queued YouTube or Archive.org task whose metadata extraction fails with a network timeout
- **WHEN** the discovery phase handles the failure
- **THEN** discovery SHALL retry the transient timeout up to the configured retry budget and SHALL NOT fall back to HTML open-directory crawling; fallback to open-directory crawling SHALL occur only for unsupported-URL extraction failures.

#### Scenario: Rate-limit responses trigger bounded global backoff and fail cleanly after exhaustion
- **GIVEN** concurrent download workers encountering HTTP `429 Too Many Requests`, bot-check, or Cloudflare rate-limit errors
- **WHEN** rate-limit backoff activates
- **THEN** workers SHALL pause cooperatively for at most 3 backoff cycles per track with a 120-second ceiling (honoring `Retry-After` delta-seconds or HTTP-date when HTTP response headers are available, and bounded exponential backoff otherwise), and if the track still fails after 3 cycles it SHALL be recorded as `FAILED` for the run without entering the deferred pass.

#### Scenario: HTTP 403 and permanent errors do not freeze sibling workers or false-positive on URLs
- **GIVEN** a batch download where one track returns HTTP `403 Forbidden`, another returns HTTP `404 Not Found` or private/deleted status, and another has a URL containing `"robot"` or `"404"` that times out
- **WHEN** the orchestrator classifies and processes those failures
- **THEN** the `403` track SHALL retry at most a bounded per-track count without extending the global backoff gate for sibling workers, the permanent `404`/deleted track SHALL fail immediately without retrying, and the timed-out URL containing `"robot"`/`"404"` SHALL be classified as a transient network error rather than rate-limit or permanent.

### Requirement: Accurate Per-Track Persistence, Partial Task Lifecycle, and Resumable Staging
The harvester SHALL isolate per-track staging outputs, preserve split-piece attribution and non-overwriting `.pklz` compilation, persist accurate cumulative task and per-track statuses in SQLite, protect `PARTIAL` tasks from completion cleanup, and preserve resumable staging across manual stops while ensuring bounded cancellation.

#### Scenario: Partial batch compiles succeeded tracks and retries preserve earlier `.pklz` databases
- **GIVEN** a harvest task of 100 discovered tracks where 95 download and compile cleanly and 5 fail after the deferred retry pass
- **WHEN** the task completes and the user later retries the 5 failed tracks
- **THEN** the first run SHALL compile `.pklz` database(s) for only the 95 readable tracks, mark ONLY those 95 items as `FINGERPRINTED`, mark the 5 failed items as `FAILED` with their error reason, set the task to `PARTIAL` (`completed_items = 95`, `failed_items = 5`), and remove staging; the retry run SHALL create a new unique `.pklz` file without overwriting the earlier `.pklz` database and clear `error_message` on newly fingerprinted items.

#### Scenario: Retrying a partial task where remaining tracks fail again preserves partial status
- **GIVEN** a `PARTIAL` task with 95 already-`FINGERPRINTED` tracks and 5 `FAILED` tracks, even when `skip_already_fingerprinted` is disabled in Settings
- **WHEN** the user triggers `Retry Failed` and all 5 remaining tracks fail again
- **THEN** the harvester SHALL skip the 95 already-`FINGERPRINTED` tracks, keep the task status as `PARTIAL` with cumulative `completed_items = 95` and `failed_items = 5` (never downgrading it to `FAILED`), and only mark a task `FAILED` when cumulative fingerprinted tracks are 0 and at least 1 track failed.

#### Scenario: Stopping mid-batch persists STOPPED status and preserves isolated staging for resume
- **GIVEN** a running harvest task downloading concurrently or splitting audio inside deterministic per-item subdirectories under `.staging_task_{id}`
- **WHEN** the user triggers Stop mid-download or mid-split and later resumes the queue
- **THEN** active download/split/build workers SHALL abort without blocking past the bounded shutdown window, the task status SHALL persist as `STOPPED` (never remaining `RUNNING` or turning cancellation into `FAILED`), `.staging_task_{id}` and `.part` files SHALL remain intact even if the prefix label changed after discovery, and resuming SHALL reuse intact staged or already-split files without re-downloading or double-fingerprinting them.

#### Scenario: Clear Completed protects partial tasks while Skip and Remove clean staging
- **GIVEN** a harvest queue containing `COMPLETED`, `SKIPPED`, and `PARTIAL` tasks, plus a `STOPPED` task with preserved staging files
- **WHEN** the user invokes Clear Completed, skips an active task, or removes an idle task from the queue
- **THEN** Clear Completed SHALL delete only `COMPLETED` and `SKIPPED` tasks while retaining `PARTIAL` tasks, and skipping an active task (cancelling crawl, download, split, or build) or removing a task SHALL delete its `.staging_task_{id}` directory cleanly across Windows, Linux, and macOS.

### Requirement: Targeted Failed-Task Recovery and Harvester Queue Visibility
Media Harvester UI SHALL display semantic status pills (accent for active rows), tabular progress with failure counts, an idle-hidden status strip and borderless 4px progress rail with live discovery/run updates, an inline backoff/retry badge, a `Retry Failed` action, row context actions, and active-run queue mutation locks with Light/Dark parity and centralized strings.

#### Scenario: Queue table displays semantic status pills and failure counts
- **GIVEN** a Harvest Queue containing tasks in `COMPLETED`, `PARTIAL`, `FAILED`, `RUNNING`, `PENDING`, `STOPPED`, and `SKIPPED` states
- **WHEN** the queue table renders in Dark or Light theme
- **THEN** each row's Status column SHALL display a semantic status pill with an explicit text label (`COMPLETED` green, `PARTIAL` amber, `FAILED` red, active `RUNNING`/`DISCOVERING` accent blue, and neutral for `PENDING`, `STOPPED`, and `SKIPPED`), and the Progress column SHALL render tabular monospace counts including failed track totals when non-zero.

#### Scenario: Idle state hides the status strip and slim progress rail
- **GIVEN** Media Harvester in Dark or Light theme with no queue run or local disk build active
- **WHEN** the view initializes or completes/stops an active run
- **THEN** both the borderless 4px slim progress rail and the active-run status strip (including the backoff/retry badge) SHALL remain hidden so idle workspace chrome stays uncluttered.

#### Scenario: Active discovery displays indeterminate progress, phase strip, and active-row feedback
- **GIVEN** a user starts a harvest queue run containing a YouTube channel, media URL, or open web directory on Windows, Linux, or macOS at minimum window width (`1120x740`)
- **WHEN** the worker enters the discovery phase (including `WEB_DIRECTORY` crawling) and subsequently completes metadata discovery
- **THEN** the borderless 4px slim progress rail SHALL remain visible in indeterminate mode (`0..0`) throughout discovery, the active-run status strip SHALL display the elided discovery phase label with full-text tooltip on the left and a tabular monospace task/phase indicator (`Task i/N · Discovering` or crawl count) on the right, the active queue row SHALL display an accent `DISCOVERING` pill with neutral `...` progress, and immediately upon discovery completion the row SHALL refresh to show the discovered total count and resolved title/prefix.

#### Scenario: Active download, split, and build phases update status strip and queue row live
- **GIVEN** an active harvest task (including a `PARTIAL` retry with previously fingerprinted tracks) or a local disk `.pklz` build downloading, splitting, or compiling `.pklz` databases, optionally entering rate-limit backoff or a deferred retry pass
- **WHEN** tracks complete, fail, or trigger a backoff/deferred-retry banner
- **THEN** the slim progress rail SHALL display determinate `0..100` progress, the active-run status strip SHALL become visible and display the current phase/item (with full-text tooltip) on the left, tabular monospace counts and percentage on the right, and any active `pill-warn` backoff/deferred-retry badge without crowding topbar controls at `1120x740`, while the active queue row updates its `RUNNING` accent pill and live cumulative `completed/total` (preserving prior fingerprinted counts on `PARTIAL` retries and never double-counting failures into completed totals) before the task finishes.

#### Scenario: Retry Failed runs only failed and partial tasks and active runs lock queue mutations
- **GIVEN** a Harvest Queue containing `PENDING`, `PARTIAL`, and `FAILED` tasks
- **WHEN** the user clicks `Retry Failed` while idle, and while the run is active
- **THEN** clicking `Retry Failed` SHALL launch a background run scoped strictly to `FAILED` and `PARTIAL` tasks (leaving `PENDING` tasks untouched); when no `FAILED`/`PARTIAL` tasks exist or while any run is active, `Retry Failed`, `Remove Selected`, `Clear Completed`, and destructive/retry row context actions SHALL be disabled without primary accent tinting so active staging directories cannot be mutated concurrently.

#### Scenario: Row context menu supports per-task recovery actions
- **GIVEN** a user right-clicking a row in the Harvest Queue table while idle
- **WHEN** the context menu opens
- **THEN** the menu SHALL offer `Retry Failed Tracks` (enabled for `FAILED`/`PARTIAL` rows to run only that task), `Reset to Pending` (clearing `failed_items` and resetting failed item statuses), and `Remove`, with all labels sourced from centralized UI strings.

#### Scenario: Shutdown disconnects live phase and progress signals cleanly
- **GIVEN** an active harvest queue run emitting phase, progress, task-update, and retry-banner signals
- **WHEN** `HarvesterView.shutdown_worker()` executes on window close
- **THEN** all worker signals (including phase-change and retry-banner signals) SHALL be disconnected before bounded `QThread` teardown so late emissions cannot mutate widgets after shutdown.

### Requirement: Download Resilience Settings Configuration and Cleanup
Settings SHALL expose a flat `Download Resilience` configuration section with validated defaults, integrate all new controls with dirty-state tracking, `Reset to Defaults`, and disabled-state theme parity, and remove the unused legacy `extra_ytdlp_args` setting cleanly.

#### Scenario: Settings exposes Download Resilience controls with validated defaults
- **GIVEN** a fresh workspace configuration
- **WHEN** the user opens Settings in Dark or Light theme
- **THEN** a flat `Download Resilience` panel SHALL display `Max Concurrent Downloads` (default `2`), `Socket Timeout (s)` (default `30`), `Max Retries` (default `5`), `Request Delay (s)` (default `0.5`), and `Force IPv4` (default enabled), all sourced from centralized strings, participating in dirty-state tracking, honoring disabled styling across all spinboxes/checkboxes, and restored by `Reset to Defaults` without altering secrets.

#### Scenario: Persisted settings with legacy extra_ytdlp_args load without error
- **GIVEN** an existing SQLite settings JSON record containing the removed `extra_ytdlp_args` key
- **WHEN** the application loads settings on startup
- **THEN** settings deserialization SHALL succeed cleanly by ignoring the unknown legacy key and populating the new download resilience fields with their defaults.

### Requirement: YouTube Channel Tab Normalization and Recursive Playlist Discovery
Media Harvester SHALL canonicalize bare YouTube channel URLs to their `/videos` tab while preserving explicit channel tabs, resolve legacy persisted bare-channel tasks to `/videos` with automatic root-channel fallback when a channel lacks a `/videos` tab, and recursively flatten nested playlists with cycle protection and `item_key` deduplication.

#### Scenario: Bare YouTube channel URLs canonicalize to /videos while explicit tabs are preserved
- **GIVEN** user-supplied YouTube URLs on Windows, Linux, or macOS including `@handle`, `https://www.youtube.com/@handle`, `https://www.youtube.com/@handle/videos`, `https://www.youtube.com/channel/UC123456`, explicit tab URLs ending in `/shorts`, `/shorts/`, `/streams`, `/playlists/`, `/releases`, or `/podcasts`, a `music.youtube.com` channel URL, and a non-YouTube URL such as `https://notyoutube.com/@handle`
- **WHEN** the URLs are normalized, classified, and enqueued into the harvest queue
- **THEN** bare standard YouTube channel URLs (`youtube.com` / `m.youtube.com` `@handle`, `/channel/UC...`, `/c/...`, `/user/...`) SHALL canonicalize to `.../videos` (deduplicating `@handle`, `@handle/videos`, and any legacy bare-channel row already in SQLite as a single task), explicit YouTube tab URLs SHALL strip any trailing slash and retain their explicit tab path classified as `YTDLP_URL` (never `WEB_DIRECTORY`), and `music.youtube.com` or unrelated domains containing `"youtube.com"` as a substring SHALL NOT be rewritten to `/videos`.

#### Scenario: Legacy persisted bare-channel tasks resolve to /videos during discovery
- **GIVEN** an existing harvest task persisted in SQLite with a bare YouTube channel `normalized_url` lacking a tab suffix (such as `https://www.youtube.com/@channel`)
- **WHEN** Media Harvester executes discovery for that task
- **THEN** discovery SHALL query the canonical `.../videos` tab URL so multi-tab channels extract only their Videos tab by default without requiring the user to re-add the task.

#### Scenario: Channel without a /videos tab falls back automatically to the root channel URL
- **GIVEN** a YouTube channel that has no `Videos` tab (such as a Shorts-only channel or a YouTube Music Topic channel) whose `/videos` discovery fails with a missing-videos-tab extractor error
- **WHEN** Media Harvester handles that discovery error
- **THEN** discovery SHALL retry once against the bare root channel URL, recursively flatten any returned tab or uploads playlist entries, and deduplicate discovered tracks instead of failing the task.

#### Scenario: Nested playlists flatten recursively with cycle protection and never dispatch tab URLs as tracks
- **GIVEN** a media extraction result containing nested playlist entries (`_type` of `playlist` or `multi_video`, or entries containing nested `entries` lists), duplicate video IDs across nested entries, or unresolved channel-tab playlist stubs
- **WHEN** Media Harvester extracts track items during discovery
- **THEN** discovery SHALL recursively traverse nested `entries` up to a bounded depth with visited-URL cycle protection, emit only concrete leaf media items deduplicated by `item_key` in discovery order, and SHALL NOT enqueue or pass channel-tab playlist URLs to single-track download.
