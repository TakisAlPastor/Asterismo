"""Discord webhook client for real-time acoustic match alerts and testing."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import re
import time
from typing import Any, Mapping

import httpx

from src.core.config.constants import (
    DISCORD_DEFAULT_TIMEOUT_SEC,
    DISCORD_EMBED_COLOR_HIGH_CONFIDENCE,
    DISCORD_EMBED_COLOR_MEDIUM_CONFIDENCE,
    DISCORD_EMBED_COLOR_TEST,
    DISCORD_EMBED_FOOTER_BRAND,
    DISCORD_MAX_RETRIES,
    DISCORD_MAX_RETRY_AFTER_SEC,
    DISCORD_MIN_DISPATCH_INTERVAL_SEC,
    REDACTED_SECRET_PLACEHOLDER,
)
from src.core.config.models import ScanMatchRecord

logger = logging.getLogger(__name__)

_DISCORD_WEBHOOK_URL_PATTERN = re.compile(
    r"https?://[^\s'\"<>)}\]]*discord(?:app)?\.com/api/webhooks/[^\s'\"<>)}\]]+",
    re.IGNORECASE,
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
    ) -> httpx.Response:
        """Post JSON payload to Discord webhook endpoint with exponential backoff on HTTP 429."""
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
                        resp = await client.post(url, json=payload)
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

    def build_match_embed(
        self,
        candidate_name: str,
        match: ScanMatchRecord,
        variation_label: str = "Raw Audio",
    ) -> dict[str, Any]:
        """Construct Discord rich embed dictionary for an acoustic match hit."""
        color = (
            DISCORD_EMBED_COLOR_HIGH_CONFIDENCE
            if match.confidence >= 0.80 or match.aligned_hashes >= 15
            else DISCORD_EMBED_COLOR_MEDIUM_CONFIDENCE
        )

        conf_str = (
            f"{int(round(match.confidence * 100))}% ({match.aligned_hashes} hashes)"
            if match.aligned_hashes > 0
            else f"{int(round(match.confidence * 100))}%"
        )

        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

        fields = [
            {"name": "Candidate Track", "value": f"`{candidate_name}`", "inline": False},
            {"name": "Matched Song",
                "value": f"**{match.matched_track}**", "inline": False},
            {"name": "Engine", "value": match.engine.upper(), "inline": True},
            {"name": "Database / Source",
                "value": match.matched_database, "inline": True},
            {"name": "Confidence / Hashes", "value": conf_str, "inline": True},
            {"name": "Scan Variation", "value": variation_label, "inline": True},
        ]

        if match.offset_seconds > 0.0:
            m, s = divmod(int(round(match.offset_seconds)), 60)
            fields.append(
                {"name": "Time Offset", "value": f"{m:02d}:{s:02d}", "inline": True})

        return {
            "embeds": [
                {
                    "title": "🎵 Audio Match Identified",
                    "color": color,
                    "fields": fields,
                    "footer": {"text": f"Asterismo Lost Media Suite • {now_iso}"},
                }
            ]
        }

    async def send_match_alert(
        self,
        candidate_name: str,
        match: ScanMatchRecord,
        variation_label: str = "Raw Audio",
    ) -> bool:
        """Asynchronously dispatch an acoustic match embed alert to Discord."""
        if not self.is_configured:
            return False

        payload = self.build_match_embed(
            candidate_name=candidate_name,
            match=match,
            variation_label=variation_label,
        )
        try:
            await self._post_with_retry(payload)
            return True
        except DiscordWebhookError as exc:
            logger.warning(
                "Failed to send Discord match alert: %s",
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
