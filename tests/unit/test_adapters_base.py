"""Unit tests for recognition engine adapters base protocol and models."""
from __future__ import annotations

from pathlib import Path
import threading
from typing import Sequence

import pytest

from src.core.config.models import ConfigurationError
from src.core.matcher.adapters.base import CloudMatchResult, RecognitionEngine


class MockCompliantEngine:
    """Minimal stub implementing the RecognitionEngine protocol."""

    @property
    def engine_name(self) -> str:
        return "mock_engine"

    @property
    def is_available(self) -> bool:
        return True

    async def identify(
        self,
        audio_path: Path,
        cancel_token: threading.Event | None = None,
    ) -> Sequence[CloudMatchResult]:
        return ()

    async def aclose(self) -> None:
        return None


class MockNonCompliantEngine:
    """Class missing required protocol members."""

    def identify(self, path: Path) -> list:
        return []


def test_cloud_match_result_valid() -> None:
    """Verify valid CloudMatchResult creation stores all fields exactly."""
    result = CloudMatchResult(
        engine="shazam",
        matched_track="The Most Mysterious Song - Subways Of Your Mind",
        matched_database="Shazam",
        confidence=1.0,
        offset_seconds=12.5,
        details_json='{"isrc": "US12345"}',
        aligned_hashes=18,
        raw_hashes=42,
    )
    assert result.engine == "shazam"
    assert result.matched_track == "The Most Mysterious Song - Subways Of Your Mind"
    assert result.matched_database == "Shazam"
    assert result.confidence == 1.0
    assert result.offset_seconds == 12.5
    assert result.details_json == '{"isrc": "US12345"}'
    assert result.aligned_hashes == 18
    assert result.raw_hashes == 42


@pytest.mark.parametrize(
    ("overrides", "error_match"),
    [
        ({"engine": ""}, "engine cannot be empty"),
        ({"engine": "   "}, "engine cannot be empty"),
        ({"matched_track": ""}, "matched_track cannot be empty"),
        ({"matched_track": " \t "}, "matched_track cannot be empty"),
        ({"matched_database": ""}, "matched_database cannot be empty"),
        ({"matched_database": "   "}, "matched_database cannot be empty"),
        ({"confidence": 1.5}, "confidence must be between 0.0 and 1.0"),
        ({"confidence": -0.1}, "confidence must be between 0.0 and 1.0"),
        ({"aligned_hashes": -1}, "aligned_hashes must be >= 0"),
        ({"raw_hashes": -1}, "raw_hashes must be >= 0"),
    ],
)
def test_cloud_match_result_validation(
    overrides: dict[str, object], error_match: str
) -> None:
    """Verify validation boundaries on CloudMatchResult."""
    kwargs: dict[str, object] = {
        "engine": "shazam",
        "matched_track": "Song",
        "matched_database": "DB",
        "confidence": 0.5,
    }
    kwargs.update(overrides)
    with pytest.raises(ConfigurationError, match=error_match):
        CloudMatchResult(**kwargs)


def test_recognition_engine_protocol() -> None:
    """Verify runtime checkability of RecognitionEngine protocol."""
    engine = MockCompliantEngine()
    assert isinstance(engine, RecognitionEngine)
    assert engine.engine_name == "mock_engine"
    assert engine.is_available is True

    bad_engine = MockNonCompliantEngine()
    assert not isinstance(bad_engine, RecognitionEngine)
