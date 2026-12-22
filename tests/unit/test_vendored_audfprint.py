"""Unit tests for cross-platform & frozen PyInstaller patches in vendored audfprint."""

from __future__ import annotations

import io
import json
import sys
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


