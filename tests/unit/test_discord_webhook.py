"""Unit tests for DiscordWebhookService."""
from __future__ import annotations

import asyncio
from dataclasses import FrozenInstanceError
import json
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from src.core.config.constants import (
    DISCORD_ATTACHMENT_MAX_STEM_CHARS,
    DISCORD_EMBED_COLOR_HIGH_CONFIDENCE,
    DISCORD_EMBED_COLOR_MEDIUM_CONFIDENCE,
    DISCORD_EMBED_DESCRIPTION_MAX_CHARS,
    DISCORD_EMBED_MAX_LABEL_CHARS,
    DISCORD_EMBED_TITLE_MAX_CHARS,
    DISCORD_MAX_RETRIES,
    DISCORD_SUMMARY_MAX_INLINE_GROUPS,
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


def test_discord_webhook_not_configured_or_empty_matches(sample_match: ScanMatchRecord) -> None:
    """Verify unconfigured service or empty match list returns False with zero HTTP calls."""
    async def _run() -> None:
        mock_client = AsyncMock(spec=httpx.AsyncClient)
        service = DiscordWebhookService(webhook_url="", client=mock_client)
        assert not service.is_configured

        result = await service.send_scan_summary("clip.mp3", [sample_match])
        assert result is False
        mock_client.post.assert_not_called()

        success, msg = await service.send_test_notification()
        assert success is False
        assert "empty" in msg.lower()

        configured = DiscordWebhookService(
            webhook_url="https://discord.com/api/webhooks/123/token",
            client=mock_client,
        )
        empty_result = await configured.send_scan_summary("clip.mp3", [])
        assert empty_result is False
        mock_client.post.assert_not_called()

    asyncio.run(_run())


def test_send_scan_summary_json_post_without_attachment(sample_match: ScanMatchRecord) -> None:
    """Verify send_scan_summary sends a JSON POST when no Markdown attachment is needed."""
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

        success = await service.send_scan_summary(
            "song.mp3",
            [sample_match],
            engines_queried=("audfprint",),
            elapsed_seconds=1.2,
        )
        assert success is True
        assert mock_client.post.call_count == 1
        call_args = mock_client.post.call_args
        assert call_args[0][0] == "https://discord.com/api/webhooks/123/token"
        assert "embeds" in call_args.kwargs["json"]
        assert "files" not in call_args.kwargs
        assert "data" not in call_args.kwargs

    asyncio.run(_run())


def test_send_scan_summary_multipart_post_with_attachment() -> None:
    """Verify send_scan_summary sends multipart/form-data (payload_json + files[0]) when attached."""
    async def _run() -> None:
        mock_client = AsyncMock(spec=httpx.AsyncClient)
        mock_resp = MagicMock(spec=httpx.Response)
        mock_resp.status_code = 200
        mock_resp.is_error = False
        mock_client.post.return_value = mock_resp

        service = DiscordWebhookService(
            webhook_url="https://discord.com/api/webhooks/123/token",
            client=mock_client,
        )

        matches = _make_group_matches(12)
        success = await service.send_scan_summary(
            r"C:\Audio\mystery.mp3",
            matches,
            engines_queried=("audfprint",),
            elapsed_seconds=3.4,
        )
        assert success is True
        assert mock_client.post.call_count == 1
        call_args = mock_client.post.call_args
        assert call_args[0][0] == "https://discord.com/api/webhooks/123/token"
        assert "json" not in call_args.kwargs
        payload_data = json.loads(call_args.kwargs["data"]["payload_json"])
        assert "embeds" in payload_data
        file_tuple = call_args.kwargs["files"]["files[0]"]
        filename, content_bytes, content_type = file_tuple
        assert filename == "mystery_matches.md"
        assert content_type == "text/markdown; charset=utf-8"
        assert b"Track 12.mp3" in content_bytes

    asyncio.run(_run())


def test_send_scan_summary_multipart_rate_limit_retry() -> None:
    """Verify HTTP 429 retry_after backoff retries multipart posts with payload and attachment."""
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

        matches = _make_group_matches(11)
        with patch(
            "src.core.notifications.discord_webhook.asyncio.sleep",
            new_callable=AsyncMock,
        ) as mock_sleep:
            success = await service.send_scan_summary("song.mp3", matches)

        assert success is True
        assert mock_client.post.call_count == 2
        for call in mock_client.post.call_args_list:
            assert "payload_json" in call.kwargs["data"]
            assert "files[0]" in call.kwargs["files"]
        mock_sleep.assert_awaited()

    asyncio.run(_run())


def test_send_scan_summary_http_error_fails_immediately_with_redacted_urls(
    sample_match: ScanMatchRecord,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify HTTP 4xx/5xx fails immediately without retries and scrubs Discord/custom URLs."""
    async def _run() -> None:
        for target_url, secret_fragment in (
            ("https://discord.com/api/webhooks/999/secret_discord_tok", "secret_discord_tok"),
            ("https://relay.internal/hooks/custom_relay_secret_88", "custom_relay_secret_88"),
        ):
            caplog.clear()
            mock_client = AsyncMock(spec=httpx.AsyncClient)
            resp_500 = MagicMock(spec=httpx.Response)
            resp_500.status_code = 500
            resp_500.is_error = True
            resp_500.text = f"Upstream error for {target_url}"
            mock_client.post.return_value = resp_500

            service = DiscordWebhookService(
                webhook_url=target_url,
                client=mock_client,
            )

            with caplog.at_level("WARNING"):
                ok = await service.send_scan_summary("clip.mp3", [sample_match])

            assert ok is False
            assert mock_client.post.call_count == 1
            assert target_url not in caplog.text
            assert secret_fragment not in caplog.text
            assert REDACTED_SECRET_PLACEHOLDER in caplog.text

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


def test_concurrent_send_scan_summary_serialized_pacing(
    sample_match: ScanMatchRecord,
) -> None:
    """Verify concurrent send_scan_summary calls serialize without overlapping posts."""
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
                service.send_scan_summary("track1.mp3", [sample_match]),
                service.send_scan_summary("track2.mp3", [sample_match]),
            )

        assert results == [True, True]
        assert mock_client.post.call_count == 2
        assert max_concurrent == 1

    asyncio.run(_run())


def test_send_scan_summary_network_and_rate_limit_retry_exhaustion(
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
            ok_net = await service_net.send_scan_summary("clip.mp3", [sample_match])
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
            ok_429 = await service_429.send_scan_summary("clip.mp3", [sample_match])
        assert ok_429 is False
        assert mock_client_429.post.call_count == DISCORD_MAX_RETRIES

    asyncio.run(_run())


def test_legacy_per_match_api_removed() -> None:
    """Verify deprecated per-match build_match_embed and send_match_alert are removed."""
    assert not hasattr(DiscordWebhookService, "build_match_embed")
    assert not hasattr(DiscordWebhookService, "send_match_alert")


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


def test_build_scan_summary_raises_on_empty_matches() -> None:
    """Verify build_scan_summary rejects empty match sequences with ValueError."""
    service = DiscordWebhookService(
        webhook_url="https://discord.com/api/webhooks/123/token"
    )
    with pytest.raises(ValueError, match="empty"):
        service.build_scan_summary("clip.mp3", [])


def test_build_scan_summary_ranks_by_confidence_hashes_and_raw_audio_tiebreaker() -> None:
    """Verify ranking by (confidence DESC, aligned_hashes DESC) and Raw Audio tie-breaking."""
    service = DiscordWebhookService(
        webhook_url="https://discord.com/api/webhooks/123/token"
    )
    matches = [
        ScanMatchRecord(
            candidate_id=1,
            matched_track="Local Track B",
            matched_database="archive.pklz",
            engine="audfprint",
            aligned_hashes=22,
            confidence=0.88,
            details_json=json.dumps({"variation": "Raw Audio"}),
        ),
        ScanMatchRecord(
            candidate_id=1,
            matched_track="Cloud Track A",
            matched_database="Shazam",
            engine="shazam",
            aligned_hashes=0,
            confidence=0.98,
            details_json="{}",
        ),
        ScanMatchRecord(
            candidate_id=1,
            matched_track="Local Track C",
            matched_database="archive.pklz",
            engine="audfprint",
            aligned_hashes=26,
            confidence=0.88,
            details_json=json.dumps({"variation": "+0.5 st"}),
        ),
        # Equal score to Local Track C, listed second, but Raw Audio must win deterministically
        ScanMatchRecord(
            candidate_id=1,
            matched_track="Local Track C",
            matched_database="archive.pklz",
            engine="audfprint",
            aligned_hashes=26,
            confidence=0.88,
            details_json=json.dumps({"variation": "Raw Audio"}),
        ),
    ]

    summary = service.build_scan_summary("mystery.mp3", matches)
    description = summary.embed_payload["embeds"][0]["description"]

    assert summary.total_matches == 4
    assert summary.unique_groups == 3
    pos_cloud = description.index("Cloud Track A")
    pos_local_c = description.index("Local Track C")
    pos_local_b = description.index("Local Track B")
    assert pos_cloud < pos_local_c < pos_local_b
    # Local Track C tied at 88%/26 hashes: Raw Audio won, so "+0.5 st" is not the primary label
    local_c_line = next(line for line in description.splitlines() if "Local Track C" in line)
    assert "+0.5 st" not in local_c_line
    assert "+1" in local_c_line


def test_build_scan_summary_groups_variations_and_separates_cross_engine_and_db() -> None:
    """Verify grouping collapses same (clean_track, engine, db) while keeping cross-engine/DB separate."""
    service = DiscordWebhookService(
        webhook_url="https://discord.com/api/webhooks/123/token"
    )
    matches = [
        ScanMatchRecord(
            candidate_id=1,
            matched_track=r"D:\Archive\Mystery_Track.mp3",
            matched_database="commercials.pklz",
            engine="audfprint",
            aligned_hashes=25,
            confidence=0.90,
            details_json=json.dumps({"variation": "Raw Audio"}),
        ),
        ScanMatchRecord(
            candidate_id=1,
            matched_track="/mnt/archive/mystery_track.mp3",
            matched_database="commercials.pklz",
            engine="audfprint",
            aligned_hashes=20,
            confidence=0.85,
            details_json=json.dumps({"variation": "+0.5 st"}),
        ),
        ScanMatchRecord(
            candidate_id=1,
            matched_track="Mystery_Track.mp3",
            matched_database="commercials.pklz",
            engine="audfprint",
            aligned_hashes=18,
            confidence=0.82,
            details_json=json.dumps({"variation": "-0.5 st"}),
        ),
        ScanMatchRecord(
            candidate_id=1,
            matched_track="Mystery_Track.mp3",
            matched_database="commercials.pklz",
            engine="audfprint",
            aligned_hashes=17,
            confidence=0.80,
            details_json=json.dumps({"variation": "+2%"}),
        ),
        ScanMatchRecord(
            candidate_id=1,
            matched_track="Mystery_Track.mp3",
            matched_database="radio.pklz",
            engine="audfprint",
            aligned_hashes=16,
            confidence=0.79,
            details_json="{}",
        ),
        ScanMatchRecord(
            candidate_id=1,
            matched_track="Mystery_Track.mp3",
            matched_database="Shazam",
            engine="shazam",
            aligned_hashes=0,
            confidence=0.75,
            details_json="{}",
        ),
    ]

    summary = service.build_scan_summary("clip.mp3", matches)
    description = summary.embed_payload["embeds"][0]["description"]

    assert summary.total_matches == 6
    assert summary.unique_groups == 3
    commercials_lines = [line for line in description.splitlines() if "commercials.pklz" in line]
    radio_lines = [line for line in description.splitlines() if "radio.pklz" in line]
    shazam_lines = [line for line in description.splitlines() if "Shazam" in line]
    assert len(commercials_lines) == 1
    assert "+3" in commercials_lines[0]
    assert len(radio_lines) == 1
    assert len(shazam_lines) == 1


def test_build_scan_summary_variation_provenance_safely_parses_details_json() -> None:
    """Verify details_json variation parsing handles valid, Raw Audio, missing, non-dict, non-string, blank, and malformed JSON."""
    service = DiscordWebhookService(
        webhook_url="https://discord.com/api/webhooks/123/token"
    )
    matches = [
        ScanMatchRecord(
            candidate_id=1,
            matched_track="Track NonRaw",
            matched_database="db1.pklz",
            engine="audfprint",
            aligned_hashes=20,
            confidence=0.95,
            details_json=json.dumps({"variation": "Speed Drift (+2%)"}),
        ),
        ScanMatchRecord(
            candidate_id=1,
            matched_track="Track RawExplicit",
            matched_database="db2.pklz",
            engine="audfprint",
            aligned_hashes=18,
            confidence=0.90,
            details_json=json.dumps({"variation": "Raw Audio"}),
        ),
        ScanMatchRecord(
            candidate_id=1,
            matched_track="Track MissingKey",
            matched_database="db3.pklz",
            engine="audfprint",
            aligned_hashes=16,
            confidence=0.85,
            details_json=json.dumps({"source": "wzs"}),
        ),
        ScanMatchRecord(
            candidate_id=1,
            matched_track="Track NonDict",
            matched_database="db4.pklz",
            engine="audfprint",
            aligned_hashes=15,
            confidence=0.80,
            details_json='["not", "a", "dict"]',
        ),
        ScanMatchRecord(
            candidate_id=1,
            matched_track="Track NonString",
            matched_database="db5.pklz",
            engine="audfprint",
            aligned_hashes=14,
            confidence=0.75,
            details_json=json.dumps({"variation": 12345}),
        ),
        ScanMatchRecord(
            candidate_id=1,
            matched_track="Track Blank",
            matched_database="db6.pklz",
            engine="audfprint",
            aligned_hashes=13,
            confidence=0.70,
            details_json=json.dumps({"variation": "   "}),
        ),
        ScanMatchRecord(
            candidate_id=1,
            matched_track="Track Malformed",
            matched_database="db7.pklz",
            engine="audfprint",
            aligned_hashes=12,
            confidence=0.65,
            details_json="{not valid json",
        ),
    ]

    summary = service.build_scan_summary("clip.mp3", matches)
    description = summary.embed_payload["embeds"][0]["description"]

    assert summary.total_matches == 7
    assert summary.unique_groups == 7
    non_raw_line = next(line for line in description.splitlines() if "Track NonRaw" in line)
    assert "Speed Drift (+2%)" in non_raw_line
    assert "Raw Audio" not in description


def test_build_scan_summary_strips_windows_and_posix_paths_and_truncates_title() -> None:
    """Verify Windows/POSIX path stripping and title newline collapsing + length bounding."""
    service = DiscordWebhookService(
        webhook_url="https://discord.com/api/webhooks/123/token"
    )
    match = ScanMatchRecord(
        candidate_id=1,
        matched_track=r"D:\Archive\1984\Mystery_Track.mp3",
        matched_database="commercials.pklz",
        engine="audfprint",
        aligned_hashes=20,
        confidence=0.90,
    )

    for candidate_path in (
        r"C:\Users\Alice\Audio\mystery_clip.mp3",
        "/home/alice/audio/mystery_clip.mp3",
    ):
        summary = service.build_scan_summary(candidate_path, [match])
        embed = summary.embed_payload["embeds"][0]
        assert embed["title"] == "Audio Scan Matches: mystery_clip.mp3"
        for forbidden in ("C:", "Users", "Alice", "/home/", "D:", "Archive", "1984"):
            assert forbidden not in embed["title"]
            assert forbidden not in embed["description"]
        assert r"Mystery\_Track.mp3" in embed["description"]

    long_candidate = f"line1\r\n{'a' * 300}.mp3"
    long_summary = service.build_scan_summary(long_candidate, [match])
    long_title = long_summary.embed_payload["embeds"][0]["title"]
    assert "\r" not in long_title
    assert "\n" not in long_title
    assert len(long_title) <= DISCORD_EMBED_TITLE_MAX_CHARS


def test_build_scan_summary_header_color_offset_and_footer() -> None:
    """Verify header metadata, defaults, emerald/amber thresholds, MM:SS offset, and UTC footer."""
    service = DiscordWebhookService(
        webhook_url="https://discord.com/api/webhooks/123/token"
    )
    grouped_matches = [
        ScanMatchRecord(
            candidate_id=1,
            matched_track="High Track.mp3",
            matched_database="db.pklz",
            engine="audfprint",
            aligned_hashes=0,
            offset_seconds=75.0,
            confidence=0.80,
            details_json=json.dumps({"variation": "Raw Audio"}),
        ),
        ScanMatchRecord(
            candidate_id=1,
            matched_track="High Track.mp3",
            matched_database="db.pklz",
            engine="audfprint",
            aligned_hashes=0,
            offset_seconds=75.0,
            confidence=0.70,
            details_json=json.dumps({"variation": "+0.5 st"}),
        ),
    ]

    summary = service.build_scan_summary(
        "clip.mp3",
        grouped_matches,
        engines_queried=("audfprint", "shazam"),
        elapsed_seconds=4.27,
    )
    embed = summary.embed_payload["embeds"][0]
    header_line = embed["description"].splitlines()[0]
    assert "Matches: 2 (1 unique)" in header_line
    assert "Engines: AUDFPRINT, SHAZAM" in header_line
    assert "Time: 4.3s" in header_line
    assert embed["color"] == DISCORD_EMBED_COLOR_HIGH_CONFIDENCE
    assert "@ 01:15" in embed["description"]
    assert embed["footer"]["text"].startswith("Asterismo • ")
    assert embed["footer"]["text"].endswith(" UTC")

    # Defaults: engines derived from matches, elapsed_seconds omitted, amber color, zero offset omitted
    amber_match = ScanMatchRecord(
        candidate_id=1,
        matched_track="Low Track.mp3",
        matched_database="Shazam",
        engine="shazam",
        aligned_hashes=10,
        offset_seconds=0.0,
        confidence=0.65,
    )
    amber_summary = service.build_scan_summary("clip.mp3", [amber_match])
    amber_embed = amber_summary.embed_payload["embeds"][0]
    amber_header = amber_embed["description"].splitlines()[0]
    assert "Matches: 1" in amber_header
    assert "unique" not in amber_header
    assert "Engines: SHAZAM" in amber_header
    assert "Time:" not in amber_header
    assert amber_embed["color"] == DISCORD_EMBED_COLOR_MEDIUM_CONFIDENCE
    assert "00:00" not in amber_embed["description"]

    # Hash threshold >= 15 triggers emerald even when confidence < 0.80
    hash_high_match = ScanMatchRecord(
        candidate_id=1,
        matched_track="Hash High.mp3",
        matched_database="db.pklz",
        engine="audfprint",
        aligned_hashes=15,
        offset_seconds=0.0,
        confidence=0.50,
    )
    hash_summary = service.build_scan_summary("clip.mp3", [hash_high_match])
    assert hash_summary.embed_payload["embeds"][0]["color"] == DISCORD_EMBED_COLOR_HIGH_CONFIDENCE


def test_build_scan_summary_collapses_newlines_truncates_pre_escape_and_escapes_markdown() -> None:
    """Verify newline collapsing, pre-escape label truncation, and backslash-first Markdown escaping."""
    service = DiscordWebhookService(
        webhook_url="https://discord.com/api/webhooks/123/token"
    )
    tricky_track = "Track\r\n*bold* _ital_ ~strike~ `code` |pipe| [link] >quote"
    tricky_match = ScanMatchRecord(
        candidate_id=1,
        matched_track=tricky_track,
        matched_database=r"db\1_test*x.pklz",
        engine="audfprint",
        aligned_hashes=20,
        confidence=0.92,
    )

    summary = service.build_scan_summary("clip.mp3", [tricky_match])
    desc = summary.embed_payload["embeds"][0]["description"]
    entry_lines = [line for line in desc.splitlines() if line.startswith("1. ")]
    assert len(entry_lines) == 1
    entry = entry_lines[0]
    assert "\r" not in entry
    assert r"db\\1\_test\*x.pklz" in entry
    assert r"\*bold\*" in entry
    assert r"\_ital\_" in entry
    assert r"\~strike\~" in entry
    assert r"\`code\`" in entry
    assert r"\|pipe\|" in entry
    assert r"\[link\]" in entry
    assert r"\>quote" in entry

    # Pre-escape truncation: truncating raw text before escaping never splits an escape sequence
    all_stars_match = ScanMatchRecord(
        candidate_id=1,
        matched_track="*" * (DISCORD_EMBED_MAX_LABEL_CHARS + 20),
        matched_database="db.pklz",
        engine="audfprint",
        aligned_hashes=20,
        confidence=0.92,
    )
    star_summary = service.build_scan_summary("clip.mp3", [all_stars_match])
    star_line = next(
        line
        for line in star_summary.embed_payload["embeds"][0]["description"].splitlines()
        if line.startswith("1. ")
    )
    # Extract the bolded track segment between "1. **" and "** —"
    bold_inner = star_line.split("1. **", 1)[1].split("** —", 1)[0]
    assert not bold_inner.endswith("\\")
    assert bold_inner.endswith("…")
    assert bold_inner.count(r"\*") == DISCORD_EMBED_MAX_LABEL_CHARS - 1


def _make_group_matches(count: int, *, track_prefix: str = "Track") -> list[ScanMatchRecord]:
    """Build deterministic unique-group ScanMatchRecord entries for hybrid attachment tests."""
    return [
        ScanMatchRecord(
            candidate_id=1,
            matched_track=f"{track_prefix} {i:02d}.mp3",
            matched_database="archive.pklz",
            engine="audfprint",
            aligned_hashes=30 - i,
            offset_seconds=float(i * 5),
            confidence=max(0.50, round(0.99 - i * 0.01, 2)),
            details_json=json.dumps({"variation": "Raw Audio"}),
        )
        for i in range(1, count + 1)
    ]


def test_build_scan_summary_no_attachment_when_ten_or_fewer_unique_groups() -> None:
    """Verify <= 10 unique groups (even with > 10 raw hits) produce no attachment."""
    service = DiscordWebhookService(
        webhook_url="https://discord.com/api/webhooks/123/token"
    )
    matches: list[ScanMatchRecord] = []
    # 6 unique groups across 14 raw hits
    for group_idx in range(1, 7):
        for var_idx, var_name in enumerate(("Raw Audio", "+0.5 st", "-0.5 st")):
            if group_idx > 2 and var_idx == 2:
                continue
            matches.append(
                ScanMatchRecord(
                    candidate_id=1,
                    matched_track=f"Track {group_idx}.mp3",
                    matched_database="archive.pklz",
                    engine="audfprint",
                    aligned_hashes=25 - group_idx - var_idx,
                    confidence=round(0.95 - group_idx * 0.02 - var_idx * 0.01, 2),
                    details_json=json.dumps({"variation": var_name}),
                )
            )

    summary = service.build_scan_summary("clip.mp3", matches)
    assert summary.total_matches == 14
    assert summary.unique_groups == 6
    assert summary.embed_truncated is False
    assert summary.attachment_truncated is False
    assert summary.attachment_filename is None
    assert summary.attachment_bytes is None


def test_build_scan_summary_attaches_markdown_when_exceeding_ten_unique_groups() -> None:
    """Verify > 10 unique groups trigger a sanitized full-hit .md attachment."""
    service = DiscordWebhookService(
        webhook_url="https://discord.com/api/webhooks/123/token"
    )
    matches = _make_group_matches(12)
    # Add an extra variation on group 1 and a tricky track with Windows path, newline, and pipe
    matches[0] = ScanMatchRecord(
        candidate_id=1,
        matched_track=r"D:\Vault\Track 01" + "\r\n|pipe|.mp3",
        matched_database="archive.pklz",
        engine="audfprint",
        aligned_hashes=35,
        offset_seconds=12.0,
        confidence=0.99,
        details_json=json.dumps({"variation": "Raw Audio"}),
    )
    matches.append(
        ScanMatchRecord(
            candidate_id=1,
            matched_track=r"D:\Vault\Track 01" + "\r\n|pipe|.mp3",
            matched_database="archive.pklz",
            engine="audfprint",
            aligned_hashes=28,
            offset_seconds=12.0,
            confidence=0.94,
            details_json=json.dumps({"variation": "+2%"}),
        )
    )

    summary = service.build_scan_summary(
        r"C:\Audio\mystery_clip.mp3",
        matches,
        engines_queried=("audfprint",),
        elapsed_seconds=2.5,
    )
    desc = summary.embed_payload["embeds"][0]["description"]

    assert summary.total_matches == 13
    assert summary.unique_groups == 12
    assert summary.embed_truncated is True
    assert summary.attachment_truncated is False
    assert summary.attachment_filename == "mystery_clip_matches.md"
    assert summary.attachment_bytes is not None
    assert len(desc) <= DISCORD_EMBED_DESCRIPTION_MAX_CHARS
    assert f"{DISCORD_SUMMARY_MAX_INLINE_GROUPS}. " in desc
    assert f"{DISCORD_SUMMARY_MAX_INLINE_GROUPS + 1}. " not in desc
    assert "mystery_clip_matches.md" in desc

    md_text = summary.attachment_bytes.decode("utf-8")
    assert "D:\\Vault" not in md_text
    assert "Track 12.mp3" in md_text
    assert "+2%" in md_text
    # Table rows must sanitize newlines and escape pipes
    data_rows = [line for line in md_text.splitlines() if line.startswith("| ") and not line.startswith("| # ") and not line.startswith("| ---")]
    assert len(data_rows) == 13
    assert r"\|pipe\|" in data_rows[0]


def test_build_scan_summary_attaches_markdown_when_embed_description_hits_char_budget() -> None:
    """Verify <= 10 unique groups hitting DISCORD_EMBED_DESCRIPTION_MAX_CHARS still attach .md."""
    service = DiscordWebhookService(
        webhook_url="https://discord.com/api/webhooks/123/token"
    )
    # 10 unique groups with long names full of '*' that expand on escaping to exceed 3500 chars
    long_prefix = "*" * (DISCORD_EMBED_MAX_LABEL_CHARS - 5)
    matches = [
        ScanMatchRecord(
            candidate_id=1,
            matched_track=f"{long_prefix}_{i:02d}.mp3",
            matched_database=f"{long_prefix}_db_{i:02d}.pklz",
            engine="audfprint",
            aligned_hashes=30 - i,
            confidence=round(0.99 - i * 0.01, 2),
        )
        for i in range(1, 11)
    ]

    summary = service.build_scan_summary("long_clip.mp3", matches)
    desc = summary.embed_payload["embeds"][0]["description"]

    assert summary.unique_groups == 10
    assert summary.embed_truncated is True
    assert summary.attachment_filename == "long_clip_matches.md"
    assert summary.attachment_bytes is not None
    assert len(desc) <= DISCORD_EMBED_DESCRIPTION_MAX_CHARS
    assert "1. " in desc
    assert "long_clip_matches.md" in desc


def test_build_scan_summary_sanitizes_attachment_filename_cross_platform() -> None:
    """Verify attachment filename strips OS-illegal chars, bounds stem, and falls back to scan_matches.md."""
    service = DiscordWebhookService(
        webhook_url="https://discord.com/api/webhooks/123/token"
    )
    matches = _make_group_matches(11)

    special = service.build_scan_summary('clip:01*?"<>|test.mp3', matches)
    assert special.attachment_filename is not None
    assert special.attachment_filename.endswith("_matches.md")
    for illegal in (":", "*", "?", '"', "<", ">", "|", "\\", "/"):
        assert illegal not in special.attachment_filename

    only_illegal = service.build_scan_summary("...***???:::.mp3", matches)
    assert only_illegal.attachment_filename == "scan_matches.md"

    very_long = service.build_scan_summary(f"{'x' * 150}.mp3", matches)
    assert very_long.attachment_filename is not None
    assert very_long.attachment_filename.endswith("_matches.md")
    stem = very_long.attachment_filename.removesuffix("_matches.md")
    assert len(stem) <= DISCORD_ATTACHMENT_MAX_STEM_CHARS


def test_build_scan_summary_bounds_markdown_attachment_utf8_bytes_with_truncation_notice() -> None:
    """Verify UTF-8 byte ceiling reserves truncation-notice bytes upfront so size <= max_attachment_bytes."""
    service = DiscordWebhookService(
        webhook_url="https://discord.com/api/webhooks/123/token"
    )
    matches = _make_group_matches(12, track_prefix="Canción_日本語_🎵_Track")

    byte_cap = 600
    summary = service.build_scan_summary(
        "unicode_clip.mp3",
        matches,
        max_attachment_bytes=byte_cap,
    )

    assert summary.embed_truncated is True
    assert summary.attachment_truncated is True
    assert summary.attachment_bytes is not None
    assert len(summary.attachment_bytes) <= byte_cap
    decoded = summary.attachment_bytes.decode("utf-8")
    assert "truncated" in decoded.lower() or "omitted" in decoded.lower()
