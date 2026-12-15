"""Unit tests for AcoustID and MusicBrainz recognition adapter."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import threading
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from src.core.config.constants import ENGINE_NAME_ACOUSTID
from src.core.matcher.adapters.base import (
    RecognitionEngine,
    RecognitionEngineCancelledError,
    RecognitionEngineError,
)
from src.core.matcher.adapters.acoustid_adapter import AcoustIDAdapter
from src.core.process.runner import ProcessResult


@pytest.fixture
def dummy_audio_file(tmp_path: Path) -> Path:
    audio = tmp_path / "track.mp3"
    audio.write_bytes(b"\xFF\xFB\x90\x00")
    return audio


def test_acoustid_adapter_protocol_and_availability(tmp_path: Path) -> None:
    """Verify AcoustIDAdapter protocol compliance and availability checks."""
    mock_locator = MagicMock()
    mock_locator.locate.return_value = tmp_path / "fpcalc.exe"

    adapter = AcoustIDAdapter(api_key="valid_key", locator=mock_locator)
    assert isinstance(adapter, RecognitionEngine)
    assert adapter.engine_name == ENGINE_NAME_ACOUSTID
    assert adapter.is_available is True

    # Unavailable when no key
    adapter_no_key = AcoustIDAdapter(api_key="", locator=mock_locator)
    assert adapter_no_key.is_available is False

    # Unavailable when fpcalc missing
    mock_locator_missing = MagicMock()
    mock_locator_missing.locate.return_value = None
    adapter_no_fpcalc = AcoustIDAdapter(
        api_key="valid_key", locator=mock_locator_missing)
    assert adapter_no_fpcalc.is_available is False


def test_acoustid_adapter_positive_match(dummy_audio_file: Path) -> None:
    """Verify successful AcoustID lookup and MusicBrainz metadata mapping."""
    async def _run() -> None:
        mock_locator = MagicMock()
        mock_locator.locate.return_value = Path("/bin/fpcalc.exe")

        mock_runner = MagicMock()
        mock_runner.run.return_value = ProcessResult(
            returncode=0,
            stdout=json.dumps(
                {"duration": 180.5, "fingerprint": "AQAAZEkSRYmiRAkm"}),
            stderr="",
            command=("fpcalc",),
        )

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
            locator=mock_locator,
            runner=mock_runner,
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
        mock_locator = MagicMock()
        mock_locator.locate.return_value = Path("/bin/fpcalc.exe")

        mock_runner = MagicMock()
        mock_runner.run.return_value = ProcessResult(
            returncode=0,
            stdout=json.dumps(
                {"duration": 120.0, "fingerprint": "AQAAZEkSRYmiRAkm"}),
            stderr="",
            command=("fpcalc",),
        )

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
            locator=mock_locator,
            runner=mock_runner,
            http_client=mock_http,
            rate_limit_delay=0.0,
        )

        results = await adapter.identify(dummy_audio_file)
        assert results == ()

    asyncio.run(_run())


def test_acoustid_adapter_fpcalc_failure(dummy_audio_file: Path) -> None:
    """Verify error raised when fpcalc fails or exits non-zero."""
    async def _run() -> None:
        mock_locator = MagicMock()
        mock_locator.locate.return_value = Path("/bin/fpcalc.exe")

        mock_runner = MagicMock()
        mock_runner.run.return_value = ProcessResult(
            returncode=1,
            stdout="",
            stderr="Invalid audio header",
            command=("fpcalc",),
        )

        adapter = AcoustIDAdapter(
            api_key="test_key",
            locator=mock_locator,
            runner=mock_runner,
            rate_limit_delay=0.0,
        )

        with pytest.raises(RecognitionEngineError, match="fpcalc failed"):
            await adapter.identify(dummy_audio_file)

    asyncio.run(_run())


def test_acoustid_adapter_api_error_response(dummy_audio_file: Path) -> None:
    """Verify error raised when AcoustID API returns status != 'ok'."""
    async def _run() -> None:
        mock_locator = MagicMock()
        mock_locator.locate.return_value = Path("/bin/fpcalc.exe")

        mock_runner = MagicMock()
        mock_runner.run.return_value = ProcessResult(
            returncode=0,
            stdout=json.dumps(
                {"duration": 120.0, "fingerprint": "AQAAZEkSRYmiRAkm"}),
            stderr="",
            command=("fpcalc",),
        )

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
            locator=mock_locator,
            runner=mock_runner,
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


def test_acoustid_adapter_missing_binary_malformed_json_and_http_errors(
    dummy_audio_file: Path, tmp_path: Path
) -> None:
    """Verify availability guard, missing fpcalc, malformed JSON, missing file, and HTTP errors."""
    from src.core.process.binary_locator import BinaryLocator
    from src.core.process.runner import SilentProcessRunner

    async def _run() -> None:
        mock_locator = MagicMock(spec=BinaryLocator)
        mock_runner = MagicMock(spec=SilentProcessRunner)

        # Missing API key or missing fpcalc -> is_available is False
        assert AcoustIDAdapter(api_key="", locator=mock_locator).is_available is False
        mock_locator.locate.return_value = None
        no_bin = AcoustIDAdapter(api_key="key", locator=mock_locator, runner=mock_runner, rate_limit_delay=0.0)
        assert no_bin.is_available is False

        with pytest.raises(RecognitionEngineError, match="binary not found"):
            await no_bin.identify(dummy_audio_file)

        # Missing audio file
        mock_locator.locate.return_value = Path("/bin/fpcalc.exe")
        with pytest.raises(RecognitionEngineError, match="does not exist"):
            await no_bin.identify(tmp_path / "missing.mp3")

        # Malformed JSON from fpcalc
        mock_runner.run.return_value = ProcessResult(
            returncode=0, stdout="{not-json", stderr="", command=("fpcalc",)
        )
        with pytest.raises(RecognitionEngineError, match="Failed to parse fpcalc JSON"):
            await no_bin.identify(dummy_audio_file)

        # Empty fingerprint -> parse error
        mock_runner.run.return_value = ProcessResult(
            returncode=0, stdout=json.dumps({"duration": 0, "fingerprint": ""}), stderr="", command=("fpcalc",)
        )
        with pytest.raises(RecognitionEngineError, match="Failed to parse fpcalc JSON"):
            await no_bin.identify(dummy_audio_file)

        # HTTP error during POST
        mock_runner.run.return_value = ProcessResult(
            returncode=0,
            stdout=json.dumps({"duration": 30.0, "fingerprint": "FP123"}),
            stderr="",
            command=("fpcalc",),
        )
        mock_http = MagicMock()
        mock_http.post = AsyncMock(side_effect=RuntimeError("TLS timeout"))
        adapter = AcoustIDAdapter(
            api_key="key",
            locator=mock_locator,
            runner=mock_runner,
            http_client=mock_http,
            rate_limit_delay=0.0,
        )
        with pytest.raises(RecognitionEngineError, match="AcoustID request failed"):
            await adapter.identify(dummy_audio_file)

    asyncio.run(_run())


def test_acoustid_adapter_rate_limiting_sleep(dummy_audio_file: Path) -> None:
    """Verify consecutive requests within rate_limit_delay invoke asyncio.sleep."""
    from unittest.mock import patch
    from src.core.process.binary_locator import BinaryLocator
    from src.core.process.runner import SilentProcessRunner

    async def _run() -> None:
        mock_locator = MagicMock(spec=BinaryLocator)
        mock_locator.locate.return_value = Path("/bin/fpcalc.exe")
        mock_runner = MagicMock(spec=SilentProcessRunner)
        mock_runner.run.return_value = ProcessResult(
            returncode=0,
            stdout=json.dumps({"duration": 45.0, "fingerprint": "FP_ABC"}),
            stderr="",
            command=("fpcalc",),
        )
        mock_http = MagicMock()
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"status": "ok", "results": []}
        mock_http.post = AsyncMock(return_value=mock_resp)

        adapter = AcoustIDAdapter(
            api_key="key",
            locator=mock_locator,
            runner=mock_runner,
            http_client=mock_http,
            rate_limit_delay=0.5,
        )

        with patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
            await adapter.identify(dummy_audio_file)
            await adapter.identify(dummy_audio_file)
            mock_sleep.assert_awaited_once()

    asyncio.run(_run())


def test_acoustid_adapter_reuses_owned_client_recreates_after_aclose_and_keeps_external_open(
    dummy_audio_file: Path,
) -> None:
    """Verify AcoustIDAdapter reuses owned AsyncClient, recreates after aclose(), and never closes external clients."""
    async def _run() -> None:
        mock_locator = MagicMock()
        mock_locator.locate.return_value = Path("/bin/fpcalc")
        mock_runner = MagicMock()
        mock_runner.run.return_value = ProcessResult(
            returncode=0,
            stdout=json.dumps({"duration": 60.0, "fingerprint": "FP_POOL"}),
            stderr="",
            command=("fpcalc",),
        )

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
                locator=mock_locator,
                runner=mock_runner,
                rate_limit_delay=0.0,
            )
            await adapter.identify(dummy_audio_file)
            await adapter.identify(dummy_audio_file)
            assert len(created_clients) == 1
            created_clients[0].aclose.assert_not_awaited()

            await adapter.aclose()
            created_clients[0].aclose.assert_awaited_once()

            # Recreates cleanly after aclose()
            await adapter.identify(dummy_audio_file)
            assert len(created_clients) == 2
            await adapter.aclose()
            created_clients[1].aclose.assert_awaited_once()

        # External client must not be closed by aclose()
        external_client = MagicMock()
        external_client.aclose = AsyncMock()
        ext_adapter = AcoustIDAdapter(
            api_key="test_key",
            locator=mock_locator,
            runner=mock_runner,
            http_client=external_client,
            rate_limit_delay=0.0,
        )
        await ext_adapter.aclose()
        external_client.aclose.assert_not_awaited()

    asyncio.run(_run())
