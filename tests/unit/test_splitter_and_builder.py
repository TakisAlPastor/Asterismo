"""Unit tests for AudioSplitterService and FingerprintBuilderService."""
from __future__ import annotations

import os
import sys
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src.core.config.constants import (
    DEFAULT_SPLIT_SEGMENT_SECONDS,
    DEFAULT_SPLIT_THRESHOLD_SECONDS,
    PKLZ_EXTENSION,
)
from src.core.config.models import PklzCatalogEntry
from src.core.fingerprinter.builder import (
    FingerprintBatchResult,
    FingerprintBuilderCancelledError,
    FingerprintBuilderError,
    FingerprintBuilderService,
    PklzInspectionStats,
    compute_file_sha256,
    partition_into_batches,
    resolve_unique_pklz_path,
)
from src.core.harvester.audio_splitter import (
    AudioSplitDirectorySummary,
    AudioSplitResult,
    AudioSplitterCancelledError,
    AudioSplitterError,
    AudioSplitterService,
    compute_split_segments,
    format_split_piece_name,
)
from src.core.process.binary_locator import BinaryLocator
from src.core.process.runner import ProcessResult, SilentProcessRunner


# ==============================================================================
# Audio Splitter Pure Function Tests
# ==============================================================================


def test_compute_split_segments_short_file() -> None:
    # 540s or below should never be split
    assert compute_split_segments(540.0) == []
    assert compute_split_segments(300.0) == []
    assert compute_split_segments(0.0) == []


def test_compute_split_segments_tail_merge_floor() -> None:
    # 720s or below is not strictly greater than default threshold (720s), so left whole
    assert compute_split_segments(720.0) == []
    assert compute_split_segments(600.0) == []

    # With threshold 540s: 720s yields exactly two 360s segments
    segments_720 = compute_split_segments(720.0, threshold_seconds=540)
    assert len(segments_720) == 2
    assert segments_720[0] == (0.0, 360.0)
    assert segments_720[1] == (360.0, 720.0)

    # 750s: 2 segments of 360s = 720s leaves 30s remainder.
    # Remainder < 360s, so tail merges into segment 2 -> [0..360, 360..750] (piece 2 is 390s >= 360s)
    segments_750 = compute_split_segments(750.0)
    assert len(segments_750) == 2
    assert segments_750[0] == (0.0, 360.0)
    assert segments_750[1] == (360.0, 750.0)

    # 960s: 2 segments of 360s = 720s leaves 240s remainder.
    # Remainder < 360s, so tail merges into segment 2 -> [0..360, 360..960] (piece 2 is 600s >= 360s)
    segments_960 = compute_split_segments(960.0)
    assert len(segments_960) == 2
    assert segments_960[0] == (0.0, 360.0)
    assert segments_960[1] == (360.0, 960.0)

    # 1080s: Exactly three 360s segments
    segments_1080 = compute_split_segments(1080.0)
    assert len(segments_1080) == 3
    assert segments_1080[0] == (0.0, 360.0)
    assert segments_1080[1] == (360.0, 720.0)
    assert segments_1080[2] == (720.0, 1080.0)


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
# Audio Splitter Service Tests
# ==============================================================================


def test_probe_duration(tmp_path: Path) -> None:
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = Path("C:/tools/ffprobe.exe")

    mock_runner.run.return_value = ProcessResult(
        returncode=0,
        stdout="345.678\n",
        stderr="",
        command=("ffprobe",),
    )

    service = AudioSplitterService(runner=mock_runner, locator=mock_locator)
    dummy_file = tmp_path / "song.mp3"
    duration = service.probe_duration(dummy_file)

    assert duration == pytest.approx(345.678)
    mock_runner.run.assert_called_once()


def test_probe_duration_failure(tmp_path: Path) -> None:
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = Path("C:/tools/ffprobe.exe")

    mock_runner.run.return_value = ProcessResult(
        returncode=1,
        stdout="",
        stderr="Invalid data found when processing input",
        command=("ffprobe",),
    )

    service = AudioSplitterService(runner=mock_runner, locator=mock_locator)
    dummy_file = tmp_path / "corrupt.mp3"
    assert service.probe_duration(dummy_file) is None


def test_split_file_in_place_success(tmp_path: Path) -> None:
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = Path("C:/tools/ffmpeg.exe")

    # When runner.run is called for slicing, create fake .part file
    def _fake_slice(cmd: list[str], **kwargs: object) -> ProcessResult:
        part_arg = Path(cmd[-1])
        part_arg.write_bytes(b"FAKE_SLICE_AUDIO")
        return ProcessResult(0, "", "", tuple(cmd))

    mock_runner.run.side_effect = _fake_slice

    service = AudioSplitterService(runner=mock_runner, locator=mock_locator)
    source_file = tmp_path / "podcast.mp3"
    source_file.write_bytes(b"ORIGINAL_AUDIO_CONTENT")

    # 720s duration with threshold=540s -> 2 pieces: 0..360 and 360..720
    result = service.split_file_in_place(
        file_path=source_file,
        threshold_seconds=540,
        duration=720.0,
    )

    assert result.was_split is True
    assert not source_file.exists()
    assert len(result.piece_paths) == 2
    assert result.piece_paths[0].exists()
    assert result.piece_paths[1].exists()
    assert result.piece_paths[0].name == "podcast_split_000m-006m.mp3"
    assert result.piece_paths[1].name == "podcast_split_006m-012m.mp3"


