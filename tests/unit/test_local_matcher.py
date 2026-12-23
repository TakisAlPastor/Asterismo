"""Unit tests for LocalMatcherService."""
from __future__ import annotations

import os
from pathlib import Path
import threading
import time
from unittest.mock import MagicMock, patch
import wave

import numpy as np
import pytest

from src.core.config.models import (
    MatchOptions,
    ScanCandidateRecord,
    ScanCandidateStatus,
    ScanPhase,
    ScanProgressUpdate,
)
from src.core.database.candidate_repository import CandidateRepository
from src.core.database.connection import DatabaseManager
from src.core.matcher.local_matcher import (
    BatchQueryItem,
    LocalMatcherCancelledError,
    LocalMatcherError,
    LocalMatcherService,
)
from src.core.process.binary_locator import BinaryLocator
from src.core.process.runner import SilentProcessRunner


def test_match_hashes_against_database_hits(memory_db: DatabaseManager, tmp_path: Path) -> None:
    """Verify matching query hashes against HashTable returns ScanMatchRecords."""
    repo = CandidateRepository(memory_db)
    service = LocalMatcherService(candidate_repo=repo)

    db_path = tmp_path / "test.pklz"
    db_path.write_bytes(b"PKLZ")

    query_hashes = np.array([[10, 12345], [20, 67890]], dtype=np.int32)

    with (
        patch("hash_table.HashTable") as mock_ht_cls,
        patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
        patch("audfprint_match.Matcher") as mock_matcher_cls,
    ):
        mock_ht = MagicMock()
        mock_ht.names = ["Artist - Track Title", "Other Song"]
        mock_ht_cls.return_value = mock_ht

        mock_analyzer = MagicMock()
        mock_analyzer.n_hop = 256
        mock_analyzer.target_sr = 11025
        mock_analyzer_cls.return_value = mock_analyzer

        mock_matcher = MagicMock()
        # [id, filtered_count, time_skew, raw_count, ...]
        mock_matcher.match_hashes.return_value = np.array([[0, 18, 50.0, 40, 0, 0, 0]])
        mock_matcher_cls.return_value = mock_matcher

        matches = service.match_hashes_against_database(
            query_hashes=query_hashes,
            database_path=db_path,
            candidate_id=42,
            min_aligned_hashes=5,
        )

        assert len(matches) == 1
        m = matches[0]
        assert m.candidate_id == 42
        assert m.matched_track == "Artist - Track Title"
        assert m.matched_database == "test.pklz"
        assert m.aligned_hashes == 18
        assert m.offset_seconds == 1.16
        assert m.confidence == 0.6


