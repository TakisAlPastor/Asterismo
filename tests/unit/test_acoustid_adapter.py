"""Unit tests for AcoustID and MusicBrainz recognition adapter."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import threading
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.core.config.constants import ENGINE_NAME_ACOUSTID
from src.core.matcher.adapters.acoustid_adapter import AcoustIDAdapter
from src.core.matcher.adapters.base import (
    RecognitionEngine,
    RecognitionEngineCancelledError,
    RecognitionEngineError,
)
from src.core.process.binary_locator import BinaryLocator
from src.core.process.runner import ProcessResult, SilentProcessRunner


@pytest.fixture
def dummy_audio_file(tmp_path: Path) -> Path:
    audio = tmp_path / "track.mp3"
    audio.write_bytes(b"\xFF\xFB\x90\x00")
    return audio


def _make_fpcalc_success(
    duration: float = 120.0, fingerprint: str = "AQAAZEkSRYmiRAkm"
) -> ProcessResult:
    return ProcessResult(
        returncode=0,
        stdout=json.dumps({"duration": duration, "fingerprint": fingerprint}),
        stderr="",
        command=("fpcalc",),
    )


def _make_locator(binary_path: Path | None = Path("/bin/fpcalc")) -> MagicMock:
    locator = MagicMock(spec=BinaryLocator)
    locator.locate.return_value = binary_path
    return locator


def _make_runner(result: ProcessResult) -> MagicMock:
    runner = MagicMock(spec=SilentProcessRunner)
    runner.run.return_value = result
    return runner


def test_acoustid_adapter_protocol_and_availability(tmp_path: Path) -> None:
    """Verify AcoustIDAdapter protocol compliance and availability checks."""
    mock_locator = _make_locator(tmp_path / "fpcalc.exe")

    adapter = AcoustIDAdapter(api_key="valid_key", locator=mock_locator)
    assert isinstance(adapter, RecognitionEngine)
    assert adapter.engine_name == ENGINE_NAME_ACOUSTID
    assert adapter.is_available is True

    adapter_no_key = AcoustIDAdapter(api_key="", locator=mock_locator)
    assert adapter_no_key.is_available is False

    adapter_no_fpcalc = AcoustIDAdapter(
        api_key="valid_key", locator=_make_locator(None)
    )
    assert adapter_no_fpcalc.is_available is False


def test_acoustid_adapter_positive_match(dummy_audio_file: Path) -> None:
    """Verify successful AcoustID lookup and MusicBrainz metadata mapping."""
    async def _run() -> None:
        mock_http = MagicMock()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "status": "ok",
            "results": [
                {
                    "id": "11223344",
                    "score": 0.88,
                    "recordings": [
                        {
                            "id": "rec-1",
                            "title": "Blind The Wind",
                            "artists": [{"name": "FEX"}],
                        }
                    ],
                }
            ],
        }
        mock_http.post = AsyncMock(return_value=mock_resp)

        adapter = AcoustIDAdapter(
            api_key="test_api_key",
            locator=_make_locator(),
            runner=_make_runner(_make_fpcalc_success(duration=180.5)),
            http_client=mock_http,
            rate_limit_delay=0.0,
        )

        results = await adapter.identify(dummy_audio_file)
        assert len(results) == 1
        match = results[0]
        assert match.engine == ENGINE_NAME_ACOUSTID
        assert match.matched_track == "FEX - Blind The Wind"
        assert match.matched_database == "MusicBrainz"
        assert match.confidence == 0.88
        assert "11223344" in match.details_json

    asyncio.run(_run())


def test_acoustid_adapter_filters_low_score_and_blacklisted(dummy_audio_file: Path) -> None:
    """Verify blacklisted IDs and matches below score threshold are discarded."""
    async def _run() -> None:
        mock_http = MagicMock()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "status": "ok",
            "results": [
                {"id": "94765123", "score": 0.99},  # Blacklisted regex match
                {"id": "55667788", "score": 0.40},  # Below 0.60 threshold
            ],
        }
        mock_http.post = AsyncMock(return_value=mock_resp)

        adapter = AcoustIDAdapter(
            api_key="test_key",
            locator=_make_locator(),
            runner=_make_runner(_make_fpcalc_success()),
            http_client=mock_http,
            rate_limit_delay=0.0,
        )

        results = await adapter.identify(dummy_audio_file)
        assert results == ()

    asyncio.run(_run())


def test_acoustid_adapter_fpcalc_failure(dummy_audio_file: Path) -> None:
    """Verify error raised when fpcalc exits non-zero."""
    async def _run() -> None:
        adapter = AcoustIDAdapter(
            api_key="test_key",
            locator=_make_locator(),
            runner=_make_runner(
                ProcessResult(
                    returncode=1,
                    stdout="",
                    stderr="Invalid audio header",
                    command=("fpcalc",),
                )
            ),
            rate_limit_delay=0.0,
        )

        with pytest.raises(RecognitionEngineError, match="fpcalc failed"):
            await adapter.identify(dummy_audio_file)

    asyncio.run(_run())


def test_acoustid_adapter_api_error_response(dummy_audio_file: Path) -> None:
    """Verify error raised when AcoustID API returns status != 'ok'."""
    async def _run() -> None:
        mock_http = MagicMock()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "status": "error",
            "error": {"message": "invalid API key"},
        }
        mock_http.post = AsyncMock(return_value=mock_resp)

        adapter = AcoustIDAdapter(
            api_key="bad_key",
            locator=_make_locator(),
            runner=_make_runner(_make_fpcalc_success()),
            http_client=mock_http,
            rate_limit_delay=0.0,
        )

        with pytest.raises(RecognitionEngineError, match="AcoustID API error: invalid API key"):
            await adapter.identify(dummy_audio_file)

    asyncio.run(_run())


def test_acoustid_adapter_cancelled(dummy_audio_file: Path) -> None:
    """Verify cancellation token stops identification before fpcalc."""
    async def _run() -> None:
        cancel_token = threading.Event()
        cancel_token.set()

        adapter = AcoustIDAdapter(api_key="test_key", rate_limit_delay=0.0)
        with pytest.raises(RecognitionEngineCancelledError):
            await adapter.identify(dummy_audio_file, cancel_token=cancel_token)

    asyncio.run(_run())


def test_acoustid_adapter_missing_fpcalc_raises(dummy_audio_file: Path) -> None:
    """Verify missing fpcalc binary raises RecognitionEngineError."""
    async def _run() -> None:
        adapter = AcoustIDAdapter(
            api_key="key",
            locator=_make_locator(None),
            runner=MagicMock(spec=SilentProcessRunner),
            rate_limit_delay=0.0,
        )
        with pytest.raises(RecognitionEngineError, match="binary not found"):
            await adapter.identify(dummy_audio_file)

    asyncio.run(_run())


def test_acoustid_adapter_missing_audio_file_raises(tmp_path: Path) -> None:
    """Verify nonexistent audio path raises RecognitionEngineError."""
    async def _run() -> None:
        adapter = AcoustIDAdapter(
            api_key="key",
            locator=_make_locator(),
            runner=MagicMock(spec=SilentProcessRunner),
            rate_limit_delay=0.0,
        )
        with pytest.raises(RecognitionEngineError, match="does not exist"):
            await adapter.identify(tmp_path / "missing.mp3")

    asyncio.run(_run())


@pytest.mark.parametrize(
    "stdout_payload",
    [
        "{not-json",
        json.dumps({"duration": 0, "fingerprint": ""}),
    ],
)
def test_acoustid_adapter_malformed_fpcalc_json_raises(
    dummy_audio_file: Path, stdout_payload: str
) -> None:
    """Verify malformed or empty fpcalc JSON raises RecognitionEngineError."""
    async def _run() -> None:
        adapter = AcoustIDAdapter(
            api_key="key",
            locator=_make_locator(),
            runner=_make_runner(
                ProcessResult(
                    returncode=0,
                    stdout=stdout_payload,
                    stderr="",
                    command=("fpcalc",),
                )
            ),
            rate_limit_delay=0.0,
        )
        with pytest.raises(RecognitionEngineError, match="Failed to parse fpcalc JSON"):
            await adapter.identify(dummy_audio_file)

    asyncio.run(_run())


def test_acoustid_adapter_http_error_raises(dummy_audio_file: Path) -> None:
    """Verify network errors during lookup POST are wrapped in RecognitionEngineError."""
    async def _run() -> None:
        mock_http = MagicMock()
        mock_http.post = AsyncMock(side_effect=RuntimeError("TLS timeout"))
        adapter = AcoustIDAdapter(
            api_key="key",
            locator=_make_locator(),
            runner=_make_runner(_make_fpcalc_success(duration=30.0, fingerprint="FP123")),
            http_client=mock_http,
            rate_limit_delay=0.0,
        )
        with pytest.raises(RecognitionEngineError, match="AcoustID request failed"):
            await adapter.identify(dummy_audio_file)

    asyncio.run(_run())


def test_acoustid_adapter_rate_limiting_sleep(dummy_audio_file: Path) -> None:
    """Verify consecutive requests within rate_limit_delay sleep the remaining interval."""
    async def _run() -> None:
        mock_http = MagicMock()
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"status": "ok", "results": []}
        mock_http.post = AsyncMock(return_value=mock_resp)

        adapter = AcoustIDAdapter(
            api_key="key",
            locator=_make_locator(),
            runner=_make_runner(_make_fpcalc_success(duration=45.0, fingerprint="FP_ABC")),
            http_client=mock_http,
            rate_limit_delay=0.5,
        )

        # Call 1 reads 10.0 (no sleep) and records 10.0; Call 2 reads 10.2 (sleeps 0.3) and records 10.5.
        with (
            patch(
                "src.core.matcher.adapters.acoustid_adapter.time.monotonic",
                side_effect=[10.0, 10.0, 10.2, 10.5],
            ),
            patch(
                "src.core.matcher.adapters.acoustid_adapter.asyncio.sleep",
                new_callable=AsyncMock,
            ) as mock_sleep,
        ):
            await adapter.identify(dummy_audio_file)
            mock_sleep.assert_not_awaited()

            await adapter.identify(dummy_audio_file)
            mock_sleep.assert_awaited_once()
            assert mock_sleep.call_args[0][0] == pytest.approx(0.3)

    asyncio.run(_run())


def test_acoustid_adapter_reuses_owned_client_and_recreates_after_aclose(
    dummy_audio_file: Path,
) -> None:
    """Verify AcoustIDAdapter reuses owned AsyncClient and recreates cleanly after aclose()."""
    async def _run() -> None:
        created_clients: list[MagicMock] = []

        def _make_async_client(*args: object, **kwargs: object) -> MagicMock:
            client = MagicMock()
            client.is_closed = False

            async def _aclose() -> None:
                client.is_closed = True

            client.aclose = AsyncMock(side_effect=_aclose)
            resp = MagicMock()
            resp.json.return_value = {"status": "ok", "results": []}
            client.post = AsyncMock(return_value=resp)
            created_clients.append(client)
            return client

        with patch(
            "src.core.matcher.adapters.acoustid_adapter.httpx.AsyncClient",
            side_effect=_make_async_client,
        ):
            adapter = AcoustIDAdapter(
                api_key="test_key",
                locator=_make_locator(),
                runner=_make_runner(_make_fpcalc_success(duration=60.0, fingerprint="FP_POOL")),
                rate_limit_delay=0.0,
            )
            await adapter.identify(dummy_audio_file)
            await adapter.identify(dummy_audio_file)
            assert len(created_clients) == 1
            created_clients[0].aclose.assert_not_awaited()

            await adapter.aclose()
            created_clients[0].aclose.assert_awaited_once()

            await adapter.identify(dummy_audio_file)
            assert len(created_clients) == 2
            await adapter.aclose()
            created_clients[1].aclose.assert_awaited_once()

    asyncio.run(_run())


def test_acoustid_adapter_does_not_close_external_client() -> None:
    """Verify aclose() leaves an externally injected AsyncClient open."""
    async def _run() -> None:
        external_client = MagicMock()
        external_client.aclose = AsyncMock()
        adapter = AcoustIDAdapter(
            api_key="test_key",
            locator=_make_locator(),
            runner=MagicMock(spec=SilentProcessRunner),
            http_client=external_client,
            rate_limit_delay=0.0,
        )
        await adapter.aclose()
        external_client.aclose.assert_not_awaited()

    asyncio.run(_run())