def test_split_file_in_place_rollback_on_failure(tmp_path: Path) -> None:
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = Path("C:/tools/ffmpeg.exe")

    calls = [0]

    def _fake_slice(cmd: list[str], **kwargs: object) -> ProcessResult:
        calls[0] += 1
        part_arg = Path(cmd[-1])
        if calls[0] == 1:
            part_arg.write_bytes(b"PARTIAL_SLICE_1")
            return ProcessResult(0, "", "", tuple(cmd))
        # Second slice fails
        return ProcessResult(1, "", "Muxer failed", tuple(cmd))

    mock_runner.run.side_effect = _fake_slice

    service = AudioSplitterService(runner=mock_runner, locator=mock_locator)
    source_file = tmp_path / "long_track.mp3"
    source_file.write_bytes(b"ORIGINAL_AUDIO_CONTENT")

    result = service.split_file_in_place(source_file, duration=720.0)

    # Must rollback: original file kept, pieces deleted
    assert result.was_split is False
    assert source_file.exists()
    assert not (tmp_path / "long_track_split_000m-006m.mp3").exists()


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
    mock_locator.locate.return_value = Path("C:/tools/ffprobe.exe")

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
    durations = service.probe_durations_parallel(
        [file1, file2, file3], worker_count=3)

    assert len(durations) == 3
    assert durations[file1] == pytest.approx(120.5)
    assert durations[file2] == pytest.approx(340.0)
    assert durations[file3] is None


def test_probe_durations_parallel_cancelled(tmp_path: Path) -> None:
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = Path("C:/tools/ffprobe.exe")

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
    import time

    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.side_effect = lambda name: Path(f"/bin/{name}")

    for fname in ("a_track.mp3", "b_track.mp3", "c_track.mp3"):
        (tmp_path / fname).write_bytes(b"ORIGINAL_LONG_AUDIO")

    active_lock = threading.Lock()
    active_slices = 0
    peak_concurrent_slices = 0
    both_entered = threading.Event()

    def _fake_run(cmd: list[str], **kwargs: object) -> ProcessResult:
        nonlocal active_slices, peak_concurrent_slices
        exe = Path(cmd[0]).name
        if "ffprobe" in exe:
            return ProcessResult(0, "750.0\n", "", tuple(cmd))

        # ffmpeg slice
        src_name = Path(cmd[cmd.index("-i") + 1]).name
        part_arg = Path(cmd[-1])
        with active_lock:
            active_slices += 1
            if active_slices > peak_concurrent_slices:
                peak_concurrent_slices = active_slices
            if active_slices >= 2:
                both_entered.set()

        try:
            # Wait briefly so concurrent workers overlap; a_track finishes last to test ordering
            both_entered.wait(timeout=0.5)
            if src_name == "a_track.mp3":
                time.sleep(0.05)
            part_arg.write_bytes(b"SLICE_DATA")
            return ProcessResult(0, "", "", tuple(cmd))
        finally:
            with active_lock:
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
    import time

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
    import time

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


# ==============================================================================
# Fingerprint Builder Service Tests
# ==============================================================================


def test_partition_into_batches() -> None:
    files = [Path(f"track_{i}.mp3") for i in range(25)]
    batches = partition_into_batches(files, batch_size=10)

    assert len(batches) == 3
    assert len(batches[0]) == 10
    assert len(batches[1]) == 10
    assert len(batches[2]) == 5


def test_resolve_unique_pklz_path(tmp_path: Path) -> None:
    path1 = resolve_unique_pklz_path(
        tmp_path, "@Artist", batch_index=1, overwrite=False)
    assert path1.name == "@Artist-1.pklz"
    path1.write_bytes(b"FAKE_PKLZ")

    path2 = resolve_unique_pklz_path(
        tmp_path, "@Artist", batch_index=1, overwrite=False)
    assert path2.name == "@Artist-1_2.pklz"

    path_overwrite = resolve_unique_pklz_path(
        tmp_path, "@Artist", batch_index=1, overwrite=True)
    assert path_overwrite.name == "@Artist-1.pklz"


def test_builder_inspect_and_register_in_catalog(tmp_path: Path) -> None:
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_catalog_repo = MagicMock()

    service = FingerprintBuilderService(
        runner=mock_runner,
        locator=mock_locator,
        catalog_repo=mock_catalog_repo,
    )

    fake_pklz = tmp_path / "test-1.pklz"
    fake_pklz.write_bytes(b"FAKE_PKLZ_CONTENT_12345")

    stats = PklzInspectionStats(
        file_path=fake_pklz,
        track_count=10,
        total_hashes=5000,
        stored_hashes=4950,
        dropped_hashes=50,
        dropped_percent=1.0,
        sample_rate=11025,
        hashbits=20,
        bucketsize=100,
        maxtime=16384,
        file_size_bytes=fake_pklz.stat().st_size,
        sha256_hash="abcdef1234567890",
    )

    service.register_in_catalog(
        stats, prefix_label="TestPrefix", batch_index=1)
    mock_catalog_repo.upsert_entry.assert_called_once_with(
        file_path=fake_pklz,
        prefix_label="TestPrefix",
        batch_index=1,
        track_count=10,
        total_hashes=5000,
        file_size_bytes=fake_pklz.stat().st_size,
        sha256_hash="abcdef1234567890",
    )


def test_builder_compute_file_sha256(tmp_path: Path) -> None:
    test_file = tmp_path / "sample.bin"
    test_file.write_bytes(b"Asterismo landmark test string")
    sha = compute_file_sha256(test_file)
    assert len(sha) == 64
    assert isinstance(sha, str)


