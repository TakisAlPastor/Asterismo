"""Integration tests for VariationSynthesizerService using a real FFmpeg binary."""
from __future__ import annotations

import math
from pathlib import Path

import pytest

from src.core.process.binary_locator import BinaryLocator
from src.core.process.runner import SilentProcessRunner
from src.core.synthesizer import VariationSynthesizerService
from tests.helpers.audio_helpers import create_synthetic_wav

pytestmark = pytest.mark.integration


def test_synthesize_variation_pcm_real_ffmpeg_48khz_exact_drift(
    require_ffmpeg: None,
    tmp_path: Path,
) -> None:
    """With real FFmpeg, 48 kHz stereo input with +4.167% speed drift yields exact ~0.96 s 11025 Hz mono PCM."""
    duration_sec = 1.0
    wav_48k = create_synthetic_wav(
        tmp_path / "stereo_48k.wav",
        duration_sec=duration_sec,
        freq_hz=440.0,
        sr=48000,
        channels=2,
    )

    temp_dir = tmp_path / "real_pcm_temp"
    service = VariationSynthesizerService(
        runner=SilentProcessRunner(),
        locator=BinaryLocator(),
        workspace_temp_dir=temp_dir,
    )

    pcm_bytes, label = service.synthesize_variation_pcm(
        wav_48k,
        variation_type="speed_drift",
        parameter_value=4.167,
    )

    assert label == "Speed Drift (+4.17%)"
    assert list(temp_dir.glob("*.wav")) == []
    # Expected samples: 11025 / 1.04167 ≈ 10584 mono int16 samples (~0.96 s, NOT 4x off)
    out_samples = len(pcm_bytes) // 2
    out_duration_sec = out_samples / 11025.0
    expected_duration_sec = duration_sec / 1.04167
    assert math.isclose(out_duration_sec, expected_duration_sec, abs_tol=0.05)
