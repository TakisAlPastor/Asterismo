"""Discord webhook client for real-time acoustic match alerts and testing."""
from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import re
import time
from typing import Any, Mapping

import httpx

from src.core.config.constants import (
    DISCORD_ATTACHMENT_MAX_BYTES,
    DISCORD_ATTACHMENT_MAX_STEM_CHARS,
    DISCORD_DEFAULT_TIMEOUT_SEC,
    DISCORD_EMBED_COLOR_HIGH_CONFIDENCE,
    DISCORD_EMBED_COLOR_MEDIUM_CONFIDENCE,
    DISCORD_EMBED_COLOR_TEST,
    DISCORD_EMBED_DESCRIPTION_MAX_CHARS,
    DISCORD_EMBED_FOOTER_BRAND,
    DISCORD_EMBED_MAX_LABEL_CHARS,
    DISCORD_EMBED_TITLE_MAX_CHARS,
    DISCORD_HIGH_CONFIDENCE_HASH_THRESHOLD,
    DISCORD_HIGH_CONFIDENCE_THRESHOLD,
    DISCORD_MAX_RETRIES,
    DISCORD_MAX_RETRY_AFTER_SEC,
    DISCORD_MIN_DISPATCH_INTERVAL_SEC,
    DISCORD_SUMMARY_MAX_INLINE_GROUPS,
    MATCH_METADATA_VARIATION_KEY,
    RAW_AUDIO_VARIATION_LABEL,
    REDACTED_SECRET_PLACEHOLDER,
    UTF8_ENCODING,
)
from src.core.config.models import ScanMatchRecord
from src.core.process.env_utils import extract_crossplatform_filename

logger = logging.getLogger(__name__)

_DISCORD_WEBHOOK_URL_PATTERN = re.compile(
    r"https?://[^\s'\"<>)}\]]*discord(?:app)?\.com/api/webhooks/[^\s'\"<>)}\]]+",
    re.IGNORECASE,
)
_NEWLINE_COLLAPSE_RE = re.compile(r"[\r\n]+")
_ILLEGAL_FILENAME_CHARS_RE = re.compile(r'[\x00-\x1f\x7f\\/:*?"<>|]+')
_COLLAPSE_UNDERSCORES_RE = re.compile(r"_+")
_FALLBACK_ATTACHMENT_STEM: str = "scan"
_ATTACHMENT_SUFFIX: str = "_matches.md"
_MARKDOWN_CONTENT_TYPE: str = "text/markdown; charset=utf-8"
_DISCORD_MARKDOWN_ESCAPE_CHARS: tuple[str, ...] = (
    "\\",
    "*",
    "_",
    "~",
    "`",
    "|",
    "[",
    "]",
    ">",
)


def redact_webhook_url(text: str, webhook_url: str = "") -> str:
    """Scrub exact webhook URLs and Discord webhook URL patterns from diagnostic text."""
    if not text:
        return ""
    sanitized = text
    cleaned_url = webhook_url.strip()
    if cleaned_url:
        sanitized = sanitized.replace(cleaned_url, REDACTED_SECRET_PLACEHOLDER)
    return _DISCORD_WEBHOOK_URL_PATTERN.sub(REDACTED_SECRET_PLACEHOLDER, sanitized)


class DiscordWebhookError(Exception):
    """Raised when Discord webhook delivery fails."""


@dataclass(frozen=True)
class DiscordScanSummaryPayload:
    """Consolidated Discord scan summary embed and optional Markdown attachment payload."""

    embed_payload: dict[str, Any]
    attachment_filename: str | None
    attachment_bytes: bytes | None
    total_matches: int
    unique_groups: int
    embed_truncated: bool
    attachment_truncated: bool


@dataclass(frozen=True)
class _RankedMatch:
    """Normalized match entry used during deterministic ranking and grouping."""

    record: ScanMatchRecord
    clean_track: str
    variation: str


