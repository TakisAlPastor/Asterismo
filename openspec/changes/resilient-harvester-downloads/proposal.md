# Proposal

## Why

Python-library `yt-dlp` invocations in Asterismo currently run with zero HTTP or fragment retries (`retries=None` evaluates to `0` in `RetryManager`), a 20s default socket timeout, no IPv4 preference, and 4 unpaced concurrent workers. Combined with `HarvesterService` skipping timeout retries, falsely marking failed tracks as `FINGERPRINTED`, deleting `.part` staging files on stop, and entering infinite `403`/`429` backoff loops, large batch harvests frequently lose tracks or stall indefinitely.

## What Changes

- Configure explicit `yt-dlp` resilience defaults: 30s socket timeout, 5 HTTP retries, fragment/extractor/file-access retries, IPv4 preference (`0.0.0.0`), cooperative exponential retry backoff, cooperative 0.5s inter-request pacing in Asterismo's layer, default concurrency lowered from 4 to 2, redacted retry log forwarding, and combined stop/skip cancellation.
- Add matching timeout, IPv4, cooperative retry, root-crawl retry, and HTTP `Range` `.part` resumption support to `WebDirectoryCrawler`.
- Introduce regex-based error classification in `HarvesterService` with bounded global `429` backoff (max 3 cycles, 120s cap), bounded per-track `403` retry without freezing sibling workers, discovery timeout retries (falling back to web crawling only on unsupported URLs), and an automatic end-of-batch deferred retry pass (concurrency 1, expanded timeout) for transient failures.
- Persist accurate per-track `FAILED`/`DOWNLOADED`/`FINGERPRINTED` states via `MIGRATION_V6` (`harvest_queue.failed_items`, `harvest_items.error_message`, `harvest_items.local_path`), isolate per-item staging under `.staging_task_{id}/{item_hash}/` preserved on `STOPPED`, preserve split-to-source attribution in `AudioSplitterService`, and enable non-overwriting `.pklz` builds in `FingerprintBuilderService` so `PARTIAL` retries never clobber prior `.pklz` databases.
- Upgrade `HarvesterView` with semantic status pills, tabular progress with failed counts, inline deferred-retry/backoff banner, active-run lock on queue removal, dedicated `Retry Failed` action (only `FAILED`/`PARTIAL` tasks), and row context actions; add a flat `Download Resilience` panel to `SettingsView` aligned with `DESIGN.md` and `src/ui/strings.py`.
- **BREAKING**: Remove unused `AppSettings.extra_ytdlp_args` and its erroneous wiring to `impersonate_target` in `HarvesterService` (existing persisted settings JSON ignores the dropped key on load).

## Capabilities

### New Capabilities
- `harvester-download-resilience`: Resilient `yt-dlp` and direct web directory downloads with cooperative retries, deferred batch recovery, accurate partial-task persistence, non-overwriting `.pklz` retries, resumable staging, and Harvester/Settings UX controls.

### Modified Capabilities
- None.

## Non-Goals

- Exposing raw `yt-dlp` CLI flag passthrough in Settings.
- Adding external downloader binaries (such as `aria2c`).
- Modifying vendored `audfprint` internals or removing `yt_dlp.networking.impersonate` / `curl_cffi` from PyInstaller packaging.

## Key Risks

- **IPv6-only networks**: Forcing IPv4 by default may fail on IPv6-only hosts; mitigated by the `Force IPv4` toggle in Settings.
- **SQLite V6 rollback**: Rolling back `ALTER TABLE ADD COLUMN` requires SQLite >= 3.35 (bundled in Python 3.12+) and unindexed dropped columns.
- **Cross-platform file locking**: Windows file handles during `.part` replacement and staging cleanup require closing streams before rename/removal.

## Impact

- `src/core/harvester/{ytdlp_adapter,web_crawler,audio_splitter,service}.py`, `src/core/fingerprinter/builder.py`
- `src/core/config/{constants,models}.py`, `src/core/database/{migrations,harvest_repository}.py`
- `src/ui/workers/harvester_worker.py`, `src/ui/views/{harvester_view,settings_view}.py`, `src/ui/{strings,theme}.py`
- Unit and integration test suites across harvester, builder, database, config, and UI seams.
