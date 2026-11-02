"""Unit tests for VariationSynthesizerService and ephemeral file lifecycle."""
from __future__ import annotations

import math
from pathlib import Path
import threading
from unittest.mock import MagicMock, patch
import pytest

from src.core.process.runner import ProcessResult
from src.core.synthesizer import (
    AudioVariation,
    VariationSynthesizerCancelledError,
    VariationSynthesizerError,
    VariationSynthesizerService,
)


@pytest.fixture
def dummy_audio_file(tmp_path: Path) -> Path:
    """Create a mock audio file on disk."""
    audio = tmp_path / "candidate_song.mp3"
    audio.write_bytes(b"MOCK_MP3_DATA_FOR_SYNTH_TESTS")
    return audio


def test_pitch_and_drift_scale_calculations() -> None:
    """Verify mathematical conversions for semitone pitch and percentage speed drift."""
    service = VariationSynthesizerService()

    # Semitone pitch scales: 2^(semitones / 12)
    assert math.isclose(service.calculate_pitch_scale(0.0), 1.0, rel_tol=1e-5)
    assert math.isclose(service.calculate_pitch_scale(12.0), 2.0, rel_tol=1e-5)
    assert math.isclose(
        service.calculate_pitch_scale(-12.0), 0.5, rel_tol=1e-5)
    assert math.isclose(service.calculate_pitch_scale(1.0),
                        1.059463, rel_tol=1e-5)
    assert math.isclose(service.calculate_pitch_scale(-1.0),
                        0.943874, rel_tol=1e-5)

    # Speed drift scales: 1 + (drift / 100)
    assert math.isclose(service.calculate_drift_scale(0.0), 1.0, rel_tol=1e-5)
    assert math.isclose(service.calculate_drift_scale(
        4.167), 1.04167, rel_tol=1e-5)
    assert math.isclose(
        service.calculate_drift_scale(-2.0), 0.98, rel_tol=1e-5)


def test_filtergraph_construction() -> None:
    """Verify FFmpeg filtergraph string generation."""
    service = VariationSynthesizerService()

    # Speed drift filter: asetrate + aresample
    drift_filter = service.build_speed_drift_filter(4.167, sample_rate=44100)
    assert "asetrate=45938" in drift_filter  # 44100 * 1.04167 = 45937.6 -> 45938
    assert "aresample=44100" in drift_filter

    # Rubberband semitone filter
    rb_filter = service.build_semitone_filter(1.0, use_rubberband=True)
    assert "rubberband=pitch=1.059463:tempo=1.0" in rb_filter

    # Fallback semitone filter: asetrate + atempo + aresample
    fb_filter = service.build_semitone_filter(
        1.0, use_rubberband=False, sample_rate=44100)
    assert "asetrate=" in fb_filter
    assert "atempo=" in fb_filter
    assert "aresample=44100" in fb_filter


def test_synthesize_variation_validations(tmp_path: Path) -> None:
    """Verify input file and parameter validation guards."""
    service = VariationSynthesizerService(
        workspace_temp_dir=tmp_path / "temp_synth")

    # Non-existent file
    with pytest.raises(VariationSynthesizerError, match="Input audio file does not exist"):
        service.synthesize_variation(
            tmp_path / "missing.wav", "speed_drift", 2.0)

    # Invalid variation type
    valid_file = tmp_path / "valid.mp3"
    valid_file.write_bytes(b"DATA")
    with pytest.raises(VariationSynthesizerError, match="Unknown variation_type"):
        service.synthesize_variation(valid_file, "invalid_type", 2.0)


def test_synthesize_variation_execution(dummy_audio_file: Path, tmp_path: Path) -> None:
    """Verify successful invocation of FFmpeg runner with proper command arguments."""
    mock_runner = MagicMock()
    mock_locator = MagicMock()
    ffmpeg_exe = tmp_path / "bin" / "ffmpeg.exe"
    mock_locator.locate.return_value = ffmpeg_exe

    temp_dir = tmp_path / "custom_temp"
    service = VariationSynthesizerService(
        runner=mock_runner, locator=mock_locator, workspace_temp_dir=temp_dir
    )

    # Mock runner simulating FFmpeg writing output file
    def _fake_run(cmd, timeout=None):
        out_path = Path(cmd[-1])
        out_path.write_bytes(b"MOCK_WAV_OUTPUT")
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run.side_effect = _fake_run

    variation = service.synthesize_variation(
        dummy_audio_file,
        variation_type="speed_drift",
        parameter_value=4.167,
    )

    assert variation.candidate_path == dummy_audio_file.resolve()
    assert variation.variation_path.exists()
    assert variation.variation_type == "speed_drift"
    assert variation.parameter_value == 4.167
    assert "Speed Drift (+4.17%)" in variation.label

    # Verify command structure
    called_cmd = mock_runner.run.call_args[0][0]
    assert str(ffmpeg_exe) == called_cmd[0]
    assert "-filter:a" in called_cmd
    assert "pcm_s16le" in called_cmd