@dataclass(frozen=True)
class _MatchGroup:
    """Grouped unique (track, engine, database) match entry with extra variation count."""

    top: _RankedMatch
    extra_count: int


def _extract_variation_label(details_json: str) -> str:
    """Safely extract variation label from match metadata JSON, defaulting to Raw Audio."""
    if not details_json:
        return RAW_AUDIO_VARIATION_LABEL
    try:
        parsed = json.loads(details_json)
    except (TypeError, ValueError, json.JSONDecodeError):
        return RAW_AUDIO_VARIATION_LABEL
    if not isinstance(parsed, dict):
        return RAW_AUDIO_VARIATION_LABEL
    raw_val = parsed.get(MATCH_METADATA_VARIATION_KEY)
    if not isinstance(raw_val, str) or not raw_val.strip():
        return RAW_AUDIO_VARIATION_LABEL
    return raw_val.strip()


def _collapse_newlines(text: str) -> str:
    """Collapse CR/LF sequences into single spaces for single-line rendering."""
    return _NEWLINE_COLLAPSE_RE.sub(" ", text)


def _truncate_text(text: str, max_chars: int) -> str:
    """Bound raw text to max_chars using a single ellipsis when truncated."""
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    if max_chars == 1:
        return "…"
    return f"{text[: max_chars - 1]}…"


def _escape_discord_markdown(text: str) -> str:
    """Escape Discord Markdown metacharacters backslash-first."""
    escaped = text
    for ch in _DISCORD_MARKDOWN_ESCAPE_CHARS:
        escaped = escaped.replace(ch, f"\\{ch}")
    return escaped


def _format_embed_label(text: str, max_chars: int = DISCORD_EMBED_MAX_LABEL_CHARS) -> str:
    """Collapse newlines, truncate raw text before escaping, then escape Discord Markdown."""
    return _escape_discord_markdown(_truncate_text(_collapse_newlines(text), max_chars))


def _format_offset_mmss(offset_seconds: float) -> str:
    """Format positive match offset in seconds as MM:SS."""
    minutes, seconds = divmod(int(round(offset_seconds)), 60)
    return f"{minutes:02d}:{seconds:02d}"


def _sanitize_markdown_cell(text: str) -> str:
    """Collapse newlines and escape pipe characters for Markdown table cells."""
    return _collapse_newlines(text).replace("|", r"\|")


def _sanitize_attachment_filename(clean_candidate: str) -> str:
    """Derive a cross-platform safe '<stem>_matches.md' filename from a candidate name."""
    raw_stem = Path(clean_candidate).stem if clean_candidate else ""
    cleaned = _ILLEGAL_FILENAME_CHARS_RE.sub("_", raw_stem)
    cleaned = _COLLAPSE_UNDERSCORES_RE.sub("_", cleaned)
    cleaned = cleaned.strip(" ._")
    if len(cleaned) > DISCORD_ATTACHMENT_MAX_STEM_CHARS:
        cleaned = cleaned[:DISCORD_ATTACHMENT_MAX_STEM_CHARS].strip(" ._")
    if not cleaned:
        return f"{_FALLBACK_ATTACHMENT_STEM}{_ATTACHMENT_SUFFIX}"
    return f"{cleaned}{_ATTACHMENT_SUFFIX}"