def test_match_hashes_deduplication_and_dominance_ratio(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify multiple time alignments of same track are deduplicated and low-ratio hits discarded."""
    repo = CandidateRepository(memory_db)
    service = LocalMatcherService(candidate_repo=repo)

    db_path = tmp_path / "album.pklz"
    db_path.write_bytes(b"PKLZ")

    query_hashes = np.array([[10, 100], [20, 200]])

    with (
        patch("hash_table.HashTable") as mock_ht_cls,
        patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
        patch("audfprint_match.Matcher") as mock_matcher_cls,
    ):
        mock_ht = MagicMock()
        mock_ht.names = ["Wonderless", "Secondary Track"]
        mock_ht_cls.return_value = mock_ht

        mock_analyzer = MagicMock()
        mock_analyzer.n_hop = 256
        mock_analyzer.target_sr = 11025
        mock_analyzer_cls.return_value = mock_analyzer

        mock_matcher = MagicMock()
        # Hit 0 has 3 alignments (7536, 26, 12); Hit 1 has 8 hashes (< 7536 * 0.10)
        mock_matcher.match_hashes.return_value = np.array([
            [0, 7536, 0.0, 8000],
            [0, 26, 50.0, 8000],
            [0, 12, 100.0, 8000],
            [1, 8, 20.0, 50],
        ])
        mock_matcher_cls.return_value = mock_matcher

        matches = service.match_hashes_against_database(
            query_hashes=query_hashes,
            database_path=db_path,
            candidate_id=1,
            min_aligned_hashes=5,
        )

        assert len(matches) == 1
        assert matches[0].matched_track == "Wonderless"
        assert matches[0].aligned_hashes == 7536


def test_match_single_candidate_early_stopping(memory_db: DatabaseManager, tmp_path: Path) -> None:
    """Verify early stopping skips subsequent databases upon a high-confidence hit."""
    repo = CandidateRepository(memory_db)
    candidate_file = tmp_path / "query.mp3"
    candidate_file.write_bytes(b"AUDIO")

    cand_rec = repo.upsert_candidate(
        file_path=candidate_file,
        file_name="query.mp3",
        relative_path="query.mp3",
        file_size_bytes=5,
    )

    db1 = tmp_path / "db1.pklz"
    db2 = tmp_path / "db2.pklz"
    db1.write_bytes(b"DB1")
    db2.write_bytes(b"DB2")

    service = LocalMatcherService(candidate_repo=repo)

    with (
        patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
        patch("hash_table.HashTable") as mock_ht_cls,
        patch("audfprint_match.Matcher") as mock_matcher_cls,
    ):
        mock_analyzer = MagicMock()
        mock_analyzer.wavfile2hashes.return_value = [[1, 2]]
        mock_analyzer.n_hop = 256
        mock_analyzer.target_sr = 11025
        mock_analyzer_cls.return_value = mock_analyzer

        mock_ht = MagicMock()
        mock_ht.names = ["Hit Track"]
        mock_ht_cls.return_value = mock_ht

        mock_matcher = MagicMock()
        mock_matcher.match_hashes.return_value = [[0, 20, 10.0, 22]]
        mock_matcher_cls.return_value = mock_matcher

        options = MatchOptions(
            target_databases=(db1, db2),
            stop_on_first_match=True,
            early_stop_threshold=15,
        )

        result = service.match_single_candidate(
            candidate=cand_rec,
            target_databases=(db1, db2),
            options=options,
        )

        assert result.early_stopped is True
        assert result.databases_searched == 1
        assert len(result.matches) == 1
        assert result.matches[0].matched_track == "Hit Track"
        assert result.matches[0].matched_database == "db1.pklz"
        assert mock_matcher.match_hashes.call_count == 1

        updated_cand = repo.get_candidate_by_id(cand_rec.id)
        assert updated_cand is not None
        assert updated_cand.status == ScanCandidateStatus.SCANNED
        assert updated_cand.quick_scanned_at is not None


def test_match_single_candidate_exhaustive_without_early_stop(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify exhaustive matching when stop_on_first_match is False."""
    repo = CandidateRepository(memory_db)
    cand_file = tmp_path / "cand.mp3"
    cand_file.write_bytes(b"A")

    cand_rec = repo.upsert_candidate(cand_file, "cand.mp3", "cand.mp3", 1)

    db1 = tmp_path / "db1.pklz"
    db2 = tmp_path / "db2.pklz"
    db1.write_bytes(b"1")
    db2.write_bytes(b"2")

    service = LocalMatcherService(candidate_repo=repo)

    with (
        patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
        patch("hash_table.HashTable") as mock_ht_cls,
        patch("audfprint_match.Matcher") as mock_matcher_cls,
    ):
        mock_analyzer = MagicMock()
        mock_analyzer.wavfile2hashes.return_value = [[1, 2]]
        mock_analyzer.n_hop = 256
        mock_analyzer.target_sr = 11025
        mock_analyzer_cls.return_value = mock_analyzer

        ht1 = MagicMock()
        ht1.names = ["Track 1"]
        ht2 = MagicMock()
        ht2.names = ["Track 2"]
        mock_ht_cls.side_effect = [ht1, ht2]

        mock_matcher = MagicMock()
        mock_matcher.match_hashes.side_effect = [
            [[0, 25, 0.0, 25]],
            [[0, 12, 0.0, 12]],
        ]
        mock_matcher_cls.return_value = mock_matcher

        options = MatchOptions(stop_on_first_match=False)
        result = service.match_single_candidate(
            candidate=cand_rec,
            target_databases=(db1, db2),
            options=options,
        )

        assert result.early_stopped is False
        assert result.databases_searched == 2
        assert len(result.matches) == 2
        assert mock_matcher.match_hashes.call_count == 2


def test_batch_match_and_cancellation(memory_db: DatabaseManager, tmp_path: Path) -> None:
    """Verify batch orchestration progress callbacks and cancellation."""
    repo = CandidateRepository(memory_db)
    c1_file = tmp_path / "c1.mp3"
    c2_file = tmp_path / "c2.mp3"
    c1_file.write_bytes(b"1")
    c2_file.write_bytes(b"2")

    c1 = repo.upsert_candidate(c1_file, "c1.mp3", "c1.mp3", 1)
    c2 = repo.upsert_candidate(c2_file, "c2.mp3", "c2.mp3", 2)

    db = tmp_path / "ref.pklz"
    db.write_bytes(b"D")

    service = LocalMatcherService(candidate_repo=repo)

    progress_records = []

    def on_prog(cur: int, tot: int, cand: ScanCandidateRecord, res: object) -> None:
        progress_records.append((cur, tot, cand.file_name))

    with (
        patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
        patch("hash_table.HashTable") as mock_ht_cls,
        patch("audfprint_match.Matcher") as mock_matcher_cls,
    ):
        mock_analyzer = MagicMock()
        mock_analyzer.wavfile2hashes.return_value = [[1, 2]]
        mock_analyzer_cls.return_value = mock_analyzer
        mock_ht_cls.return_value = MagicMock(names=[])
        mock_matcher = MagicMock()
        mock_matcher.match_hashes.return_value = []
        mock_matcher_cls.return_value = mock_matcher

        results = service.batch_match(
            candidates=[c1, c2],
            target_databases=[db],
            progress_callback=on_prog,
        )

        assert len(results) == 2
        assert progress_records == [(1, 2, "c1.mp3"), (2, 2, "c2.mp3")]

    cancel_event = threading.Event()
    cancel_event.set()

    with pytest.raises(LocalMatcherCancelledError):
        service.batch_match(
            candidates=[c1, c2],
            target_databases=[db],
            cancel_event=cancel_event,
        )


def test_match_single_candidate_skips_missing_database(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify non-existent database file is skipped gracefully without raising LocalMatcherError."""
    repo = CandidateRepository(memory_db)
    audio_file = tmp_path / "track.mp3"
    audio_file.write_bytes(b"AUDIO")
    cand = repo.upsert_candidate(audio_file, "track.mp3", "track.mp3", 100)

    missing_db = tmp_path / "non_existent.pklz"
    valid_db = tmp_path / "valid.pklz"
    valid_db.write_bytes(b"PKLZ")

    service = LocalMatcherService(candidate_repo=repo)
    checked_dbs = []

    def on_checked(path: Path, matches: list) -> None:
        checked_dbs.append(path)

    with (
        patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
        patch("hash_table.HashTable") as mock_ht_cls,
        patch("audfprint_match.Matcher") as mock_matcher_cls,
    ):
        mock_analyzer = MagicMock()
        mock_analyzer.wavfile2hashes.return_value = [[10, 20]]
        mock_analyzer_cls.return_value = mock_analyzer
        mock_ht_cls.return_value = MagicMock(names=[])
        mock_matcher = MagicMock()
        mock_matcher.match_hashes.return_value = []
        mock_matcher_cls.return_value = mock_matcher

        result = service.match_single_candidate(
            candidate=cand,
            target_databases=[missing_db, valid_db],
            on_database_checked=on_checked,
        )

        assert result.candidate_id == cand.id
        assert result.databases_searched == 1
        assert checked_dbs == [missing_db, valid_db]


def test_extract_hashes_missing_file_raises(memory_db: DatabaseManager, tmp_path: Path) -> None:
    """Verify extract_hashes raises LocalMatcherError when audio file does not exist."""
    service = LocalMatcherService(candidate_repo=CandidateRepository(memory_db))
    with pytest.raises(LocalMatcherError, match="not found"):
        service.extract_hashes(tmp_path / "does_not_exist.mp3")


def test_match_hashes_missing_database_raises(memory_db: DatabaseManager, tmp_path: Path) -> None:
    """Verify match_hashes_against_database raises LocalMatcherError for missing database."""
    service = LocalMatcherService(candidate_repo=CandidateRepository(memory_db))
    with pytest.raises(LocalMatcherError, match="Target database file not found"):
        service.match_hashes_against_database(
            query_hashes=np.array([[1, 2]]),
            database_path=tmp_path / "missing.pklz",
        )


def test_match_hashes_empty_input_returns_empty(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify empty query hashes return an empty match list without opening the hash table."""
    existing_db = tmp_path / "exists.pklz"
    existing_db.write_bytes(b"PKLZ")
    service = LocalMatcherService(candidate_repo=CandidateRepository(memory_db))

    with patch("hash_table.HashTable") as mock_ht_cls:
        matches = service.match_hashes_against_database(
            np.empty((0, 2), dtype=np.int32), existing_db
        )

    assert matches == []
    mock_ht_cls.assert_not_called()


def test_match_single_candidate_missing_file_raises(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify missing candidate file triggers LocalMatcherError during hash extraction."""
    existing_db = tmp_path / "exists.pklz"
    existing_db.write_bytes(b"PKLZ")
    unsaved_missing = ScanCandidateRecord(
        id=None,
        file_path=tmp_path / "does_not_exist.mp3",
        file_name="does_not_exist.mp3",
        relative_path="does_not_exist.mp3",
        file_size_bytes=10,
    )
    service = LocalMatcherService(candidate_repo=CandidateRepository(memory_db))

    with pytest.raises(LocalMatcherError, match="Candidate audio file not found"):
        service.match_single_candidate(unsaved_missing, [existing_db])


def test_match_single_candidate_empty_hashes_skips_db_and_records_scan(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Empty extracted hashes skip database loading while still recording Quick Scan in SQLite."""
    repo = CandidateRepository(memory_db)
    existing_db = tmp_path / "exists.pklz"
    existing_db.write_bytes(b"PKLZ")
    empty_audio = tmp_path / "silent.mp3"
    empty_audio.write_bytes(b"SILENCE")
    silent_cand = repo.upsert_candidate(empty_audio, "silent.mp3", "silent.mp3", 7)

    service = LocalMatcherService(candidate_repo=repo)

    with (
        patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
        patch("hash_table.HashTable") as mock_ht_cls,
    ):
        mock_analyzer = MagicMock()
        mock_analyzer.wavfile2hashes.return_value = []
        mock_analyzer_cls.return_value = mock_analyzer

        res = service.match_single_candidate(silent_cand, [existing_db])

    mock_ht_cls.assert_not_called()
    assert res.databases_searched == 1
    assert res.matches == ()
    assert res.early_stopped is False

    persisted = repo.get_candidate_by_id(silent_cand.id)
    assert persisted is not None
    assert persisted.status == ScanCandidateStatus.SCANNED
    assert persisted.quick_scanned_at is not None


def test_match_single_candidate_persist_false_preserves_existing_sqlite_rows(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify persist=False computes in-memory hits without purging or mutating SQLite rows."""
    repo = CandidateRepository(memory_db)
    audio_file = tmp_path / "var_clip.wav"
    audio_file.write_bytes(b"WAV")
    cand = repo.upsert_candidate(audio_file, "var_clip.wav", "var_clip.wav", 3)
    assert cand.id is not None

    prior_saved = repo.add_match(
        candidate_id=cand.id,
        matched_track="Prior Quick Scan Hit",
        matched_database="prior.pklz",
        engine="audfprint",
        aligned_hashes=8,
        raw_hashes=20,
        offset_seconds=1.5,
        confidence=0.267,
    )

    db_path = tmp_path / "target.pklz"
    db_path.write_bytes(b"PKLZ")
    service = LocalMatcherService(candidate_repo=repo)

    with (
        patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
        patch("hash_table.HashTable") as mock_ht_cls,
        patch("audfprint_match.Matcher") as mock_matcher_cls,
    ):
        mock_analyzer = MagicMock()
        mock_analyzer.wavfile2hashes.return_value = [[10, 111], [20, 222]]
        mock_analyzer.n_hop = 256
        mock_analyzer.target_sr = 11025
        mock_analyzer_cls.return_value = mock_analyzer

        mock_ht = MagicMock()
        mock_ht.names = ["Variation Track Match"]
        mock_ht_cls.return_value = mock_ht

        mock_matcher = MagicMock()
        mock_matcher.match_hashes.return_value = [[0, 12, 43.0, 20]]
        mock_matcher_cls.return_value = mock_matcher

        res = service.match_single_candidate(
            candidate=cand,
            target_databases=[db_path],
            options=MatchOptions(target_databases=(db_path,), stop_on_first_match=False),
            persist=False,
        )

    assert len(res.matches) == 1
    assert res.matches[0].matched_track == "Variation Track Match"
    assert res.matches[0].id is None

    stored = repo.get_matches_for_candidate(cand.id)
    assert [m.id for m in stored] == [prior_saved.id]
    assert stored[0].matched_track == "Prior Quick Scan Hit"
    refreshed_cand = repo.get_candidate_by_id(cand.id)
    assert refreshed_cand is not None
    assert refreshed_cand.quick_scanned_at is None


def test_local_matcher_propagates_ffmpeg_bin_and_exact_path(
    memory_db: DatabaseManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LocalMatcherService sets ASTERISMO_FFMPEG_BIN and prepends ffmpeg dir even with substring collision."""
    repo = CandidateRepository(memory_db)
    mock_locator = MagicMock(spec=BinaryLocator)
    ffmpeg_bin = tmp_path / "bin" / "ffmpeg"
    mock_locator.locate.return_value = ffmpeg_bin

    sep = os.pathsep
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin_extra'}{sep}/usr/bin")
    monkeypatch.delenv("ASTERISMO_FFMPEG_BIN", raising=False)

    LocalMatcherService(candidate_repo=repo, locator=mock_locator)

    assert os.environ["ASTERISMO_FFMPEG_BIN"] == str(ffmpeg_bin)
    assert os.environ["PATH"].split(sep)[0] == str(ffmpeg_bin.parent)


def test_local_matcher_extract_hashes_refreshes_path_with_pathsep_split(
    memory_db: DatabaseManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify extract_hashes refreshes ffmpeg dir in PATH using exact os.pathsep entry matching."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    unrelated_superdir = str(bin_dir) + "_extra"
    monkeypatch.setenv("PATH", unrelated_superdir)

    locator = BinaryLocator(bin_dir=tmp_path / "empty_initially")
    local = LocalMatcherService(
        candidate_repo=CandidateRepository(memory_db),
        locator=locator,
        runner=SilentProcessRunner(),
    )

    ffmpeg_bin = bin_dir / "ffmpeg"
    ffmpeg_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    ffmpeg_bin.chmod(0o755)
    locator.bin_dir = bin_dir

    audio = tmp_path / "clip.wav"
    audio.write_bytes(b"RIFF")

    mock_analyzer = MagicMock()
    mock_analyzer.wavfile2hashes.return_value = [(1, 2)]
    with patch("audfprint_analyze.Analyzer", return_value=mock_analyzer):
        hashes = local.extract_hashes(audio)

    assert len(hashes) == 1
    path_entries = os.environ.get("PATH", "").split(os.pathsep)
    assert str(bin_dir.resolve()) in path_entries


def test_extract_hashes_from_pcm_matches_wavfile2hashes(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify extract_hashes_from_pcm produces identical landmarks to Analyzer.wavfile2hashes."""
    repo = CandidateRepository(memory_db)
    service = LocalMatcherService(candidate_repo=repo)

    sr = 11025
    t = np.arange(sr * 3, dtype=np.float64) / sr
    signal = (
        0.35 * np.sin(2.0 * np.pi * (300.0 + 900.0 * t / 3.0) * t)
        + 0.25 * np.sin(2.0 * np.pi * (1200.0 + 400.0 * np.sin(2.0 * np.pi * 2.0 * t)) * t)
        + 0.20 * np.sin(2.0 * np.pi * 2400.0 * t) * (0.5 + 0.5 * np.sin(2.0 * np.pi * 5.0 * t))
    )
    pcm_int16 = np.clip(signal * 32767.0, -32768, 32767).astype("<i2")
    pcm_bytes = pcm_int16.tobytes()

    wav_path = tmp_path / "chirp_11025_mono.wav"
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm_bytes)

    pcm_hashes = service.extract_hashes_from_pcm(pcm_bytes, sample_rate=sr)
    wav_hashes = service.extract_hashes(wav_path)

    assert len(pcm_hashes) > 0
    assert pcm_hashes.dtype == np.int32
    assert pcm_hashes.ndim == 2 and pcm_hashes.shape[1] == 2
    assert np.array_equal(pcm_hashes, wav_hashes)


def test_extract_hashes_from_pcm_empty_and_odd_byte_guards(
    memory_db: DatabaseManager,
) -> None:
    """Verify extract_hashes_from_pcm safely handles empty, 1-byte, and odd-byte truncated PCM."""
    repo = CandidateRepository(memory_db)
    service = LocalMatcherService(candidate_repo=repo)

    empty_hashes = service.extract_hashes_from_pcm(b"")
    assert empty_hashes.shape == (0, 2)
    assert empty_hashes.dtype == np.int32

    one_byte_hashes = service.extract_hashes_from_pcm(b"\x7f")
    assert one_byte_hashes.shape == (0, 2)
    assert one_byte_hashes.dtype == np.int32

    sr = 11025
    t = np.arange(sr * 2, dtype=np.float64) / sr
    signal = 0.4 * np.sin(2.0 * np.pi * (440.0 + 800.0 * t / 2.0) * t)
    pcm_bytes = np.clip(signal * 32767.0, -32768, 32767).astype("<i2").tobytes()

    even_hashes = service.extract_hashes_from_pcm(pcm_bytes, sample_rate=sr)
    odd_hashes = service.extract_hashes_from_pcm(pcm_bytes + b"\xaa", sample_rate=sr)

    assert len(even_hashes) > 0
    assert np.array_equal(odd_hashes, even_hashes)


def test_extract_hashes_from_pcm_accepts_bytearray_and_memoryview_without_locking(
    memory_db: DatabaseManager,
) -> None:
    """Verify extract_hashes_from_pcm accepts bytes, bytearray, and memoryview and releases buffer locks."""
    service = LocalMatcherService(candidate_repo=CandidateRepository(memory_db))

    for empty_buf in (bytearray(), bytearray(b"\x7f"), memoryview(b""), memoryview(b"\x7f")):
        empty_result = service.extract_hashes_from_pcm(empty_buf)
        assert empty_result.shape == (0, 2)
        assert empty_result.dtype == np.int32

    sr = 11025
    t = np.arange(sr * 2, dtype=np.float64) / sr
    signal = 0.4 * np.sin(2.0 * np.pi * (440.0 + 800.0 * t / 2.0) * t)
    pcm_bytes = np.clip(signal * 32767.0, -32768, 32767).astype("<i2").tobytes()

    expected_hashes = service.extract_hashes_from_pcm(pcm_bytes, sample_rate=sr)
    assert len(expected_hashes) > 0

    even_ba = bytearray(pcm_bytes)
    odd_ba = bytearray(pcm_bytes + b"\xaa")
    even_mv = memoryview(pcm_bytes)
    odd_mv = memoryview(pcm_bytes + b"\xaa")
    try:
        assert np.array_equal(
            service.extract_hashes_from_pcm(even_ba, sample_rate=sr), expected_hashes
        )
        assert np.array_equal(
            service.extract_hashes_from_pcm(odd_ba, sample_rate=sr), expected_hashes
        )
        assert np.array_equal(
            service.extract_hashes_from_pcm(even_mv, sample_rate=sr), expected_hashes
        )
        assert np.array_equal(
            service.extract_hashes_from_pcm(odd_mv, sample_rate=sr), expected_hashes
        )
    finally:
        even_mv.release()
        odd_mv.release()

    # Must not raise BufferError: no exported memoryview may remain attached to bytearray
    even_ba.clear()
    odd_ba.clear()
    assert len(even_ba) == 0
    assert len(odd_ba) == 0


def test_extract_hashes_from_pcm_zero_copy_odd_truncation_and_exact_float32_scaling(
    memory_db: DatabaseManager,
) -> None:
    """Verify odd-byte truncation uses zero-copy memoryview slicing and bit-exact float32 scaling."""
    service = LocalMatcherService(candidate_repo=CandidateRepository(memory_db))

    class _NoSliceCopyByteArray(bytearray):
        def __getitem__(self, key: object) -> object:
            raise AssertionError("bytearray was sliced/copied instead of zero-copy memoryview")

    raw_int16 = np.array([-32768, -16384, -1, 0, 1, 16384, 32767], dtype="<i2")
    buf = _NoSliceCopyByteArray(raw_int16.tobytes() + b"\xfe")
    captured_samples: list[np.ndarray] = []

    mock_analyzer = MagicMock()

    def _capture_find_peaks(samples: np.ndarray, _sr: int) -> list[object]:
        captured_samples.append(samples.copy())
        return []

    mock_analyzer.find_peaks.side_effect = _capture_find_peaks

    with patch("audfprint_analyze.Analyzer", return_value=mock_analyzer):
        hashes = service.extract_hashes_from_pcm(buf, sample_rate=11025)

    assert hashes.shape == (0, 2)
    assert len(captured_samples) == 1
    samples = captured_samples[0]
    assert samples.dtype == np.float32
    expected_samples = raw_int16.astype(np.float32) / np.float32(32768.0)
    assert np.array_equal(samples, expected_samples)

    # Confirm nested memoryviews were released before returning
    buf.clear()
    assert len(buf) == 0


def test_match_batch_against_databases_loads_each_pklz_once(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify match_batch_against_databases deserializes each .pklz once across all items."""
    repo = CandidateRepository(memory_db)
    service = LocalMatcherService(candidate_repo=repo)

    db1 = tmp_path / "db1.pklz"
    db2 = tmp_path / "db2.pklz"
    db1.write_bytes(b"DB1")
    db2.write_bytes(b"DB2")

    q1 = BatchQueryItem(
        item_key="c1",
        candidate_key="c1",
        candidate_id=1,
        query_hashes=np.array([[10, 100]], dtype=np.int32),
    )
    q2 = BatchQueryItem(
        item_key="c2",
        candidate_key="c2",
        candidate_id=2,
        query_hashes=np.array([[20, 200]], dtype=np.int32),
    )
    q3 = BatchQueryItem(
        item_key="c3",
        candidate_key="c3",
        candidate_id=3,
        query_hashes=np.array([[30, 300]], dtype=np.int32),
    )

    ht1 = MagicMock(names=["Track A"])
    ht2 = MagicMock(names=["Track B"])

    with (
        patch("hash_table.HashTable", side_effect=[ht1, ht2]) as mock_ht_cls,
        patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
        patch("audfprint_match.Matcher") as mock_matcher_cls,
    ):
        mock_analyzer = MagicMock()
        mock_analyzer.n_hop = 256
        mock_analyzer.target_sr = 11025
        mock_analyzer_cls.return_value = mock_analyzer

        mock_matcher = MagicMock()
        mock_matcher.match_hashes.side_effect = [
            [[0, 10, 1.0, 15]],  # db1 x c1
            [],                  # db1 x c2
            [],                  # db1 x c3
            [],                  # db2 x c1
            [[0, 12, 2.0, 18]],  # db2 x c2
            [],                  # db2 x c3
        ]
        mock_matcher_cls.return_value = mock_matcher

        matches_by_item = service.match_batch_against_databases(
            query_items=[q1, q2, q3],
            target_databases=[db1, db2],
            options=MatchOptions(stop_on_first_match=False),
        )

    assert mock_ht_cls.call_count == 2
    assert len(matches_by_item["c1"]) == 1
    assert matches_by_item["c1"][0].matched_track == "Track A"
    assert len(matches_by_item["c2"]) == 1
    assert matches_by_item["c2"][0].matched_track == "Track B"
    assert matches_by_item["c3"] == []


def test_match_batch_against_databases_per_candidate_early_stop(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Early stop skips remaining variations and databases only for the matched candidate."""
    repo = CandidateRepository(memory_db)
    service = LocalMatcherService(candidate_repo=repo)

    db1 = tmp_path / "db1.pklz"
    db2 = tmp_path / "db2.pklz"
    db1.write_bytes(b"DB1")
    db2.write_bytes(b"DB2")

    item_a_v1 = BatchQueryItem("A:v1", "A", 1, np.array([[1, 10]], dtype=np.int32))
    item_a_v2 = BatchQueryItem("A:v2", "A", 1, np.array([[2, 20]], dtype=np.int32))
    item_b_v1 = BatchQueryItem("B:v1", "B", 2, np.array([[3, 30]], dtype=np.int32))

    ht1 = MagicMock(names=["Hit A in DB1"])
    ht2 = MagicMock(names=["Hit B in DB2"])

    matched_queries: list[tuple[object, int]] = []

    def _fake_match_hashes(ht: object, qh: np.ndarray) -> list[list[float]]:
        tag = int(qh[0, 0])
        matched_queries.append((ht, tag))
        if ht is ht1 and tag == 1:
            return [[0, 20, 0.0, 25]]
        if ht is ht2 and tag == 3:
            return [[0, 18, 0.0, 22]]
        return []

    with (
        patch("hash_table.HashTable", side_effect=[ht1, ht2]) as mock_ht_cls,
        patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
        patch("audfprint_match.Matcher") as mock_matcher_cls,
    ):
        mock_analyzer = MagicMock()
        mock_analyzer.n_hop = 256
        mock_analyzer.target_sr = 11025
        mock_analyzer_cls.return_value = mock_analyzer

        mock_matcher = MagicMock()
        mock_matcher.match_hashes.side_effect = _fake_match_hashes
        mock_matcher_cls.return_value = mock_matcher

        result = service.match_batch_against_databases(
            query_items=[item_a_v1, item_a_v2, item_b_v1],
            target_databases=[db1, db2],
            options=MatchOptions(stop_on_first_match=True, early_stop_threshold=15),
        )

    assert mock_ht_cls.call_count == 2
    assert matched_queries == [(ht1, 1), (ht1, 3), (ht2, 3)]
    assert len(result["A:v1"]) == 1
    assert result["A:v2"] == []
    assert len(result["B:v1"]) == 1
    assert result["B:v1"][0].matched_track == "Hit B in DB2"


def test_match_batch_against_databases_skips_missing_and_corrupt_pklz(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Missing and corrupt .pklz databases are skipped without aborting batch matching."""
    repo = CandidateRepository(memory_db)
    service = LocalMatcherService(candidate_repo=repo)

    missing_db = tmp_path / "missing.pklz"
    corrupt_db = tmp_path / "corrupt.pklz"
    valid_db = tmp_path / "valid.pklz"
    corrupt_db.write_bytes(b"NOT_A_VALID_PKLZ")
    valid_db.write_bytes(b"VALID_PKLZ")

    item = BatchQueryItem("c1", "c1", 1, np.array([[5, 55]], dtype=np.int32))
    ht_valid = MagicMock(names=["Recovered Track"])

    def _open_ht(path_str: str) -> MagicMock:
        if Path(path_str).name == "corrupt.pklz":
            raise RuntimeError("corrupt pickle stream")
        return ht_valid

    with (
        patch("hash_table.HashTable", side_effect=_open_ht) as mock_ht_cls,
        patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
        patch("audfprint_match.Matcher") as mock_matcher_cls,
    ):
        mock_analyzer = MagicMock()
        mock_analyzer.n_hop = 256
        mock_analyzer.target_sr = 11025
        mock_analyzer_cls.return_value = mock_analyzer

        mock_matcher = MagicMock()
        mock_matcher.match_hashes.return_value = [[0, 16, 4.0, 20]]
        mock_matcher_cls.return_value = mock_matcher

        result = service.match_batch_against_databases(
            query_items=[item],
            target_databases=[missing_db, corrupt_db, valid_db],
            options=MatchOptions(stop_on_first_match=False),
        )

    assert mock_ht_cls.call_count == 2
    assert len(result["c1"]) == 1
    assert result["c1"][0].matched_track == "Recovered Track"


def test_batch_match_loads_each_pklz_once_across_candidates(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """batch_match loads each .pklz once across all candidates and persists matches."""
    repo = CandidateRepository(memory_db)
    candidates = []
    for idx in range(3):
        f = tmp_path / f"track_{idx}.mp3"
        payload = f"AUDIO_{idx}".encode()
        f.write_bytes(payload)
        candidates.append(repo.upsert_candidate(f, f.name, f.name, len(payload)))

    db1 = tmp_path / "lib1.pklz"
    db2 = tmp_path / "lib2.pklz"
    db1.write_bytes(b"L1")
    db2.write_bytes(b"L2")

    service = LocalMatcherService(candidate_repo=repo)
    ht1 = MagicMock(names=["Lib1 Song"])
    ht2 = MagicMock(names=["Lib2 Song"])

    with (
        patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
        patch("hash_table.HashTable", side_effect=[ht1, ht2]) as mock_ht_cls,
        patch("audfprint_match.Matcher") as mock_matcher_cls,
    ):
        mock_analyzer = MagicMock()
        mock_analyzer.wavfile2hashes.return_value = [[10, 123]]
        mock_analyzer.n_hop = 256
        mock_analyzer.target_sr = 11025
        mock_analyzer_cls.return_value = mock_analyzer

        mock_matcher = MagicMock()
        mock_matcher.match_hashes.return_value = [[0, 10, 0.0, 12]]
        mock_matcher_cls.return_value = mock_matcher

        results = service.batch_match(
            candidates=candidates,
            target_databases=[db1, db2],
            options=MatchOptions(stop_on_first_match=False),
        )

    assert len(results) == 3
    assert mock_ht_cls.call_count == 2  # O(D), not O(C * D) = 6
    for cand in candidates:
        assert cand.id is not None
        persisted = repo.get_candidate_by_id(cand.id)
        assert persisted is not None
        assert persisted.quick_scanned_at is not None
        assert len(repo.get_matches_for_candidate(cand.id)) == 2


def test_batch_match_non_blocking_cancel_terminates_audio_read_ffmpeg(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Cancellation during parallel extraction exits promptly and terminates active audio_read FFmpeg procs."""
    repo = CandidateRepository(memory_db)
    c1_file = tmp_path / "slow1.mp3"
    c2_file = tmp_path / "slow2.mp3"
    c1_file.write_bytes(b"1")
    c2_file.write_bytes(b"2")
    c1 = repo.upsert_candidate(c1_file, "slow1.mp3", "slow1.mp3", 1)
    c2 = repo.upsert_candidate(c2_file, "slow2.mp3", "slow2.mp3", 1)

    db1 = tmp_path / "db1.pklz"
    db1.write_bytes(b"DB1")

    service = LocalMatcherService(candidate_repo=repo)
    cancel_event = threading.Event()
    release_workers = threading.Event()
    started = threading.Event()

    def _blocking_extract(_path: str) -> list[list[int]]:
        started.set()
        release_workers.wait(timeout=5.0)
        return [[1, 2]]

    def _trigger_cancel() -> None:
        started.wait(timeout=2.0)
        cancel_event.set()

    canceller = threading.Thread(target=_trigger_cancel, daemon=True)
    canceller.start()

    with (
        patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
        patch("hash_table.HashTable") as mock_ht_cls,
        patch("audio_read.terminate_active_ffmpeg_processes") as mock_term_ffmpeg,
    ):
        mock_analyzer = MagicMock()
        mock_analyzer.wavfile2hashes.side_effect = _blocking_extract
        mock_analyzer_cls.return_value = mock_analyzer

        try:
            t0 = time.monotonic()
            with pytest.raises(LocalMatcherCancelledError):
                service.batch_match(
                    candidates=[c1, c2],
                    target_databases=[db1],
                    cancel_event=cancel_event,
                )
            elapsed = time.monotonic() - t0
        finally:
            release_workers.set()
            canceller.join(timeout=2.0)

        assert elapsed < 2.0, f"Cancellation blocked for {elapsed:.2f}s waiting on ThreadPoolExecutor"
        mock_term_ffmpeg.assert_called_once()
        mock_ht_cls.assert_not_called()


def test_extract_hashes_parallel_on_item_extracted_single_and_parallel_orchestrator_thread(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """on_item_extracted fires on the calling orchestrator thread for single and parallel paths."""
    repo = CandidateRepository(memory_db)
    service = LocalMatcherService(candidate_repo=repo)
    orchestrator_tid = threading.get_ident()

    files = []
    for idx in range(3):
        p = tmp_path / f"cand_{idx}.wav"
        p.write_bytes(f"AUDIO_{idx}".encode())
        files.append(p)

    single_events: list[tuple[int, int, Path, int]] = []
    parallel_events: list[tuple[int, int, Path, int]] = []

    with patch("audfprint_analyze.Analyzer") as mock_analyzer_cls:
        mock_analyzer = MagicMock()
        mock_analyzer.wavfile2hashes.return_value = [[10, 100]]
        mock_analyzer_cls.return_value = mock_analyzer

        service.extract_hashes_parallel(
            [files[0]],
            on_item_extracted=lambda c, t, path: single_events.append(
                (c, t, path, threading.get_ident())
            ),
        )
        service.extract_hashes_parallel(
            files,
            max_workers=2,
            on_item_extracted=lambda c, t, path: parallel_events.append(
                (c, t, path, threading.get_ident())
            ),
        )

    assert single_events == [(1, 1, files[0], orchestrator_tid)]
    assert len(parallel_events) == 3
    assert [e[0] for e in parallel_events] == [1, 2, 3]
    assert all(e[1] == 3 for e in parallel_events)
    assert all(e[3] == orchestrator_tid for e in parallel_events)
    assert {e[2] for e in parallel_events} == set(files)


def test_match_batch_against_databases_progress_callbacks_missing_corrupt_and_cancel(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """O(D) DB callbacks advance through missing/corrupt DBs and halt immediately on cancel."""
    repo = CandidateRepository(memory_db)
    service = LocalMatcherService(candidate_repo=repo)

    missing_db = tmp_path / "missing.pklz"
    corrupt_db = tmp_path / "corrupt.pklz"
    valid_db = tmp_path / "valid.pklz"
    corrupt_db.write_bytes(b"CORRUPT")
    valid_db.write_bytes(b"VALID")

    item = BatchQueryItem("c1", "c1", 1, np.array([[5, 55]], dtype=np.int32))
    ht_valid = MagicMock(names=["Song"])

    started: list[tuple[int, int, str]] = []
    completed: list[tuple[int, int, str]] = []

    def _open_ht(path_str: str) -> MagicMock:
        if Path(path_str).name == "corrupt.pklz":
            raise RuntimeError("corrupt archive")
        return ht_valid

    with (
        patch("hash_table.HashTable", side_effect=_open_ht),
        patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
        patch("audfprint_match.Matcher") as mock_matcher_cls,
    ):
        mock_analyzer = MagicMock()
        mock_analyzer.n_hop = 256
        mock_analyzer.target_sr = 11025
        mock_analyzer_cls.return_value = mock_analyzer

        mock_matcher = MagicMock()
        mock_matcher.match_hashes.return_value = [[0, 12, 1.0, 15]]
        mock_matcher_cls.return_value = mock_matcher

        service.match_batch_against_databases(
            query_items=[item],
            target_databases=[missing_db, corrupt_db, valid_db],
            options=MatchOptions(stop_on_first_match=False),
            on_database_started=lambda i, n, p: started.append((i, n, p.name)),
            on_database_completed=lambda i, n, p: completed.append((i, n, p.name)),
        )

    assert started == [
        (1, 3, "missing.pklz"),
        (2, 3, "corrupt.pklz"),
        (3, 3, "valid.pklz"),
    ]
    assert completed == [
        (1, 3, "missing.pklz"),
        (2, 3, "corrupt.pklz"),
        (3, 3, "valid.pklz"),
    ]

    # Verify cancellation mid-DB halts on_database_completed and subsequent DB callbacks
    cancel_event = threading.Event()
    cancel_started: list[str] = []
    cancel_completed: list[str] = []

    def _cancel_during_open(_path_str: str) -> MagicMock:
        cancel_event.set()
        return ht_valid

    with (
        patch("hash_table.HashTable", side_effect=_cancel_during_open),
        patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
        patch("audfprint_match.Matcher") as mock_matcher_cls,
    ):
        mock_analyzer = MagicMock()
        mock_analyzer.n_hop = 256
        mock_analyzer.target_sr = 11025
        mock_analyzer_cls.return_value = mock_analyzer

        mock_matcher = MagicMock()
        mock_matcher.match_hashes.return_value = []
        mock_matcher_cls.return_value = mock_matcher

        with pytest.raises(LocalMatcherCancelledError):
            service.match_batch_against_databases(
                query_items=[item],
                target_databases=[valid_db, corrupt_db],
                options=MatchOptions(stop_on_first_match=False),
                cancel_event=cancel_event,
                on_database_started=lambda _i, _n, p: cancel_started.append(p.name),
                on_database_completed=lambda _i, _n, p: cancel_completed.append(p.name),
            )

    assert cancel_started == ["valid.pklz"]
    assert cancel_completed == []


def test_match_single_candidate_on_progress_extraction_dbs_and_early_stop(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """match_single_candidate emits monotonic extraction + DB progress and credits early-stop."""
    repo = CandidateRepository(memory_db)
    audio_file = tmp_path / "single.wav"
    audio_file.write_bytes(b"AUDIO")
    candidate = repo.upsert_candidate(audio_file, "single.wav", "single.wav", 5)

    dbs = []
    for idx in range(1, 4):
        db = tmp_path / f"db{idx}.pklz"
        db.write_bytes(b"DB")
        dbs.append(db)

    service = LocalMatcherService(candidate_repo=repo)
    updates: list[ScanProgressUpdate] = []
    ht = MagicMock(names=["Hit Track"])

    with (
        patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
        patch("hash_table.HashTable", return_value=ht) as mock_ht_cls,
        patch("audfprint_match.Matcher") as mock_matcher_cls,
    ):
        mock_analyzer = MagicMock()
        mock_analyzer.wavfile2hashes.return_value = [[10, 200]]
        mock_analyzer.n_hop = 256
        mock_analyzer.target_sr = 11025
        mock_analyzer_cls.return_value = mock_analyzer

        mock_matcher = MagicMock()
        mock_matcher.match_hashes.return_value = [[0, 20, 0.0, 25]]
        mock_matcher_cls.return_value = mock_matcher

        result = service.match_single_candidate(
            candidate=candidate,
            target_databases=dbs,
            options=MatchOptions(stop_on_first_match=True, early_stop_threshold=15),
            on_progress=updates.append,
        )

    assert result.early_stopped is True
    assert mock_ht_cls.call_count == 1
    assert any(u.phase is ScanPhase.EXTRACTING for u in updates)
    assert any(u.phase is ScanPhase.MATCHING_DB and u.detail_label == "db1.pklz" for u in updates)
    assert [u.completed_steps for u in updates] == sorted(u.completed_steps for u in updates)
    assert updates[-1].completed_steps == updates[-1].total_steps
    assert updates[-1].percent == 100


def test_batch_match_on_step_progress_weighted_and_early_stop(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """batch_match emits weighted monotonic ScanProgressUpdate events and credits early-stop."""
    repo = CandidateRepository(memory_db)
    candidates = []
    for idx in range(2):
        f = tmp_path / f"batch_{idx}.mp3"
        f.write_bytes(f"AUDIO_{idx}".encode())
        candidates.append(repo.upsert_candidate(f, f.name, f.name, 7))

    dbs = []
    for idx in range(1, 4):
        db = tmp_path / f"lib{idx}.pklz"
        db.write_bytes(b"LIB")
        dbs.append(db)

    service = LocalMatcherService(candidate_repo=repo)
    updates: list[ScanProgressUpdate] = []
    ht = MagicMock(names=["Matched Song"])

    with (
        patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
        patch("hash_table.HashTable", return_value=ht) as mock_ht_cls,
        patch("audfprint_match.Matcher") as mock_matcher_cls,
    ):
        mock_analyzer = MagicMock()
        mock_analyzer.wavfile2hashes.return_value = [[10, 123]]
        mock_analyzer.n_hop = 256
        mock_analyzer.target_sr = 11025
        mock_analyzer_cls.return_value = mock_analyzer

        mock_matcher = MagicMock()
        mock_matcher.match_hashes.return_value = [[0, 22, 0.0, 25]]
        mock_matcher_cls.return_value = mock_matcher

        results = service.batch_match(
            candidates=candidates,
            target_databases=dbs,
            options=MatchOptions(stop_on_first_match=True, early_stop_threshold=15),
            on_step_progress=updates.append,
        )

    assert len(results) == 2
    assert all(r.early_stopped for r in results)
    assert mock_ht_cls.call_count == 1
    assert any(u.phase is ScanPhase.EXTRACTING for u in updates)
    assert any(u.phase is ScanPhase.MATCHING_DB and u.detail_label == "lib1.pklz" for u in updates)
    assert [u.completed_steps for u in updates] == sorted(u.completed_steps for u in updates)
    assert updates[-1].completed_steps == updates[-1].total_steps
    assert updates[-1].percent == 100


def test_match_hashes_against_database_real_matcher_positive_zero_and_negative_skews(
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Real HashTable + Matcher approximate matching preserves exact scores and signed offsets."""
    from src.core.fingerprinter.builder import ensure_audfprint_importable

    ensure_audfprint_importable()
    import hash_table as bare_hash_table  # type: ignore[import-not-found]

    db_path = tmp_path / "skews.pklz"
    ht = bare_hash_table.HashTable(hashbits=8, depth=16, maxtime=4096)
    # Positive skew (+50 frames), zero skew (0 frames), negative skew (-40 frames)
    ht.store("Positive Skew Track", [(150 + i * 3, 10 + i) for i in range(10)])
    ht.store("Zero Skew Track", [(100 + i * 3, 40 + i) for i in range(9)])
    ht.store("Negative Skew Track", [(60 + i * 3, 70 + i) for i in range(8)])
    ht.save(str(db_path))

    query_hashes = np.array(
        [(100 + i * 3, 10 + i) for i in range(10)]
        + [(100 + i * 3, 40 + i) for i in range(9)]
        + [(100 + i * 3, 70 + i) for i in range(8)],
        dtype=np.int32,
    )

    repo = CandidateRepository(memory_db)
    service = LocalMatcherService(candidate_repo=repo)
    matches = service.match_hashes_against_database(
        query_hashes=query_hashes,
        database_path=db_path,
        candidate_id=7,
        min_aligned_hashes=5,
    )

    by_track = {m.matched_track: m for m in matches}
    assert set(by_track.keys()) == {
        "Positive Skew Track",
        "Zero Skew Track",
        "Negative Skew Track",
    }
    assert by_track["Positive Skew Track"].aligned_hashes == 10
    assert by_track["Positive Skew Track"].offset_seconds == round(50 * 256 / 11025, 2)
    assert by_track["Zero Skew Track"].aligned_hashes == 9
    assert by_track["Zero Skew Track"].offset_seconds == 0.0
    assert by_track["Negative Skew Track"].aligned_hashes == 8
    assert by_track["Negative Skew Track"].offset_seconds == round(-40 * 256 / 11025, 2)


def test_batch_match_end_to_end_real_pklz_bounded_gzip_o_d_loading_and_match_semantics(
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """End-to-end batch_match exercises bounded gzip reads, O(D) DB loads, dominance, and early-stop."""
    import gzip

    from src.core.fingerprinter.builder import ensure_audfprint_importable

    ensure_audfprint_importable()
    import hash_table as bare_hash_table  # type: ignore[import-not-found]

    # Build two real gzip-compressed .pklz databases large enough to span multiple 512-byte chunks
    db1 = tmp_path / "db1.pklz"
    ht1 = bare_hash_table.HashTable(hashbits=10, depth=16, maxtime=4096)
    dominant_pairs = [(130 + i * 3, 10 + i) for i in range(70)]
    weak_pairs = [(110 + i * 3, 300 + i) for i in range(6)]  # 6 > threshcount=5, < 70*0.10 dominance
    ht1.store("Dominant Track", dominant_pairs)
    ht1.store("Weak Noise Track", weak_pairs)
    ht1.save(str(db1))

    db2 = tmp_path / "db2.pklz"
    ht2 = bare_hash_table.HashTable(hashbits=10, depth=16, maxtime=4096)
    second_db_pairs = [(75 + i * 3, 600 + i) for i in range(10)]  # negative skew (-25)
    ht2.store("Second DB Track", second_db_pairs)
    ht2.save(str(db2))

    repo = CandidateRepository(memory_db)
    f1 = tmp_path / "cand1.wav"
    f2 = tmp_path / "cand2.wav"
    f1.write_bytes(b"RIFF1")
    f2.write_bytes(b"RIFF2")
    cand1 = repo.upsert_candidate(f1, f1.name, f1.name, 5)
    cand2 = repo.upsert_candidate(f2, f2.name, f2.name, 5)

    cand1_query = np.array(
        [(100 + i * 3, 10 + i) for i in range(70)]
        + [(100 + i * 3, 300 + i) for i in range(6)],
        dtype=np.int32,
    )
    cand2_query = np.array(
        [(100 + i * 3, 600 + i) for i in range(10)],
        dtype=np.int32,
    )

    small_chunk = 512
    opened_paths: list[str] = []
    recorded_handles: list[object] = []
    real_gzip_open = bare_hash_table.gzip.open

    class _SpyGzip:
        def __init__(self, inner: gzip.GzipFile) -> None:
            self._inner = inner
            self.read_sizes: list[int | None] = []
            self.readinto_sizes: list[int] = []

        @property
        def closed(self) -> bool:
            return self._inner.closed

        def read(self, size: int = -1) -> bytes:
            self.read_sizes.append(size)
            return self._inner.read(size)

        def readinto(self, b: bytearray | memoryview) -> int:
            with memoryview(b) as view:
                self.readinto_sizes.append(view.nbytes)
            return self._inner.readinto(b)

        def readline(self, size: int = -1) -> bytes:
            return self._inner.readline(size)

        def __enter__(self) -> _SpyGzip:
            self._inner.__enter__()
            return self

        def __exit__(self, exc_type, exc_val, exc_tb) -> None:
            self._inner.__exit__(exc_type, exc_val, exc_tb)

    def tracking_gzip_open(path, *args, **kwargs):
        opened_paths.append(str(path))
        spy = _SpyGzip(real_gzip_open(path, *args, **kwargs))
        recorded_handles.append(spy)
        return spy

    service = LocalMatcherService(candidate_repo=repo)
    query_by_path = {
        str(f1.resolve()): cand1_query,
        str(f2.resolve()): cand2_query,
    }

    with (
        patch.object(bare_hash_table, "PKLZ_STREAM_READ_CHUNK_BYTES", small_chunk),
        patch.object(bare_hash_table.gzip, "open", side_effect=tracking_gzip_open),
        patch(
            "audfprint_analyze.Analyzer.wavfile2hashes",
            side_effect=lambda audio_path: query_by_path[str(Path(audio_path).resolve())],
        ),
    ):
        results = service.batch_match(
            candidates=[cand1, cand2],
            target_databases=[db1, db2],
            options=MatchOptions(
                min_aligned_hashes=5,
                stop_on_first_match=True,
                early_stop_threshold=15,
            ),
        )

    # O(D) outer-DB loading: each .pklz database opened exactly once across both candidates
    assert opened_paths == [str(db1), str(db2)]
    assert len(recorded_handles) == 2
    for spy in recorded_handles:
        assert spy.closed is True
        assert all(s is not None and 0 <= s <= small_chunk for s in spy.read_sizes)
        assert all(0 <= s <= small_chunk for s in spy.readinto_sizes)
        assert (len(spy.read_sizes) + len(spy.readinto_sizes)) > 4

    assert len(results) == 2
    res1, res2 = results

    # Candidate 1: dominant match triggers early stop on db1; weak noise track filtered by dominance
    assert res1.early_stopped is True
    assert res1.databases_searched == 1
    assert len(res1.matches) == 1
    assert res1.matches[0].matched_track == "Dominant Track"
    assert res1.matches[0].matched_database == "db1.pklz"
    assert res1.matches[0].aligned_hashes == 70
    assert res1.matches[0].offset_seconds == round(30 * 256 / 11025, 2)

    # Candidate 2: no hit in db1, matched in db2 with negative skew offset
    assert res2.early_stopped is False
    assert res2.databases_searched == 2
    assert len(res2.matches) == 1
    assert res2.matches[0].matched_track == "Second DB Track"
    assert res2.matches[0].matched_database == "db2.pklz"
    assert res2.matches[0].aligned_hashes == 10
    assert res2.matches[0].offset_seconds == round(-25 * 256 / 11025, 2)

    # Both candidates persisted as SCANNED in SQLite
    persisted1 = repo.get_candidate_by_id(cand1.id)
    persisted2 = repo.get_candidate_by_id(cand2.id)
    assert persisted1 is not None and persisted1.status == ScanCandidateStatus.SCANNED
    assert persisted2 is not None and persisted2.status == ScanCandidateStatus.SCANNED


def test_local_matcher_serializes_heavy_loads_via_shared_memory_coordinator(
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Concurrent LocalMatcherService and FingerprintBuilderService heavy loads never overlap."""
    from src.core.fingerprinter.builder import FingerprintBuilderService
    from src.core.fingerprinter.memory_coordinator import PklzMemoryCoordinator

    coordinator = PklzMemoryCoordinator(poll_interval=0.01)
    repo = CandidateRepository(memory_db)
    matcher = LocalMatcherService(
        candidate_repo=repo,
        memory_coordinator=coordinator,
    )
    builder = FingerprintBuilderService(
        runner=MagicMock(spec=SilentProcessRunner),
        locator=MagicMock(spec=BinaryLocator),
        memory_coordinator=coordinator,
    )
    assert matcher.memory_coordinator is coordinator

    db_path = tmp_path / "shared_coord.pklz"
    db_path.write_bytes(b"PKLZ")
    audio_path = tmp_path / "track.mp3"
    audio_path.write_bytes(b"AUDIO")
    out_pklz = tmp_path / "built.pklz"

    active_lock = threading.Lock()
    active_count = 0
    peak_active = 0
    errors: list[BaseException] = []

    def _make_ht(*args, **kwargs):
        nonlocal active_count, peak_active
        with active_lock:
            active_count += 1
            peak_active = max(peak_active, active_count)
        try:
            time.sleep(0.06)
            ht = MagicMock()
            ht.names = ["Song A"]
            ht.counts = np.array([10], dtype=np.int32)
            ht.depth = 4
            ht.hashbits = 8
            ht.maxtimebits = 10
            ht.params = {"samplerate": 11025}
            ht.save.side_effect = lambda p: Path(p).write_bytes(b"SAVED")
            return ht
        finally:
            with active_lock:
                active_count -= 1

    def _run_matcher() -> None:
        try:
            matcher.match_hashes_against_database(
                query_hashes=np.array([[10, 100]], dtype=np.int32),
                database_path=db_path,
            )
        except BaseException as exc:
            errors.append(exc)

    def _run_builder() -> None:
        try:
            builder.build_batch_inprocess(
                audio_files=[audio_path],
                output_pklz=out_pklz,
                worker_count=1,
            )
        except BaseException as exc:
            errors.append(exc)

    with (
        patch("hash_table.HashTable", side_effect=_make_ht),
        patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
        patch("audfprint_match.Matcher") as mock_matcher_cls,
    ):
        mock_analyzer = MagicMock()
        mock_analyzer.n_hop = 256
        mock_analyzer.target_sr = 11025
        mock_analyzer.ingest.return_value = (10.0, 20)
        mock_analyzer_cls.return_value = mock_analyzer

        mock_matcher = MagicMock()
        mock_matcher.match_hashes.return_value = np.empty((0, 7))
        mock_matcher_cls.return_value = mock_matcher

        t1 = threading.Thread(target=_run_matcher)
        t2 = threading.Thread(target=_run_builder)
        t1.start()
        t2.start()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)

    assert errors == []
    assert peak_active == 1
    assert coordinator.active_holders == 0


def test_local_matcher_translates_heavy_load_cancellation(
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Waiting match_hashes_against_database and match_batch_against_databases raise LocalMatcherCancelledError."""
    from src.core.fingerprinter.memory_coordinator import PklzMemoryCoordinator

    coordinator = PklzMemoryCoordinator(poll_interval=0.01)
    repo = CandidateRepository(memory_db)
    matcher = LocalMatcherService(
        candidate_repo=repo,
        memory_coordinator=coordinator,
    )

    db_path = tmp_path / "blocked.pklz"
    db_path.write_bytes(b"PKLZ")
    query_hashes = np.array([[10, 100]], dtype=np.int32)

    slot_held = threading.Event()
    release_slot = threading.Event()

    def _hold_slot() -> None:
        with coordinator.acquire_heavy_load(owner="builder_holder"):
            slot_held.set()
            release_slot.wait(timeout=5.0)

    holder = threading.Thread(target=_hold_slot, daemon=True)
    holder.start()
    assert slot_held.wait(timeout=2.0)

    try:
        # 1. Single-DB matching translates HeavyLoadCancelledError
        cancel_single = threading.Event()
        timer1 = threading.Timer(0.05, cancel_single.set)
        timer1.start()
        try:
            with pytest.raises(LocalMatcherCancelledError):
                matcher.match_hashes_against_database(
                    query_hashes=query_hashes,
                    database_path=db_path,
                    cancel_event=cancel_single,
                )
        finally:
            timer1.cancel()

        # 2. Batch matching translates HeavyLoadCancelledError without swallowing as corrupt DB
        cancel_batch = threading.Event()
        timer2 = threading.Timer(0.05, cancel_batch.set)
        timer2.start()
        try:
            with pytest.raises(LocalMatcherCancelledError):
                matcher.match_batch_against_databases(
                    query_items=[
                        BatchQueryItem(
                            item_key="0",
                            candidate_key="0",
                            candidate_id=1,
                            query_hashes=query_hashes,
                        )
                    ],
                    target_databases=[db_path],
                    cancel_event=cancel_batch,
                )
        finally:
            timer2.cancel()
    finally:
        release_slot.set()
        holder.join(timeout=2.0)



