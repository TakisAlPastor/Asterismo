"""Unit tests for VariationSynthesizerService and ephemeral file lifecycle."""
from __future__ import annotations

import math
from pathlib import Path
import struct
import threading
import time
from unittest.mock import MagicMock, patch
import wave
import pytest

from src.core.process.binary_locator import BinaryLocator
from src.core.process.runner import BinaryProcessResult, ProcessResult, SilentProcessRunner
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
        if "-filters" in cmd:
            return ProcessResult(returncode=0, stdout="rubberband", stderr="", command=tuple(cmd))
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
        if "-filters" in cmd:
            return ProcessResult(returncode=0, stdout="rubberband", stderr="", command=tuple(cmd))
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
        if "-filters" in cmd:
            return ProcessResult(returncode=0, stdout="rubberband", stderr="", command=tuple(cmd))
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


def test_has_rubberband_filter_probes_and_caches_by_path_and_mtime(tmp_path: Path) -> None:
    """Verify has_rubberband_filter probes ffmpeg -filters once per (path, mtime_ns) and re-probes on mtime change."""
    mock_runner = MagicMock()
    mock_locator = MagicMock()
    ffmpeg_exe = tmp_path / "ffmpeg"
    ffmpeg_exe.write_bytes(b"v1")

    mock_runner.run.return_value = ProcessResult(
        returncode=0,
        stdout=" ... rubberband        A->A      Apply time-stretching\n",
        stderr="",
        command=(str(ffmpeg_exe), "-filters"),
    )

    service = VariationSynthesizerService(
        runner=mock_runner, locator=mock_locator, workspace_temp_dir=tmp_path
    )

    # First probe hits runner
    assert service.has_rubberband_filter(ffmpeg_exe) is True
    assert mock_runner.run.call_count == 1
    assert mock_runner.run.call_args[0][0] == [str(ffmpeg_exe), "-filters"]

    # Second call with same file and mtime uses cache
    assert service.has_rubberband_filter(ffmpeg_exe) is True
    assert mock_runner.run.call_count == 1

    # Bump mtime to simulate binary replacement -> cache invalidated, re-probed
    import os

    st = ffmpeg_exe.stat()
    os.utime(ffmpeg_exe, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    mock_runner.run.return_value = ProcessResult(
        returncode=0,
        stdout=" ... atempo            A->A      Adjust audio tempo\n",
        stderr="",
        command=(str(ffmpeg_exe), "-filters"),
    )

    assert service.has_rubberband_filter(ffmpeg_exe) is False
    assert mock_runner.run.call_count == 2


def test_synthesize_semitone_falls_back_when_rubberband_unavailable(
    dummy_audio_file: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Verify semitone_pitch falls back to asetrate+atempo+aresample and logs a warning when rubberband is absent."""
    mock_runner = MagicMock()
    mock_locator = MagicMock()
    ffmpeg_exe = tmp_path / "ffmpeg"
    ffmpeg_exe.write_bytes(b"fake-ffmpeg")
    mock_locator.locate.return_value = ffmpeg_exe

    synth_commands: list[list[str]] = []

    def _fake_run(cmd, timeout=None):
        if "-filters" in cmd:
            return ProcessResult(
                returncode=0,
                stdout=" ... atempo            A->A      Adjust audio tempo\n",
                stderr="",
                command=tuple(cmd),
            )
        synth_commands.append(list(cmd))
        out_path = Path(cmd[-1])
        out_path.write_bytes(b"FALLBACK_WAV")
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run.side_effect = _fake_run
    service = VariationSynthesizerService(
        runner=mock_runner, locator=mock_locator, workspace_temp_dir=tmp_path
    )

    with caplog.at_level("WARNING"):
        variation = service.synthesize_variation(
            dummy_audio_file,
            variation_type="semitone_pitch",
            parameter_value=1.0,
            use_rubberband=True,
        )

    assert variation.variation_path.exists()
    assert len(synth_commands) == 1
    filter_idx = synth_commands[0].index("-filter:a") + 1
    filter_str = synth_commands[0][filter_idx]
    assert "rubberband" not in filter_str
    assert "asetrate=" in filter_str
    assert "atempo=" in filter_str
    assert "aresample=" in filter_str
    assert any("rubberband" in rec.message.lower() for rec in caplog.records)


def test_synthesize_semitone_uses_rubberband_and_caches_across_calls(
    dummy_audio_file: Path, tmp_path: Path
) -> None:
    """Verify semitone_pitch probes once and uses rubberband across multiple variations."""
    mock_runner = MagicMock()
    mock_locator = MagicMock()
    ffmpeg_exe = tmp_path / "ffmpeg"
    ffmpeg_exe.write_bytes(b"fake-ffmpeg")
    mock_locator.locate.return_value = ffmpeg_exe

    probe_calls = 0
    synth_filters: list[str] = []

    def _fake_run(cmd, timeout=None):
        nonlocal probe_calls
        if "-filters" in cmd:
            probe_calls += 1
            return ProcessResult(
                returncode=0,
                stdout=" ... rubberband        A->A      Apply time-stretching\n",
                stderr="",
                command=tuple(cmd),
            )
        filter_idx = cmd.index("-filter:a") + 1
        synth_filters.append(cmd[filter_idx])
        Path(cmd[-1]).write_bytes(b"RB_WAV")
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run.side_effect = _fake_run
    service = VariationSynthesizerService(
        runner=mock_runner, locator=mock_locator, workspace_temp_dir=tmp_path
    )

    service.synthesize_variation(dummy_audio_file, "semitone_pitch", 1.0, use_rubberband=True)
    service.synthesize_variation(dummy_audio_file, "semitone_pitch", -1.0, use_rubberband=True)

    assert probe_calls == 1
    assert len(synth_filters) == 2
    assert all("rubberband=" in f for f in synth_filters)


def test_synthesize_semitone_bypasses_probe_when_use_rubberband_false(
    dummy_audio_file: Path, tmp_path: Path
) -> None:
    """Verify explicit use_rubberband=False skips ffmpeg -filters probe."""
    mock_runner = MagicMock()
    mock_locator = MagicMock()
    ffmpeg_exe = tmp_path / "ffmpeg"
    ffmpeg_exe.write_bytes(b"fake-ffmpeg")
    mock_locator.locate.return_value = ffmpeg_exe

    commands: list[list[str]] = []

    def _fake_run(cmd, timeout=None):
        commands.append(list(cmd))
        Path(cmd[-1]).write_bytes(b"WAV")
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run.side_effect = _fake_run
    service = VariationSynthesizerService(
        runner=mock_runner, locator=mock_locator, workspace_temp_dir=tmp_path
    )

    service.synthesize_variation(
        dummy_audio_file,
        variation_type="semitone_pitch",
        parameter_value=1.0,
        use_rubberband=False,
    )

    assert len(commands) == 1
    assert "-filters" not in commands[0]
    filter_str = commands[0][commands[0].index("-filter:a") + 1]
    assert "asetrate=" in filter_str
    assert "atempo=" in filter_str
    assert "aresample=" in filter_str


def test_synthesize_variation_pcm_speed_drift_normalizes_before_asetrate_and_writes_no_wav(
    dummy_audio_file: Path, tmp_path: Path
) -> None:
    """Verify local-only speed drift normalizes to mono 11025 Hz before asetrate with zero temp WAVs."""
    mock_runner = MagicMock()
    mock_locator = MagicMock()
    ffmpeg_exe = tmp_path / "ffmpeg"
    mock_locator.locate.return_value = ffmpeg_exe

    mock_runner.run_binary.return_value = BinaryProcessResult(
        returncode=0,
        stdout=b"\x01\x00\x02\x00",
        stderr="",
        command=(str(ffmpeg_exe),),
    )

    temp_dir = tmp_path / "pcm_temp"
    service = VariationSynthesizerService(
        runner=mock_runner, locator=mock_locator, workspace_temp_dir=temp_dir
    )

    pcm_bytes, label = service.synthesize_variation_pcm(
        dummy_audio_file,
        variation_type="speed_drift",
        parameter_value=4.167,
    )

    assert pcm_bytes == b"\x01\x00\x02\x00"
    assert label == "Speed Drift (+4.17%)"
    assert list(temp_dir.glob("*.wav")) == []

    called_cmd = mock_runner.run_binary.call_args[0][0]
    filter_str = called_cmd[called_cmd.index("-filter:a") + 1]
    # 11025 * 1.04167 = 11484.41175 -> 11484; aresample=11025 MUST precede asetrate=11484
    assert filter_str == (
        "aformat=channel_layouts=mono,aresample=11025,asetrate=11484,aresample=11025"
    )
    assert "-f" in called_cmd and called_cmd[called_cmd.index("-f") + 1] == "s16le"
    assert "-ac" in called_cmd and called_cmd[called_cmd.index("-ac") + 1] == "1"
    assert "-ar" in called_cmd and called_cmd[called_cmd.index("-ar") + 1] == "11025"
    assert called_cmd[-1] == "-"


def test_synthesize_variation_pcm_semitone_mono_rubberband_and_fallback(
    dummy_audio_file: Path, tmp_path: Path
) -> None:
    """Verify PCM semitone synthesis uses mono rubberband when available and mono fallback otherwise."""
    mock_runner = MagicMock()
    mock_locator = MagicMock()
    ffmpeg_exe = tmp_path / "ffmpeg"
    ffmpeg_exe.write_bytes(b"fake")
    mock_locator.locate.return_value = ffmpeg_exe

    mock_runner.run.return_value = ProcessResult(
        returncode=0,
        stdout=" ... rubberband        A->A      Apply time-stretching\n",
        stderr="",
        command=(str(ffmpeg_exe), "-filters"),
    )
    mock_runner.run_binary.return_value = BinaryProcessResult(
        returncode=0,
        stdout=b"\x10\x00\x20\x00",
        stderr="",
        command=(str(ffmpeg_exe),),
    )

    temp_dir = tmp_path / "pcm_rb_temp"
    service = VariationSynthesizerService(
        runner=mock_runner, locator=mock_locator, workspace_temp_dir=temp_dir
    )

    pcm_rb, label_rb = service.synthesize_variation_pcm(
        dummy_audio_file,
        variation_type="semitone_pitch",
        parameter_value=1.0,
        use_rubberband=True,
    )
    assert pcm_rb == b"\x10\x00\x20\x00"
    assert label_rb == "Pitch Shift (+1.0 st)"
    rb_cmd = mock_runner.run_binary.call_args_list[0][0][0]
    rb_filter = rb_cmd[rb_cmd.index("-filter:a") + 1]
    assert rb_filter == (
        "aformat=channel_layouts=mono,rubberband=pitch=1.059463:tempo=1.0,aresample=11025"
    )

    pcm_fb, label_fb = service.synthesize_variation_pcm(
        dummy_audio_file,
        variation_type="semitone_pitch",
        parameter_value=1.0,
        use_rubberband=False,
    )
    assert pcm_fb == b"\x10\x00\x20\x00"
    assert label_fb == "Pitch Shift (+1.0 st)"
    fb_cmd = mock_runner.run_binary.call_args_list[1][0][0]
    fb_filter = fb_cmd[fb_cmd.index("-filter:a") + 1]
    assert fb_filter == (
        "aformat=channel_layouts=mono,aresample=11025,asetrate=11681,atempo=0.943874,aresample=11025"
    )
    assert list(temp_dir.glob("*.wav")) == []


def test_synthesize_variation_pcm_error_and_cancel_raise_typed_errors(
    dummy_audio_file: Path, tmp_path: Path
) -> None:
    """Verify PCM synthesis raises typed errors on FFmpeg failure and cancellation."""
    mock_runner = MagicMock()
    mock_locator = MagicMock()
    mock_locator.locate.return_value = tmp_path / "ffmpeg"

    service = VariationSynthesizerService(
        runner=mock_runner, locator=mock_locator, workspace_temp_dir=tmp_path
    )

    mock_runner.run_binary.return_value = BinaryProcessResult(
        returncode=1,
        stdout=b"",
        stderr="decoder failure",
        command=("ffmpeg",),
    )
    with pytest.raises(VariationSynthesizerError, match="decoder failure"):
        service.synthesize_variation_pcm(dummy_audio_file, "speed_drift", 2.0)

    cancel_token = threading.Event()
    cancel_token.set()
    with pytest.raises(VariationSynthesizerCancelledError):
        service.synthesize_variation_pcm(
            dummy_audio_file, "speed_drift", 2.0, cancel_token=cancel_token
        )


def test_synthesize_variations_pcm_parallel_deterministic_order_and_skips_zero(
    dummy_audio_file: Path, tmp_path: Path
) -> None:
    """Verify parallel PCM synthesis preserves deterministic order and skips 0.0 steps."""
    mock_runner = MagicMock()
    mock_locator = MagicMock()
    ffmpeg_exe = tmp_path / "ffmpeg"
    ffmpeg_exe.write_bytes(b"fake")
    mock_locator.locate.return_value = ffmpeg_exe

    mock_runner.run.return_value = ProcessResult(
        returncode=0,
        stdout=" ... rubberband        A->A\n",
        stderr="",
        command=(str(ffmpeg_exe), "-filters"),
    )

    def _delayed_run_binary(cmd, timeout=None, cancel_event=None):
        filter_str = cmd[cmd.index("-filter:a") + 1]
        # Invert completion timing so later steps finish first
        if "asetrate=10804" in filter_str:
            time.sleep(0.06)
        elif "asetrate=11484" in filter_str:
            time.sleep(0.04)
        return BinaryProcessResult(
            returncode=0,
            stdout=filter_str.encode("utf-8"),
            stderr="",
            command=tuple(cmd),
        )

    mock_runner.run_binary.side_effect = _delayed_run_binary
    temp_dir = tmp_path / "par_temp"
    service = VariationSynthesizerService(
        runner=mock_runner, locator=mock_locator, workspace_temp_dir=temp_dir
    )

    results = service.synthesize_variations_pcm_parallel(
        dummy_audio_file,
        speed_drift_steps=(-2.0, 0.0, 4.167),
        semitone_steps=(-1.0, 0.0, 1.0),
        max_workers=3,
    )

    labels = [label for _, label in results]
    assert labels == [
        "Speed Drift (-2.00%)",
        "Speed Drift (+4.17%)",
        "Pitch Shift (-1.0 st)",
        "Pitch Shift (+1.0 st)",
    ]
    assert list(temp_dir.glob("*.wav")) == []


def test_synthesize_variations_pcm_parallel_nonblocking_cancel(
    dummy_audio_file: Path, tmp_path: Path
) -> None:
    """Verify cancelling parallel PCM synthesis returns promptly without waiting for blocked workers."""
    mock_runner = MagicMock()
    mock_locator = MagicMock()
    mock_locator.locate.return_value = tmp_path / "ffmpeg"

    release_worker = threading.Event()
    worker_started = threading.Event()
    cancel_token = threading.Event()

    def _blocking_run_binary(cmd, timeout=None, cancel_event=None):
        worker_started.set()
        # Simulate a worker that ignores cancellation for several seconds unless released
        release_worker.wait(timeout=4.0)
        return BinaryProcessResult(returncode=1, stdout=b"", stderr="", command=tuple(cmd))

    mock_runner.run_binary.side_effect = _blocking_run_binary
    service = VariationSynthesizerService(
        runner=mock_runner, locator=mock_locator, workspace_temp_dir=tmp_path
    )

    def _trigger_cancel() -> None:
        worker_started.wait(timeout=2.0)
        cancel_token.set()

    canceller = threading.Thread(target=_trigger_cancel, daemon=True)
    canceller.start()
    started = time.monotonic()
    try:
        with pytest.raises(VariationSynthesizerCancelledError):
            service.synthesize_variations_pcm_parallel(
                dummy_audio_file,
                speed_drift_steps=(-4.0, -2.0, 2.0, 4.167),
                semitone_steps=(),
                max_workers=2,
                cancel_token=cancel_token,
            )
    finally:
        elapsed = time.monotonic() - started
        release_worker.set()
        canceller.join(timeout=1.0)

    assert elapsed < 1.5


def test_synthesize_variation_pcm_real_ffmpeg_48khz_exact_drift(tmp_path: Path) -> None:
    """With real FFmpeg, 48 kHz stereo input with +4.167% speed drift yields exact ~0.96 s 11025 Hz mono PCM."""
    locator = BinaryLocator()
    if locator.locate("ffmpeg") is None:
        pytest.skip("ffmpeg not available in test environment")

    # Generate 1.0 s of 48 kHz stereo 440 Hz sine wave
    sr_in = 48000
    duration_sec = 1.0
    n_frames = int(sr_in * duration_sec)
    wav_48k = tmp_path / "stereo_48k.wav"
    frames = bytearray()
    for i in range(n_frames):
        sample = int(16000 * math.sin(2.0 * math.pi * 440.0 * i / sr_in))
        frames.extend(struct.pack("<hh", sample, sample))

    with wave.open(str(wav_48k), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr_in)
        wf.writeframes(bytes(frames))

    temp_dir = tmp_path / "real_pcm_temp"
    service = VariationSynthesizerService(
        runner=SilentProcessRunner(),
        locator=locator,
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


def test_synthesize_variation_preserves_44100_wav_defaults_for_cloud_long_scan(
    dummy_audio_file: Path, tmp_path: Path
) -> None:
    """Verify cloud-compatible WAV synthesis still defaults to 44.1 kHz without PCM mono prefix."""
    mock_runner = MagicMock()
    mock_locator = MagicMock()
    mock_locator.locate.return_value = tmp_path / "ffmpeg"

    def _fake_run(cmd, timeout=None):
        Path(cmd[-1]).write_bytes(b"WAV_44100")
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run.side_effect = _fake_run
    service = VariationSynthesizerService(
        runner=mock_runner, locator=mock_locator, workspace_temp_dir=tmp_path
    )

    variation = service.synthesize_variation(dummy_audio_file, "speed_drift", 4.167)
    called_cmd = mock_runner.run.call_args[0][0]
    assert "-ar" in called_cmd and called_cmd[called_cmd.index("-ar") + 1] == "44100"
    assert called_cmd[called_cmd.index("-filter:a") + 1] == "asetrate=45938,aresample=44100"
    assert variation.variation_path.suffix == ".wav"
