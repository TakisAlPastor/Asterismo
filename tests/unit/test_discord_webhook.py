"""Unit tests for DiscordWebhookService."""
from __future__ import annotations

import asyncio
from dataclasses import FrozenInstanceError
import json
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from src.core.config.constants import (
    DISCORD_EMBED_COLOR_HIGH_CONFIDENCE,
    DISCORD_EMBED_COLOR_MEDIUM_CONFIDENCE,
    DISCORD_MAX_RETRIES,
    REDACTED_SECRET_PLACEHOLDER,
)
from src.core.config.models import ScanMatchRecord
from src.core.notifications import DiscordScanSummaryPayload
from src.core.notifications.discord_webhook import (
    DiscordWebhookService,
    redact_webhook_url,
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
    """Verify rich embed construction with named fields and high-confidence color."""
    service = DiscordWebhookService(
        webhook_url="https://discord.com/api/webhooks/123/abc"
    )
    embed_payload = service.build_match_embed(
        "test_candidate.mp3", sample_match, variation_label="Speed Drift (+4.17%)"
    )

    assert "embeds" in embed_payload
    embed = embed_payload["embeds"][0]
    assert embed["color"] == DISCORD_EMBED_COLOR_HIGH_CONFIDENCE
    fields_by_name = {f["name"]: f["value"] for f in embed["fields"]}
    assert "Mystery Track 1984" in fields_by_name["Matched Song"]
    assert fields_by_name["Engine"] == "AUDFPRINT"
    assert fields_by_name["Confidence / Hashes"] == "88% (22 hashes)"
    assert fields_by_name["Scan Variation"] == "Speed Drift (+4.17%)"
    assert "Time Offset" in fields_by_name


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
    """Verify handling of HTTP 429 with retry_after without real sleeps."""
    async def _run() -> None:
        mock_client = AsyncMock(spec=httpx.AsyncClient)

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

        with patch(
            "src.core.notifications.discord_webhook.asyncio.sleep",
            new_callable=AsyncMock,
        ) as mock_sleep:
            success = await service.send_match_alert("song.mp3", sample_match)

        assert success is True
        assert mock_client.post.call_count == 2
        mock_sleep.assert_awaited()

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
    """Verify synchronous wrapper executes HTTP test notification end-to-end."""
    mock_client = MagicMock(spec=httpx.AsyncClient)
    mock_client.is_closed = False
    resp_ok = MagicMock(spec=httpx.Response)
    resp_ok.status_code = 204
    resp_ok.is_error = False
    mock_client.post = AsyncMock(return_value=resp_ok)
    mock_client.aclose = AsyncMock()

    with patch(
        "src.core.notifications.discord_webhook.httpx.AsyncClient",
        return_value=mock_client,
    ):
        service = DiscordWebhookService(
            webhook_url="https://discord.com/api/webhooks/123/token"
        )
        ok, msg = service.send_test_notification_sync()

    assert ok is True
    assert "successfully" in msg
    mock_client.post.assert_awaited_once()
    mock_client.aclose.assert_awaited_once()


def test_concurrent_send_match_alert_serialized_pacing(
    sample_match: ScanMatchRecord,
) -> None:
    """Verify concurrent send_match_alert calls serialize without overlapping posts."""
    in_flight = 0
    max_concurrent = 0
    real_sleep = asyncio.sleep

    async def _fake_post(*args, **kwargs):
        nonlocal in_flight, max_concurrent
        in_flight += 1
        max_concurrent = max(max_concurrent, in_flight)
        await real_sleep(0)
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

        with patch(
            "src.core.notifications.discord_webhook.asyncio.sleep",
            new_callable=AsyncMock,
        ):
            results = await asyncio.gather(
                service.send_match_alert("track1.mp3", sample_match),
                service.send_match_alert("track2.mp3", sample_match),
            )

        assert results == [True, True]
        assert mock_client.post.call_count == 2
        assert max_concurrent == 1

    asyncio.run(_run())


def test_send_match_alert_network_and_rate_limit_retry_exhaustion(
    sample_match: ScanMatchRecord,
) -> None:
    """Verify RequestError and header-only 429 retry exhaustion return False after DISCORD_MAX_RETRIES."""
    async def _run() -> None:
        mock_client_net = MagicMock(spec=httpx.AsyncClient)
        mock_client_net.is_closed = False
        mock_client_net.post = AsyncMock(
            side_effect=httpx.ConnectError("connection refused")
        )

        service_net = DiscordWebhookService(
            webhook_url="https://discord.com/api/webhooks/123/token",
            client=mock_client_net,
        )
        with patch(
            "src.core.notifications.discord_webhook.asyncio.sleep",
            new_callable=AsyncMock,
        ):
            ok_net = await service_net.send_match_alert("clip.mp3", sample_match)
        assert ok_net is False
        assert mock_client_net.post.call_count == DISCORD_MAX_RETRIES

        resp_429 = MagicMock(spec=httpx.Response)
        resp_429.status_code = 429
        resp_429.json.side_effect = ValueError("not json")
        resp_429.headers = {"Retry-After": "1.5"}

        mock_client_429 = MagicMock(spec=httpx.AsyncClient)
        mock_client_429.is_closed = False
        mock_client_429.post = AsyncMock(return_value=resp_429)

        service_429 = DiscordWebhookService(
            webhook_url="https://discord.com/api/webhooks/123/token",
            client=mock_client_429,
        )
        with patch(
            "src.core.notifications.discord_webhook.asyncio.sleep",
            new_callable=AsyncMock,
        ):
            ok_429 = await service_429.send_match_alert("clip.mp3", sample_match)
        assert ok_429 is False
        assert mock_client_429.post.call_count == DISCORD_MAX_RETRIES

    asyncio.run(_run())


def test_build_match_embed_medium_confidence_and_zero_offset() -> None:
    """Verify medium confidence embed color and omission of Time Offset when offset_seconds is zero."""
    service = DiscordWebhookService(
        webhook_url="https://discord.com/api/webhooks/123/abc"
    )
    medium_match = ScanMatchRecord(
        candidate_id=2,
        matched_track="Low Confidence Candidate",
        matched_database="Shazam",
        engine="shazam",
        aligned_hashes=0,
        offset_seconds=0.0,
        confidence=0.65,
    )

    payload = service.build_match_embed("sample.wav", medium_match)
    embed = payload["embeds"][0]
    assert embed["color"] == DISCORD_EMBED_COLOR_MEDIUM_CONFIDENCE
    fields_by_name = {f["name"]: f["value"] for f in embed["fields"]}
    assert "Time Offset" not in fields_by_name
    assert fields_by_name["Confidence / Hashes"] == "65%"


def test_redact_webhook_url_handles_exact_and_discord_patterns() -> None:
    """Verify redact_webhook_url scrubs exact URLs and Discord webhook URL regex patterns."""
    secret_url = "https://discord.com/api/webhooks/123456789/super_secret_token_xyz"
    legacy_url = "https://discordapp.com/api/webhooks/987654321/legacy_secret_abc?wait=true"
    subdomain_url = "https://canary.discord.com/api/webhooks/555/canary_token_999"
    custom_proxy_url = "https://relay.example.internal/hooks/opaque_secret_42"

    # Exact custom URL match (non-Discord host)
    redacted_custom = redact_webhook_url(
        f"POST failed for '{custom_proxy_url}': connection reset",
        webhook_url=f"  {custom_proxy_url}  ",
    )
    assert custom_proxy_url not in redacted_custom
    assert "opaque_secret_42" not in redacted_custom
    assert REDACTED_SECRET_PLACEHOLDER in redacted_custom

    # Discord & discordapp & subdomain regex matches without passing webhook_url
    raw_multi = (
        f"Primary {secret_url}, legacy ({legacy_url}), canary '{subdomain_url}'"
    )
    redacted_multi = redact_webhook_url(raw_multi)
    for leaked in (
        "super_secret_token_xyz",
        "legacy_secret_abc",
        "canary_token_999",
        "discord.com/api/webhooks",
        "discordapp.com/api/webhooks",
    ):
        assert leaked not in redacted_multi
    assert redacted_multi.count(REDACTED_SECRET_PLACEHOLDER) == 3

    # Safe text without secrets remains unchanged
    plain = "Temporary DNS resolution failure"
    assert redact_webhook_url(plain, webhook_url=secret_url) == plain
    assert redact_webhook_url("", webhook_url=secret_url) == ""


def test_send_test_notification_redacts_url_in_request_error() -> None:
    """Verify httpx.RequestError messages embedding the webhook URL are redacted."""
    secret_url = "https://discord.com/api/webhooks/111222/secret_req_token"
    custom_url = "https://hooks.internal.local/notify/private_key_777"

    async def _run() -> None:
        for target_url, secret_fragment in (
            (secret_url, "secret_req_token"),
            (custom_url, "private_key_777"),
        ):
            mock_client = MagicMock(spec=httpx.AsyncClient)
            mock_client.is_closed = False
            mock_client.post = AsyncMock(
                side_effect=httpx.ConnectError(
                    f"Connection failed for URL '{target_url}' (timeout)"
                )
            )

            service = DiscordWebhookService(
                webhook_url=target_url,
                client=mock_client,
            )
            with patch(
                "src.core.notifications.discord_webhook.asyncio.sleep",
                new_callable=AsyncMock,
            ):
                ok, err_msg = await service.send_test_notification()

            assert ok is False
            assert target_url not in err_msg
            assert secret_fragment not in err_msg
            assert REDACTED_SECRET_PLACEHOLDER in err_msg

    asyncio.run(_run())


def test_send_test_notification_redacts_url_in_http_error_response() -> None:
    """Verify HTTP 4xx/5xx response bodies echoing a webhook URL are redacted."""
    secret_url = "https://discord.com/api/webhooks/333444/secret_http_token"
    echoed_legacy = "https://discordapp.com/api/webhooks/333444/other_secret_token"

    async def _run() -> None:
        mock_client = MagicMock(spec=httpx.AsyncClient)
        mock_client.is_closed = False
        resp_500 = MagicMock(spec=httpx.Response)
        resp_500.status_code = 502
        resp_500.is_error = True
        resp_500.text = (
            f"Bad Gateway forwarding {secret_url} (fallback {echoed_legacy})"
        )
        mock_client.post = AsyncMock(return_value=resp_500)

        service = DiscordWebhookService(
            webhook_url=secret_url,
            client=mock_client,
        )

        ok, err_msg = await service.send_test_notification()
        assert ok is False
        assert "502" in err_msg
        assert secret_url not in err_msg
        assert "secret_http_token" not in err_msg
        assert "other_secret_token" not in err_msg
        assert REDACTED_SECRET_PLACEHOLDER in err_msg

    asyncio.run(_run())


def test_send_test_notification_uses_unified_asterismo_footer() -> None:
    """Verify test webhook embed footer uses 'Asterismo' without 'Lost Media Suite'."""
    async def _run() -> None:
        mock_client = AsyncMock(spec=httpx.AsyncClient)
        resp_ok = MagicMock(spec=httpx.Response)
        resp_ok.status_code = 204
        resp_ok.is_error = False
        mock_client.post.return_value = resp_ok

        service = DiscordWebhookService(
            webhook_url="https://discord.com/api/webhooks/123/token",
            client=mock_client,
        )

        ok, _ = await service.send_test_notification()
        assert ok is True
        sent_payload = mock_client.post.call_args.kwargs["json"]
        footer_text = sent_payload["embeds"][0]["footer"]["text"]
        assert footer_text == "Asterismo"
        assert "Lost Media Suite" not in footer_text

    asyncio.run(_run())


def test_discord_scan_summary_payload_contract_is_frozen() -> None:
    """Verify DiscordScanSummaryPayload exposes expected fields and is immutable."""
    payload = DiscordScanSummaryPayload(
        embed_payload={"embeds": [{"title": "Audio Scan Matches: clip.mp3"}]},
        attachment_filename="clip_matches.md",
        attachment_bytes=b"# Matches\n",
        total_matches=12,
        unique_groups=11,
        embed_truncated=True,
        attachment_truncated=False,
    )

    assert payload.embed_payload["embeds"][0]["title"] == "Audio Scan Matches: clip.mp3"
    assert payload.attachment_filename == "clip_matches.md"
    assert payload.attachment_bytes == b"# Matches\n"
    assert payload.total_matches == 12
    assert payload.unique_groups == 11
    assert payload.embed_truncated is True
    assert payload.attachment_truncated is False

    with pytest.raises(FrozenInstanceError):
        payload.embed_truncated = False  # type: ignore[misc]
