# Spec Delta

## ADDED Requirements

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

## MODIFIED Requirements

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
