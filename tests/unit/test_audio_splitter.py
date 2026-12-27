"""Unit tests for audio splitting helpers and AudioSplitterService."""
from __future__ import annotations

import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from src.core.harvester.audio_splitter import (
    AudioSplitterCancelledError,
    AudioSplitterError,
    AudioSplitterService,
    compute_split_segments,
    format_split_piece_name,
)
from src.core.process.binary_locator import BinaryLocator
from src.core.process.runner import ProcessResult, SilentProcessRunner


# ==============================================================================
# Pure Function Tests
# ==============================================================================


def test_compute_split_segments_short_file() -> None:
    assert compute_split_segments(540.0) == []
    assert compute_split_segments(300.0) == []
    assert compute_split_segments(0.0) == []


def test_compute_split_segments_tail_merge_floor() -> None:
    # 720s or below is not strictly greater than default threshold (720s), so left whole
    assert compute_split_segments(720.0) == []
    assert compute_split_segments(600.0) == []

    # With threshold 540s: 720s yields exactly two 360s segments
    assert compute_split_segments(720.0, threshold_seconds=540) == [
        (0.0, 360.0),
        (360.0, 720.0),
    ]

    # Remainder < 360s merges into the previous segment
    assert compute_split_segments(750.0) == [(0.0, 360.0), (360.0, 750.0)]
    assert compute_split_segments(960.0) == [(0.0, 360.0), (360.0, 960.0)]

    # 1080s splits cleanly into three 360s segments
    assert compute_split_segments(1080.0) == [
        (0.0, 360.0),
        (360.0, 720.0),
        (720.0, 1080.0),
    ]


def test_format_split_piece_name() -> None:
    assert (
        format_split_piece_name("concert", 0.0, 360.0, ".mp3")
        == "concert_split_000m-006m.mp3"
    )
    assert (
        format_split_piece_name("concert", 360.0, 765.0, ".m4a")
        == "concert_split_006m-012m45s.m4a"
    )


# ==============================================================================
# AudioSplitterService Tests
# ==============================================================================


def test_probe_duration_success_and_failure(tmp_path: Path) -> None:
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = Path("/bin/ffprobe")
    service = AudioSplitterService(runner=mock_runner, locator=mock_locator)

    mock_runner.run.return_value = ProcessResult(
        returncode=0, stdout="345.678\n", stderr="", command=("ffprobe",)
    )
    assert service.probe_duration(tmp_path / "song.mp3") == pytest.approx(345.678)

    mock_runner.run.return_value = ProcessResult(
        returncode=1,
        stdout="",
        stderr="Invalid data found when processing input",
        command=("ffprobe",),
    )
    assert service.probe_duration(tmp_path / "corrupt.mp3") is None


def test_probe_duration_raises_when_ffprobe_missing(tmp_path: Path) -> None:
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = AudioSplitterService(runner=mock_runner, locator=mock_locator)

    audio = tmp_path / "long_show.mp3"
    audio.write_bytes(b"ORIGIN")
    with pytest.raises(AudioSplitterError, match="ffprobe binary not found"):
        service.probe_duration(audio)


def test_slice_segment_failure_cleans_up_part_file(tmp_path: Path) -> None:
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = tmp_path / "ffmpeg.exe"
    service = AudioSplitterService(runner=mock_runner, locator=mock_locator)

    audio = tmp_path / "long_show.mp3"
    audio.write_bytes(b"ORIGIN")
    dst = tmp_path / "out_piece.mp3"
    part = dst.with_name(dst.name + ".part")

    def _failing_slice(cmd: list[str], timeout: float | None = None) -> ProcessResult:
        part.write_bytes(b"PARTIAL")
        return ProcessResult(returncode=1, stdout="", stderr="mux error", command=tuple(cmd))

    mock_runner.run.side_effect = _failing_slice
    assert service.slice_segment(audio, 0.0, 400.0, dst) is False
    assert not part.exists()
    assert not dst.exists()