def test_inspect_hashtable_in_memory(tmp_path: Path) -> None:
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    service = FingerprintBuilderService(
        runner=mock_runner, locator=mock_locator)

    fake_file = tmp_path / "mock.pklz"
    fake_file.write_bytes(b"DATA")

    # Construct mock HashTable
    mock_ht = MagicMock()
    mock_ht.names = ["track1.wav", "track2.wav", None]
    mock_ht.counts = [100, 200, 50]
    mock_ht.depth = 100
    mock_ht.params = {"samplerate": 11025}
    mock_ht.hashbits = 20
    mock_ht.maxtimebits = 14

    stats = service.inspect_hashtable(
        mock_ht, file_path=fake_file, compute_sha256=True)

    assert stats.track_count == 2
    assert stats.total_hashes == 350
    # min(100, 100) + min(100, 200) + min(100, 50) = 100 + 100 + 50 = 250
    assert stats.stored_hashes == 250
    assert stats.dropped_hashes == 100
    assert stats.sample_rate == 11025
    assert stats.hashbits == 20
    assert stats.maxtime == 16384
    assert stats.file_size_bytes == 4
    assert len(stats.sha256_hash) == 64


def test_builder_uses_tempfile_work_dir_and_cleans_up(tmp_path: Path) -> None:
    """Verify build_batches uses managed tempdir (not output_dir/.work) and records catalog stats."""
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(runner=mock_runner, locator=mock_locator)

    output_dir = tmp_path / "databases"
    output_dir.mkdir()
    audio = tmp_path / "track.wav"
    audio.write_bytes(b"RIFF")

    mock_ht = MagicMock()
    mock_ht.names = ["track.wav"]
    mock_ht.counts = [42]
    mock_ht.depth = 100
    mock_ht.params = {"samplerate": 11025}
    mock_ht.hashbits = 20
    mock_ht.maxtimebits = 14
    mock_ht.save.side_effect = lambda p: Path(p).write_bytes(b"PKLZ")

    with (
        patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
        patch("hash_table.HashTable", return_value=mock_ht),
    ):
        mock_analyzer = MagicMock()
        mock_analyzer.ingest.return_value = (12.0, 42)
        mock_analyzer_cls.return_value = mock_analyzer

        results = service.build_batches(
            audio_files=[audio],
            output_dir=output_dir,
            archive_prefix="test",
        )

    assert len(results) == 1
    assert results[0].pklz_path.is_file()
    assert results[0].stats.track_count == 1
    assert results[0].stats.total_hashes == 42
    # Verify .work was NOT created in output_dir
    assert not (output_dir / ".work").exists()


def test_builder_track_name_sanitization_inprocess(tmp_path: Path) -> None:
    """Verify build_batch_inprocess stores clean filenames instead of staging paths."""
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(runner=mock_runner, locator=mock_locator)

    staging_dir = tmp_path / "Input" / ".staging_task_9_youtubecom_watch"
    staging_dir.mkdir(parents=True)
    staging_file = staging_dir / "Wonderless.m4a"
    staging_file.write_bytes(b"AUDIO_DATA")
    output_pklz = tmp_path / "db.pklz"

    with (
        patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
        patch("hash_table.HashTable") as mock_ht_cls,
    ):
        mock_analyzer = MagicMock()
        mock_analyzer.ingest.return_value = (180.0, 500)
        mock_analyzer_cls.return_value = mock_analyzer

        mock_ht = MagicMock()
        # analyzer.ingest appends full resolved path originally
        mock_ht.names = [str(staging_file.resolve())]
        mock_ht.save.side_effect = lambda p: Path(p).write_bytes(b"PKLZ")
        mock_ht_cls.return_value = mock_ht

        service.build_batch_inprocess([staging_file], output_pklz)

        # In-process build must sanitize ht.names[-1] to just the file name
        assert mock_ht.names[-1] == "Wonderless.m4a"


def test_builder_subprocess_single_part_and_errors(tmp_path: Path) -> None:
    """Verify build_batch_subprocess parses unreadable/ingest stdout, sanitizes names, and handles errors."""
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = tmp_path / "bin" / "ffmpeg.exe"
    service = FingerprintBuilderService(runner=mock_runner, locator=mock_locator)

    audio1 = tmp_path / "good.mp3"
    audio2 = tmp_path / "bad.mp3"
    audio1.write_bytes(b"1")
    audio2.write_bytes(b"2")
    work_dir = tmp_path / "work"
    out_pklz = tmp_path / "out" / "single.pklz"

    def _run_streaming_ok(cmd, on_stdout_line=None, **kwargs):
        dbase_path = Path(cmd[cmd.index("--dbase") + 1])
        dbase_path.write_bytes(b"TMP_PKLZ")
        if on_stdout_line is not None:
            on_stdout_line(f"ingesting #0: {audio1}")
            on_stdout_line(f"wavfile2peaks: Error reading {audio2} skipping")
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run_streaming.side_effect = _run_streaming_ok
    mock_ht = MagicMock()
    mock_ht.names = [str(audio1)]

    progress: list[tuple[int, int, str]] = []
    with patch("hash_table.HashTable", return_value=mock_ht):
        built_path, unreadable = service.build_batch_subprocess(
            [audio1, audio2],
            out_pklz,
            work_dir=work_dir,
            parts=1,
            progress_callback=lambda c, t, n: progress.append((c, t, n)),
        )

    assert built_path == out_pklz
    assert out_pklz.is_file()
    assert unreadable == [audio2]
    assert progress == [(1, 2, "good.mp3")]
    assert mock_ht.names == ["good.mp3"]
    mock_ht.save.assert_called_once()

    # Non-zero exit code raises FingerprintBuilderError
    mock_runner.run_streaming.side_effect = None
    mock_runner.run_streaming.return_value = ProcessResult(
        returncode=2, stdout="", stderr="oom", command=("python",)
    )
    with pytest.raises(FingerprintBuilderError, match="audfprint failed with code 2"):
        service.build_batch_subprocess([audio1], out_pklz, work_dir=work_dir, parts=1)


