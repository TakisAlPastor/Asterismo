# Goldfish Review

## Findings

### Blocker
- **B1 — `DoctorWorker.run_diagnostics()` omitted from change (`src/ui/workers/doctor_worker.py:54-120`)**: `DoctorWorker` invokes individual doctor methods manually rather than `check_all()`, so omitting `check_js_runtime()` there would leave the 4th card stuck at `UNKNOWN` and cause `_missing_components_for_download()` to always request `deno`.
- **B2 — Live `update_task_progress()` inside `_download_task_items()` corrupts `PARTIAL` counts, double-counts failures, and races across SQLite worker threads (`src/core/harvester/service.py:1233-1496`, `src/core/database/connection.py:133-153`, `src/ui/views/harvester_view.py:859-861, 923-978`)**: `_download_task_items()` lacked `already_fingerprinted_count`, incremented `completed_count[0]` on failures as well as successes, committed unserialized updates from `ThreadPoolExecutor` workers, and rebuilt the whole `QTableWidget` on every track.
- **B3 — `on_phase_changed(task_id, phase, detail)` lacked `i`/`N` for `Task i/N · Discovering`, and `status_changed` bound directly to `_status_label.setText` clobbered phase text and skipped tooltips (`src/ui/views/harvester_view.py:743, 815`)**.

### Major
- **M1 — `asterismo.spec` missed `yt_dlp_ejs.yt.solver` hidden import, `release.yml` lacked `.js` asset verification, and `uv.lock` regeneration was omitted (`asterismo.spec`, `.github/workflows/release.yml:51-166`)**.
- **M2 — Local-first `BinaryLocator.locate()` could let a broken/outdated `bin_dir/deno` shadow a valid `PATH` `deno` (`src/core/process/binary_locator.py:67-99`)**.
- **M3 — `WEB_DIRECTORY` crawling `on_progress(files, files, ...)`, `run_local_disk_folder()` / `start_disk_build()`, and standalone `retry_banner` emissions broke the idle-hidden status-strip / indeterminate-rail state machine (`src/core/harvester/service.py:933-1026, 1086-1088`, `src/ui/views/harvester_view.py:783-882`)**.
- **M4 — Explicit YouTube tab URLs with trailing `/` were misclassified as `WEB_DIRECTORY` in `classify_url()`, and `"youtube.com" in clean_host` over-matched unrelated/music hosts (`src/core/harvester/url_utils.py:95-131`)**.
- **M5 — Passing a 4th `js_runtimes` argument through `self._ytdlp_factory(...)` would break the 3-argument factory contract used by custom callers and unit tests (`src/core/harvester/service.py:217-234`)**.

### Nit
- **N1 — Dead-code YAGNI**: `WINGET_DENO_PACKAGE_ID` had no UI consumer (`src/core/config/constants.py:237-238`, `src/ui/views/dependency_doctor_view.py:213-282`).
- **N2 — Stale `src/ui/strings.py` diagnostic/install copy** (`DOCTOR_UNSUPPORTED_PLATFORM_TOOLTIP`, `DOCTOR_CMD_*`, `SETTINGS_DIAG_DESCRIPTION`) needed updates for JS runtime / `deno`.
- **N3 — Missing-videos-tab fallback retry interaction with transient network retries was unspecified (`design.md:32`)**.
- **N4 — Legacy bare-channel SQLite rows would not deduplicate against newly canonicalized `.../videos` inputs in `add_links()` (`src/core/harvester/service.py:394-412`)**.

## Decisions & Applied Updates

- **B1 (Fixed)**: Added `src/ui/workers/doctor_worker.py` to `proposal.md`, `design.md` (Decision 3 & TDD seams), and `specs/on-demand-dependency-setup/spec.md` so `DoctorWorker.run_diagnostics()` calls `check_js_runtime()` and emits `DEP_KEY_JS_RUNTIME`.
- **B2 (Fixed)**: Updated `design.md` (Decision 4) and `specs/harvester-download-resilience/spec.md` to pass `already_fingerprinted_count` into `_download_task_items()`, track `succeeded_count` separately from `failed_count`, serialize `update_task_progress()` under `state_lock` with cumulative counts, and update the active queue row's Progress cell in-place via `on_task_progress`.
- **B3 (Fixed)**: Updated `design.md` (Decision 4) and `specs/harvester-download-resilience/spec.md` to carry `(task_id, phase, detail, task_index, total_tasks)` in `on_phase_changed` / `HarvesterWorker.phase_changed` and route `status_changed` through `_on_worker_status_changed(text)` setting both text and tooltip.
- **M1 (Fixed)**: Added `yt_dlp_ejs.yt.solver` to `specs/pyinstaller-frozen-runtime/spec.md` and `design.md`, added `_internal/yt_dlp_ejs` `.js` smoke-test checks to `specs/external-binary-provisioning-and-release/spec.md` and `design.md`, and included `uv.lock` regeneration in `proposal.md` and `design.md`.
- **M2 (Fixed)**: Updated `design.md` (Decision 2) and both `harvester-download-resilience` and `on-demand-dependency-setup` delta specs to probe all unique local + `PATH` candidates via `BinaryLocator.locate_all()` so broken/outdated local binaries fall through cleanly.
- **M3 (Fixed)**: Updated `design.md` (Decision 4) and `specs/harvester-download-resilience/spec.md` to keep `slim-progress` indeterminate during `WEB_DIRECTORY` discovery crawling, emit phases and show strip/rail on `start_disk_build()` / `run_local_disk_folder()`, and unhide `_harvest_status_bar` on `on_worker_retry_banner` / `on_worker_backoff`.
- **M4 (Fixed)**: Updated `design.md` (Decision 1) and `specs/harvester-download-resilience/spec.md` to strip trailing slashes on explicit YouTube tabs, use exact `_YOUTUBE_STANDARD_HOSTS` / `_YOUTUBE_DOMAINS` matching (excluding `music.youtube.com` and non-YouTube domains), and check `_YOUTUBE_DOMAINS` before `endswith("/")` in `classify_url()`.
- **M5 (Fixed)**: Updated `design.md` (Decision 2) to cache `self._active_js_runtimes` on `HarvesterService` for the duration of `run_queue()` (cleared in `finally`) and read it inside `_default_ytdlp_factory()`, preserving the 3-argument factory contract.
- **N1–N4 (Fixed)**: Dropped `WINGET_DENO_PACKAGE_ID`, added `src/ui/strings.py` diagnostic/install copy updates, specified that missing-videos-tab fallback re-enters the transient-network retry loop with remaining budget, and added legacy bare-channel deduplication in `HarvesterService.add_links()`.
