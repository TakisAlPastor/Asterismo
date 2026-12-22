"""Unit tests for VariationSynthesizerService and ephemeral file lifecycle."""
from __future__ import annotations

import math
import os
from pathlib import Path
import threading
import time
from unittest.mock import MagicMock
import pytest

from src.core.process.binary_locator import BinaryLocator
from src.core.process.runner import BinaryProcessResult, ProcessResult, SilentProcessRunner
from src.core.synthesizer import (
    AudioVariation,
    VariationSynthesizerCancelledError,
    VariationSynthesizerError,
    VariationSynthesizerService,
)


def _mock_deps() -> tuple[MagicMock, MagicMock]:
    """Return spec-constrained MagicMocks for SilentProcessRunner and BinaryLocator."""
    return MagicMock(spec=SilentProcessRunner), MagicMock(spec=BinaryLocator)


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
    mock_runner, mock_locator = _mock_deps()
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
    mock_runner, mock_locator = _mock_deps()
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
    mock_runner, mock_locator = _mock_deps()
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
    mock_runner, mock_locator = _mock_deps()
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
    mock_runner, mock_locator = _mock_deps()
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
    mock_runner, mock_locator = _mock_deps()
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
    mock_runner, mock_locator = _mock_deps()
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
    mock_runner, mock_locator = _mock_deps()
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
    mock_runner, mock_locator = _mock_deps()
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
    mock_runner, mock_locator = _mock_deps()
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
    mock_runner, mock_locator = _mock_deps()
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
    rb_filter = mock_runner.run_binary.call_args_list[0][0][0]
    rb_filter_val = rb_filter[rb_filter.index("-filter:a") + 1]
    assert rb_filter_val.startswith("aformat=channel_layouts=mono,rubberband=")

    pcm_fb, label_fb = service.synthesize_variation_pcm(
        dummy_audio_file,
        variation_type="semitone_pitch",
        parameter_value=1.0,
        use_rubberband=False,
    )
    assert pcm_fb == b"\x10\x00\x20\x00"
    assert label_fb == "Pitch Shift (+1.0 st)"
    fb_cmd = mock_runner.run_binary.call_args_list[1][0][0]
    fb_filter_val = fb_cmd[fb_cmd.index("-filter:a") + 1]
    assert fb_filter_val.startswith("aformat=channel_layouts=mono,aresample=11025,asetrate=")
    assert "atempo=" in fb_filter_val
    assert list(temp_dir.glob("*.wav")) == []


def test_synthesize_variation_pcm_error_and_cancel_raise_typed_errors(
    dummy_audio_file: Path, tmp_path: Path
) -> None:
    """Verify PCM synthesis raises typed errors on FFmpeg failure and cancellation."""
    mock_runner, mock_locator = _mock_deps()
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
    mock_runner, mock_locator = _mock_deps()
    ffmpeg_exe = tmp_path / "ffmpeg"
    ffmpeg_exe.write_bytes(b"fake")
    mock_locator.locate.return_value = ffmpeg_exe

    mock_runner.run.return_value = ProcessResult(
        returncode=0,
        stdout=" ... rubberband        A->A\n",
        stderr="",
        command=(str(ffmpeg_exe), "-filters"),
    )

    lock = threading.Lock()
    pitch_done_count = 0
    pitches_done = threading.Event()
    drift_pos_done = threading.Event()

    def _ordered_run_binary(cmd, timeout=None, cancel_event=None):
        nonlocal pitch_done_count
        filter_str = cmd[cmd.index("-filter:a") + 1]
        # Invert completion order deterministically: pitches -> +4.167% -> -2.0%
        if "asetrate=10804" in filter_str:
            drift_pos_done.wait(timeout=2.0)
        elif "asetrate=11484" in filter_str:
            pitches_done.wait(timeout=2.0)
            drift_pos_done.set()
        else:
            with lock:
                pitch_done_count += 1
                if pitch_done_count >= 2:
                    pitches_done.set()
        return BinaryProcessResult(
            returncode=0,
            stdout=filter_str.encode("utf-8"),
            stderr="",
            command=tuple(cmd),
        )

    mock_runner.run_binary.side_effect = _ordered_run_binary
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
    mock_runner, mock_locator = _mock_deps()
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


def test_synthesize_variation_preserves_44100_wav_defaults_for_cloud_long_scan(
    dummy_audio_file: Path, tmp_path: Path
) -> None:
    """Verify cloud-compatible WAV synthesis still defaults to 44.1 kHz without PCM mono prefix."""
    mock_runner, mock_locator = _mock_deps()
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
    assert not called_cmd[called_cmd.index("-filter:a") + 1].startswith("aformat=")
    assert variation.variation_path.suffix == ".wav"