def test_split_file_in_place_success(tmp_path: Path) -> None:
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = Path("/bin/ffmpeg")

    def _fake_slice(cmd: list[str], **kwargs: object) -> ProcessResult:
        Path(cmd[-1]).write_bytes(b"FAKE_SLICE_AUDIO")
        return ProcessResult(0, "", "", tuple(cmd))

    mock_runner.run.side_effect = _fake_slice
    service = AudioSplitterService(runner=mock_runner, locator=mock_locator)

    source_file = tmp_path / "podcast.mp3"
    source_file.write_bytes(b"ORIGINAL_AUDIO_CONTENT")

    result = service.split_file_in_place(
        file_path=source_file,
        threshold_seconds=540,
        duration=720.0,
    )

    assert result.was_split is True
    assert not source_file.exists()
    assert [p.name for p in result.piece_paths] == [
        "podcast_split_000m-006m.mp3",
        "podcast_split_006m-012m.mp3",
    ]
    assert all(p.exists() for p in result.piece_paths)


def test_split_file_in_place_rollback_on_failure(tmp_path: Path) -> None:
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = Path("/bin/ffmpeg")

    calls = 0

    def _fake_slice(cmd: list[str], **kwargs: object) -> ProcessResult:
        nonlocal calls
        calls += 1
        if calls == 1:
            Path(cmd[-1]).write_bytes(b"PARTIAL_SLICE_1")
            return ProcessResult(0, "", "", tuple(cmd))
        return ProcessResult(1, "", "Muxer failed", tuple(cmd))

    mock_runner.run.side_effect = _fake_slice
    service = AudioSplitterService(runner=mock_runner, locator=mock_locator)

    source_file = tmp_path / "long_track.mp3"
    source_file.write_bytes(b"ORIGINAL_AUDIO_CONTENT")

    result = service.split_file_in_place(source_file, duration=720.0)

    assert result.was_split is False
    assert result.piece_paths == (source_file,)
    assert source_file.exists()
    assert list(tmp_path.glob("*_split_*")) == []


def test_process_directory_skips_probing_when_disabled(tmp_path: Path) -> None:
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    service = AudioSplitterService(runner=mock_runner, locator=mock_locator)

    (tmp_path / "track1.mp3").write_bytes(b"A")
    (tmp_path / "track2.wav").write_bytes(b"B")

    summary = service.process_directory(tmp_path, split_enabled=False)

    assert summary.total_audio_files == 2
    assert summary.files_split == 0
    assert len(summary.resulting_files) == 2
    mock_runner.run.assert_not_called()


def test_process_directory_recursive_skips_hidden_and_staging_subdirectories(
    tmp_path: Path,
) -> None:
    """Verify recursive process_directory excludes audio inside .-prefixed staging and hidden folders."""
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    service = AudioSplitterService(runner=mock_runner, locator=mock_locator)

    root_track = tmp_path / "good.mp3"
    nested_dir = tmp_path / "album"
    nested_dir.mkdir()
    nested_track = nested_dir / "also_good.wav"
    staging_dir = tmp_path / ".staging_task_1_channel"
    staging_dir.mkdir()
    staged_track = staging_dir / "temp.m4a"
    hidden_nested = tmp_path / ".hidden" / "deep"
    hidden_nested.mkdir(parents=True)
    hidden_track = hidden_nested / "secret.mp3"

    for audio in (root_track, nested_track, staged_track, hidden_track):
        audio.write_bytes(b"AUDIO")

    summary = service.process_directory(tmp_path, recursive=True, split_enabled=False)

    assert summary.total_audio_files == 2
    assert summary.resulting_files == tuple(sorted([root_track, nested_track]))
    mock_runner.run.assert_not_called()


