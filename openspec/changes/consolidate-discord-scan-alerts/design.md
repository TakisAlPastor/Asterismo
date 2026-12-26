# Design

## Context

See `proposal.md` for motivation and `specs/discord-scan-notifications/spec.md` for normative behavior.

Today, `MatcherWorker` (`src/ui/workers/matcher_worker.py`) spawns a Discord webhook task inside `_emit_engine_matches` for every individual `ScanMatchRecord` as engines finish, and `_run_legacy_local_scan` loops over matches to send one alert per match. `DiscordWebhookService` (`src/core/notifications/discord_webhook.py`) only sends JSON-only single-match embeds via `build_match_embed` / `send_match_alert`. In addition, single-candidate Long Scans pass `current_variation` (the last synthesized variation) rather than reading the persisted variation from `match.details_json["variation"]`.

`src/core` must remain strictly decoupled from PySide6, and `src/core/process/env_utils.py` already provides `extract_crossplatform_filename` for OS-independent filename extraction.

## Goals / Non-Goals

**Goals:**
- Consolidate Discord alert formatting and delivery into a pure, testable core API supporting both JSON embeds and `multipart/form-data` Markdown attachments.
- Centralize all Discord limits and formatting thresholds as named constants in `src/core/config/constants.py`.
- Dispatch at most one Discord summary per completed scanned audio candidate across single, batch, and legacy local `MatcherWorker` paths while preserving cancellation and teardown guarantees.
- Establish explicit public TDD seams for `DiscordWebhookService` and `MatcherWorker`.

**Non-Goals:**
- Adding UI settings, database persistence, or SQLite schema migrations (none are required).
- Changing `ReportExporterService` on-disk export formats or `SettingsView` webhook test UI flow.
- Altering real-time Qt `match_detected` signals or `[MATCH - ...]` console logs.

## Decisions

