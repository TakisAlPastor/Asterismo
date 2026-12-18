"""Unit tests for AudioTag cloud recognition adapter."""
from __future__ import annotations

import asyncio
from pathlib import Path
import threading
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.core.config.constants import ENGINE_NAME_AUDIOTAG
from src.core.matcher.adapters.audiotag_adapter import AudioTagAdapter
from src.core.matcher.adapters.base import (
    RecognitionEngine,
    RecognitionEngineCancelledError,
    RecognitionEngineError,
    RecognitionQuotaExhaustedError,
)
from src.core.process.binary_locator import BinaryLocator
from src.core.process.runner import ProcessResult, SilentProcessRunner


@pytest.fixture
def dummy_audio_file(tmp_path: Path) -> Path:
    audio = tmp_path / "lostwave.mp3"
    audio.write_bytes(b"\xFF\xFB\x90\x00" * 100)
    return audio


def _make_locator(binary_path: Path | None = None) -> MagicMock:
    locator = MagicMock(spec=BinaryLocator)
    locator.locate.return_value = binary_path
    return locator


def test_audiotag_adapter_protocol_and_availability() -> None:
    """Verify AudioTagAdapter conforms to protocol and checks credentials."""
    adapter = AudioTagAdapter(api_key="valid_tag_key")
    assert isinstance(adapter, RecognitionEngine)
    assert adapter.engine_name == ENGINE_NAME_AUDIOTAG
    assert adapter.is_available is True

    adapter_no_key = AudioTagAdapter(api_key="")
    assert adapter_no_key.is_available is False


def test_audiotag_adapter_immediate_match(dummy_audio_file: Path) -> None:
    """Verify phase 1 immediate match mapping."""
    async def _run() -> None:
        mock_http = MagicMock()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "success": True,
            "job_status": "found",
            "data": [
                {
                    "tracks": [
                        {
                            "title": "Stay The Second Time Around",
                            "artist": "The Sponges",
                            "confidence": 98,
                        }
                    ]
                }
            ],
        }
        mock_http.post = AsyncMock(return_value=mock_resp)

        adapter = AudioTagAdapter(
            api_key="valid_key",
            locator=_make_locator(None),
            http_client=mock_http,
            cooldown_min=0.0,
            cooldown_max=0.0,
        )

        results = await adapter.identify(dummy_audio_file)
        assert len(results) == 1
        match = results[0]
        assert match.engine == ENGINE_NAME_AUDIOTAG
        assert match.matched_track == "The Sponges - Stay The Second Time Around"
        assert match.matched_database == "AudioTag"
        assert match.confidence == 0.98

    asyncio.run(_run())


def test_audiotag_adapter_two_phase_polling(dummy_audio_file: Path) -> None:
    """Verify phase 2 polling loop until found status without real sleeps."""
    async def _run() -> None:
        mock_http = MagicMock()

        init_resp = MagicMock()
        init_resp.status_code = 200
        init_resp.json.return_value = {
            "success": True,
            "job_status": "wait",
            "token": "tok_xyz_123",
        }

        poll_resp_wait = MagicMock()
        poll_resp_wait.status_code = 200
        poll_resp_wait.json.return_value = {
            "success": True,
            "result": "wait",
        }

        poll_resp_found = MagicMock()
        poll_resp_found.status_code = 200
        poll_resp_found.json.return_value = {
            "success": True,
            "result": "found",
            "data": [
                {
                    "tracks": [
                        {
                            "title": "On The Roof",
                            "artist": "Johan Lindell",
                            "confidence": 100,
                        }
                    ]
                }
            ],
        }

        mock_http.post = AsyncMock(
            side_effect=[init_resp, poll_resp_wait, poll_resp_found]
        )

        adapter = AudioTagAdapter(
            api_key="valid_key",
            locator=_make_locator(None),
            http_client=mock_http,
            poll_interval=0.0,
            cooldown_min=0.0,
            cooldown_max=0.0,
        )

        with patch(
            "src.core.matcher.adapters.audiotag_adapter.asyncio.sleep",
            new_callable=AsyncMock,
        ) as mock_sleep:
            results = await adapter.identify(dummy_audio_file)

        assert mock_sleep.await_count == 2
        assert len(results) == 1
        assert results[0].matched_track == "Johan Lindell - On The Roof"
        assert results[0].confidence == 1.0

    asyncio.run(_run())


def test_audiotag_adapter_credit_exhaustion(dummy_audio_file: Path) -> None:
    """Verify quota circuit breaker is tripped on credit exhaustion."""
    async def _run() -> None:
        mock_http = MagicMock()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "success": False,
            "error": "credit balance exhausted",
        }
        mock_http.post = AsyncMock(return_value=mock_resp)

        adapter = AudioTagAdapter(
            api_key="exhausted_key",
            locator=_make_locator(None),
            http_client=mock_http,
            cooldown_min=0.0,
            cooldown_max=0.0,
        )

        assert adapter.is_available is True
        with pytest.raises(RecognitionQuotaExhaustedError, match="quota balance exhausted"):
            await adapter.identify(dummy_audio_file)

        assert adapter.is_quota_exhausted is True
        assert adapter.is_available is False

        with pytest.raises(RecognitionQuotaExhaustedError, match="marked exhausted"):
            await adapter.identify(dummy_audio_file)

    asyncio.run(_run())