def test_builder_subprocess_multipart_merge_and_failures(tmp_path: Path) -> None:
    """Verify multi-part subprocess execution invokes newmerge, cleans temp parts, and handles errors."""
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(runner=mock_runner, locator=mock_locator)

    files = [tmp_path / f"t{i}.wav" for i in range(4)]
    for f in files:
        f.write_bytes(b"RIFF")

    work_dir = tmp_path / "work"
    out_pklz = tmp_path / "merged.pklz"

    def _run_streaming_part_or_merge(cmd, on_stdout_line=None, **kwargs):
        db_path = Path(cmd[cmd.index("--dbase") + 1])
        db_path.write_bytes(b"MERGED" if "newmerge" in cmd else b"PART")
        if on_stdout_line is not None and "newmerge" not in cmd:
            on_stdout_line(f"ingesting #0: {files[0]}")
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run_streaming.side_effect = _run_streaming_part_or_merge

    with patch("hash_table.HashTable", return_value=MagicMock(names=["t0.wav"])):
        built, unreadable = service.build_batch_subprocess(
            files, out_pklz, work_dir=work_dir, parts=2
        )

    assert built == out_pklz
    assert out_pklz.is_file()
    assert unreadable == []
    assert mock_runner.run_streaming.call_count == 3
    mock_runner.run.assert_not_called()
    assert list(work_dir.glob("*.part*")) == []