class DiscordWebhookService:
    """Service dispatching rate-limited notifications and match embeds to Discord."""

    def __init__(
        self,
        webhook_url: str = "",
        client: httpx.AsyncClient | None = None,
        timeout: float = DISCORD_DEFAULT_TIMEOUT_SEC,
    ) -> None:
        self._webhook_url = webhook_url.strip()
        self._client = client
        self._timeout = timeout
        self._last_dispatch_time: float = 0.0
        self._dispatch_lock: asyncio.Lock | None = None
        self._dispatch_lock_loop: asyncio.AbstractEventLoop | None = None

    def _get_dispatch_lock(self) -> asyncio.Lock:
        """Return an asyncio.Lock bound to the active running event loop."""
        loop = asyncio.get_running_loop()
        if self._dispatch_lock is None or self._dispatch_lock_loop is not loop:
            self._dispatch_lock = asyncio.Lock()
            self._dispatch_lock_loop = loop
        return self._dispatch_lock

    @property
    def webhook_url(self) -> str:
        """Configured webhook URL."""
        return self._webhook_url

    @webhook_url.setter
    def webhook_url(self, new_url: str) -> None:
        """Update configured webhook URL."""
        self._webhook_url = new_url.strip()

    @property
    def is_configured(self) -> bool:
        """Check if a webhook URL is configured."""
        return bool(self._webhook_url)

    async def _get_client(self) -> httpx.AsyncClient:
        """Return injected client or instantiate an internal client."""
        if self._client is not None:
            is_closed = getattr(self._client, "is_closed", False)
            if is_closed is not True:
                return self._client
        return httpx.AsyncClient(timeout=self._timeout)

    async def _throttle_pacing(self) -> None:
        """Enforce minimum spacing between webhook transmissions."""
        elapsed = time.monotonic() - self._last_dispatch_time
        if elapsed < DISCORD_MIN_DISPATCH_INTERVAL_SEC:
            await asyncio.sleep(DISCORD_MIN_DISPATCH_INTERVAL_SEC - elapsed)

    async def _post_with_retry(
        self,
        payload: Mapping[str, Any],
        target_url: str | None = None,
        attachment: tuple[str, bytes, str] | None = None,
    ) -> httpx.Response:
        """Post JSON or multipart payload to Discord webhook with backoff on HTTP 429."""
        url = (target_url or self._webhook_url).strip()
        if not url:
            raise DiscordWebhookError("No Discord webhook URL configured.")

        async with self._get_dispatch_lock():
            client = await self._get_client()
            owns_client = client is not self._client

            attempts = 0
            try:
                while attempts < DISCORD_MAX_RETRIES:
                    attempts += 1
                    await self._throttle_pacing()

                    try:
                        if attachment is None:
                            resp = await client.post(url, json=payload)
                        else:
                            resp = await client.post(
                                url,
                                data={"payload_json": json.dumps(payload)},
                                files={"files[0]": attachment},
                            )
                    except httpx.RequestError as exc:
                        if attempts >= DISCORD_MAX_RETRIES:
                            safe_error = redact_webhook_url(str(exc), url)
                            raise DiscordWebhookError(
                                f"Discord webhook network failure after {attempts} attempts: {safe_error}"
                            ) from exc
                        await asyncio.sleep(1.0 * attempts)
                        continue

                    if resp.status_code == 429:
                        # Discord rate-limit encountered
                        retry_after = 1.0
                        try:
                            retry_data = resp.json()
                            retry_after = float(
                                retry_data.get("retry_after", 1.0))
                        except (ValueError, KeyError, json.JSONDecodeError):
                            retry_header = resp.headers.get("Retry-After")
                            if retry_header:
                                try:
                                    retry_after = float(retry_header)
                                except ValueError:
                                    retry_after = 2.0

                        retry_after = min(max(retry_after, 0.5),
                                          DISCORD_MAX_RETRY_AFTER_SEC)
                        logger.warning(
                            "Discord webhook rate-limited (HTTP 429). Retrying after %.2fs...",
                            retry_after,
                        )
                        await asyncio.sleep(retry_after)
                        continue

                    if resp.is_error:
                        safe_body = redact_webhook_url(resp.text, url)
                        raise DiscordWebhookError(
                            f"Discord webhook returned error HTTP {resp.status_code}: {safe_body}"
                        )

                    self._last_dispatch_time = time.monotonic()
                    return resp

                raise DiscordWebhookError(
                    f"Discord webhook exceeded maximum retry attempts ({DISCORD_MAX_RETRIES})."
                )
            finally:
                if owns_client:
                    await client.aclose()

    def build_scan_summary(
        self,
        candidate_name: str,
        matches: Sequence[ScanMatchRecord],
        engines_queried: Sequence[str] = (),
        elapsed_seconds: float | None = None,
        *,
        max_attachment_bytes: int = DISCORD_ATTACHMENT_MAX_BYTES,
    ) -> DiscordScanSummaryPayload:
        """Build a consolidated Discord scan summary embed payload from match records."""
        if not matches:
            raise ValueError("Cannot build Discord scan summary for an empty match list.")

        ranked = sorted(
            (
                _RankedMatch(
                    record=m,
                    clean_track=extract_crossplatform_filename(m.matched_track),
                    variation=_extract_variation_label(m.details_json),
                )
                for m in matches
            ),
            key=lambda item: (
                -item.record.confidence,
                -item.record.aligned_hashes,
                item.clean_track.casefold(),
                item.record.engine.lower(),
                item.record.matched_database.casefold(),
                item.variation != RAW_AUDIO_VARIATION_LABEL,
                item.variation.casefold(),
                item.record.offset_seconds,
            ),
        )

        grouped_order: list[tuple[str, str, str]] = []
        grouped_map: dict[tuple[str, str, str], list[_RankedMatch]] = {}
        for item in ranked:
            key = (
                item.clean_track.casefold(),
                item.record.engine.lower(),
                item.record.matched_database.casefold(),
            )
            if key not in grouped_map:
                grouped_order.append(key)
                grouped_map[key] = [item]
            else:
                grouped_map[key].append(item)

        groups = [
            _MatchGroup(top=grouped_map[key][0], extra_count=len(grouped_map[key]) - 1)
            for key in grouped_order
        ]

        top_record = groups[0].top.record
        color = (
            DISCORD_EMBED_COLOR_HIGH_CONFIDENCE
            if (
                top_record.confidence >= DISCORD_HIGH_CONFIDENCE_THRESHOLD
                or top_record.aligned_hashes >= DISCORD_HIGH_CONFIDENCE_HASH_THRESHOLD
            )
            else DISCORD_EMBED_COLOR_MEDIUM_CONFIDENCE
        )

        clean_candidate = extract_crossplatform_filename(candidate_name)
        title = _truncate_text(
            _collapse_newlines(f"Audio Scan Matches: {clean_candidate}"),
            DISCORD_EMBED_TITLE_MAX_CHARS,
        )

        engine_sources = engines_queried if engines_queried else tuple(m.engine for m in matches)
        unique_engines: list[str] = []
        seen_engines: set[str] = set()
        for eng in engine_sources:
            norm = eng.strip().upper()
            if norm and norm not in seen_engines:
                seen_engines.add(norm)
                unique_engines.append(norm)

        total_matches = len(ranked)
        unique_groups = len(groups)
        matches_part = (
            f"Matches: {total_matches} ({unique_groups} unique)"
            if unique_groups < total_matches
            else f"Matches: {total_matches}"
        )
        header_parts = [matches_part]
        if unique_engines:
            header_parts.append(f"Engines: {', '.join(unique_engines)}")
        if elapsed_seconds is not None:
            header_parts.append(f"Time: {elapsed_seconds:.1f}s")
        header_line = " · ".join(header_parts)

        candidate_attachment_filename = _sanitize_attachment_filename(clean_candidate)
        attachment_notice = f"\n\n📎 Full report attached: `{candidate_attachment_filename}`"

        rendered_entries: list[str] = []
        for idx, group in enumerate(groups[:DISCORD_SUMMARY_MAX_INLINE_GROUPS], start=1):
            rec = group.top.record
            conf_pct = int(round(rec.confidence * 100))
            score_part = (
                f"{conf_pct}% ({rec.aligned_hashes} hashes)"
                if rec.aligned_hashes > 0
                else f"{conf_pct}%"
            )
            meta_parts = [
                rec.engine.upper(),
                _format_embed_label(rec.matched_database),
                score_part,
            ]
            if rec.offset_seconds > 0.0:
                meta_parts.append(f"@ {_format_offset_mmss(rec.offset_seconds)}")
            if group.top.variation != RAW_AUDIO_VARIATION_LABEL:
                meta_parts.append(_format_embed_label(group.top.variation))
            if group.extra_count > 0:
                suffix = "variation" if group.extra_count == 1 else "variations"
                meta_parts.append(f"+{group.extra_count} {suffix}")
            track_label = _format_embed_label(group.top.clean_track)
            rendered_entries.append(f"{idx}. **{track_label}** — {' · '.join(meta_parts)}")

        embed_truncated = unique_groups > DISCORD_SUMMARY_MAX_INLINE_GROUPS
        kept_entries: list[str] = []
        base_prefix = f"{header_line}\n\n"
        current_len = len(base_prefix)

        for idx, entry in enumerate(rendered_entries):
            sep_len = 1 if kept_entries else 0
            has_more_entries = (idx + 1) < len(rendered_entries)
            needs_notice_budget = embed_truncated or has_more_entries
            projected_len = (
                current_len
                + sep_len
                + len(entry)
                + (len(attachment_notice) if needs_notice_budget else 0)
            )
            if projected_len > DISCORD_EMBED_DESCRIPTION_MAX_CHARS and kept_entries:
                embed_truncated = True
                break
            kept_entries.append(entry)
            current_len += sep_len + len(entry)

        description = f"{base_prefix}{'\n'.join(kept_entries)}"
        attachment_filename: str | None = None
        attachment_bytes: bytes | None = None
        attachment_truncated = False

        if embed_truncated:
            if len(description) + len(attachment_notice) <= DISCORD_EMBED_DESCRIPTION_MAX_CHARS:
                description = f"{description}{attachment_notice}"
            attachment_filename = candidate_attachment_filename
            attachment_bytes, attachment_truncated = self._build_matches_markdown(
                clean_candidate=clean_candidate,
                ranked=ranked,
                header_line=header_line,
                max_attachment_bytes=max_attachment_bytes,
            )

        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        embed_payload = {
            "embeds": [
                {
                    "title": title,
                    "description": description,
                    "color": color,
                    "footer": {"text": f"{DISCORD_EMBED_FOOTER_BRAND} • {now_iso}"},
                }
            ]
        }

        return DiscordScanSummaryPayload(
            embed_payload=embed_payload,
            attachment_filename=attachment_filename,
            attachment_bytes=attachment_bytes,
            total_matches=total_matches,
            unique_groups=unique_groups,
            embed_truncated=embed_truncated,
            attachment_truncated=attachment_truncated,
        )

    def _build_matches_markdown(
        self,
        clean_candidate: str,
        ranked: Sequence[_RankedMatch],
        header_line: str,
        max_attachment_bytes: int,
    ) -> tuple[bytes, bool]:
        """Build UTF-8 bounded Markdown report listing all ungrouped raw hits in ranked order."""
        safe_candidate = _collapse_newlines(clean_candidate)
        header_text = (
            f"# Audio Scan Matches: {safe_candidate}\n\n"
            f"{header_line}\n\n"
            "| # | Track | Engine | Database | Confidence | Hashes | Offset | Variation |\n"
            "| --- | --- | --- | --- | --- | --- | --- | --- |\n"
        )
        chunks: list[bytes] = []
        header_bytes = header_text.encode(UTF8_ENCODING)
        current_bytes = len(header_bytes)
        chunks.append(header_bytes)

        notice_template = (
            "\n> Report truncated at size limit ({omitted} additional match(es) omitted).\n"
        )
        reserved_notice_bytes = len(
            notice_template.format(omitted=len(ranked)).encode(UTF8_ENCODING)
        )

        written_rows = 0
        attachment_truncated = False
        total_rows = len(ranked)

        for idx, item in enumerate(ranked, start=1):
            rec = item.record
            conf_pct = int(round(rec.confidence * 100))
            offset_str = _format_offset_mmss(rec.offset_seconds) if rec.offset_seconds > 0.0 else "-"
            row_text = (
                f"| {idx} | {_sanitize_markdown_cell(item.clean_track)} "
                f"| {rec.engine.upper()} "
                f"| {_sanitize_markdown_cell(rec.matched_database)} "
                f"| {conf_pct}% "
                f"| {rec.aligned_hashes} "
                f"| {offset_str} "
                f"| {_sanitize_markdown_cell(item.variation)} |\n"
            )
            row_bytes = row_text.encode(UTF8_ENCODING)
            is_last_row = idx == total_rows
            required_bytes = (
                current_bytes + len(row_bytes)
                if is_last_row
                else current_bytes + len(row_bytes) + reserved_notice_bytes
            )
            if required_bytes > max_attachment_bytes:
                attachment_truncated = True
                break
            chunks.append(row_bytes)
            current_bytes += len(row_bytes)
            written_rows += 1

        if attachment_truncated:
            omitted = total_rows - written_rows
            notice_bytes = notice_template.format(omitted=omitted).encode(UTF8_ENCODING)
            if current_bytes + len(notice_bytes) <= max_attachment_bytes:
                chunks.append(notice_bytes)

        content = b"".join(chunks)
        if len(content) > max_attachment_bytes:
            # Defensive fallback when max_attachment_bytes is smaller than the header itself
            content = content[:max_attachment_bytes].decode(UTF8_ENCODING, errors="ignore").encode(UTF8_ENCODING)
            attachment_truncated = True

        return content, attachment_truncated

    async def send_scan_summary(
        self,
        candidate_name: str,
        matches: Sequence[ScanMatchRecord],
        engines_queried: Sequence[str] = (),
        elapsed_seconds: float | None = None,
    ) -> bool:
        """Asynchronously dispatch a consolidated per-candidate scan summary to Discord."""
        if not self.is_configured or not matches:
            return False

        summary = self.build_scan_summary(
            candidate_name=candidate_name,
            matches=matches,
            engines_queried=engines_queried,
            elapsed_seconds=elapsed_seconds,
        )
        attachment: tuple[str, bytes, str] | None = None
        if summary.attachment_filename is not None and summary.attachment_bytes is not None:
            attachment = (
                summary.attachment_filename,
                summary.attachment_bytes,
                _MARKDOWN_CONTENT_TYPE,
            )

        try:
            await self._post_with_retry(summary.embed_payload, attachment=attachment)
            return True
        except DiscordWebhookError as exc:
            logger.warning(
                "Failed to send Discord scan summary: %s",
                redact_webhook_url(str(exc), self._webhook_url),
            )
            return False

    async def send_test_notification(self, custom_url: str | None = None) -> tuple[bool, str]:
        """Dispatch a test embed verifying webhook reachability."""
        target_url = (custom_url or self._webhook_url).strip()
        if not target_url:
            return False, "Discord Webhook URL is empty."

        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        payload = {
            "embeds": [
                {
                    "title": "✅ Asterismo Webhook Test",
                    "description": "Discord match alert delivery is configured and operational.",
                    "color": DISCORD_EMBED_COLOR_TEST,
                    "fields": [
                        {"name": "Status", "value": "Operational", "inline": True},
                        {"name": "Dispatched At", "value": now_iso, "inline": True},
                    ],
                    "footer": {"text": DISCORD_EMBED_FOOTER_BRAND},
                }
            ]
        }

        try:
            await self._post_with_retry(payload, target_url=target_url)
            return True, "Webhook test delivered successfully."
        except DiscordWebhookError as exc:
            return False, str(exc)

    def send_test_notification_sync(self, custom_url: str | None = None) -> tuple[bool, str]:
        """Synchronous wrapper for test notification dispatch in Qt worker threads or dialogs."""
        return asyncio.run(self.send_test_notification(custom_url=custom_url))