def test_iter_variations_pcm_parallel_deterministic_order_and_skips_zero(
    dummy_audio_file: Path, tmp_path: Path
) -> None:
    """Verify iter_variations_pcm_parallel yields speed drifts then semitone shifts, skipping 0.0."""
    mock_runner, mock_locator = _mock_deps()
    ffmpeg_exe = tmp_path / "ffmpeg"
    ffmpeg_exe.write_bytes(b"fake")
    mock_locator.locate.return_value = ffmpeg_exe

    mock_runner.run.return_value = ProcessResult(
        returncode=0,
        stdout=" ... rubberband        A->A\n",
        stderr="",
        command=(str(ffmpeg_exe), "-filters"),
    )

    second_done = threading.Event()

    def _out_of_order_run_binary(cmd, timeout=None, cancel_event=None):
        filter_str = cmd[cmd.index("-filter:a") + 1]
        # Force second item (+4.167%) to complete before first item (-2.0%) within window=2
        if "asetrate=10804" in filter_str:
            second_done.wait(timeout=2.0)
        elif "asetrate=11484" in filter_str:
            second_done.set()
        return BinaryProcessResult(
            returncode=0,
            stdout=bytearray(filter_str.encode("utf-8")),
            stderr="",
            command=tuple(cmd),
        )

    mock_runner.run_binary.side_effect = _out_of_order_run_binary
    service = VariationSynthesizerService(
        runner=mock_runner, locator=mock_locator, workspace_temp_dir=tmp_path
    )

    yielded = list(
        service.iter_variations_pcm_parallel(
            dummy_audio_file,
            speed_drift_steps=(-2.0, 0.0, 4.167),
            semitone_steps=(-1.0, 0.0, 1.0),
            max_workers=2,
        )
    )

    assert [label for _, label in yielded] == [
        "Speed Drift (-2.00%)",
        "Speed Drift (+4.17%)",
        "Pitch Shift (-1.0 st)",
        "Pitch Shift (+1.0 st)",
    ]
    assert all(isinstance(pcm, bytearray) for pcm, _ in yielded)

    # All-zero steps yield nothing
    assert (
        list(
            service.iter_variations_pcm_parallel(
                dummy_audio_file,
                speed_drift_steps=(0.0,),
                semitone_steps=(0.0,),
            )
        )
        == []
    )


def test_iter_variations_pcm_parallel_enforces_bounded_backpressure_window(
    dummy_audio_file: Path, tmp_path: Path
) -> None:
    """Verify in-flight + buffered PCM items never exceed max_workers while consumer pauses."""
    mock_runner, mock_locator = _mock_deps()
    mock_locator.locate.return_value = tmp_path / "ffmpeg"

    lock = threading.Lock()
    started_count = 0
    active_count = 0
    max_active = 0

    def _counting_run_binary(cmd, timeout=None, cancel_event=None):
        nonlocal started_count, active_count, max_active
        with lock:
            started_count += 1
            active_count += 1
            max_active = max(max_active, active_count)
        try:
            time.sleep(0.01)
            filter_str = cmd[cmd.index("-filter:a") + 1]
            return BinaryProcessResult(
                returncode=0,
                stdout=bytearray(filter_str.encode("utf-8")),
                stderr="",
                command=tuple(cmd),
            )
        finally:
            with lock:
                active_count -= 1

    mock_runner.run_binary.side_effect = _counting_run_binary
    service = VariationSynthesizerService(
        runner=mock_runner, locator=mock_locator, workspace_temp_dir=tmp_path
    )

    drifts = (-4.0, -2.0, -1.0, 1.0, 2.0, 4.167)
    gen = service.iter_variations_pcm_parallel(
        dummy_audio_file,
        speed_drift_steps=drifts,
        semitone_steps=(),
        max_workers=2,
    )

    first_pcm, first_label = next(gen)
    assert first_label == "Speed Drift (-4.00%)"
    assert isinstance(first_pcm, bytearray)

    # Pause while consumer holds item 0: at most max_workers (2) tasks may have been submitted
    time.sleep(0.08)
    with lock:
        started_while_paused = started_count
    assert started_while_paused <= 2

    remaining_labels = [label for _, label in gen]
    assert len(remaining_labels) == len(drifts) - 1
    assert max_active <= 2
    assert started_count == len(drifts)


def test_iter_variations_pcm_parallel_nonblocking_cancel(
    dummy_audio_file: Path, tmp_path: Path
) -> None:
    """Verify cancelling iter_variations_pcm_parallel exits promptly without waiting for stuck workers."""
    mock_runner, mock_locator = _mock_deps()
    mock_locator.locate.return_value = tmp_path / "ffmpeg"

    release_worker = threading.Event()
    worker_started = threading.Event()
    cancel_token = threading.Event()

    def _blocking_run_binary(cmd, timeout=None, cancel_event=None):
        worker_started.set()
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
            list(
                service.iter_variations_pcm_parallel(
                    dummy_audio_file,
                    speed_drift_steps=(-4.0, -2.0, 2.0, 4.167),
                    semitone_steps=(),
                    max_workers=2,
                    cancel_token=cancel_token,
                )
            )
    finally:
        elapsed = time.monotonic() - started
        release_worker.set()
        canceller.join(timeout=1.0)

    assert elapsed < 1.5


