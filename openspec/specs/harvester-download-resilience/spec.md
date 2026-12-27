# harvester-download-resilience Specification

## Purpose

Defines resilient media and direct web directory downloads in Media Harvester with explicit retry and timeout controls, cooperative cancellation, automatic deferred batch recovery, accurate partial-task persistence, non-overwriting `.pklz` retries, resumable staging, and dedicated recovery and settings UX across Windows, Linux, and macOS.

## Requirements

### Requirement: Resilient Media Downloader Network Configuration and Cooperative Retries
The media harvester downloader SHALL configure explicit socket timeouts, HTTP/fragment/extractor/file-access retry budgets, partial-file continuation, optional IPv4 binding, cooperative inter-request pacing, secret-redacted retry diagnostics, and cooperative cancellation across both Stop and Skip signals.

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
Media Harvester UI SHALL display semantic status pills, tabular progress with failure counts, an inline backoff/deferred-retry banner, a dedicated `Retry Failed` action, row context actions, and active-run protection against mutating queued tasks while running, with Light and Dark theme parity and centralized strings.

#### Scenario: Queue table displays semantic status pills and failure counts
- **GIVEN** a Harvest Queue containing tasks in `COMPLETED`, `PARTIAL`, `FAILED`, `RUNNING`, `PENDING`, `STOPPED`, and `SKIPPED` states
- **WHEN** the queue table renders in Dark or Light theme
- **THEN** each row's Status column SHALL display a semantic status pill with an explicit text label (`COMPLETED` green, `PARTIAL` amber, `FAILED` red, neutral for non-error states), and the Progress column SHALL render tabular monospace counts including failed track totals when non-zero.

#### Scenario: Retry Failed runs only failed and partial tasks and active runs lock queue mutations
- **GIVEN** a Harvest Queue containing `PENDING`, `PARTIAL`, and `FAILED` tasks
- **WHEN** the user clicks `Retry Failed` while idle, and while the run is active
- **THEN** clicking `Retry Failed` SHALL launch a background run scoped strictly to `FAILED` and `PARTIAL` tasks (leaving `PENDING` tasks untouched); when no `FAILED`/`PARTIAL` tasks exist or while any run is active, `Retry Failed`, `Remove Selected`, `Clear Completed`, and destructive/retry row context actions SHALL be disabled without primary accent tinting so active staging directories cannot be mutated concurrently.

#### Scenario: Row context menu supports per-task recovery actions
- **GIVEN** a user right-clicking a row in the Harvest Queue table while idle
- **WHEN** the context menu opens
- **THEN** the menu SHALL offer `Retry Failed Tracks` (enabled for `FAILED`/`PARTIAL` rows to run only that task), `Reset to Pending` (clearing `failed_items` and resetting failed item statuses), and `Remove`, with all labels sourced from centralized UI strings.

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