def test_probe_durations_parallel(tmp_path: Path) -> None:
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = Path("/bin/ffprobe")

    file1 = tmp_path / "track1.mp3"
    file2 = tmp_path / "track2.wav"
    file3 = tmp_path / "bad.mp3"

    def _fake_run(cmd: list[str], **kwargs: object) -> ProcessResult:
        path_str = cmd[-1]
        if "track1" in path_str:
            return ProcessResult(0, "120.5\n", "", tuple(cmd))
        if "track2" in path_str:
            return ProcessResult(0, "340.0\n", "", tuple(cmd))
        return ProcessResult(1, "", "corrupt file", tuple(cmd))

    mock_runner.run.side_effect = _fake_run
    service = AudioSplitterService(runner=mock_runner, locator=mock_locator)

    durations = service.probe_durations_parallel([file1, file2, file3], worker_count=3)

    assert len(durations) == 3
    assert durations[file1] == pytest.approx(120.5)
    assert durations[file2] == pytest.approx(340.0)
    assert durations[file3] is None


def test_probe_durations_parallel_cancelled(tmp_path: Path) -> None:
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = Path("/bin/ffprobe")
    service = AudioSplitterService(runner=mock_runner, locator=mock_locator)

    cancel_evt = threading.Event()
    cancel_evt.set()

    with pytest.raises(AudioSplitterCancelledError):
        service.probe_durations_parallel(
            [tmp_path / "f1.mp3", tmp_path / "f2.mp3"],
            cancel_event=cancel_evt,
        )


def test_process_directory_slices_concurrently_in_deterministic_order(
    tmp_path: Path,
) -> None:
    """Verify concurrent slicing preserves input ordering even when the first track finishes last."""
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.side_effect = lambda name: Path(f"/bin/{name}")

    for fname in ("a_track.mp3", "b_track.mp3", "c_track.mp3"):
        (tmp_path / fname).write_bytes(b"ORIGINAL_LONG_AUDIO")

    state_lock = threading.Lock()
    active_slices = 0
    peak_concurrent_slices = 0
    other_slices_done = 0
    both_entered = threading.Event()
    others_finished = threading.Event()

    def _fake_run(cmd: list[str], **kwargs: object) -> ProcessResult:
        nonlocal active_slices, peak_concurrent_slices, other_slices_done
        exe = Path(cmd[0]).name
        if "ffprobe" in exe:
            return ProcessResult(0, "750.0\n", "", tuple(cmd))

        src_name = Path(cmd[cmd.index("-i") + 1]).name
        part_arg = Path(cmd[-1])
        with state_lock:
            active_slices += 1
            peak_concurrent_slices = max(peak_concurrent_slices, active_slices)
            if active_slices >= 2:
                both_entered.set()

        try:
            both_entered.wait(timeout=1.0)
            if src_name == "a_track.mp3":
                # Guarantee a_track completes strictly after b_track and c_track finish
                others_finished.wait(timeout=2.0)
            part_arg.write_bytes(b"SLICE_DATA")
            if src_name != "a_track.mp3":
                with state_lock:
                    other_slices_done += 1
                    if other_slices_done >= 4:
                        others_finished.set()
            return ProcessResult(0, "", "", tuple(cmd))
        finally:
            with state_lock:
                active_slices -= 1

    mock_runner.run.side_effect = _fake_run
    service = AudioSplitterService(runner=mock_runner, locator=mock_locator)

    summary = service.process_directory(
        tmp_path,
        split_enabled=True,
        threshold_seconds=720,
        segment_seconds=360,
        worker_count=3,
    )

    assert peak_concurrent_slices >= 2
    assert summary.total_audio_files == 3
    assert summary.files_split == 3
    assert summary.pieces_created == 6
    assert summary.unreadable_files == 0
    assert [p.name for p in summary.resulting_files] == [
        "a_track_split_000m-006m.mp3",
        "a_track_split_006m-012m30s.mp3",
        "b_track_split_000m-006m.mp3",
        "b_track_split_006m-012m30s.mp3",
        "c_track_split_000m-006m.mp3",
        "c_track_split_006m-012m30s.mp3",
    ]