def test_audiotag_adapter_loop_extension(dummy_audio_file: Path) -> None:
    """Verify loop extension triggers when clip duration is under threshold."""
    async def _run() -> None:
        mock_locator = MagicMock(spec=BinaryLocator)
        mock_locator.locate.side_effect = lambda name: Path(f"/bin/{name}")

        mock_runner = MagicMock(spec=SilentProcessRunner)
        mock_runner.run.side_effect = [
            ProcessResult(returncode=0, stdout="8.0\n", stderr="", command=("ffprobe",)),
            ProcessResult(returncode=0, stdout="", stderr="", command=("ffmpeg",)),
        ]

        mock_http = MagicMock()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "success": True,
            "job_status": "not found",
        }
        mock_http.post = AsyncMock(return_value=mock_resp)

        adapter = AudioTagAdapter(
            api_key="valid_key",
            locator=mock_locator,
            runner=mock_runner,
            http_client=mock_http,
            cooldown_min=0.0,
            cooldown_max=0.0,
            min_duration=20.0,
        )

        results = await adapter.identify(dummy_audio_file)
        assert results == ()
        assert mock_runner.run.call_count == 2
        ffmpeg_call = mock_runner.run.call_args_list[1][0][0]
        assert "-stream_loop" in ffmpeg_call

    asyncio.run(_run())


def test_audiotag_adapter_cancelled(dummy_audio_file: Path) -> None:
    """Verify cancellation token stops AudioTag before upload."""
    async def _run() -> None:
        cancel_token = threading.Event()
        cancel_token.set()

        adapter = AudioTagAdapter(
            api_key="valid_key",
            cooldown_min=0.0,
            cooldown_max=0.0,
        )

        with pytest.raises(RecognitionEngineCancelledError):
            await adapter.identify(dummy_audio_file, cancel_token=cancel_token)

    asyncio.run(_run())


def test_audiotag_adapter_trims_long_clip_with_ffmpeg_fallback_and_cleans_temp(
    dummy_audio_file: Path,
) -> None:
    """Verify ffmpeg duration fallback trims long clips and deletes the temporary output file."""
    async def _run() -> None:
        mock_locator = MagicMock(spec=BinaryLocator)
        mock_locator.locate.side_effect = (
            lambda name: None if "ffprobe" in name else Path("/bin/ffmpeg")
        )

        created_temps: list[Path] = []

        def _runner_side_effect(cmd, timeout=None):
            if "-f" in cmd and "null" in cmd:
                return ProcessResult(
                    returncode=1,
                    stdout="",
                    stderr="  Duration: 00:02:00.00, start: 0.000000, bitrate: 128 kb/s\n",
                    command=tuple(cmd),
                )
            out_file = Path(cmd[-1])
            out_file.write_bytes(b"TRIMMED_MP3")
            created_temps.append(out_file)
            return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

        mock_runner = MagicMock(spec=SilentProcessRunner)
        mock_runner.run.side_effect = _runner_side_effect

        mock_http = MagicMock()
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"success": True, "job_status": "not found"}
        mock_http.post = AsyncMock(return_value=mock_resp)

        adapter = AudioTagAdapter(
            api_key="key",
            locator=mock_locator,
            runner=mock_runner,
            http_client=mock_http,
            cooldown_min=0.0,
            cooldown_max=0.0,
            max_upload_duration=45.0,
        )

        results = await adapter.identify(dummy_audio_file)
        assert results == ()
        assert len(created_temps) == 1
        assert not created_temps[0].exists()

    asyncio.run(_run())


def test_audiotag_adapter_parses_tuple_track_hit(dummy_audio_file: Path) -> None:
    """Verify list/tuple track payloads map title and confidence properly."""
    async def _run() -> None:
        mock_http = MagicMock()
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "success": True,
            "job_status": "found",
            "data": [
                {
                    "confidence": 87,
                    "tracks": [["Rare Signal", "Unknown Artist", "Archive Tape", "1998"]],
                }
            ],
        }
        mock_http.post = AsyncMock(return_value=mock_resp)

        adapter = AudioTagAdapter(
            api_key="key",
            locator=_make_locator(None),
            http_client=mock_http,
            cooldown_min=0.0,
            cooldown_max=0.0,
        )

        results = await adapter.identify(dummy_audio_file)
        assert len(results) == 1
        assert results[0].matched_track == "Rare Signal"
        assert results[0].confidence == pytest.approx(0.87)

    asyncio.run(_run())


