"""Unit tests for cross-platform & frozen PyInstaller patches in vendored audfprint."""

from __future__ import annotations

import builtins
import gc
import io
import json
import pickle
import struct
import sys
import weakref
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from src.core.fingerprinter.builder import ensure_audfprint_importable


def _import_audfprint_modules():
    ensure_audfprint_importable()
    import audfprint
    import audfprint_analyze
    import audfprint_match
    import audio_read
    import hash_table

    return audfprint, audfprint_analyze, audfprint_match, audio_read, hash_table


def _failing_popen(*args: object, **kwargs: object) -> MagicMock:
    """Return a mock subprocess handle that fails with an invalid-audio stderr line."""
    proc = MagicMock()
    proc.stdout = io.BytesIO(b"")
    proc.stderr = io.BytesIO(b"Invalid data found when processing input\n")
    proc.stdin = None
    proc.returncode = 1
    return proc


class TestAudioReadFrozenAndParsing:
    """Verify FFmpegAudioFile env sanitization, ASTERISMO_FFMPEG_BIN, and stderr parsing."""

    def test_ffmpeg_audio_file_sanitizes_frozen_linux_env_and_honors_override(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, _, _, audio_read, _ = _import_audfprint_modules()
        dummy_audio = tmp_path / "clip.wav"
        dummy_audio.write_bytes(b"RIFF0000WAVE")

        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEI999/_internal")
        monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/usr/lib/host_orig")
        monkeypatch.setenv("ASTERISMO_FFMPEG_BIN", "/custom/bin/ffmpeg")

        stderr_lines = [
            b"Input #0, wav, from '/tmp/clip.wav':\n",
            b"  Duration: 00:00:03.00, bitrate: 176 kb/s\n",
            b"  Stream #0:0: Audio: pcm_s16le, 11025 Hz, mono, s16, 176 kb/s\n",
            b"",
        ]
        mock_proc = MagicMock()
        mock_proc.stdout = io.BytesIO(b"")
        mock_proc.stderr = io.BytesIO(b"".join(stderr_lines))
        mock_proc.stdin = None
        mock_proc.returncode = 0

        with patch.object(audio_read.subprocess, "Popen", return_value=mock_proc) as mock_popen:
            with audio_read.FFmpegAudioFile(str(dummy_audio), channels=1, sample_rate=11025) as f:
                assert f.sample_rate == 11025
                assert f.channels == 1

        mock_popen.assert_called_once()
        args, kwargs = mock_popen.call_args
        assert args[0][0] == "/custom/bin/ffmpeg"
        assert "env" in kwargs and kwargs["env"] is not None
        assert kwargs["env"]["LD_LIBRARY_PATH"] == "/usr/lib/host_orig"
        assert kwargs["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"

    def test_ffmpeg_audio_file_ignores_non_stream_audio_colon_in_stderr(
        self, tmp_path: Path
    ) -> None:
        _, _, _, audio_read, _ = _import_audfprint_modules()
        dummy_audio = tmp_path / "clip.wav"
        dummy_audio.write_bytes(b"RIFF0000WAVE")

        stderr_payload = (
            b"Input #0, wav, from '/tmp/Audio: Tape 1/clip.wav':\n"
            b"  Metadata:\n"
            b"    title           : Audio: Session 1\n"
            b"  Duration: 00:00:04.50, bitrate: 176 kb/s\n"
            b"  Stream #0:0: Audio: pcm_s16le, 22050 Hz, stereo, s16, 705 kb/s\n"
        )
        mock_proc = MagicMock()
        mock_proc.stdout = io.BytesIO(b"")
        mock_proc.stderr = io.BytesIO(stderr_payload)
        mock_proc.stdin = None
        mock_proc.returncode = 0

        with patch.object(audio_read.subprocess, "Popen", return_value=mock_proc):
            with audio_read.FFmpegAudioFile(str(dummy_audio)) as f:
                assert f.sample_rate_orig == 22050
                assert f.channels_orig == 2
                assert f.duration == pytest.approx(4.5, abs=0.05)

    def test_ffmpeg_audio_file_eof_surfaces_stderr_preview(self, tmp_path: Path) -> None:
        _, _, _, audio_read, _ = _import_audfprint_modules()
        dummy_audio = tmp_path / "broken.wav"
        dummy_audio.write_bytes(b"not audio")

        stderr_payload = (
            b"/usr/bin/ffmpeg: /tmp/_MEI/_internal/libstdc++.so.6: "
            b"version `GLIBCXX_3.4.32' not found\n"
        )
        mock_proc = MagicMock()
        mock_proc.stdout = io.BytesIO(b"")
        mock_proc.stderr = io.BytesIO(stderr_payload)
        mock_proc.stdin = None
        mock_proc.returncode = 1

        with patch.object(audio_read.subprocess, "Popen", return_value=mock_proc):
            with pytest.raises(ValueError, match="GLIBCXX_3.4.32"):
                audio_read.FFmpegAudioFile(str(dummy_audio))


class TestAudfprintAnalyzeAndCliGuards:
    """Verify Analyzer.ingest skips 0-hash tracks and audfprint.py guards zero duration."""

    def test_ingest_skips_hashtable_store_when_zero_hashes(
        self, tmp_path: Path
    ) -> None:
        _, audfprint_analyze, _, audio_read, hash_table = _import_audfprint_modules()
        analyzer = audfprint_analyze.Analyzer()
        analyzer.fail_on_error = False
        ht = hash_table.HashTable(hashbits=8, depth=8, maxtime=1024)

        unreadable = tmp_path / "unreadable.mp3"
        unreadable.write_bytes(b"NOT_AUDIO")

        with patch.object(audio_read.subprocess, "Popen", side_effect=_failing_popen):
            dur, nhashes = analyzer.ingest(ht, str(unreadable))

        assert dur == 0.0
        assert nhashes == 0
        assert len(ht.names) == 0

    def test_do_cmd_new_handles_zero_total_duration_without_zero_division(
        self, tmp_path: Path
    ) -> None:
        audfprint, audfprint_analyze, _, audio_read, hash_table = _import_audfprint_modules()
        analyzer = audfprint_analyze.Analyzer()
        analyzer.fail_on_error = False
        ht = hash_table.HashTable(hashbits=8, depth=8, maxtime=1024)

        bad1 = tmp_path / "bad1.mp3"
        bad2 = tmp_path / "bad2.mp3"
        bad1.write_bytes(b"NOT_AUDIO")
        bad2.write_bytes(b"NOT_AUDIO")
        reported: list[str] = []

        with patch.object(audio_read.subprocess, "Popen", side_effect=_failing_popen):
            audfprint.do_cmd(
                "new",
                analyzer,
                ht,
                [str(bad1), str(bad2)],
                None,
                ".",
                "hashes",
                reported.extend,
            )

        assert any("0.0 hashes/sec" in msg for msg in reported)
        assert len(ht.names) == 0


class TestAudfprintMatchProcessInfo:
    """Verify audfprint_match.process_info works on POSIX without legacy psutil methods."""

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX only")
    def test_process_info_returns_memory_and_cpu_times_on_posix(self) -> None:
        _, _, audfprint_match, _, _ = _import_audfprint_modules()
        rss, usrtime = audfprint_match.process_info()
        assert isinstance(rss, int) and rss > 0
        assert isinstance(usrtime, (int, float)) and usrtime >= 0.0


class TestAudfprintOptimizationPatches:
    """Verify audfprint.py flags/stats output and audio_read active process termination."""

    def test_audfprint_cli_new_raw_compress_basename_only_and_stats_marker(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        audfprint, audfprint_analyze, _, _, hash_table = _import_audfprint_modules()
        raw_part = tmp_path / "part1.pklz"

        def _fake_ingest(self_analyzer, ht, filename):
            hashes = np.array([[10, 100], [20, 200]], dtype=np.int32)
            ht.store(filename, hashes)
            self_analyzer.soundfiletotaldur += 2.0
            self_analyzer.soundfilecount += 1
            return 2.0, len(hashes)

        win_track = r"C:\Users\demo\Music\win_song.mp3"
        posix_track = "/tmp/music/posix_song.wav"

        with patch.object(audfprint_analyze.Analyzer, "ingest", _fake_ingest):
            audfprint.main(
                [
                    "audfprint.py",
                    "new",
                    "--hashbits",
                    "8",
                    "--bucketsize",
                    "8",
                    "--maxtime",
                    "1024",
                    "--compress-level",
                    "0",
                    "--basename-only",
                    "--dbase",
                    str(raw_part),
                    win_track,
                    posix_track,
                ]
            )

        out = capsys.readouterr().out
        assert raw_part.is_file()
        assert raw_part.read_bytes()[:2] != b"\x1f\x8b"

        stats_lines = [
            line for line in out.splitlines() if line.startswith("ASTERISMO_PKLZ_STATS ")
        ]
        assert len(stats_lines) == 1
        stats_payload = json.loads(stats_lines[0].split(" ", 1)[1])
        assert stats_payload["track_count"] == 2
        assert stats_payload["total_hashes"] == 4
        assert stats_payload["stored_hashes"] == 4
        assert stats_payload["sample_rate"] == 11025
        assert stats_payload["hashbits"] == 8
        assert stats_payload["bucketsize"] == 8
        assert stats_payload["maxtime"] == 1024
        assert stats_payload["track_names"] == ["win_song.mp3", "posix_song.wav"]

        loaded_part = hash_table.HashTable(str(raw_part))
        assert loaded_part.names == ["win_song.mp3", "posix_song.wav"]

    def test_audfprint_cli_newmerge_gzip_and_stats_marker(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        audfprint, _, _, _, hash_table = _import_audfprint_modules()
        raw_part = tmp_path / "part1.pklz"
        merged_out = tmp_path / "merged.pklz"

        ht = hash_table.HashTable(hashbits=8, depth=8, maxtime=1024)
        ht.params["samplerate"] = 11025
        hashes = np.array([[10, 100], [20, 200]], dtype=np.int32)
        ht.store(r"C:\Users\demo\Music\win_song.mp3", hashes)
        ht.store("/tmp/music/posix_song.wav", hashes)
        ht.save(str(raw_part), compresslevel=0)

        audfprint.main(
            [
                "audfprint.py",
                "newmerge",
                "--hashbits",
                "8",
                "--bucketsize",
                "8",
                "--maxtime",
                "1024",
                "--compress-level",
                "2",
                "--basename-only",
                "--dbase",
                str(merged_out),
                str(raw_part),
            ]
        )

        merge_out = capsys.readouterr().out
        assert merged_out.is_file()
        assert merged_out.read_bytes()[:2] == b"\x1f\x8b"
        merge_stats_lines = [
            line for line in merge_out.splitlines() if line.startswith("ASTERISMO_PKLZ_STATS ")
        ]
        assert len(merge_stats_lines) == 1
        merge_payload = json.loads(merge_stats_lines[0].split(" ", 1)[1])
        assert merge_payload["track_count"] == 2
        assert merge_payload["total_hashes"] == 4
        assert merge_payload["track_names"] == ["win_song.mp3", "posix_song.wav"]

    def test_audio_read_terminate_active_ffmpeg_processes_kills_inflight_decoders(
        self,
        tmp_path: Path,
    ) -> None:
        _, _, _, audio_read, _ = _import_audfprint_modules()
        dummy_audio = tmp_path / "live.wav"
        dummy_audio.write_bytes(b"RIFF0000WAVE")

        stderr_payload = (
            b"Input #0, wav, from '/tmp/live.wav':\n"
            b"  Duration: 00:00:03.00, bitrate: 176 kb/s\n"
            b"  Stream #0:0: Audio: pcm_s16le, 11025 Hz, mono, s16, 176 kb/s\n"
        )
        mock_proc = MagicMock()
        mock_proc.stdout = io.BytesIO(b"")
        mock_proc.stderr = io.BytesIO(stderr_payload)
        mock_proc.stdin = None
        mock_proc.returncode = None
        mock_proc.poll.return_value = None

        with patch.object(audio_read.subprocess, "Popen", return_value=mock_proc):
            f = audio_read.FFmpegAudioFile(str(dummy_audio), channels=1, sample_rate=11025)
            try:
                audio_read.terminate_active_ffmpeg_processes()
                assert mock_proc.kill.called or mock_proc.terminate.called
            finally:
                mock_proc.returncode = 0
                f.close()

        # After close, subsequent terminate call must not touch already-closed process
        mock_proc.kill.reset_mock()
        mock_proc.terminate.reset_mock()
        audio_read.terminate_active_ffmpeg_processes()
        mock_proc.kill.assert_not_called()
        mock_proc.terminate.assert_not_called()


def _reference_get_hits(ht: object, hashes: object) -> np.ndarray:
    """Reference HashTable.get_hits implementation for bit-for-bit parity checks."""
    maxtimemask = (1 << ht.maxtimebits) - 1
    hashmask = (1 << ht.hashbits) - 1
    rows: list[list[int]] = []
    for pair in hashes:
        time_ = int(pair[0])
        hash_ = int(pair[1]) & hashmask
        nids = min(ht.depth, int(ht.counts[hash_]))
        tabvals = ht.table[hash_, :nids]
        for val in tabvals:
            val_int = int(val)
            track_id = (val_int >> ht.maxtimebits) - 1
            delta_time = (val_int & maxtimemask) - time_
            rows.append([track_id, delta_time, hash_, time_])
    if not rows:
        return np.empty((0, 4), dtype=np.int32)
    return np.array(rows, dtype=np.int32)


class TestHashTableExactGetHits:
    """Verify HashTable.get_hits allocates exact (total_hits, 4) int32 arrays with parity."""

    def test_get_hits_allocates_exact_size_without_worst_case_preallocation_or_resize(
        self,
    ) -> None:
        _, _, _, _, hash_table = _import_audfprint_modules()
        ht = hash_table.HashTable(hashbits=8, depth=100, maxtime=1024)
        ht.store("Track A", [(10, 5), (20, 5), (30, 17)])
        ht.store("Track B", [(40, 5), (50, 42)])

        # 200 query hashes where only 2 buckets match (5 hits total vs 20,000 worst-case rows)
        query = np.array([[i * 2, 100 + (i % 150)] for i in range(200)], dtype=np.int32)
        query[0] = [15, 5]   # 3 hits
        query[100] = [25, 17]  # 1 hit
        query[199] = [35, 42]  # 1 hit
        expected = _reference_get_hits(ht, query)
        assert expected.shape == (5, 4)

        alloc_shapes: list[tuple[str, object]] = []
        real_zeros = hash_table.np.zeros
        real_empty = hash_table.np.empty

        def spy_zeros(shape, *args, **kwargs):
            alloc_shapes.append(("zeros", shape))
            return real_zeros(shape, *args, **kwargs)

        def spy_empty(shape, *args, **kwargs):
            alloc_shapes.append(("empty", shape))
            return real_empty(shape, *args, **kwargs)

        with patch.object(hash_table.np, "zeros", side_effect=spy_zeros):
            with patch.object(hash_table.np, "empty", side_effect=spy_empty):
                hits = ht.get_hits(query)

        assert hits.shape == expected.shape
        assert hits.dtype == np.int32
        assert np.array_equal(hits, expected)
        # Must never pre-allocate worst-case (nhashes * depth, 4)
        assert ("zeros", (len(query) * ht.depth, 4)) not in alloc_shapes
        assert ("empty", (len(query) * ht.depth, 4)) not in alloc_shapes
        assert ("empty", (len(expected), 4)) in alloc_shapes

    @pytest.mark.parametrize(
        "empty_query",
        [
            [],
            np.empty((0, 2), dtype=np.int32),
            np.zeros((0, 2), dtype=np.int64),
        ],
    )
    def test_get_hits_and_match_hashes_handle_empty_and_zero_hit_queries(
        self,
        empty_query: object,
    ) -> None:
        _, _, audfprint_match, _, hash_table = _import_audfprint_modules()
        ht = hash_table.HashTable(hashbits=8, depth=64, maxtime=1024)
        ht.store("Track A", [(10, 5), (20, 15)])

        hits = ht.get_hits(empty_query)
        assert hits.shape == (0, 4)
        assert hits.dtype == np.int32

        matcher = audfprint_match.Matcher()
        matched = matcher.match_hashes(ht, empty_query)
        assert matched.shape == (0, 7)

        # Non-empty query with zero matching hashes in the table
        zero_hit_query = np.array([[i, 200 + (i % 50)] for i in range(50)], dtype=np.int32)
        alloc_shapes: list[object] = []
        real_zeros = hash_table.np.zeros
        real_empty = hash_table.np.empty

        def spy_zeros(shape, *args, **kwargs):
            alloc_shapes.append(shape)
            return real_zeros(shape, *args, **kwargs)

        def spy_empty(shape, *args, **kwargs):
            alloc_shapes.append(shape)
            return real_empty(shape, *args, **kwargs)

        with patch.object(hash_table.np, "zeros", side_effect=spy_zeros):
            with patch.object(hash_table.np, "empty", side_effect=spy_empty):
                zero_hits = ht.get_hits(zero_hit_query)

        assert zero_hits.shape == (0, 4)
        assert zero_hits.dtype == np.int32
        assert (len(zero_hit_query) * ht.depth, 4) not in alloc_shapes
        assert matcher.match_hashes(ht, zero_hit_query).shape == (0, 7)

    @pytest.mark.parametrize("input_kind", ["list", "ndarray_int32", "ndarray_int64"])
    def test_get_hits_matches_reference_with_overfull_unmasked_and_negative_deltas(
        self,
        input_kind: str,
    ) -> None:
        _, _, _, _, hash_table = _import_audfprint_modules()
        ht = hash_table.HashTable(hashbits=6, depth=4, maxtime=1024)

        # Partial bucket (hash 3), exact-depth bucket (hash 7), overfull bucket (hash 12: counts=7 > depth=4)
        ht.store("Track 0", [(5, 3), (10, 7), (15, 7), (20, 12), (25, 12), (30, 12)])
        ht.store("Track 1", [(40, 7), (45, 7), (50, 12), (55, 12), (60, 12), (65, 12)])
        assert ht.counts[12] == 7 > ht.depth

        raw_pairs = [
            (0, 3),                  # positive delta
            (5, 3),                  # zero delta
            (500, 3),                # negative delta (-495) -> guards NumPy 2.x uint32 underflow
            (100, 99),               # unseen hash (99 & 63 = 35, empty bucket)
            (12, 7 + (1 << 6)),      # unmasked hash >= 2^hashbits -> maps to 7
            (800, 12 + (5 << 6)),    # unmasked hash + overfull bucket + large negative delta
        ]
        if input_kind == "list":
            query: object = raw_pairs
        elif input_kind == "ndarray_int32":
            query = np.array(raw_pairs, dtype=np.int32)
        else:
            query = np.array(raw_pairs, dtype=np.int64)

        expected = _reference_get_hits(ht, raw_pairs)
        hits = ht.get_hits(query)

        assert hits.dtype == np.int32
        assert hits.shape == expected.shape
        assert np.array_equal(hits, expected)
        # Verify negative deltas were preserved as signed negative int32 values
        assert int(np.min(hits[:, 1])) < -400


class _TrackingInt32Array(np.ndarray):
    """ndarray subclass that records argsort() and astype() calls across views."""

    def __new__(cls, input_array: object) -> _TrackingInt32Array:
        obj = np.asarray(input_array, dtype=np.int32).view(cls)
        obj.argsort_calls = []
        obj.astype_calls = []
        return obj

    def __array_finalize__(self, obj: object) -> None:
        if obj is None:
            return
        self.argsort_calls = getattr(obj, "argsort_calls", [])
        self.astype_calls = getattr(obj, "astype_calls", [])

    def argsort(self, *args, **kwargs):
        self.argsort_calls.append(self.shape)
        return super().argsort(*args, **kwargs)

    def astype(self, dtype, *args, **kwargs):
        self.astype_calls.append((self.shape, np.dtype(dtype)))
        return super().astype(dtype, *args, **kwargs)


def _reference_approx_match_counts(
    matcher: object,
    audfprint_match: object,
    hits: np.ndarray,
    ids: np.ndarray,
    rawcounts: np.ndarray,
) -> np.ndarray:
    """Reference _approx_match_counts implementation for exact parity verification."""
    results = np.zeros((len(ids), 7), np.int32)
    if not hits.size:
        return results
    sorted_hits = hits[hits[:, 3].argsort()]
    allids = sorted_hits[:, 0].astype(np.int64)
    alltimes = sorted_hits[:, 1].astype(np.int64)
    mintime = int(np.amin(alltimes))
    alltimes = alltimes - mintime
    nresults = 0
    min_time = 0
    max_time = 0
    for urank, (track_id, rawcount) in enumerate(zip(ids, rawcounts)):
        track_id = int(track_id)
        bincounts = np.bincount(alltimes[allids == track_id])
        still_looking = True
        filtered_bincounts = audfprint_match.keep_local_maxes(bincounts)
        found_this_id = 0
        while still_looking:
            mode = int(np.argmax(filtered_bincounts))
            if filtered_bincounts[mode] <= matcher.threshcount:
                still_looking = False
                continue
            count = int(
                np.sum(bincounts[max(0, mode - matcher.window) : (mode + matcher.window + 1)])
            )
            if matcher.find_time_range:
                min_time, max_time = matcher._calculate_time_ranges(
                    sorted_hits, track_id, mode + mintime
                )
            results[nresults, :] = [
                track_id,
                count,
                mode + mintime,
                int(rawcount),
                urank,
                min_time,
                max_time,
            ]
            nresults += 1
            if nresults >= results.shape[0]:
                results = np.vstack([results, np.zeros(results.shape, np.int32)])
            filtered_bincounts[max(0, mode - matcher.window) : (mode + matcher.window + 1)] = 0
            found_this_id += 1
            if found_this_id > matcher.max_alignments_per_id:
                still_looking = False
    return results[:nresults, :]


class TestMatcherApproxMatchCountsOptimization:
    """Verify Matcher._approx_match_counts avoids full int64 copies and unnecessary sorts."""

    @pytest.mark.parametrize("find_time_range", [False, True])
    def test_approx_match_counts_avoids_full_int64_copies_and_sorts_only_when_needed(
        self,
        find_time_range: bool,
    ) -> None:
        _, _, audfprint_match, _, _ = _import_audfprint_modules()
        matcher = audfprint_match.Matcher()
        matcher.threshcount = 4
        matcher.find_time_range = find_time_range
        matcher.max_alignments_per_id = 1

        # Build 400 hits: 12 aligned hits for track 0 (unsorted orig_time), 388 noise hits for others
        rows: list[list[int]] = []
        for i in range(12):
            rows.append([0, -25, 100 + i, 500 - i * 10])
        for i in range(388):
            rows.append([1 + (i % 10), (i * 7) % 200 - 100, 1000 + i, i * 3])
        raw_hits = np.array(rows, dtype=np.int32)
        snapshot = raw_hits.copy()
        tracked_hits = _TrackingInt32Array(raw_hits)

        ids = np.array([0], dtype=np.int32)
        rawcounts = np.array([12], dtype=np.int32)
        expected = _reference_approx_match_counts(
            matcher, audfprint_match, raw_hits, ids, rawcounts
        )

        actual = matcher._approx_match_counts(tracked_hits, ids, rawcounts)

        # Exact parity and zero in-place mutation of hits
        assert np.array_equal(actual, expected)
        assert np.array_equal(np.asarray(tracked_hits), snapshot)

        # Must never copy full-length allids or alltimes into int64
        full_len = len(raw_hits)
        full_length_int64_copies = [
            call
            for call in tracked_hits.astype_calls
            if call[0] == (full_len,) and call[1] == np.dtype(np.int64)
        ]
        assert full_length_int64_copies == [], (
            f"Unexpected full-length int64 copies: {full_length_int64_copies}"
        )

        # Must skip full hits sorting when find_time_range is False
        if find_time_range:
            assert tracked_hits.argsort_calls == [(full_len,)]
        else:
            assert tracked_hits.argsort_calls == []

    def test_approx_match_counts_handles_wide_negative_skews_without_int32_overflow(
        self,
    ) -> None:
        _, _, audfprint_match, _, _ = _import_audfprint_modules()
        matcher = audfprint_match.Matcher()
        matcher.threshcount = 4
        matcher.find_time_range = False
        matcher.max_alignments_per_id = 1

        # Track 0 at -1.5e9 and Track 1 at +1.5e9: global span (3e9) exceeds int32 max,
        # while per-ID span is only 2 bins (6 hits at mode > threshcount=4, plus 2 adjacent).
        rows = (
            [[0, -1_500_000_000, 10 + i, i * 5] for i in range(6)]
            + [[0, -1_499_999_999, 20 + i, i * 5] for i in range(2)]
            + [[1, 1_500_000_000, 200 + i, i * 5] for i in range(6)]
            + [[1, 1_500_000_001, 220 + i, i * 5] for i in range(2)]
        )
        hits = np.array(rows, dtype=np.int32)
        snapshot = hits.copy()
        ids = np.array([0, 1], dtype=np.int32)
        rawcounts = np.array([8, 8], dtype=np.int32)

        real_bincount = audfprint_match.np.bincount

        def bounded_bincount(x, *args, **kwargs):
            arr = np.asarray(x)
            if arr.size and int(np.amax(arr)) > 100:
                raise AssertionError(
                    f"bincount span {int(np.amax(arr))} exceeded per-ID bound"
                )
            return real_bincount(arr, *args, **kwargs)

        with patch.object(audfprint_match.np, "bincount", side_effect=bounded_bincount):
            results = matcher._approx_match_counts(hits, ids, rawcounts)

        assert np.array_equal(hits, snapshot)
        assert results.shape == (2, 7)
        assert results[0, 0] == 0
        assert results[0, 1] == 8
        assert results[0, 2] in (-1_500_000_000, -1_499_999_999)
        assert results[1, 0] == 1
        assert results[1, 1] == 8
        assert results[1, 2] in (1_500_000_000, 1_500_000_001)

    @pytest.mark.parametrize("find_time_range", [False, True])
    def test_approx_match_counts_parity_multiple_alignments_empty_and_hashesfor(
        self,
        find_time_range: bool,
    ) -> None:
        _, _, audfprint_match, _, hash_table = _import_audfprint_modules()
        ht = hash_table.HashTable(hashbits=8, depth=16, maxtime=4096)

        # Track 0 has two distinct alignments (skew +30 and skew +200); Track 1 has negative skew (-40)
        track0_pairs = [(130 + i * 4, 10 + i) for i in range(10)] + [
            (300 + i * 4, 50 + i) for i in range(8)
        ]
        track1_pairs = [(60 + i * 4, 90 + i) for i in range(9)]
        ht.store("Track Zero", track0_pairs)
        ht.store("Track One", track1_pairs)

        query = np.array(
            [(100 + i * 4, 10 + i) for i in range(10)]
            + [(100 + i * 4, 50 + i) for i in range(8)]
            + [(100 + i * 4, 90 + i) for i in range(9)],
            dtype=np.int32,
        )

        matcher = audfprint_match.Matcher()
        matcher.exact_count = False
        matcher.threshcount = 4
        matcher.find_time_range = find_time_range
        matcher.max_alignments_per_id = 2

        hits = ht.get_hits(query)
        hits_snapshot = hits.copy()
        bestids, rawcounts = matcher._best_count_ids(hits, ht)

        expected_approx = _reference_approx_match_counts(
            matcher, audfprint_match, hits, bestids, rawcounts
        )
        actual_approx = matcher._approx_match_counts(hits, bestids, rawcounts)
        assert np.array_equal(actual_approx, expected_approx)
        assert np.array_equal(hits, hits_snapshot)
        # Track 0 must produce 2 distinct alignments
        assert int(np.sum(actual_approx[:, 0] == 0)) == 2
        # Track 1 must produce 1 alignment with negative skew (-40)
        track1_rows = actual_approx[actual_approx[:, 0] == 1]
        assert track1_rows.shape[0] == 1
        assert int(track1_rows[0, 2]) == -40

        # Empty hits returns (0, 7) int32
        empty_res = matcher._approx_match_counts(
            np.empty((0, 4), dtype=np.int32),
            np.empty((0,), dtype=np.int32),
            np.empty((0,), dtype=np.int32),
        )
        assert empty_res.shape == (0, 7)
        assert empty_res.dtype == np.int32

        # match_hashes(..., hashesfor=0) must recover exact unique match hashes
        res, match_hashes = matcher.match_hashes(ht, query, hashesfor=0)
        assert res.shape[0] == 3
        assert int(res[0, 0]) == 0
        assert int(res[0, 1]) == 10
        assert int(res[0, 2]) == 30
        assert match_hashes.shape == (10, 2)


def _make_synthetic_multiharmonic_audio(
    duration_s: float = 15.0,
    sr: int = 11025,
) -> np.ndarray:
    """Create deterministic multi-harmonic + transient float32 audio for parity tests."""
    n_samples = int(duration_s * sr)
    t = np.arange(n_samples, dtype=np.float64) / sr
    # Multi-harmonic chords with slow FM modulation
    signal = (
        0.30 * np.sin(2.0 * np.pi * (220.0 + 18.0 * np.sin(2.0 * np.pi * 0.4 * t)) * t)
        + 0.22 * np.sin(2.0 * np.pi * (440.0 + 35.0 * np.cos(2.0 * np.pi * 0.25 * t)) * t)
        + 0.16 * np.sin(2.0 * np.pi * (880.0 + 60.0 * np.sin(2.0 * np.pi * 0.7 * t)) * t)
        + 0.12 * np.sin(2.0 * np.pi * (1760.0 + 90.0 * np.sin(2.0 * np.pi * 1.1 * t)) * t)
    )
    # Periodic damped percussive bursts at distinct frequencies
    rng = np.random.default_rng(42)
    for idx in range(1, int(duration_s * 3)):
        start = int(idx * sr / 3)
        burst_len = min(int(0.08 * sr), n_samples - start)
        if burst_len <= 0:
            break
        bt = np.arange(burst_len, dtype=np.float64) / sr
        freq = 500.0 + (idx % 7) * 320.0
        env = np.exp(-bt / 0.02)
        signal[start : start + burst_len] += 0.35 * env * np.sin(2.0 * np.pi * freq * bt)
    signal += 0.015 * rng.standard_normal(n_samples)
    peak = np.max(np.abs(signal))
    if peak > 0:
        signal = signal / peak * 0.85
    return signal.astype(np.float32)


def _reference_first_order_hpf_float64(
    sgram: np.ndarray,
    pole: float,
) -> np.ndarray:
    """Independent pure-Python float64 Direct Form II Transposed 1st-order IIR reference.

    Implements y[t] = x[t] - x[t-1] + pole * y[t-1] (b=[1, -1], a=[1, -pole]) along axis=1.
    """
    n_rows, n_cols = sgram.shape
    out = np.empty((n_rows, n_cols), dtype=np.float64)
    p = float(pole)
    for r in range(n_rows):
        z = 0.0
        for c in range(n_cols):
            x_val = float(sgram[r, c])
            y_val = x_val + z
            z = -x_val + p * y_val
            out[r, c] = y_val
    return out


def _reference_float64_dedup_hashes(
    audfprint_analyze: object,
    signal_f32: np.ndarray,
) -> np.ndarray:
    """Reference float64 landmark extraction matching the original audfprint pipeline."""
    analyzer = audfprint_analyze.Analyzer()
    d = np.asarray(signal_f32, dtype=np.float64)
    n_fft = analyzer.n_fft
    n_hop = analyzer.n_hop
    a_dec = (1 - 0.01 * (analyzer.density * np.sqrt(n_hop / 352.8) / 35)) ** (
        1 / audfprint_analyze.OVERSAMP
    )
    mywin = np.hanning(n_fft + 2)[1:-1]
    padded = np.pad(d, n_fft // 2, mode="reflect")
    num_frames = 1 + ((padded.shape[0] - len(mywin)) // n_hop)
    frames = np.lib.stride_tricks.as_strided(
        padded,
        shape=(num_frames, len(mywin)),
        strides=(padded.strides[0] * n_hop, padded.strides[0]),
    )
    sgram = np.abs(np.fft.rfft(frames * mywin, n_fft).transpose())
    sgrammax = np.max(sgram)
    if sgrammax > 0.0:
        sgram = np.log(np.maximum(sgram, sgrammax / 1e6))
        sgram = sgram - np.mean(sgram)
    sgram = _reference_first_order_hpf_float64(
        sgram,
        audfprint_analyze.HPF_POLE ** (1 / audfprint_analyze.OVERSAMP),
    )[:-1, :]
    peaks = analyzer._decaying_threshold_fwd_prune(sgram, a_dec)
    peaks = analyzer._decaying_threshold_bwd_prune_peaks(sgram, peaks, a_dec)
    pklist = [
        (col, bin_)
        for col in range(sgram.shape[1])
        for bin_ in np.nonzero(peaks[:, col])[0]
    ]
    raw_hashes = audfprint_analyze.landmarks2hashes(analyzer.peaks2landmarks(pklist))
    if len(raw_hashes) == 0:
        return np.zeros((0, 2), dtype=np.int32)
    merged = (raw_hashes[:, 0].astype(np.uint64) << 32) + raw_hashes[:, 1].astype(np.uint64)
    unique_merged = np.sort(np.unique(merged))
    return np.hstack(
        [
            (unique_merged >> 32)[:, np.newaxis],
            (unique_merged & ((1 << 32) - 1))[:, np.newaxis],
        ]
    ).astype(np.int32)


class TestCompactSinglePrecisionStftAndPeaks:
    """Verify chunked float32 STFT, stft_magnitude, vectorized HPF, bool peaks, and hash parity."""

    def test_stft_preserves_float32_complex64_and_float64_complex128_chunked(self) -> None:
        ensure_audfprint_importable()
        import stft

        assert not hasattr(stft, "scipy")
        assert stft._DEFAULT_STFT_CHUNK_FRAMES == 2048

        # ~2188 frames at hop=256 so chunking (> 2048 frames) is exercised
        n_fft = 512
        hop = 256
        rng = np.random.default_rng(123)
        sig_f32 = rng.standard_normal(560_000).astype(np.float32)
        win_f32 = np.hanning(n_fft + 2)[1:-1].astype(np.float32)

        rfft_calls: list[tuple[tuple[int, ...], np.dtype]] = []
        real_rfft = np.fft.rfft

        def spy_rfft(x, *args, **kwargs):
            arr = np.asarray(x)
            rfft_calls.append((arr.shape, arr.dtype))
            return real_rfft(x, *args, **kwargs)

        with patch.object(stft.np.fft, "rfft", side_effect=spy_rfft):
            out_f32 = stft.stft(sig_f32, n_fft=n_fft, hop_length=hop, window=win_f32)

        # Verify chunked single-precision execution via numpy.fft.rfft
        assert len(rfft_calls) == 2
        assert all(shape[0] <= stft._DEFAULT_STFT_CHUNK_FRAMES for shape, _ in rfft_calls)
        assert all(dtype == np.float32 for _, dtype in rfft_calls)
        assert out_f32.dtype == np.complex64

        # Bit-exact parity with unchunked single-precision numpy.fft.rfft
        padded_f32 = np.pad(sig_f32, n_fft // 2, mode="reflect")
        frames_f32 = stft.frame(padded_f32, len(win_f32), hop)
        expected_f32 = real_rfft(frames_f32 * win_f32, n=n_fft).transpose()
        assert expected_f32.dtype == np.complex64
        assert out_f32.shape == expected_f32.shape
        assert np.array_equal(out_f32, expected_f32)

        # Default window=None on float32 also preserves complex64
        out_default_win = stft.stft(sig_f32[:4096], n_fft=n_fft, hop_length=hop)
        assert out_default_win.dtype == np.complex64

        # float64 input preserves complex128 and matches unchunked output
        sig_f64 = sig_f32[:600_000:10].astype(np.float64)
        out_f64 = stft.stft(sig_f64, n_fft=n_fft, hop_length=hop)
        assert out_f64.dtype == np.complex128
        padded_f64 = np.pad(sig_f64, n_fft // 2, mode="reflect")
        win_f64 = stft.periodic_hann(n_fft).astype(np.float64)
        frames_f64 = stft.frame(padded_f64, n_fft, hop)
        expected_f64 = real_rfft(frames_f64 * win_f64, n=n_fft).transpose()
        assert np.array_equal(out_f64, expected_f64)

    def test_stft_imports_and_computes_without_scipy(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import importlib.util

        ensure_audfprint_importable()
        import stft as existing_stft

        monkeypatch.setitem(sys.modules, "scipy", None)
        monkeypatch.setitem(sys.modules, "scipy.fft", None)

        spec = importlib.util.spec_from_file_location("_stft_no_scipy", existing_stft.__file__)
        assert spec is not None and spec.loader is not None
        isolated_stft = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(isolated_stft)

        sig_f32 = np.linspace(-0.5, 0.5, 4096, dtype=np.float32)
        spec_out = isolated_stft.stft(sig_f32, n_fft=512, hop_length=256)
        mag_out = isolated_stft.stft_magnitude(sig_f32, n_fft=512, hop_length=256)
        assert spec_out.dtype == np.complex64
        assert mag_out.dtype == np.float32
        assert np.array_equal(mag_out, np.abs(spec_out))

    def test_stft_magnitude_returns_float32_bit_exact_with_abs_stft(self) -> None:
        ensure_audfprint_importable()
        import stft

        n_fft = 512
        hop = 256
        rng = np.random.default_rng(77)
        sig_f32 = rng.standard_normal(560_000).astype(np.float32)
        win_f32 = np.hanning(n_fft + 2)[1:-1].astype(np.float32)

        mag_f32 = stft.stft_magnitude(sig_f32, n_fft=n_fft, hop_length=hop, window=win_f32)
        expected_f32 = np.abs(stft.stft(sig_f32, n_fft=n_fft, hop_length=hop, window=win_f32))

        assert mag_f32.dtype == np.float32
        assert mag_f32.shape == (n_fft // 2 + 1, expected_f32.shape[1])
        assert np.array_equal(mag_f32, expected_f32)

        sig_f64 = sig_f32[:16_000].astype(np.float64)
        mag_f64 = stft.stft_magnitude(sig_f64, n_fft=n_fft, hop_length=hop)
        expected_f64 = np.abs(stft.stft(sig_f64, n_fft=n_fft, hop_length=hop))
        assert mag_f64.dtype == np.float64
        assert np.array_equal(mag_f64, expected_f64)

    def test_apply_first_order_hpf_matches_float64_reference_preserves_float32_and_handles_empty(
        self,
    ) -> None:
        _, audfprint_analyze, _, _, _ = _import_audfprint_modules()
        rng = np.random.default_rng(2025)
        sgram_f32 = rng.standard_normal((32, 64)).astype(np.float32)

        # Passing an np.float64 scalar pole must NOT silently upcast float32 output to float64
        pole_f64 = np.float64(audfprint_analyze.HPF_POLE)
        out_f32 = audfprint_analyze.apply_first_order_hpf(sgram_f32, pole_f64)
        expected_f64 = _reference_first_order_hpf_float64(sgram_f32, float(pole_f64))

        assert out_f32.dtype == np.float32
        assert out_f32.shape == sgram_f32.shape
        assert np.allclose(out_f32, expected_f64, rtol=1e-5, atol=1e-5)

        # float64 input preserves float64 precision
        sgram_f64 = sgram_f32.astype(np.float64)
        out_f64 = audfprint_analyze.apply_first_order_hpf(sgram_f64, pole_f64)
        assert out_f64.dtype == np.float64
        assert np.allclose(out_f64, expected_f64, rtol=1e-12, atol=1e-12)

        # Empty time axis (n_cols == 0) returns cleanly without index errors
        empty_f32 = np.empty((16, 0), dtype=np.float32)
        out_empty = audfprint_analyze.apply_first_order_hpf(empty_f32, pole_f64)
        assert out_empty.shape == (16, 0)
        assert out_empty.dtype == np.float32

    def test_analyze_and_match_modules_import_without_scipy_signal(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import importlib.util

        _, existing_analyze, existing_match, _, _ = _import_audfprint_modules()
        assert not hasattr(existing_analyze, "scipy")
        assert not hasattr(existing_match, "scipy")

        monkeypatch.setitem(sys.modules, "scipy", None)
        monkeypatch.setitem(sys.modules, "scipy.signal", None)

        for mod_name, file_path in (
            ("_audfprint_analyze_no_scipy", existing_analyze.__file__),
            ("_audfprint_match_no_scipy", existing_match.__file__),
        ):
            spec = importlib.util.spec_from_file_location(mod_name, file_path)
            assert spec is not None and spec.loader is not None
            isolated_mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(isolated_mod)
            assert not hasattr(isolated_mod, "scipy")

    def test_find_peaks_uses_float32_spectrogram_pure_numpy_hpf_and_bool_peaks(self) -> None:
        _, audfprint_analyze, _, _, _ = _import_audfprint_modules()

        analyzer = audfprint_analyze.Analyzer()
        sig_f32 = _make_synthetic_multiharmonic_audio(duration_s=4.0, sr=11025)

        hpf_calls: list[dict[str, object]] = []
        real_hpf = audfprint_analyze.apply_first_order_hpf

        def spy_hpf(sgram, pole):
            res = real_hpf(sgram, pole)
            hpf_calls.append(
                {
                    "x_dtype": np.asarray(sgram).dtype,
                    "x_shape": np.asarray(sgram).shape,
                    "pole": pole,
                    "out_dtype": np.asarray(res).dtype,
                    "out_shape": np.asarray(res).shape,
                }
            )
            return res

        fwd_observed: dict[str, object] = {}
        bwd_observed: dict[str, object] = {}
        real_fwd = analyzer._decaying_threshold_fwd_prune
        real_bwd = analyzer._decaying_threshold_bwd_prune_peaks

        def spy_fwd(sgram, a_dec):
            fwd_observed["sgram_dtype"] = sgram.dtype
            fwd_observed["sgram_shape"] = sgram.shape
            peaks = real_fwd(sgram, a_dec)
            fwd_observed["peaks_dtype"] = peaks.dtype
            return peaks

        def spy_bwd(sgram, peaks, a_dec):
            pruned = real_bwd(sgram, peaks, a_dec)
            bwd_observed["peaks_dtype"] = pruned.dtype
            return pruned

        with (
            patch.object(audfprint_analyze, "apply_first_order_hpf", side_effect=spy_hpf),
            patch.object(analyzer, "_decaying_threshold_fwd_prune", side_effect=spy_fwd),
            patch.object(analyzer, "_decaying_threshold_bwd_prune_peaks", side_effect=spy_bwd),
        ):
            pklist = analyzer.find_peaks(sig_f32, 11025)

        assert len(pklist) > 0
        # Single pure-NumPy HPF call along axis=1 in float32 (Nyquist already sliced)
        assert len(hpf_calls) == 1
        call = hpf_calls[0]
        assert call["x_dtype"] == np.float32
        assert call["out_dtype"] == np.float32
        assert call["x_shape"][0] == analyzer.n_fft // 2

        # Forward and backward peak pruning operate on float32 sgram and bool peaks matrix
        assert fwd_observed["sgram_dtype"] == np.float32
        assert fwd_observed["peaks_dtype"] == np.bool_
        assert bwd_observed["peaks_dtype"] == np.bool_

    def test_compact_float32_bool_extraction_matches_reference_float64_hash_parity(self) -> None:
        _, audfprint_analyze, _, _, _ = _import_audfprint_modules()
        sig_f32 = _make_synthetic_multiharmonic_audio(duration_s=15.0, sr=11025)

        analyzer = audfprint_analyze.Analyzer()
        pklist = analyzer.find_peaks(sig_f32, 11025)
        raw_hashes = audfprint_analyze.landmarks2hashes(analyzer.peaks2landmarks(pklist))
        merged = (raw_hashes[:, 0].astype(np.uint64) << 32) + raw_hashes[:, 1].astype(np.uint64)
        unique_merged = np.sort(np.unique(merged))
        actual_hashes = np.hstack(
            [
                (unique_merged >> 32)[:, np.newaxis],
                (unique_merged & ((1 << 32) - 1))[:, np.newaxis],
            ]
        ).astype(np.int32)

        ref_hashes = _reference_float64_dedup_hashes(audfprint_analyze, sig_f32)

        assert len(ref_hashes) > 100
        assert actual_hashes.shape == ref_hashes.shape
        assert np.array_equal(actual_hashes, ref_hashes)

    def test_find_peaks_edge_cases_empty_silence_short_and_float64(self) -> None:
        _, audfprint_analyze, _, _, _ = _import_audfprint_modules()
        analyzer = audfprint_analyze.Analyzer()

        # Empty waveform
        assert analyzer.find_peaks(np.array([], dtype=np.float32), 11025) == []

        # All-zero silence
        assert analyzer.find_peaks(np.zeros(11025, dtype=np.float32), 11025) == []

        # 1-sample short waveform pads and transforms cleanly without raising
        short_peaks = analyzer.find_peaks(np.array([0.5], dtype=np.float32), 11025)
        assert isinstance(short_peaks, list)

        # float64 input (e.g. wavread fallback) normalizes cleanly to float32
        sig_f32 = _make_synthetic_multiharmonic_audio(duration_s=3.0, sr=11025)
        sig_f64 = sig_f32.astype(np.float64)
        peaks_f32 = analyzer.find_peaks(sig_f32, 11025)
        peaks_f64 = analyzer.find_peaks(sig_f64, 11025)
        assert len(peaks_f64) > 0
        assert peaks_f64 == peaks_f32


class TestAudfprintMergeMemoryRelease:
    """Verify do_cmd('merge'/'newmerge') releases each hash_tab2 before loading the next."""

    @staticmethod
    def _save_part_pklz(
        hash_table_mod: object,
        path: Path,
        track_name: str,
        *,
        samplerate: int = 11025,
        hash_seed: int = 10,
    ) -> None:
        ht = hash_table_mod.HashTable(hashbits=8, depth=8, maxtime=1024)
        ht.params["samplerate"] = samplerate
        hashes = np.array(
            [[10 + hash_seed, 20 + hash_seed], [30 + hash_seed, 40 + hash_seed]],
            dtype=np.int32,
        )
        ht.store(track_name, hashes)
        ht.save(str(path), compresslevel=0)

    @pytest.mark.parametrize("cmd", ["merge", "newmerge"])
    def test_do_cmd_merge_releases_each_part_table_before_loading_next(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        cmd: str,
    ) -> None:
        audfprint, _, _, _, hash_table = _import_audfprint_modules()
        part_paths = [tmp_path / f"part{i}.pklz" for i in range(1, 4)]
        for idx, part_path in enumerate(part_paths, start=1):
            self._save_part_pklz(
                hash_table,
                part_path,
                f"track_{idx}.mp3",
                samplerate=11025,
                hash_seed=idx * 5,
            )

        dest_ht = hash_table.HashTable(hashbits=8, depth=8, maxtime=1024)
        if cmd == "merge":
            dest_ht.params["samplerate"] = 11025

        all_refs: list[weakref.ReferenceType[object]] = [weakref.ref(dest_ht)]
        part_refs: list[weakref.ReferenceType[object]] = []
        concurrent_counts: list[int] = []
        real_init = hash_table.HashTable.__init__

        def spy_init(self_ht, *args, **kwargs):
            gc.collect()
            # Previous part table must already be released before the next one is loaded
            assert all(ref() is None for ref in part_refs), (
                "Previous hash_tab2 was still alive when loading the next part"
            )
            real_init(self_ht, *args, **kwargs)
            ref = weakref.ref(self_ht)
            part_refs.append(ref)
            all_refs.append(ref)
            gc.collect()
            concurrent_counts.append(sum(1 for r in all_refs if r() is not None))

        monkeypatch.setattr(hash_table.HashTable, "__init__", spy_init)
        audfprint.do_cmd(
            cmd,
            None,
            dest_ht,
            [str(p) for p in part_paths],
            None,
            ".",
            "hashes",
            lambda _msgs: None,
        )

        gc.collect()
        assert len(part_refs) == 3
        assert max(concurrent_counts) <= 2
        assert all(ref() is None for ref in part_refs)
        assert dest_ht.params["samplerate"] == 11025
        assert dest_ht.names == ["track_1.mp3", "track_2.mp3", "track_3.mp3"]

    @pytest.mark.parametrize("cmd", ["merge", "newmerge"])
    def test_do_cmd_merge_releases_part_table_on_samplerate_mismatch_error(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        cmd: str,
    ) -> None:
        audfprint, _, _, _, hash_table = _import_audfprint_modules()
        part1 = tmp_path / "part1.pklz"
        part2_bad_sr = tmp_path / "part2_bad_sr.pklz"
        self._save_part_pklz(hash_table, part1, "track_1.mp3", samplerate=11025, hash_seed=5)
        self._save_part_pklz(
            hash_table, part2_bad_sr, "track_2.mp3", samplerate=22050, hash_seed=15
        )

        dest_ht = hash_table.HashTable(hashbits=8, depth=8, maxtime=1024)
        if cmd == "merge":
            dest_ht.params["samplerate"] = 11025

        part_refs: list[weakref.ReferenceType[object]] = []
        real_init = hash_table.HashTable.__init__

        def spy_init(self_ht, *args, **kwargs):
            real_init(self_ht, *args, **kwargs)
            part_refs.append(weakref.ref(self_ht))

        monkeypatch.setattr(hash_table.HashTable, "__init__", spy_init)
        with pytest.raises(AssertionError) as exc_info:
            audfprint.do_cmd(
                cmd,
                None,
                dest_ht,
                [str(part1), str(part2_bad_sr)],
                None,
                ".",
                "hashes",
                lambda _msgs: None,
            )

        # Even while exc_info holds the traceback frame, finally: del hash_tab2
        # must have cleared the local reference to the failing part table.
        gc.collect()
        assert exc_info.value is not None
        assert len(part_refs) == 2
        assert all(ref() is None for ref in part_refs)


class TestAudfprintHashBundleExtractAndAssemble:
    """Verify compact .afhb binary bundle extraction, k-way streaming assembly, and bounds checks."""

    @staticmethod
    def _build_valid_afhb_bytes(
        records: list[tuple[int, str, np.ndarray]],
    ) -> bytes:
        chunks = [b"AFHB0001"]
        for track_idx, track_name, hashes in records:
            name_bytes = track_name.encode("utf-8")
            hash_arr = np.ascontiguousarray(hashes, dtype="<i4")
            assert hash_arr.ndim == 2 and hash_arr.shape[1] == 2
            chunks.append(struct.pack("<III", track_idx, len(name_bytes), len(hash_arr)))
            chunks.append(name_bytes)
            chunks.append(hash_arr.tobytes())
        return b"".join(chunks)

    def test_extract_writes_compact_non_pickle_afhb_bundle_without_hashtable(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        audfprint, audfprint_analyze, _, _, hash_table = _import_audfprint_modules()
        bundle_path = tmp_path / "part2.afhb"

        win_track = r"C:\Users\demo\Music\track_a.mp3"
        bad_track = "/tmp/music/unreadable.mp3"
        posix_track = "/tmp/music/track_b.wav"

        expected_hashes = {
            win_track: np.array([[10, 100], [20, 200], [30, 300]], dtype=np.int32),
            bad_track: [],
            posix_track: np.array([[40, 400], [50, 500]], dtype=np.int32),
        }

        def _fake_wavfile2hashes(self_analyzer, filename):
            hashes = expected_hashes[filename]
            self_analyzer.soundfilecount += 1
            if len(hashes) > 0:
                self_analyzer.soundfiledur = 2.0
                self_analyzer.soundfiletotaldur += 2.0
            else:
                self_analyzer.soundfiledur = 0.0
            return hashes

        ht_init_calls = 0

        def _forbid_ht_init(*args, **kwargs):
            nonlocal ht_init_calls
            ht_init_calls += 1
            raise AssertionError("extract must never instantiate HashTable")

        monkeypatch.setattr(hash_table.HashTable, "__init__", _forbid_ht_init)
        monkeypatch.setattr(audfprint_analyze.Analyzer, "wavfile2hashes", _fake_wavfile2hashes)

        audfprint.main(
            [
                "audfprint.py",
                "extract",
                "-C",
                "--ncores",
                "2",
                "--index-offset",
                "1",
                "--index-stride",
                "3",
                "--dbase",
                str(bundle_path),
                win_track,
                bad_track,
                posix_track,
            ]
        )

        out = capsys.readouterr().out
        assert ht_init_calls == 0
        assert f"ingesting #0: {win_track} ..." in out
        assert f"ingesting #1: {bad_track} ..." in out
        assert f"ingesting #2: {posix_track} ..." in out
        assert "ASTERISMO_PKLZ_STATS" not in out
        assert bundle_path.is_file()

        raw = bundle_path.read_bytes()
        assert raw[:8] == b"AFHB0001"
        offset = 8
        parsed_records: list[tuple[int, str, np.ndarray]] = []
        while offset < len(raw):
            track_idx, name_len, num_hashes = struct.unpack_from("<III", raw, offset)
            offset += 12
            name = raw[offset : offset + name_len].decode("utf-8")
            offset += name_len
            hash_bytes_len = num_hashes * 8
            hashes = np.frombuffer(
                raw[offset : offset + hash_bytes_len], dtype="<i4"
            ).reshape((num_hashes, 2))
            offset += hash_bytes_len
            parsed_records.append((track_idx, name, hashes.copy()))

        assert offset == len(raw)
        assert len(parsed_records) == 2
        # Unreadable track at local ix=1 is omitted; track indices follow offset + ix * stride
        assert parsed_records[0][0] == 1
        assert parsed_records[0][1] == win_track
        assert np.array_equal(parsed_records[0][2], expected_hashes[win_track])
        assert parsed_records[1][0] == 7
        assert parsed_records[1][1] == posix_track
        assert np.array_equal(parsed_records[1][2], expected_hashes[posix_track])

    def test_extract_all_unreadable_under_continue_on_error_writes_empty_bundle_without_zero_division(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        audfprint, _, _, audio_read, hash_table = _import_audfprint_modules()
        bundle_path = tmp_path / "empty_part.afhb"
        bad1 = tmp_path / "bad1.mp3"
        bad2 = tmp_path / "bad2.mp3"
        bad1.write_bytes(b"NOT_AUDIO")
        bad2.write_bytes(b"NOT_AUDIO")

        def _forbid_ht_init(*args, **kwargs):
            raise AssertionError("extract must never instantiate HashTable")

        monkeypatch.setattr(hash_table.HashTable, "__init__", _forbid_ht_init)

        with patch.object(audio_read.subprocess, "Popen", side_effect=_failing_popen):
            audfprint.main(
                [
                    "audfprint.py",
                    "extract",
                    "-C",
                    "--dbase",
                    str(bundle_path),
                    str(bad1),
                    str(bad2),
                ]
            )

        out = capsys.readouterr().out
        assert f"ingesting #0: {bad1} ..." in out
        assert f"ingesting #1: {bad2} ..." in out
        assert "0.0 hashes/sec" in out
        assert bundle_path.is_file()
        assert bundle_path.read_bytes() == b"AFHB0001"

    def test_assemble_streams_round_robin_bundles_in_deterministic_order_with_single_hashtable(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        audfprint, _, _, _, hash_table = _import_audfprint_modules()

        # 6 tracks distributed round-robin across 3 bundles + 1 empty bundle.
        # Tracks 0 and 3 share the same basename in different Windows/POSIX directories.
        t0 = r"C:\Music\AlbumA\shared.mp3"
        t1 = "/mnt/audio/track_1.wav"
        t2 = r"D:\Library\track_2.flac"
        t3 = "/mnt/audio/AlbumB/shared.mp3"
        t4 = "/mnt/audio/track_4.mp3"
        t5 = r"C:\Music\track_5.wav"

        h0 = np.array([[10, 11], [20, 12]], dtype=np.int32)
        h1 = np.array([[15, 21]], dtype=np.int32)
        h2 = np.array([[25, 31], [35, 32], [45, 33]], dtype=np.int32)
        h3 = np.array([[50, 41], [60, 42]], dtype=np.int32)
        h4 = np.array([[70, 51]], dtype=np.int32)
        h5 = np.array([[80, 61], [90, 62]], dtype=np.int32)

        b0 = tmp_path / "part1.afhb"
        b1 = tmp_path / "part2.afhb"
        b2 = tmp_path / "part3.afhb"
        b_empty = tmp_path / "part4.afhb"
        b0.write_bytes(self._build_valid_afhb_bytes([(0, t0, h0), (3, t3, h3)]))
        b1.write_bytes(self._build_valid_afhb_bytes([(1, t1, h1), (4, t4, h4)]))
        b2.write_bytes(self._build_valid_afhb_bytes([(2, t2, h2), (5, t5, h5)]))
        b_empty.write_bytes(b"AFHB0001")

        out_pklz = tmp_path / "assembled.pklz"

        ht_init_count = 0
        real_init = hash_table.HashTable.__init__

        def _spy_init(self_ht, *args, **kwargs):
            nonlocal ht_init_count
            ht_init_count += 1
            return real_init(self_ht, *args, **kwargs)

        save_calls: list[dict[str, object]] = []
        real_save = hash_table.HashTable.save

        def _spy_save(self_ht, name, params=None, file_object=None, compresslevel=2):
            save_calls.append({"name": name, "compresslevel": compresslevel})
            return real_save(
                self_ht,
                name,
                params=params,
                file_object=file_object,
                compresslevel=compresslevel,
            )

        def _forbid_pickle_load(*args, **kwargs):
            raise AssertionError("assemble must not invoke pickle.load/loads")

        monkeypatch.setattr(hash_table.HashTable, "__init__", _spy_init)
        monkeypatch.setattr(hash_table.HashTable, "save", _spy_save)
        monkeypatch.setattr(pickle, "load", _forbid_pickle_load)
        monkeypatch.setattr(pickle, "loads", _forbid_pickle_load)

        audfprint.main(
            [
                "audfprint.py",
                "assemble",
                "--ncores",
                "2",
                "--hashbits",
                "8",
                "--bucketsize",
                "8",
                "--maxtime",
                "1024",
                "--samplerate",
                "11025",
                "--compress-level",
                "2",
                "--basename-only",
                "--dbase",
                str(out_pklz),
                str(b0),
                str(b1),
                str(b2),
                str(b_empty),
            ]
        )

        out = capsys.readouterr().out
        assert ht_init_count == 1
        assert len(save_calls) == 1
        assert save_calls[0]["compresslevel"] == 2
        assert out_pklz.is_file()
        assert out_pklz.read_bytes()[:2] == b"\x1f\x8b"

        stats_lines = [
            line for line in out.splitlines() if line.startswith("ASTERISMO_PKLZ_STATS ")
        ]
        assert len(stats_lines) == 1
        stats = json.loads(stats_lines[0].split(" ", 1)[1])
        expected_names = [
            "shared.mp3",
            "track_1.wav",
            "track_2.flac",
            "shared.mp3",
            "track_4.mp3",
            "track_5.wav",
        ]
        expected_total_hashes = len(h0) + len(h1) + len(h2) + len(h3) + len(h4) + len(h5)
        assert stats["track_count"] == 6
        assert stats["total_hashes"] == expected_total_hashes
        assert stats["stored_hashes"] == expected_total_hashes
        assert stats["sample_rate"] == 11025
        assert stats["hashbits"] == 8
        assert stats["bucketsize"] == 8
        assert stats["maxtime"] == 1024
        assert stats["track_names"] == expected_names

        # Verify written .pklz directly (restore pickle.load first)
        monkeypatch.undo()
        loaded = hash_table.HashTable(str(out_pklz))
        assert loaded.names == expected_names
        assert loaded.params["samplerate"] == 11025
        assert int(np.sum(loaded.counts)) == expected_total_hashes

    def test_assemble_all_empty_bundles_emits_zero_hash_stats_without_hashtable_or_pklz(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        audfprint, _, _, _, hash_table = _import_audfprint_modules()
        e0 = tmp_path / "empty0.afhb"
        e1 = tmp_path / "empty1.afhb"
        e0.write_bytes(b"AFHB0001")
        e1.write_bytes(b"AFHB0001")
        out_pklz = tmp_path / "should_not_exist.pklz"

        def _forbid_ht_init(*args, **kwargs):
            raise AssertionError("assemble must skip HashTable allocation on all-empty bundles")

        monkeypatch.setattr(hash_table.HashTable, "__init__", _forbid_ht_init)

        audfprint.main(
            [
                "audfprint.py",
                "assemble",
                "--hashbits",
                "8",
                "--bucketsize",
                "8",
                "--maxtime",
                "1024",
                "--samplerate",
                "11025",
                "--compress-level",
                "2",
                "--basename-only",
                "--dbase",
                str(out_pklz),
                str(e0),
                str(e1),
            ]
        )

        out = capsys.readouterr().out
        assert not out_pklz.exists()
        stats_lines = [
            line for line in out.splitlines() if line.startswith("ASTERISMO_PKLZ_STATS ")
        ]
        assert len(stats_lines) == 1
        stats = json.loads(stats_lines[0].split(" ", 1)[1])
        assert stats == {
            "track_count": 0,
            "total_hashes": 0,
            "stored_hashes": 0,
            "sample_rate": 11025,
            "hashbits": 8,
            "bucketsize": 8,
            "maxtime": 1024,
            "track_names": [],
        }

    @pytest.mark.parametrize(
        "corrupt_payload",
        [
            pytest.param(b"BADMAGIC", id="invalid_magic"),
            pytest.param(b"AFHB", id="short_magic"),
            pytest.param(b"AFHB0001\x00\x01\x02\x03\x04", id="truncated_record_header"),
            pytest.param(
                b"AFHB0001" + struct.pack("<III", 0, 5, 0) + b"a.mp3",
                id="zero_num_hashes",
            ),
            pytest.param(
                b"AFHB0001" + struct.pack("<III", 0, 20, 1) + b"short",
                id="truncated_name_payload",
            ),
            pytest.param(
                b"AFHB0001" + struct.pack("<III", 0, 5, 4) + b"a.mp3" + (b"\x00" * 8),
                id="truncated_hash_payload",
            ),
            pytest.param(
                b"AFHB0001" + struct.pack("<III", 0, 65537, 1) + (b"x" * 16),
                id="oversized_name_len",
            ),
            pytest.param(
                b"AFHB0001" + struct.pack("<III", 0, 5, 0x3FFFFFFF) + b"a.mp3",
                id="oversized_num_hashes",
            ),
        ],
    )
    def test_assemble_rejects_corrupt_truncated_or_oversized_bundles_and_closes_handles(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        corrupt_payload: bytes,
    ) -> None:
        audfprint, _, _, _, _ = _import_audfprint_modules()
        valid_bundle = tmp_path / "valid.afhb"
        corrupt_bundle = tmp_path / "corrupt.afhb"
        out_pklz = tmp_path / "out.pklz"

        valid_bundle.write_bytes(
            self._build_valid_afhb_bytes(
                [(0, "/music/ok.mp3", np.array([[10, 20]], dtype=np.int32))]
            )
        )
        corrupt_bundle.write_bytes(corrupt_payload)

        opened_bundle_handles: list[object] = []
        real_open = builtins.open

        def _tracking_open(file, *args, **kwargs):
            fh = real_open(file, *args, **kwargs)
            if str(file).endswith(".afhb"):
                opened_bundle_handles.append(fh)
            return fh

        def _forbid_pickle_load(*args, **kwargs):
            raise AssertionError("assemble must never invoke pickle.load/loads")

        monkeypatch.setattr(builtins, "open", _tracking_open)
        monkeypatch.setattr(pickle, "load", _forbid_pickle_load)
        monkeypatch.setattr(pickle, "loads", _forbid_pickle_load)

        with pytest.raises(ValueError):
            audfprint.main(
                [
                    "audfprint.py",
                    "assemble",
                    "--hashbits",
                    "8",
                    "--bucketsize",
                    "8",
                    "--maxtime",
                    "1024",
                    "--dbase",
                    str(out_pklz),
                    str(valid_bundle),
                    str(corrupt_bundle),
                ]
            )

        assert not out_pklz.exists()
        assert len(opened_bundle_handles) >= 1
        assert all(fh.closed for fh in opened_bundle_handles)


class TestStdlibWavReadAndMatlabFallback:
    """Verify stdlib wave wavread() PCM support, PathLike handling, and load_matlab() fallback."""

    @staticmethod
    def _write_pcm_wav(
        path: Path,
        *,
        sample_rate: int,
        channels: int,
        sampwidth: int,
        raw_frames: bytes,
    ) -> Path:
        import wave

        with wave.open(str(path), "wb") as wf:
            wf.setnchannels(channels)
            wf.setsampwidth(sampwidth)
            wf.setframerate(sample_rate)
            wf.writeframes(raw_frames)
        return path

    def test_wavread_supports_8_16_24_32_bit_pcm_mono_stereo_str_and_path(
        self, tmp_path: Path
    ) -> None:
        _, _, _, audio_read, _ = _import_audfprint_modules()

        # 8-bit unsigned PCM mono (centered at 128)
        raw_8 = bytes([0, 64, 128, 255])
        wav_8 = self._write_pcm_wav(
            tmp_path / "pcm8_mono.wav",
            sample_rate=11025,
            channels=1,
            sampwidth=1,
            raw_frames=raw_8,
        )
        data_8, sr_8 = audio_read.wavread(wav_8)
        assert sr_8 == 11025
        assert data_8.shape == (4,)
        assert np.allclose(data_8, np.array([-1.0, -0.5, 0.0, 127.0 / 128.0]))

        # 16-bit signed PCM mono (str input) and stereo (Path input)
        samples_16_mono = np.array([-32768, -16384, 0, 16384, 32767], dtype="<i2")
        wav_16_mono = self._write_pcm_wav(
            tmp_path / "pcm16_mono.wav",
            sample_rate=11025,
            channels=1,
            sampwidth=2,
            raw_frames=samples_16_mono.tobytes(),
        )
        data_16m, sr_16m = audio_read.wavread(str(wav_16_mono))
        assert sr_16m == 11025
        assert data_16m.shape == (5,)
        assert np.allclose(data_16m, samples_16_mono.astype(np.float64) / 32768.0)

        samples_16_stereo = np.array(
            [[-32768, 32767], [0, -16384], [16384, 8192]], dtype="<i2"
        )
        wav_16_stereo = self._write_pcm_wav(
            tmp_path / "pcm16_stereo.wav",
            sample_rate=22050,
            channels=2,
            sampwidth=2,
            raw_frames=samples_16_stereo.tobytes(),
        )
        data_16s, sr_16s = audio_read.wavread(wav_16_stereo)
        assert sr_16s == 22050
        assert data_16s.shape == (3, 2)
        assert np.allclose(data_16s, samples_16_stereo.astype(np.float64) / 32768.0)

        # 24-bit signed PCM mono & stereo with negative-sample sign extension
        vals_24 = [-8388608, -1, 0, 1, 8388607, -4194304]
        raw_24 = b"".join(int(v).to_bytes(3, byteorder="little", signed=True) for v in vals_24)
        wav_24_mono = self._write_pcm_wav(
            tmp_path / "pcm24_mono.wav",
            sample_rate=44100,
            channels=1,
            sampwidth=3,
            raw_frames=raw_24,
        )
        data_24m, sr_24m = audio_read.wavread(wav_24_mono)
        assert sr_24m == 44100
        assert data_24m.shape == (6,)
        expected_24 = np.array(vals_24, dtype=np.float64) / float(1 << 23)
        assert np.allclose(data_24m, expected_24, rtol=1e-12, atol=1e-12)
        assert data_24m[0] == pytest.approx(-1.0)
        assert data_24m[1] < 0.0

        wav_24_stereo = self._write_pcm_wav(
            tmp_path / "pcm24_stereo.wav",
            sample_rate=44100,
            channels=2,
            sampwidth=3,
            raw_frames=raw_24,
        )
        data_24s, sr_24s = audio_read.wavread(str(wav_24_stereo))
        assert sr_24s == 44100
        assert data_24s.shape == (3, 2)
        assert np.allclose(data_24s, expected_24.reshape(3, 2), rtol=1e-12, atol=1e-12)

        # 32-bit signed PCM mono & stereo
        samples_32 = np.array([-2147483648, -1073741824, 0, 2147483647], dtype="<i4")
        wav_32 = self._write_pcm_wav(
            tmp_path / "pcm32_stereo.wav",
            sample_rate=48000,
            channels=2,
            sampwidth=4,
            raw_frames=samples_32.tobytes(),
        )
        data_32, sr_32 = audio_read.wavread(wav_32)
        assert sr_32 == 48000
        assert data_32.shape == (2, 2)
        assert np.allclose(
            data_32,
            samples_32.reshape(2, 2).astype(np.float64) / float(1 << 31),
            rtol=1e-12,
            atol=1e-12,
        )

    def test_wavread_raises_value_error_on_invalid_non_pcm_and_unsupported_width(
        self, tmp_path: Path
    ) -> None:
        import wave

        _, _, _, audio_read, _ = _import_audfprint_modules()

        corrupt = tmp_path / "corrupt.wav"
        corrupt.write_bytes(b"NOT_A_WAV_FILE")
        with pytest.raises(ValueError):
            audio_read.wavread(corrupt)

        # IEEE float WAV (format tag 3, non-PCM) rejected by stdlib wave
        float_wav = tmp_path / "ieee_float.wav"
        fmt_chunk = struct.pack("<HHIIHH", 3, 1, 11025, 11025 * 4, 4, 32)
        data_chunk = struct.pack("<4sI", b"data", 4) + struct.pack("<f", 0.25)
        body = b"WAVE" + struct.pack("<4sI", b"fmt ", len(fmt_chunk)) + fmt_chunk + data_chunk
        float_wav.write_bytes(struct.pack("<4sI", b"RIFF", len(body)) + body)
        with pytest.raises(ValueError):
            audio_read.wavread(float_wav)

        # Unsupported sample width (e.g. 5 bytes) raises ValueError
        valid_wav = self._write_pcm_wav(
            tmp_path / "valid.wav",
            sample_rate=11025,
            channels=1,
            sampwidth=2,
            raw_frames=np.zeros(4, dtype="<i2").tobytes(),
        )
        fake_wf = MagicMock()
        fake_wf.__enter__.return_value = fake_wf
        fake_wf.__exit__.return_value = False
        fake_wf.getframerate.return_value = 11025
        fake_wf.getnchannels.return_value = 1
        fake_wf.getsampwidth.return_value = 5
        fake_wf.getnframes.return_value = 4
        fake_wf.readframes.return_value = b"\x00" * 20
        with patch.object(wave, "open", return_value=fake_wf):
            with pytest.raises(ValueError, match="sample width"):
                audio_read.wavread(valid_wav)

    def test_audio_read_hash_table_and_audio_helpers_import_without_scipy(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import importlib.util

        from tests.helpers import audio_helpers

        _, _, _, existing_audio_read, existing_hash_table = _import_audfprint_modules()

        monkeypatch.setitem(sys.modules, "scipy", None)
        monkeypatch.setitem(sys.modules, "scipy.io", None)
        monkeypatch.setitem(sys.modules, "scipy.io.wavfile", None)

        loaded_mods = {}
        for mod_name, file_path in (
            ("_audio_read_no_scipy", existing_audio_read.__file__),
            ("_hash_table_no_scipy", existing_hash_table.__file__),
            ("_audio_helpers_no_scipy", audio_helpers.__file__),
        ):
            spec = importlib.util.spec_from_file_location(mod_name, file_path)
            assert spec is not None and spec.loader is not None
            isolated_mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(isolated_mod)
            loaded_mods[mod_name] = isolated_mod

        # Round-trip synthetic mono & stereo WAVs without scipy
        mono_path = loaded_mods["_audio_helpers_no_scipy"].create_synthetic_wav(
            tmp_path / "synth_mono.wav", duration_sec=0.5, sr=11025, channels=1
        )
        stereo_path = loaded_mods["_audio_helpers_no_scipy"].create_synthetic_wav(
            tmp_path / "synth_stereo.wav", duration_sec=0.5, sr=11025, channels=2
        )
        mono_data, mono_sr = loaded_mods["_audio_read_no_scipy"].wavread(mono_path)
        stereo_data, stereo_sr = loaded_mods["_audio_read_no_scipy"].wavread(stereo_path)
        assert mono_sr == 11025 and mono_data.ndim == 1 and len(mono_data) == int(0.5 * 11025)
        assert stereo_sr == 11025 and stereo_data.shape == (int(0.5 * 11025), 2)

    def test_hash_table_load_matlab_raises_clear_runtime_error_without_scipy(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, _, _, _, hash_table = _import_audfprint_modules()
        ht = hash_table.HashTable(hashbits=8, depth=4, maxtime=1024)

        monkeypatch.setitem(sys.modules, "scipy", None)
        monkeypatch.setitem(sys.modules, "scipy.io", None)

        with pytest.raises(RuntimeError, match="scipy"):
            ht.load_matlab(str(tmp_path / "legacy.mat"))