def test_process_directory_concurrent_per_file_rollback_isolates_siblings(
    tmp_path: Path,
) -> None:
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.side_effect = lambda name: Path(f"/bin/{name}")

    for fname in ("a_ok.mp3", "b_fail.mp3", "c_ok.mp3"):
        (tmp_path / fname).write_bytes(b"ORIGINAL_LONG_AUDIO")

    b_fail_calls = 0
    b_lock = threading.Lock()

    def _fake_run(cmd: list[str], **kwargs: object) -> ProcessResult:
        nonlocal b_fail_calls
        exe = Path(cmd[0]).name
        if "ffprobe" in exe:
            return ProcessResult(0, "750.0\n", "", tuple(cmd))

        src_name = Path(cmd[cmd.index("-i") + 1]).name
        part_arg = Path(cmd[-1])
        if src_name == "b_fail.mp3":
            with b_lock:
                b_fail_calls += 1
                call_num = b_fail_calls
            if call_num == 1:
                part_arg.write_bytes(b"PARTIAL_1")
                return ProcessResult(0, "", "", tuple(cmd))
            return ProcessResult(1, "", "muxer failure", tuple(cmd))

        part_arg.write_bytes(b"SLICE_OK")
        return ProcessResult(0, "", "", tuple(cmd))

    mock_runner.run.side_effect = _fake_run
    service = AudioSplitterService(runner=mock_runner, locator=mock_locator)

    summary = service.process_directory(
        tmp_path,
        split_enabled=True,
        threshold_seconds=720,
        segment_seconds=360,
        worker_count=3,
    )

    assert summary.files_split == 2
    assert summary.pieces_created == 4
    assert (tmp_path / "b_fail.mp3").exists()
    assert not (tmp_path / "b_fail_split_000m-006m.mp3").exists()
    assert [p.name for p in summary.resulting_files] == [
        "a_ok_split_000m-006m.mp3",
        "a_ok_split_006m-012m30s.mp3",
        "b_fail.mp3",
        "c_ok_split_000m-006m.mp3",
        "c_ok_split_006m-012m30s.mp3",
    ]


def test_probe_durations_parallel_cancellation_is_non_blocking(
    tmp_path: Path,
) -> None:
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = Path("/bin/ffprobe")

    cancel_evt = threading.Event()
    slow_started = threading.Event()
    release_blocker = threading.Event()

    def _fake_run(cmd: list[str], **kwargs: object) -> ProcessResult:
        if "fast" in cmd[-1]:
            slow_started.wait(timeout=1.0)
            cancel_evt.set()
            return ProcessResult(0, "100.0\n", "", tuple(cmd))
        slow_started.set()
        release_blocker.wait(timeout=3.0)
        return ProcessResult(0, "200.0\n", "", tuple(cmd))

    mock_runner.run.side_effect = _fake_run
    service = AudioSplitterService(runner=mock_runner, locator=mock_locator)

    start = time.monotonic()
    try:
        with pytest.raises(AudioSplitterCancelledError):
            service.probe_durations_parallel(
                [tmp_path / "fast.mp3", tmp_path / "slow.mp3"],
                worker_count=2,
                cancel_event=cancel_evt,
            )
        elapsed = time.monotonic() - start
    finally:
        release_blocker.set()

    assert elapsed < 1.0