def test_builder_subprocess_frozen_single_and_multipart_commands_and_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify frozen build_batch_subprocess uses --audfprint-worker, PYTHONUNBUFFERED=1, and omits PYTHONPATH."""
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(runner=mock_runner, locator=mock_locator)

    meipass = tmp_path / "meipass"
    (meipass / "src" / "core" / "fingerprinter" / "audfprint").mkdir(parents=True)

    # First verify source mode has no trailing os.pathsep when PYTHONPATH is empty
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.delenv("PYTHONPATH", raising=False)

    work_dir = tmp_path / "work"
    single_audio = tmp_path / "s0.wav"
    single_audio.write_bytes(b"RIFF")
    single_out = tmp_path / "out" / "source_single.pklz"

    captured_source_envs: list[dict[str, str]] = []

    def _run_source_streaming(cmd, on_stdout_line=None, **kwargs):
        captured_source_envs.append(kwargs["env"])
        Path(cmd[cmd.index("--dbase") + 1]).write_bytes(b"PKLZ")
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run_streaming.side_effect = _run_source_streaming
    with patch("hash_table.HashTable", return_value=MagicMock(names=["s0.wav"])):
        service.build_batch_subprocess([single_audio], single_out, work_dir=work_dir, parts=1)

    assert captured_source_envs[0]["PYTHONUNBUFFERED"] == "1"
    assert not captured_source_envs[0]["PYTHONPATH"].endswith(os.pathsep)

    # Now simulate frozen mode for single-part and multi-part (>= 16 tracks + newmerge)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)
    monkeypatch.delenv("PYTHONPATH", raising=False)

    frozen_cmds: list[list[str]] = []
    frozen_envs: list[dict[str, str]] = []

    def _run_frozen_streaming(cmd, on_stdout_line=None, **kwargs):
        frozen_cmds.append(list(cmd))
        frozen_envs.append(kwargs["env"])
        Path(cmd[cmd.index("--dbase") + 1]).write_bytes(b"MERGED" if "newmerge" in cmd else b"PKLZ")
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run_streaming.side_effect = _run_frozen_streaming

    # Single-part frozen
    frozen_single_out = tmp_path / "out" / "frozen_single.pklz"
    with patch("hash_table.HashTable", return_value=MagicMock(names=["s0.wav"])):
        service.build_batch_subprocess([single_audio], frozen_single_out, work_dir=work_dir, parts=1)

    assert frozen_cmds[0][:3] == [sys.executable, "--audfprint-worker", "new"]
    assert "-u" not in frozen_cmds[0]
    assert not any("audfprint.py" in part for part in frozen_cmds[0])
    assert frozen_envs[0]["PYTHONUNBUFFERED"] == "1"
    assert "PYTHONPATH" not in frozen_envs[0]

    # Multi-part frozen (16 tracks, 2 parts + newmerge)
    frozen_cmds.clear()
    frozen_envs.clear()
    tracks = [tmp_path / f"track_{i:02d}.wav" for i in range(16)]
    for t in tracks:
        t.write_bytes(b"RIFF")
    frozen_multi_out = tmp_path / "out" / "frozen_multi.pklz"
    with patch("hash_table.HashTable", return_value=MagicMock(names=["track_00.wav"])):
        service.build_batch_subprocess(tracks, frozen_multi_out, work_dir=work_dir, parts=2)

    assert len(frozen_cmds) == 3  # 2 parts + 1 newmerge
    for cmd, env in zip(frozen_cmds, frozen_envs):
        assert cmd[:2] == [sys.executable, "--audfprint-worker"]
        assert "-u" not in cmd
        assert not any("audfprint.py" in part for part in cmd)
        assert env["PYTHONUNBUFFERED"] == "1"
        assert "PYTHONPATH" not in env
    assert any(cmd[2] == "newmerge" for cmd in frozen_cmds)


def test_builder_inspect_pklz_errors_and_empty_or_cancelled_batches(tmp_path: Path) -> None:
    """Verify inspect_pklz missing/corrupt errors and build_batches empty/cancelled paths."""
    service = FingerprintBuilderService(
        runner=MagicMock(spec=SilentProcessRunner),
        locator=MagicMock(spec=BinaryLocator),
    )

    assert service.build_batches([], tmp_path, "empty") == []

    missing_pklz = tmp_path / "missing.pklz"
    with pytest.raises(FingerprintBuilderError, match="Database file not found"):
        service.inspect_pklz(missing_pklz)

    corrupt_pklz = tmp_path / "corrupt.pklz"
    corrupt_pklz.write_bytes(b"NOT_A_PICKLE")
    with patch("hash_table.HashTable", side_effect=ValueError("bad pickle")):
        with pytest.raises(FingerprintBuilderError, match="Failed loading"):
            service.inspect_pklz(corrupt_pklz)

    audio = tmp_path / "a.wav"
    audio.write_bytes(b"A")
    cancel_ev = threading.Event()
    cancel_ev.set()
    with pytest.raises(FingerprintBuilderCancelledError):
        service.build_batches([audio], tmp_path, "pref", cancel_event=cancel_ev)


def test_splitter_error_cancellation_and_rollback_paths(tmp_path: Path) -> None:
    """Verify missing binaries, .part cleanup on failed slice, parallel probe cancellation, and rollback."""
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    service = AudioSplitterService(runner=mock_runner, locator=mock_locator)

    # 1. Missing ffprobe raises AudioSplitterError
    mock_locator.locate.return_value = None
    audio = tmp_path / "long_show.mp3"
    audio.write_bytes(b"ORIGIN")
    with pytest.raises(AudioSplitterError, match="ffprobe binary not found"):
        service.probe_duration(audio)

    # 2. Failed slice_segment cleans up partial .part file and returns False
    mock_locator.locate.return_value = tmp_path / "ffmpeg.exe"
    dst = tmp_path / "out_piece.mp3"
    part = dst.with_name(dst.name + ".part")

    def _failing_slice(cmd, timeout=None):
        part.write_bytes(b"PARTIAL")
        return ProcessResult(returncode=1, stdout="", stderr="mux error", command=tuple(cmd))

    mock_runner.run.side_effect = _failing_slice
    assert service.slice_segment(audio, 0.0, 400.0, dst) is False
    assert not part.exists()
    assert not dst.exists()

    # 3. Partial rollback inside split_file_in_place leaves original untouched when segment #2 fails
    calls = {"n": 0}

    def _first_ok_second_fails(cmd, timeout=None):
        calls["n"] += 1
        part_arg = Path(cmd[-1])
        if calls["n"] == 1:
            part_arg.write_bytes(b"SLICE1")
            return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))
        return ProcessResult(returncode=1, stdout="", stderr="fail2", command=tuple(cmd))

    mock_runner.run.side_effect = _first_ok_second_fails
    res = service.split_file_in_place(
        audio, threshold_seconds=540, segment_seconds=360, duration=750.0
    )
    assert res.was_split is False
    assert res.piece_paths == (audio,)
    assert audio.is_file()
    assert list(tmp_path.glob("*_split_*")) == []

    # 4. Cancelled probe_durations_parallel raises AudioSplitterCancelledError
    cancel_ev = threading.Event()
    cancel_ev.set()
    mock_runner.run.side_effect = None
    mock_runner.run.return_value = ProcessResult(returncode=0, stdout="10.0\n", stderr="", command=("ffprobe",))
    with pytest.raises(AudioSplitterCancelledError):
        service.probe_durations_parallel([audio], cancel_event=cancel_ev)


def test_builder_inprocess_rejects_zero_hash_batch_without_writing_or_cataloging(
    memory_db,
    tmp_path: Path,
) -> None:
    """In-process batch producing 0 hashes raises FingerprintBuilderError without saving or cataloging."""
    import io
    from src.core.database.catalog_repository import CatalogRepository
    from src.core.fingerprinter.audfprint_runtime import ensure_audfprint_importable

    ensure_audfprint_importable()
    import audio_read

    catalog_repo = CatalogRepository(memory_db)
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(
        runner=mock_runner, locator=mock_locator, catalog_repo=catalog_repo
    )

    bad_audio = tmp_path / "corrupt.mp3"
    bad_audio.write_bytes(b"NOT_AUDIO")
    out_dir = tmp_path / "dbs"

    def _failing_popen(*args, **kwargs):
        proc = MagicMock()
        proc.stdout = io.BytesIO(b"")
        proc.stderr = io.BytesIO(b"Invalid data found when processing input\n")
        proc.stdin = None
        proc.returncode = 1
        return proc

    with patch.object(audio_read.subprocess, "Popen", side_effect=_failing_popen):
        with pytest.raises(FingerprintBuilderError, match="0"):
            service.build_batches([bad_audio], out_dir, "broken")

    assert list(out_dir.glob("*.pklz*")) == []
    assert catalog_repo.list_entries() == []


def test_builder_subprocess_rejects_zero_hash_batch_and_uses_single_tmp_suffix(
    tmp_path: Path,
) -> None:
    """Subprocess batch with 0 hashes unlinks temp archive, uses single .pklz.tmp, and raises."""
    from src.core.fingerprinter.audfprint_runtime import ensure_audfprint_importable

    ensure_audfprint_importable()
    import hash_table

    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    ffmpeg_bin = tmp_path / "bin" / "ffmpeg"
    mock_locator.locate.return_value = ffmpeg_bin
    service = FingerprintBuilderService(runner=mock_runner, locator=mock_locator)

    bad_audio = tmp_path / "bad.mp3"
    bad_audio.write_bytes(b"BAD")
    work_dir = tmp_path / "work"
    out_pklz = tmp_path / "out" / "zero.pklz"
    seen_dbase_args: list[Path] = []

    def _run_zero(cmd, on_stdout_line=None, **kwargs):
        dbase_path = Path(cmd[cmd.index("--dbase") + 1])
        seen_dbase_args.append(dbase_path)
        empty_ht = hash_table.HashTable(hashbits=20, depth=100, maxtime=16384)
        empty_ht.save(str(dbase_path))
        if on_stdout_line is not None:
            on_stdout_line(f"wavfile2peaks: Error reading {bad_audio} skipping")
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run_streaming.side_effect = _run_zero

    with pytest.raises(FingerprintBuilderError, match="0"):
        service.build_batch_subprocess([bad_audio], out_pklz, work_dir=work_dir, parts=1)

    assert len(seen_dbase_args) == 1
    assert seen_dbase_args[0].name == "zero.pklz.tmp"
    assert not out_pklz.exists()
    assert list(out_pklz.parent.glob("*.tmp")) == []


def test_builder_inprocess_propagates_ffmpeg_bin_and_exact_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In-process builder sets ASTERISMO_FFMPEG_BIN and prepends PATH without substring collision."""
    import io
    import numpy as np
    from src.core.fingerprinter.audfprint_runtime import ensure_audfprint_importable

    ensure_audfprint_importable()
    import audio_read

    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    ffmpeg_bin = tmp_path / "bin" / "ffmpeg"
    mock_locator.locate.return_value = ffmpeg_bin
    service = FingerprintBuilderService(runner=mock_runner, locator=mock_locator)

    # Substring collision in PATH: bin_extra contains "bin"
    sep = os.pathsep
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin_extra'}{sep}/usr/bin")
    monkeypatch.delenv("ASTERISMO_FFMPEG_BIN", raising=False)

    audio = tmp_path / "track.wav"
    audio.write_bytes(b"RIFF0000WAVE")
    out_pklz = tmp_path / "out" / "batch.pklz"

    # Synthetic 3s multi-tone PCM stream at 11025 Hz so real Analyzer produces hashes.
    rng = np.random.default_rng(42)
    t = np.linspace(0.0, 3.0, 3 * 11025, endpoint=False)
    signal = 0.4 * np.sin(2 * np.pi * (440 + 220 * t) * t) + 0.2 * rng.standard_normal(t.size)
    pcm_bytes = (np.clip(signal, -1.0, 1.0) * 32767).astype("<i2").tobytes()
    stderr_payload = (
        b"Input #0, wav, from 'track.wav':\n"
        b"  Duration: 00:00:03.00, bitrate: 176 kb/s\n"
        b"  Stream #0:0: Audio: pcm_s16le, 11025 Hz, mono, s16, 176 kb/s\n"
    )

    def _fake_popen(*args, **kwargs):
        proc = MagicMock()
        proc.stdout = io.BytesIO(pcm_bytes)
        proc.stderr = io.BytesIO(stderr_payload)
        proc.stdin = None
        proc.returncode = 0
        return proc

    with patch.object(audio_read.subprocess, "Popen", side_effect=_fake_popen):
        built_path, unreadable, _ = service.build_batch_inprocess([audio], out_pklz)

    assert built_path == out_pklz
    assert unreadable == []
    assert out_pklz.is_file()
    assert list(out_pklz.parent.glob("*.tmp")) == []
    assert os.environ["ASTERISMO_FFMPEG_BIN"] == str(ffmpeg_bin)
    assert os.environ["PATH"].split(sep)[0] == str(ffmpeg_bin.parent)


