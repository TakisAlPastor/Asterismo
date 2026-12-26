# Goldfish Review

## Findings

### Blocker
- None

### Major
- **M1 — Undefined empty-`matches` contract on public `DiscordWebhookService` APIs** (`design.md:49-61`, `specs/discord-scan-notifications/spec.md:10,17-20`): Direct callers invoking `send_scan_summary` or `build_scan_summary` with an empty `matches` sequence had no specified behavior, risking `IndexError` or empty embed dispatch.
- **M2 — Ambiguous `DiscordScanSummaryPayload.truncated` semantics** (`design.md:41-47`): Single `truncated: bool` field did not distinguish Embed truncation (triggering `.md` attachment) from `.md` attachment truncation at the 8 MiB ceiling.
- **M3 — 8 MiB attachment ceiling overflow risk on truncation notice** (`specs/discord-scan-notifications/spec.md:73-76`, `design.md:32,59`): Appending the truncation notice after reaching `DISCORD_ATTACHMENT_MAX_BYTES` without tracking UTF-8 encoded byte length and reserving notice bytes upfront could exceed 8 MiB.
- **M4 — Incomplete Markdown escaping and truncation-order hazards** (`design.md:31,60,95`, `specs/discord-scan-notifications/spec.md:101-104`): Escaping omitted `\` and `\r`/`\n` collapsing, did not specify `.md` row newline/pipe sanitization, and risked splitting escape sequences if truncated after escaping.
- **M5 — Public `build_matches_markdown` leaked pre-processed internal state** (`design.md:51,86`): Requiring pre-sorted `ranked_matches` and `unique_group_count` exposed internal coupling and made testing the 8 MiB cap cumbersome without an injectable byte ceiling.
- **M6 — Unused `DISCORD_EMBED_TITLE_MAX_CHARS` and unspecified header defaults** (`design.md:30,50,58`, `specs/discord-scan-notifications/spec.md:91-94`): Embed `title` format and fallback/omission rules for `engines_queried=()` and `elapsed_seconds=None` were unspecified.
- **M7 — Custom webhook URL redaction risk in `MatcherWorker._dispatch_scan_summary`** (`design.md:79`, `src/core/notifications/discord_webhook.py:34-42`, `tests/unit/test_matcher_worker.py:374`): Calling `redact_webhook_url(str(exc))` without `webhook_url=` would fail to scrub non-Discord relay URLs, while minimal test doubles may omit `.webhook_url`.

### Nit
- **N1 — Input-order-dependent tie-breaker across equal-score variations** (`design.md:56`, `specs/discord-scan-notifications/spec.md:38`): Equal-score variations of the same `(track, engine, database)` tied completely instead of deterministically preferring `Raw Audio`.
- **N2 — Duplicate brand literal constant** (`design.md:34`, `src/core/config/constants.py:6`): `APP_NAME: str = "Asterismo"` already exists and should be reused for `DISCORD_EMBED_FOOTER_BRAND`.
- **N3 — Non-dict / non-string `details_json` variation edge case** (`design.md:55`, `specs/discord-scan-notifications/spec.md:50-53`): Valid non-dict JSON or non-string/blank `variation` values needed explicit type/strip guards.
- **N4 — Inaccurate HTTP 500 retry phrasing in spec** (`specs/discord-scan-notifications/spec.md:114-117`, `src/core/notifications/discord_webhook.py:157-161`): `_post_with_retry` fails immediately on HTTP 4xx/5xx and retries only network errors and HTTP 429.
- **N5 — Batch callback `candidate_name` source** (`design.md:81`, `src/ui/workers/matcher_worker.py:396-403`): `_on_batch_candidate_completed` receives `MultiEngineCandidateResult` with `res.candidate_path` rather than `candidate.file_name`.

## Decisions & Applied Updates

All 12 findings (M1–M7 and N1–N5) were approved by the user and applied directly to `specs/discord-scan-notifications/spec.md` and `design.md`:
- **M1**: Defined `send_scan_summary(..., []) -> False` (no HTTP I/O) and `build_scan_summary(..., []) -> ValueError` in `design.md` and `spec.md`.
- **M2**: Replaced `truncated` with explicit `embed_truncated: bool` and `attachment_truncated: bool` in `design.md`.
- **M3**: Specified upfront UTF-8 byte tracking reserving `len(truncation_notice.encode("utf-8"))` inside `max_attachment_bytes` in `spec.md` and `design.md`.
- **M4**: Specified `\r`/`\n` collapsing, pre-escape truncation, backslash-first Discord Markdown escaping, and `.md` row sanitization in `spec.md` and `design.md`.
- **M5**: Made `_build_matches_markdown` private and added optional `max_attachment_bytes` to `build_scan_summary` in `design.md`.
- **M6**: Specified Embed `title` format (`Audio Scan Matches: <clean_candidate>` truncated to `DISCORD_EMBED_TITLE_MAX_CHARS`), engine derivation from `matches` when `engines_queried=()`, and omitting duration when `elapsed_seconds is None` in `design.md`.
- **M7**: Specified `redact_webhook_url(str(exc), getattr(self._webhook_service, "webhook_url", ""))` in `design.md`.
- **N1–N5**: Added deterministic `Raw Audio` tie-breaker (`design.md`), reused `APP_NAME` (`design.md`), guarded non-dict/non-string `variation` (`spec.md`, `design.md`), clarified immediate HTTP 4xx/5xx failure vs bounded network/429 retries (`spec.md`), and specified passing `str(res.candidate_path)` in `_on_batch_candidate_completed` (`design.md`).