### 1. Named Constants for Discord Budgets and Branding
Add named constants in `src/core/config/constants.py` rather than embedding magic numbers:
- `DISCORD_SUMMARY_MAX_INLINE_GROUPS: int = 10`
- `DISCORD_EMBED_DESCRIPTION_MAX_CHARS: int = 3500` (safe headroom below Discord's 4,096-char description and 6,000-char total embed caps)
- `DISCORD_EMBED_TITLE_MAX_CHARS: int = 256`
- `DISCORD_EMBED_MAX_LABEL_CHARS: int = 160`
- `DISCORD_ATTACHMENT_MAX_BYTES: int = 8 * 1024 * 1024` (8 MiB ceiling below Discord's 10 MiB webhook limit)
- `DISCORD_ATTACHMENT_MAX_STEM_CHARS: int = 80`
- `DISCORD_EMBED_FOOTER_BRAND: str = APP_NAME` (reusing the existing `APP_NAME = "Asterismo"` constant)
- `DISCORD_HIGH_CONFIDENCE_THRESHOLD: float = 0.80`
- `DISCORD_HIGH_CONFIDENCE_HASH_THRESHOLD: int = 15`

*Alternative considered*: Hardcoding limits inside `discord_webhook.py`. Rejected to uphold project constant hygiene and make test assertions independent of magic literals.

### 2. Pure Summary Builder & Replacement of Per-Match Alert API
Introduce a frozen dataclass `DiscordScanSummaryPayload` in `src/core/notifications/discord_webhook.py` (exported in `src/core/notifications/__init__.py`) holding:
- `embed_payload: dict[str, Any]`
- `attachment_filename: str | None`
- `attachment_bytes: bytes | None`
- `total_matches: int`
- `unique_groups: int`
- `embed_truncated: bool` (True when unique groups exceeded `DISCORD_SUMMARY_MAX_INLINE_GROUPS` or the Embed description hit `DISCORD_EMBED_DESCRIPTION_MAX_CHARS`, triggering the `.md` attachment)
- `attachment_truncated: bool` (True when the serialized `.md` attachment hit `max_attachment_bytes`)

Expose two public methods on `DiscordWebhookService` (keeping `_build_matches_markdown` as a private helper so callers never pass pre-sorted state):
- `build_scan_summary(candidate_name, matches, engines_queried=(), elapsed_seconds=None, *, max_attachment_bytes=DISCORD_ATTACHMENT_MAX_BYTES) -> DiscordScanSummaryPayload` — raises `ValueError` if `matches` is empty.
- `async def send_scan_summary(candidate_name, matches, engines_queried=(), elapsed_seconds=None) -> bool` — returns `False` immediately without HTTP I/O if `not self.is_configured` or `not matches`.

Ranking, formatting, and grouping rules inside `build_scan_summary`:
1. Extract clean basenames via `extract_crossplatform_filename` (strips both Windows `\` and POSIX `/` directory prefixes). Read variation provenance from `details_json` by guarding `isinstance(parsed, dict)` and `isinstance(val, str) and val.strip()` for `MATCH_METADATA_VARIATION_KEY`, falling back to `RAW_AUDIO_VARIATION_LABEL` on missing, non-dict, non-string, blank, or malformed JSON.
2. Sort all raw hits deterministically by `(-match.confidence, -match.aligned_hashes, clean_track.casefold(), match.engine.lower(), match.matched_database.casefold(), variation != RAW_AUDIO_VARIATION_LABEL, variation.casefold(), match.offset_seconds)` so equal-score variations deterministically prefer `Raw Audio`.
3. Group into ordered unique entries keyed by `(clean_track.casefold(), match.engine.lower(), match.matched_database.casefold())`, preserving the highest-ranked hit and counting extra hits (`extra_count = len(group) - 1`).
4. Build Embed `title` as `Audio Scan Matches: <clean_candidate>` (with newlines collapsed and raw title truncated to `DISCORD_EMBED_TITLE_MAX_CHARS`). Build Embed `description` with a metadata header line (`Matches: <total>` plus `(<unique> unique)` when `unique < total`, `Engines: <ENGINES>` deriving unique engines from `matches` when `engines_queried` is empty, and `Time: <X.Xs>` omitted when `elapsed_seconds is None`) followed by up to `DISCORD_SUMMARY_MAX_INLINE_GROUPS` grouped entries, checking `DISCORD_EMBED_DESCRIPTION_MAX_CHARS` before appending each entry (reserving space for the optional attachment notice line).
5. Generate and attach `<sanitized_stem>_matches.md` (all ungrouped raw hits in ranked order) **only** when `embed_truncated` is `True` (`len(groups) > DISCORD_SUMMARY_MAX_INLINE_GROUPS` or an entry was omitted due to the character budget). Inside `_build_matches_markdown`, track UTF-8 encoded byte length per entry and reserve `len(truncation_notice.encode("utf-8"))` upfront from `max_attachment_bytes` so total UTF-8 output stays strictly `<= max_attachment_bytes`.
6. Collapse `\r`/`\n` to spaces and truncate raw display labels to `DISCORD_EMBED_MAX_LABEL_CHARS` *before* escaping so escape sequences are never split; escape `\` first alongside `*`, `_`, `~`, `` ` ``, `|`, `[`, `]`, `>` for Embed text; sanitize newlines and `|` in `.md` rows; and sanitize attachment stems against OS-reserved characters (`\ / : * ? " < > |`, control chars, leading/trailing dots/spaces), falling back to `scan_matches.md`.
7. Update both scan summary embeds (`f"{DISCORD_EMBED_FOOTER_BRAND} • {now_iso}"`) and `send_test_notification` (`DISCORD_EMBED_FOOTER_BRAND`) to use `"Asterismo"`.

Remove unused `build_match_embed` and `send_match_alert` (no external callers exist outside `MatcherWorker` and unit tests).

*Alternative considered*: Keeping `send_match_alert` as a deprecated wrapper. Rejected under YAGNI because Asterismo is a desktop application at v0.1.0 with no external Python consumers.

### 3. Multipart Extension in `_post_with_retry`
Extend `DiscordWebhookService._post_with_retry` with an optional `attachment: tuple[str, bytes, str] | None = None` parameter (`(filename, content_bytes, "text/markdown; charset=utf-8")`):
- When `attachment is None`: `await client.post(url, json=payload)` (identical to current behavior).
- When `attachment is not None`: `await client.post(url, data={"payload_json": json.dumps(payload)}, files={"files[0]": attachment})`.

All existing resilience guarantees (`_get_dispatch_lock()`, `_throttle_pacing()`, HTTP 429 `retry_after` parsing and clamping, `DISCORD_MAX_RETRIES`, `owns_client` closing, and `redact_webhook_url` scrubbing) apply identically to both JSON and multipart requests.

*Alternative considered*: Posting a second follow-up message for the attachment. Rejected because the spec requires a single Discord message per scanned audio.

### 4. Qt Worker & Threading Boundaries (`MatcherWorker`)
`MatcherWorker` runs in a dedicated `QThread` executing `asyncio.run(self._run_multi_engine_scan(...))` (or synchronous `_run_legacy_local_scan`).
- Remove webhook task creation from `_emit_engine_matches` so real-time UI `match_detected` signals and `[MATCH - ...]` logs continue immediately without firing Discord requests.
- Add `async def _dispatch_scan_summary(self, candidate_name, matches, engines_queried, elapsed_seconds) -> bool`, logging one concise status line per completed candidate (`[+] Discord summary dispatched...` or `[!] Discord summary failed...`) and redacting any exception text via `redact_webhook_url(str(exc), getattr(self._webhook_service, "webhook_url", ""))` so both Discord and custom relay URLs are scrubbed safely even with minimal test doubles.
- **Single-candidate multi-engine path**: After `res = await self._service.match_candidate(...)` returns (meaning it was not cancelled), if `res.matches` and webhook is configured and `not self._cancel_event.is_set()`, schedule `_dispatch_scan_summary` into `webhook_tasks`.
- **Batch multi-engine path**: Inside `_on_batch_candidate_completed(res)`, if `res.matches` and webhook is configured and `not self._cancel_event.is_set()`, pass `str(res.candidate_path)` as `candidate_name` and schedule `asyncio.create_task(self._dispatch_scan_summary(...))` into `webhook_tasks`. If the user cancels mid-batch, `batch_match` raises `RecognitionEngineCancelledError` before `_on_batch_candidate_completed` fires for the interrupted candidate, so zero partial summaries are scheduled, while `finally: await asyncio.gather(*webhook_tasks, return_exceptions=True)` flushes any already-scheduled summaries for completed candidates before loop exit.
- **Legacy local path**: Inside `_emit_local_result(current, candidate, result)`, if `matches` and webhook is configured and `not self._cancel_event.is_set()`, run a single `asyncio.run(self._dispatch_scan_summary(..., engines_queried=(ENGINE_NAME_AUDFPRINT,), elapsed_seconds=getattr(result, "elapsed_seconds", None)))`.

### 5. Pre-Agreed TDD Seams
Implementation will proceed in vertical red -> green slices at two public seams:
1. **`DiscordWebhookService` seam** (`tests/unit/test_discord_webhook.py`): Exercise `build_scan_summary`, `send_scan_summary`, and `send_test_notification` with an injected `httpx.AsyncClient` boundary mock.
2. **`MatcherWorker` seam** (`tests/unit/test_matcher_worker.py`): Exercise `worker.run()` and `worker.cancel()` with injected `MultiEngineMatcherService` / `LocalMatcherService` and `DiscordWebhookService` doubles, asserting Qt signals, log output, and consolidated webhook calls.

### 6. Database & Packaging Impact
- **SQLite migrations**: None required; existing `scan_matches.details_json` already stores variation metadata.
- **PyInstaller packaging**: None required; uses existing `httpx` dependency and Python stdlib (`json`, `re`, `datetime`).

## Risks / Trade-offs

- [Very long single track or database names exceeding inline budget] -> Truncate individual display labels defensively to `DISCORD_EMBED_MAX_LABEL_CHARS` and always fit at least one entry in the Embed while attaching the full `.md` report.
- [Batch cancellation while a completed candidate's webhook retry is sleeping] -> `finally` awaits already-scheduled `webhook_tasks` so completed candidates do not lose notifications; `DISCORD_DEFAULT_TIMEOUT_SEC` and bounded retries cap teardown time, consistent with existing `MatcherWorker` teardown behavior.
- [Breaking change to internal `send_match_alert` / `build_match_embed` test signatures] -> Update `tests/unit/test_discord_webhook.py` and `tests/unit/test_matcher_worker.py` in lockstep during TDD slices; no other modules reference them.