def test_builder_subprocess_sanitizes_windows_and_posix_track_names_in_pklz(
    tmp_path: Path,
) -> None:
    """Subprocess builder normalizes Windows backslash and POSIX track paths to bare filenames."""
    import numpy as np
    from src.core.fingerprinter.audfprint_runtime import ensure_audfprint_importable

    ensure_audfprint_importable()
    import hash_table

    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(runner=mock_runner, locator=mock_locator)

    audio = tmp_path / "win_song.mp3"
    audio.write_bytes(b"AUDIO")
    work_dir = tmp_path / "work"
    out_pklz = tmp_path / "out" / "sanitized.pklz"

    def _run_with_windows_names(cmd, on_stdout_line=None, **kwargs):
        dbase_path = Path(cmd[cmd.index("--dbase") + 1])
        ht = hash_table.HashTable(hashbits=20, depth=100, maxtime=16384)
        hashes = np.array([[10, 12345], [20, 67890]], dtype=np.int32)
        ht.store(r"C:\Users\demo\Music\win_song.mp3", hashes)
        ht.store("/home/user/posix_song.flac", hashes)
        ht.save(str(dbase_path))
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run_streaming.side_effect = _run_with_windows_names

    built_path, unreadable = service.build_batch_subprocess(
        [audio], out_pklz, work_dir=work_dir, parts=1
    )

    assert built_path == out_pklz
    assert unreadable == []
    saved_ht = hash_table.HashTable(str(out_pklz))
    assert saved_ht.names == ["win_song.mp3", "posix_song.flac"]