def test_process_directory_cancellation_during_parallel_slicing_is_non_blocking(
    tmp_path: Path,
) -> None:
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.side_effect = lambda name: Path(f"/bin/{name}")

    (tmp_path / "a_fast.mp3").write_bytes(b"AUDIO_A")
    (tmp_path / "b_slow.mp3").write_bytes(b"AUDIO_B")

    cancel_evt = threading.Event()
    slow_started = threading.Event()
    release_blocker = threading.Event()

    def _fake_run(cmd: list[str], **kwargs: object) -> ProcessResult:
        exe = Path(cmd[0]).name
        if "ffprobe" in exe:
            return ProcessResult(0, "750.0\n", "", tuple(cmd))

        src_name = Path(cmd[cmd.index("-i") + 1]).name
        part_arg = Path(cmd[-1])
        if src_name == "a_fast.mp3":
            slow_started.wait(timeout=1.0)
            part_arg.write_bytes(b"SLICE_1")
            cancel_evt.set()
            return ProcessResult(0, "", "", tuple(cmd))

        slow_started.set()
        release_blocker.wait(timeout=3.0)
        part_arg.write_bytes(b"SLICE_SLOW")
        return ProcessResult(0, "", "", tuple(cmd))

    mock_runner.run.side_effect = _fake_run
    service = AudioSplitterService(runner=mock_runner, locator=mock_locator)

    start = time.monotonic()
    try:
        with pytest.raises(AudioSplitterCancelledError):
            service.process_directory(
                tmp_path,
                split_enabled=True,
                threshold_seconds=720,
                segment_seconds=360,
                worker_count=2,
                cancel_event=cancel_evt,
            )
        elapsed = time.monotonic() - start
    finally:
        release_blocker.set()

    assert elapsed < 1.0
    assert (tmp_path / "a_fast.mp3").exists()
    assert not (tmp_path / "a_fast_split_000m-006m.mp3").exists()


def test_process_directory_populates_source_map_for_split_and_unsplit_recursive(
    tmp_path: Path,
) -> None:
    """Verify source_map maps every original audio path (split and unsplit) to resulting piece paths."""
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.side_effect = lambda name: Path(f"/bin/{name}")

    dir_a = tmp_path / "item_aaa"
    dir_b = tmp_path / "item_bbb"
    dir_c = tmp_path / "item_ccc"
    for d in (dir_a, dir_b, dir_c):
        d.mkdir()

    long_track = dir_a / "long_mix.mp3"
    short_track = dir_b / "short_song.wav"
    unreadable_track = dir_c / "broken.m4a"
    for f in (long_track, short_track, unreadable_track):
        f.write_bytes(b"AUDIO")

    service = AudioSplitterService(runner=mock_runner, locator=mock_locator)

    # First check split_enabled=False maps each input to itself
    disabled_summary = service.process_directory(
        tmp_path, recursive=True, split_enabled=False
    )
    assert disabled_summary.source_map == {
        long_track: (long_track,),
        short_track: (short_track,),
        unreadable_track: (unreadable_track,),
    }

    # Now run with split_enabled=True recursively
    def _fake_run(cmd: list[str], **kwargs: object) -> ProcessResult:
        exe = Path(cmd[0]).name
        if "ffprobe" in exe:
            target_name = Path(cmd[-1]).name
            if target_name == "long_mix.mp3":
                return ProcessResult(0, "750.0\n", "", tuple(cmd))
            if target_name == "short_song.wav":
                return ProcessResult(0, "180.0\n", "", tuple(cmd))
            return ProcessResult(1, "", "corrupt", tuple(cmd))

        # ffmpeg slice
        Path(cmd[-1]).write_bytes(b"SLICE_BYTES")
        return ProcessResult(0, "", "", tuple(cmd))

    mock_runner.run.side_effect = _fake_run

    summary = service.process_directory(
        tmp_path,
        recursive=True,
        split_enabled=True,
        threshold_seconds=720,
        segment_seconds=360,
        worker_count=2,
    )

    expected_pieces = (
        dir_a / "long_mix_split_000m-006m.mp3",
        dir_a / "long_mix_split_006m-012m30s.mp3",
    )
    assert summary.source_map == {
        long_track: expected_pieces,
        short_track: (short_track,),
        unreadable_track: (unreadable_track,),
    }
    assert summary.resulting_files == (
        *expected_pieces,
        short_track,
        unreadable_track,
    )