def test_audiotag_adapter_polling_timeout(dummy_audio_file: Path) -> None:
    """Verify polling timeout raises RecognitionEngineError after max_poll_attempts."""
    async def _run() -> None:
        mock_http = MagicMock()
        wait_resp = MagicMock()
        wait_resp.json.return_value = {
            "success": True,
            "job_status": "wait",
            "token": "tok-1",
        }
        still_waiting = MagicMock()
        still_waiting.json.return_value = {"success": True, "result": "wait"}
        mock_http.post = AsyncMock(side_effect=[wait_resp, still_waiting, still_waiting])

        adapter = AudioTagAdapter(
            api_key="key",
            locator=_make_locator(None),
            http_client=mock_http,
            cooldown_min=0.0,
            cooldown_max=0.0,
            poll_interval=0.0,
            max_poll_attempts=2,
        )
        with patch(
            "src.core.matcher.adapters.audiotag_adapter.asyncio.sleep",
            new_callable=AsyncMock,
        ):
            with pytest.raises(RecognitionEngineError, match="timed out"):
                await adapter.identify(dummy_audio_file)

    asyncio.run(_run())


def test_audiotag_adapter_expired_key_trips_quota_breaker(dummy_audio_file: Path) -> None:
    """Verify expired API key response raises quota error and trips the breaker."""
    async def _run() -> None:
        mock_http = MagicMock()
        expired_resp = MagicMock()
        expired_resp.json.return_value = {"success": False, "error": "API key expired"}
        mock_http.post = AsyncMock(return_value=expired_resp)

        adapter = AudioTagAdapter(
            api_key="key",
            locator=_make_locator(None),
            http_client=mock_http,
            cooldown_min=0.0,
            cooldown_max=0.0,
        )
        with pytest.raises(RecognitionQuotaExhaustedError, match="invalid or expired"):
            await adapter.identify(dummy_audio_file)
        assert adapter.is_quota_exhausted is True

    asyncio.run(_run())


def test_audiotag_adapter_missing_api_key_raises(dummy_audio_file: Path) -> None:
    """Verify identify fails clearly when API key is not configured."""
    async def _run() -> None:
        adapter = AudioTagAdapter(api_key="", locator=_make_locator(None))
        with pytest.raises(RecognitionEngineError, match="not configured"):
            await adapter.identify(dummy_audio_file)

    asyncio.run(_run())


def test_audiotag_adapter_reuses_owned_client_and_recreates_after_aclose(
    dummy_audio_file: Path,
) -> None:
    """Verify AudioTagAdapter reuses owned AsyncClient across upload/polls and recreates after aclose()."""
    async def _run() -> None:
        created_clients: list[MagicMock] = []

        def _make_async_client(*args: object, **kwargs: object) -> MagicMock:
            client = MagicMock()
            client.is_closed = False

            async def _aclose() -> None:
                client.is_closed = True

            client.aclose = AsyncMock(side_effect=_aclose)
            wait_resp = MagicMock()
            wait_resp.json.return_value = {
                "success": True,
                "job_status": "wait",
                "token": "tok_pool",
            }
            done_resp = MagicMock()
            done_resp.json.return_value = {
                "success": True,
                "result": "not found",
            }
            client.post = AsyncMock(side_effect=[wait_resp, done_resp])
            created_clients.append(client)
            return client

        with (
            patch(
                "src.core.matcher.adapters.audiotag_adapter.httpx.AsyncClient",
                side_effect=_make_async_client,
            ),
            patch(
                "src.core.matcher.adapters.audiotag_adapter.asyncio.sleep",
                new_callable=AsyncMock,
            ),
        ):
            adapter = AudioTagAdapter(
                api_key="valid_key",
                locator=_make_locator(None),
                cooldown_min=0.0,
                cooldown_max=0.0,
                poll_interval=0.0,
            )
            await adapter.identify(dummy_audio_file)
            assert len(created_clients) == 1
            assert created_clients[0].post.await_count == 2
            created_clients[0].aclose.assert_not_awaited()

            await adapter.aclose()
            created_clients[0].aclose.assert_awaited_once()

            await adapter.identify(dummy_audio_file)
            assert len(created_clients) == 2
            await adapter.aclose()
            created_clients[1].aclose.assert_awaited_once()

    asyncio.run(_run())


def test_audiotag_adapter_does_not_close_external_client() -> None:
    """Verify aclose() leaves an externally injected AsyncClient open."""
    async def _run() -> None:
        external_client = MagicMock()
        external_client.aclose = AsyncMock()
        adapter = AudioTagAdapter(
            api_key="valid_key",
            locator=_make_locator(None),
            http_client=external_client,
            cooldown_min=0.0,
            cooldown_max=0.0,
        )
        await adapter.aclose()
        external_client.aclose.assert_not_awaited()

    asyncio.run(_run())