def test_pklz_inspection_stats_track_names_default_and_populated(tmp_path: Path) -> None:
    """PklzInspectionStats.track_names defaults to () and inspect_hashtable populates it."""
    fake_file = tmp_path / "stats.pklz"
    fake_file.write_bytes(b"DATA")

    stats_default = PklzInspectionStats(
        file_path=fake_file,
        track_count=1,
        total_hashes=10,
        stored_hashes=10,
        dropped_hashes=0,
        dropped_percent=0.0,
        sample_rate=11025,
        hashbits=20,
        bucketsize=100,
        maxtime=16384,
        file_size_bytes=4,
        sha256_hash="0" * 64,
    )
    assert stats_default.track_names == ()

    service = FingerprintBuilderService(
        runner=MagicMock(spec=SilentProcessRunner),
        locator=MagicMock(spec=BinaryLocator),
    )
    mock_ht = MagicMock()
    mock_ht.names = ["alpha.wav", None, "beta.mp3"]
    mock_ht.counts = [10, 20]
    mock_ht.depth = 100
    mock_ht.params = {"samplerate": 11025}
    mock_ht.hashbits = 20
    mock_ht.maxtimebits = 14

    inspected = service.inspect_hashtable(mock_ht, file_path=fake_file, compute_sha256=False)
    assert inspected.track_names == ("alpha.wav", "beta.mp3")


def test_builder_subprocess_multipart_compress_level_0_cancellable_merge_and_zero_reloads(
    tmp_path: Path,
) -> None:
    """Multi-part build uses --compress-level 0 parts, cancellable newmerge, and zero post-write reloads."""
    import json

    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(runner=mock_runner, locator=mock_locator)

    tracks = [tmp_path / f"track_{i:02d}.wav" for i in range(16)]
    for t in tracks:
        t.write_bytes(b"RIFF")

    out_dir = tmp_path / "dbs"
    cancel_ev = threading.Event()
    captured_cmds: list[list[str]] = []
    captured_cancel_events: list[object] = []

    def _run_streaming(cmd, on_stdout_line=None, cancel_event=None, **kwargs):
        captured_cmds.append(list(cmd))
        captured_cancel_events.append(cancel_event)
        db_path = Path(cmd[cmd.index("--dbase") + 1])
        db_path.write_bytes(b"PKLZ_PAYLOAD")
        if "newmerge" in cmd and on_stdout_line is not None:
            stats_json = json.dumps(
                {
                    "track_count": 16,
                    "total_hashes": 320,
                    "stored_hashes": 320,
                    "sample_rate": 11025,
                    "hashbits": 20,
                    "bucketsize": 100,
                    "maxtime": 16384,
                    "track_names": [t.name for t in tracks],
                }
            )
            on_stdout_line(f"ASTERISMO_PKLZ_STATS {stats_json}")
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run_streaming.side_effect = _run_streaming

    # Zero post-write .pklz reloads: HashTable must never be instantiated
    with patch("hash_table.HashTable", side_effect=AssertionError("Unexpected .pklz reload")):
        results = service.build_batches(
            audio_files=tracks,
            output_dir=out_dir,
            archive_prefix="pack",
            worker_count=2,
            cancel_event=cancel_ev,
        )

    assert len(results) == 1
    assert results[0].stats.track_count == 16
    assert results[0].stats.total_hashes == 320
    assert results[0].stats.track_names == tuple(t.name for t in tracks)
    mock_runner.run.assert_not_called()

    part_cmds = [c for c in captured_cmds if "new" in c]
    merge_cmds = [c for c in captured_cmds if "newmerge" in c]
    assert len(part_cmds) == 2
    assert len(merge_cmds) == 1

    for pc in part_cmds:
        idx = pc.index("--compress-level")
        assert pc[idx + 1] == "0"
        assert "--basename-only" in pc

    mc = merge_cmds[0]
    m_idx = mc.index("--compress-level")
    assert mc[m_idx + 1] == "2"
    assert "--basename-only" in mc
    assert all(ce is cancel_ev for ce in captured_cancel_events)

    # Verify newmerge cancellation raises FingerprintBuilderCancelledError and cleans up tmp/parts
    cancel_merge_ev = threading.Event()
    work_dir = tmp_path / "cancel_work"
    cancel_out = tmp_path / "cancel_out.pklz"

    def _run_streaming_cancel_on_merge(cmd, on_stdout_line=None, cancel_event=None, **kwargs):
        db_path = Path(cmd[cmd.index("--dbase") + 1])
        db_path.write_bytes(b"PART")
        if "newmerge" in cmd and cancel_event is not None:
            cancel_event.set()
            return ProcessResult(returncode=-1, stdout="", stderr="cancelled", command=tuple(cmd))
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run_streaming.side_effect = _run_streaming_cancel_on_merge
    with pytest.raises(FingerprintBuilderCancelledError):
        service._build_batch_subprocess_with_stats(
            audio_files=tracks,
            output_pklz=cancel_out,
            work_dir=work_dir,
            parts=2,
            cancel_event=cancel_merge_ev,
        )
    assert not cancel_out.exists()
    assert list(work_dir.glob("*.part*")) == []
    assert list(cancel_out.parent.glob("*.tmp")) == []