def test_iter_variations_pcm_parallel_early_close_and_worker_error_cleanup(
    dummy_audio_file: Path, tmp_path: Path
) -> None:
    """Verify early close() and worker exceptions shut down the pool promptly without blocking."""
    mock_runner, mock_locator = _mock_deps()
    mock_locator.locate.return_value = tmp_path / "ffmpeg"

    service = VariationSynthesizerService(
        runner=mock_runner, locator=mock_locator, workspace_temp_dir=tmp_path
    )

    # Part A: early break / close() while second worker is still blocked
    release_stuck = threading.Event()
    stuck_started = threading.Event()

    def _first_fast_rest_stuck(cmd, timeout=None, cancel_event=None):
        filter_str = cmd[cmd.index("-filter:a") + 1]
        if "asetrate=10584" in filter_str:  # -4.0%
            return BinaryProcessResult(
                returncode=0, stdout=bytearray(b"fast_0"), stderr="", command=tuple(cmd)
            )
        stuck_started.set()
        release_stuck.wait(timeout=4.0)
        return BinaryProcessResult(
            returncode=0, stdout=bytearray(b"slow"), stderr="", command=tuple(cmd)
        )

    mock_runner.run_binary.side_effect = _first_fast_rest_stuck
    gen = service.iter_variations_pcm_parallel(
        dummy_audio_file,
        speed_drift_steps=(-4.0, -2.0, 2.0, 4.167),
        semitone_steps=(),
        max_workers=2,
    )
    started = time.monotonic()
    try:
        pcm0, label0 = next(gen)
        assert pcm0 == b"fast_0"
        assert label0 == "Speed Drift (-4.00%)"
        stuck_started.wait(timeout=2.0)
        close_start = time.monotonic()
        gen.close()
        close_elapsed = time.monotonic() - close_start
    finally:
        release_stuck.set()
    assert close_elapsed < 1.0
    assert (time.monotonic() - started) < 2.0

    # Part B: worker failure shuts down pool promptly while sibling worker is blocked
    release_sibling = threading.Event()
    sibling_started = threading.Event()

    def _first_fails_sibling_blocks(cmd, timeout=None, cancel_event=None):
        filter_str = cmd[cmd.index("-filter:a") + 1]
        if "asetrate=10584" in filter_str:
            sibling_started.wait(timeout=2.0)
            return BinaryProcessResult(
                returncode=1, stdout=b"", stderr="boom_ffmpeg", command=tuple(cmd)
            )
        sibling_started.set()
        release_sibling.wait(timeout=4.0)
        return BinaryProcessResult(returncode=0, stdout=b"ok", stderr="", command=tuple(cmd))

    mock_runner.run_binary.side_effect = _first_fails_sibling_blocks
    err_start = time.monotonic()
    try:
        with pytest.raises(VariationSynthesizerError, match="boom_ffmpeg"):
            list(
                service.iter_variations_pcm_parallel(
                    dummy_audio_file,
                    speed_drift_steps=(-4.0, -2.0, 2.0),
                    semitone_steps=(),
                    max_workers=2,
                )
            )
    finally:
        err_elapsed = time.monotonic() - err_start
        release_sibling.set()

    assert err_elapsed < 1.5


def test_synthesize_variations_pcm_parallel_delegates_to_iter_for_backwards_compat(
    dummy_audio_file: Path, tmp_path: Path
) -> None:
    """Verify synthesize_variations_pcm_parallel delegates to iter_variations_pcm_parallel."""
    mock_runner, mock_locator = _mock_deps()
    mock_locator.locate.return_value = tmp_path / "ffmpeg"
    mock_runner.run_binary.return_value = BinaryProcessResult(
        returncode=0,
        stdout=bytearray(b"\x01\x00"),
        stderr="",
        command=("ffmpeg",),
    )

    service = VariationSynthesizerService(
        runner=mock_runner, locator=mock_locator, workspace_temp_dir=tmp_path
    )

    result_list = service.synthesize_variations_pcm_parallel(
        dummy_audio_file,
        speed_drift_steps=(-2.0, 2.0),
        semitone_steps=(),
        max_workers=2,
    )
    iter_list = list(
        service.iter_variations_pcm_parallel(
            dummy_audio_file,
            speed_drift_steps=(-2.0, 2.0),
            semitone_steps=(),
            max_workers=2,
        )
    )

    assert isinstance(result_list, list)
    assert result_list == iter_list
    assert [label for _, label in result_list] == [
        "Speed Drift (-2.00%)",
        "Speed Drift (+2.00%)",
    ]