def test_synthesize_variation_error_cleanup(dummy_audio_file: Path, tmp_path: Path) -> None:
    """Verify that failed FFmpeg executions clean up temporary target files."""
    mock_runner = MagicMock()
    mock_locator = MagicMock()
    mock_locator.locate.return_value = Path("ffmpeg.exe")

    service = VariationSynthesizerService(
        runner=mock_runner, locator=mock_locator, workspace_temp_dir=tmp_path
    )

    # Runner exits with error code and leaves partial file
    def _failing_run(cmd, timeout=None):
        out_path = Path(cmd[-1])
        out_path.write_bytes(b"PARTIAL_BROKEN_FILE")
        return ProcessResult(returncode=1, stdout="", stderr="Corrupt input frame", command=tuple(cmd))

    mock_runner.run.side_effect = _failing_run

    with pytest.raises(VariationSynthesizerError, match="FFmpeg variation synthesis failed"):
        service.synthesize_variation(dummy_audio_file, "speed_drift", 2.0)

    # Confirm no orphan file remains in temp_dir
    assert len(list(tmp_path.glob("*.wav"))) == 0


def test_temporary_variation_lifecycle(dummy_audio_file: Path, tmp_path: Path) -> None:
    """Verify context manager guarantees deletion of ephemeral variation file upon exit."""
    mock_runner = MagicMock()
    mock_locator = MagicMock()
    mock_locator.locate.return_value = Path("ffmpeg.exe")

    service = VariationSynthesizerService(
        runner=mock_runner, locator=mock_locator, workspace_temp_dir=tmp_path
    )

    def _fake_run(cmd, timeout=None):
        out_path = Path(cmd[-1])
        out_path.write_bytes(b"TEMP_WAV")
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run.side_effect = _fake_run

    captured_path: Path | None = None
    with service.temporary_variation(dummy_audio_file, "semitone_pitch", 1.0) as var:
        captured_path = var.variation_path
        assert captured_path.exists()
        assert "Pitch Shift (+1.0 st)" in var.label

    # Outside context: file must be unlinked
    assert captured_path is not None
    assert not captured_path.exists()

    # Even on exception inside context, file must be unlinked
    with pytest.raises(RuntimeError, match="Interrupted within context"):
        with service.temporary_variation(dummy_audio_file, "semitone_pitch", -1.0) as var:
            captured_path = var.variation_path
            assert captured_path.exists()
            raise RuntimeError("Interrupted within context")

    assert not captured_path.exists()


def test_iterate_ephemeral_variations(dummy_audio_file: Path, tmp_path: Path) -> None:
    """Verify generator yields variations sequentially and purges previous file before next."""
    mock_runner = MagicMock()
    mock_locator = MagicMock()
    mock_locator.locate.return_value = Path("ffmpeg.exe")

    service = VariationSynthesizerService(
        runner=mock_runner, locator=mock_locator, workspace_temp_dir=tmp_path
    )

    def _fake_run(cmd, timeout=None):
        out_path = Path(cmd[-1])
        out_path.write_bytes(b"TEMP_WAV")
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run.side_effect = _fake_run

    seen_variations: list[AudioVariation] = []
    # Test with 2 speed drift and 2 semitone steps (including a 0.0 step that should be skipped)
    drifts = (-2.0, 0.0, 4.167)
    semitones = (-1.0, 0.0, 1.0)

    for var in service.iterate_ephemeral_variations(
        dummy_audio_file,
        semitone_steps=semitones,
        speed_drift_steps=drifts,
    ):
        seen_variations.append(var)
        # Active variation file must exist right now
        assert var.variation_path.exists()
        # Exactly 1 variation file should exist in the temp directory at any instant
        assert len(list(tmp_path.glob("*.wav"))) == 1

    # Total yielded: 2 drifts + 2 semitones = 4 (0.0 steps skipped)
    assert len(seen_variations) == 4
    # All variations must be deleted after loop termination
    assert len(list(tmp_path.glob("*.wav"))) == 0


def test_iterate_ephemeral_variations_cancellation(dummy_audio_file: Path, tmp_path: Path) -> None:
    """Verify cancellation token gracefully stops generator and cleans up."""
    mock_runner = MagicMock()
    mock_locator = MagicMock()
    mock_locator.locate.return_value = Path("ffmpeg.exe")

    service = VariationSynthesizerService(
        runner=mock_runner, locator=mock_locator, workspace_temp_dir=tmp_path
    )

    def _fake_run(cmd, timeout=None):
        out_path = Path(cmd[-1])
        out_path.write_bytes(b"TEMP_WAV")
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run.side_effect = _fake_run

    cancel_event = threading.Event()
    gen = service.iterate_ephemeral_variations(
        dummy_audio_file,
        semitone_steps=(-1.0, 1.0),
        speed_drift_steps=(-2.0, 2.0),
        cancel_token=cancel_event,
    )

    # First variation succeeds
    var1 = next(gen)
    assert var1.variation_type == "speed_drift"

    # Set cancel token before next
    cancel_event.set()
    with pytest.raises(VariationSynthesizerCancelledError):
        next(gen)

    # Confirm all temp files were purged
    assert len(list(tmp_path.glob("*.wav"))) == 0