def test_builder_subprocess_fallback_single_load_when_stats_absent_and_preserves_2tuple(
    tmp_path: Path,
) -> None:
    """When ASTERISMO_PKLZ_STATS is omitted, fallback loads .pklz once and preserves 2-tuple return."""
    import numpy as np
    from src.core.fingerprinter.audfprint_runtime import ensure_audfprint_importable

    ensure_audfprint_importable()
    import hash_table

    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(runner=mock_runner, locator=mock_locator)

    audio = tmp_path / "fallback.wav"
    audio.write_bytes(b"RIFF")
    work_dir = tmp_path / "work"
    out_pklz = tmp_path / "out" / "fallback.pklz"

    def _run_without_stats(cmd, on_stdout_line=None, **kwargs):
        db_path = Path(cmd[cmd.index("--dbase") + 1])
        ht = hash_table.HashTable(hashbits=8, depth=8, maxtime=1024)
        ht.params["samplerate"] = 11025
        ht.store(r"C:\music\fallback.wav", np.array([[10, 12], [20, 34]], dtype=np.int32))
        ht.save(str(db_path))
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run_streaming.side_effect = _run_without_stats

    load_count = 0
    real_load_pkl = hash_table.HashTable.load_pkl

    def _counting_load_pkl(self_ht, *args, **kwargs):
        nonlocal load_count
        load_count += 1
        return real_load_pkl(self_ht, *args, **kwargs)

    with patch.object(hash_table.HashTable, "load_pkl", _counting_load_pkl):
        built_path, unreadable, stats = service._build_batch_subprocess_with_stats(
            [audio], out_pklz, work_dir=work_dir, parts=1
        )

    assert load_count == 1
    assert built_path == out_pklz
    assert unreadable == []
    assert stats.track_count == 1
    assert stats.total_hashes == 2
    assert stats.track_names == ("fallback.wav",)

    # Public build_batch_subprocess still returns 2-tuple
    out_pklz2 = tmp_path / "out" / "fallback2.pklz"
    ret = service.build_batch_subprocess([audio], out_pklz2, work_dir=work_dir, parts=1)
    assert isinstance(ret, tuple) and len(ret) == 2
    assert ret[0] == out_pklz2


def test_builder_inprocess_parallel_deterministic_order_unreadable_isolation_and_cancel(
    tmp_path: Path,
) -> None:
    """Parallel build_batch_inprocess preserves input order, isolates unreadable files, and cancels cleanly."""
    import time
    import numpy as np
    from src.core.fingerprinter.audfprint_runtime import ensure_audfprint_importable

    ensure_audfprint_importable()
    import audio_read
    import audfprint_analyze
    import hash_table

    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(runner=mock_runner, locator=mock_locator)

    files = [
        tmp_path / "01_first.wav",
        tmp_path / "02_bad.wav",
        tmp_path / "03_second.wav",
        tmp_path / "04_third.wav",
    ]
    for f in files:
        f.write_bytes(b"RIFF")

    def _fake_wavfile2hashes(self_analyzer, filename):
        name = Path(filename).name
        if name == "01_first.wav":
            time.sleep(0.06)
            return np.array([[10, 100], [20, 101]], dtype=np.int32)
        if name == "02_bad.wav":
            return np.empty((0, 2), dtype=np.int32)
        if name == "03_second.wav":
            time.sleep(0.02)
            return np.array([[10, 200], [20, 201]], dtype=np.int32)
        return np.array([[10, 300], [20, 301]], dtype=np.int32)

    out_pklz = tmp_path / "parallel_small.pklz"
    with patch.object(audfprint_analyze.Analyzer, "wavfile2hashes", _fake_wavfile2hashes):
        built_path, unreadable, ht = service.build_batch_inprocess(
            files, out_pklz, worker_count=3
        )

    assert built_path == out_pklz
    assert built_path.is_file()
    assert unreadable == [files[1]]
    assert ht.names == ["01_first.wav", "03_second.wav", "04_third.wav"]
    assert int(np.sum(ht.counts)) == 6

    # Cancellation during parallel extraction is non-blocking and terminates active ffmpeg procs
    cancel_ev = threading.Event()
    started_ev = threading.Event()
    release_ev = threading.Event()

    def _slow_wavfile2hashes(self_analyzer, filename):
        started_ev.set()
        release_ev.wait(timeout=5.0)
        return np.array([[10, 100]], dtype=np.int32)

    cancel_out = tmp_path / "cancel_parallel.pklz"
    with (
        patch.object(audfprint_analyze.Analyzer, "wavfile2hashes", _slow_wavfile2hashes),
        patch.object(audio_read, "terminate_active_ffmpeg_processes") as mock_terminate,
    ):
        def _trigger_cancel() -> None:
            started_ev.wait(timeout=2.0)
            cancel_ev.set()

        canceller = threading.Thread(target=_trigger_cancel, daemon=True)
        canceller.start()
        t0 = time.monotonic()
        with pytest.raises(FingerprintBuilderCancelledError):
            service.build_batch_inprocess(
                files, cancel_out, worker_count=2, cancel_event=cancel_ev
            )
        elapsed = time.monotonic() - t0
        release_ev.set()
        canceller.join(timeout=1.0)

    assert elapsed < 2.0
    mock_terminate.assert_called()
    assert not cancel_out.exists()
    assert list(tmp_path.glob("cancel_parallel*.tmp")) == []

