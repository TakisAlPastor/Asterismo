"""Unit tests for DiscordWebhookService."""
from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch
import httpx
import pytest

from src.core.config.models import ScanMatchRecord
from src.core.notifications.discord_webhook import (
    DiscordWebhookError,
    DiscordWebhookService,
)


@pytest.fixture
def sample_match() -> ScanMatchRecord:
    """Create sample ScanMatchRecord."""
    return ScanMatchRecord(
        candidate_id=1,
        matched_track="Mystery Track 1984",
        matched_database="commercials.pklz",
        engine="audfprint",
        aligned_hashes=22,
        raw_hashes=55,
        offset_seconds=12.5,
        confidence=0.88,
        details_json=json.dumps({"source": "wzs"}),
        matched_at="2026-11-01 12:00:00",
        id=10,
    )


def test_discord_webhook_not_configured(sample_match: ScanMatchRecord) -> None:
    """Verify that unconfigured service silently returns False without raising exceptions."""
    async def _run() -> None:
        service = DiscordWebhookService(webhook_url="")
        assert not service.is_configured

        result = await service.send_match_alert("clip.mp3", sample_match)
        assert result is False

        success, msg = await service.send_test_notification()
        assert success is False
        assert "empty" in msg.lower()

    asyncio.run(_run())


def test_build_match_embed(sample_match: ScanMatchRecord) -> None:
    """Verify rich embed construction with appropriate fields and high-confidence color."""
    service = DiscordWebhookService(
        webhook_url="https://discord.com/api/webhooks/123/abc")
    embed_payload = service.build_match_embed(
        "test_candidate.mp3", sample_match, variation_label="Speed Drift (+4.17%)")

    assert "embeds" in embed_payload
    embed = embed_payload["embeds"][0]
    assert embed["color"] == 0x10B981  # High confidence green
    assert "Mystery Track 1984" in embed["fields"][1]["value"]
    assert "AUDFPRINT" == embed["fields"][2]["value"]
    assert "88% (22 hashes)" in embed["fields"][4]["value"]
    assert "Speed Drift (+4.17%)" in embed["fields"][5]["value"]


def test_send_match_alert_success(sample_match: ScanMatchRecord) -> None:
    """Verify successful dispatch of match embed via AsyncClient."""
    async def _run() -> None:
        mock_client = AsyncMock(spec=httpx.AsyncClient)
        mock_resp = MagicMock(spec=httpx.Response)
        mock_resp.status_code = 204
        mock_resp.is_error = False
        mock_client.post.return_value = mock_resp

        service = DiscordWebhookService(
            webhook_url="https://discord.com/api/webhooks/123/token",
            client=mock_client,
        )

        success = await service.send_match_alert("song.mp3", sample_match)
        assert success is True
        assert mock_client.post.call_count == 1
        call_args = mock_client.post.call_args
        assert call_args[0][0] == "https://discord.com/api/webhooks/123/token"
        assert "embeds" in call_args[1]["json"]

    asyncio.run(_run())


def test_send_match_alert_rate_limit_retry(sample_match: ScanMatchRecord) -> None:
    """Verify handling of HTTP 429 with retry_after header."""
    async def _run() -> None:
        mock_client = AsyncMock(spec=httpx.AsyncClient)

        # First call: 429 with retry_after 0.1s; Second call: 204 success
        resp_429 = MagicMock(spec=httpx.Response)
        resp_429.status_code = 429
        resp_429.is_error = False
        resp_429.json.return_value = {"retry_after": 0.05}
        resp_429.headers = {"Retry-After": "0.05"}

        resp_200 = MagicMock(spec=httpx.Response)
        resp_200.status_code = 200
        resp_200.is_error = False

        mock_client.post.side_effect = [resp_429, resp_200]

        service = DiscordWebhookService(
            webhook_url="https://discord.com/api/webhooks/123/token",
            client=mock_client,
        )

        success = await service.send_match_alert("song.mp3", sample_match)
        assert success is True
        assert mock_client.post.call_count == 2

    asyncio.run(_run())


def test_send_test_notification_success_and_failure() -> None:
    """Verify test notification dispatch and error reporting."""
    async def _run() -> None:
        mock_client = AsyncMock(spec=httpx.AsyncClient)
        resp_success = MagicMock(spec=httpx.Response)
        resp_success.status_code = 204
        resp_success.is_error = False
        mock_client.post.return_value = resp_success

        service = DiscordWebhookService(
            webhook_url="https://discord.com/api/webhooks/123/token",
            client=mock_client,
        )

        ok, msg = await service.send_test_notification()
        assert ok is True
        assert "successfully" in msg

        # Simulate HTTP 404
        resp_404 = MagicMock(spec=httpx.Response)
        resp_404.status_code = 404
        resp_404.is_error = True
        resp_404.text = "Unknown Webhook"
        mock_client.post.return_value = resp_404

        ok, err_msg = await service.send_test_notification()
        assert ok is False
        assert "404" in err_msg

    asyncio.run(_run())


def test_send_test_notification_sync() -> None:
    """Verify synchronous test notification wrapper."""
    service = DiscordWebhookService(webhook_url="")
    ok, msg = service.send_test_notification_sync()
    assert ok is False
    assert "empty" in msg


def test_concurrent_send_match_alert_serialized_pacing(sample_match: ScanMatchRecord) -> None:
    """Verify concurrent send_match_alert calls serialize without overlapping posts."""
    in_flight = 0
    max_concurrent = 0

    async def _fake_post(*args, **kwargs):
        nonlocal in_flight, max_concurrent
        in_flight += 1
        max_concurrent = max(max_concurrent, in_flight)
        await asyncio.sleep(0.01)
        in_flight -= 1
        resp = MagicMock(spec=httpx.Response)
        resp.status_code = 204
        resp.is_error = False
        return resp

    async def _run() -> None:
        mock_client = MagicMock(spec=httpx.AsyncClient)
        mock_client.is_closed = False
        mock_client.post = AsyncMock(side_effect=_fake_post)

        service = DiscordWebhookService(
            webhook_url="https://discord.com/api/webhooks/123/token",
            client=mock_client,
        )

        results = await asyncio.gather(
            service.send_match_alert("track1.mp3", sample_match),
            service.send_match_alert("track2.mp3", sample_match),
        )
        assert results == [True, True]
        assert mock_client.post.call_count == 2
        assert max_concurrent == 1

    asyncio.run(_run())
