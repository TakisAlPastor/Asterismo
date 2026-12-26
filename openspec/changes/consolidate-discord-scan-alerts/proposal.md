# Proposal

## Why

Asterismo currently dispatches one Discord webhook message per individual match as each engine or Long Scan variation finishes. On multi-database or Long Scans, this floods Discord channels, triggers HTTP 429 rate limits, and can attach stale variation labels on single-candidate Long Scans. Consolidating alerts into a single hybrid summary per completed audio candidate keeps notifications readable, complete, and resilient to Discord payload limits.

## What Changes

- Dispatch at most one consolidated Discord webhook message per completed scanned audio candidate across single-candidate, multi-candidate batch, and legacy local scan paths.
- Remain silent for candidates with zero matches and omit partial summaries when a candidate is cancelled mid-scan (while allowing previously completed batch candidates to finish delivering their summaries).
- Introduce an automatic hybrid presentation: send a summary Embed showing scan metadata and up to 10 unique `(clean_track, engine, matched_database)` match groups ranked by `(confidence DESC, aligned_hashes DESC)`, and automatically attach a full Markdown (`.md`) report of all ungrouped raw hits via `multipart/form-data` only when unique groups exceed 10 or the Embed description reaches its safe character budget.
- Read variation provenance from persisted match metadata (`details_json["variation"]`), strip local directory paths from candidate and track names across Windows/Linux/macOS, and standardize the Discord embed footer brand to `"Asterismo"` (removing `"Lost Media Suite"`) in both scan summaries and test notifications.
- Replace legacy per-match `build_match_embed` and `send_match_alert` dispatch with consolidated scan-summary APIs.

## Capabilities

### New Capabilities
- `discord-scan-notifications`: Consolidated per-candidate Discord webhook scan summaries with automatic hybrid Markdown attachments, match ranking and deduplication, variation provenance, cross-platform path sanitization, secret redaction, and cancellation semantics.

### Modified Capabilities
<!-- None: settings-inline-feedback covers Settings UI webhook testing only and its requirements do not change. -->

## Non-Goals

- No new Settings UI toggles, format selectors, or SQLite schema migrations.
- No global single-message digest combining multiple audio candidates from a batch.
- No changes to on-disk `ReportExporterService` exports or real-time UI `match_detected` signals and log streaming.

## Key Risks

- **Discord payload and attachment limits**: Oversized embed descriptions (>4,096 chars) or attachments (>10 MiB) can trigger HTTP 400/413 rejections; mitigated via explicit character and byte budgets with safe truncation.
- **Multipart delivery reliability and secret exposure**: Adding `multipart/form-data` uploads must preserve serialized pacing, HTTP 429 backoff retries, and webhook URL/token redaction on all failure paths.
- **Batch cancellation races**: Cancelling mid-batch must never emit partial summaries for an interrupted candidate while preserving delivery for already-completed candidates.

## Impact

- `src/core/config/constants.py`
- `src/core/notifications/discord_webhook.py` and `src/core/notifications/__init__.py`
- `src/ui/workers/matcher_worker.py`
- `tests/unit/test_discord_webhook.py` and `tests/unit/test_matcher_worker.py`
