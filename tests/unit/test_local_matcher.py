"""Unit tests for LocalMatcherService."""
from __future__ import annotations

from pathlib import Path
import threading
from unittest.mock import MagicMock, patch
import numpy as np
import pytest

from src.core.config.constants import MEMORY_DB_TARGET
from src.core.config.models import (
    MatchOptions,
    ScanCandidateRecord,
    ScanCandidateStatus,
)
from src.core.database.candidate_repository import CandidateRepository
from src.core.database.connection import DatabaseManager
from src.core.database.migrations import ALL_MIGRATIONS, MigrationManager
from src.core.matcher.local_matcher import (
    LocalMatcherCancelledError,
    LocalMatcherError,
    LocalMatcherService,
)


@pytest.fixture
def memory_db() -> DatabaseManager:
    """Fixture providing initialized database with all schema migrations."""
    db = DatabaseManager(MEMORY_DB_TARGET)
    manager = MigrationManager(db, migrations=ALL_MIGRATIONS)
    manager.apply_all()
    return db


def test_extract_hashes_mocked(memory_db: DatabaseManager, tmp_path: Path) -> None:
    """Verify landmark hash extraction calls Analyzer.wavfile2hashes."""
    repo = CandidateRepository(memory_db)
    service = LocalMatcherService(candidate_repo=repo)

    audio_file = tmp_path / "song.mp3"
    audio_file.write_bytes(b"DATA")

    with patch("audfprint_analyze.Analyzer") as mock_analyzer_cls:
        mock_analyzer = MagicMock()
        mock_analyzer.wavfile2hashes.return_value = [[10, 12345], [20, 67890]]
        mock_analyzer_cls.return_value = mock_analyzer

        hashes = service.extract_hashes(audio_file)
        assert len(hashes) == 2
        mock_analyzer.wavfile2hashes.assert_called_once_with(str(audio_file.resolve()))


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


def test_match_hashes_deduplication_and_dominance_ratio(memory_db: DatabaseManager, tmp_path: Path) -> None:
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
        # Simulation: Hit 0 (Wonderless) has 3 alignments: 7536, 26, 12
        # Hit 1 (Secondary Track) has 1 alignment: 8 hashes (< 7536 * 0.10)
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

        # Wonderless must be deduplicated to only 1 hit (7536 hashes)
        # Secondary Track (8 hashes) must be discarded by dominance ratio cutoff (8 < 7536 * 0.10)
        assert len(matches) == 1
        assert matches[0].matched_track == "Wonderless"
        assert matches[0].aligned_hashes == 7536
        assert mock_matcher.max_alignments_per_id == 1


def test_match_single_candidate_early_stopping(memory_db: DatabaseManager, tmp_path: Path) -> None:
    """Verify that early stopping stops searching subsequent databases upon high confidence hit."""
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
        mock_analyzer.samplerate = 11025
        mock_analyzer_cls.return_value = mock_analyzer

        mock_ht = MagicMock()
        mock_ht.names = ["Hit Track"]
        mock_ht_cls.return_value = mock_ht

        # First database returns 20 aligned hashes (>= 15 early stop threshold)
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
        # db2 should not have been called
        assert mock_matcher.match_hashes.call_count == 1

        # Check DB was updated with quick scan timestamp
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
        mock_analyzer.samplerate = 11025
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
        assert len(progress_records) == 2
        assert progress_records[0] == (1, 2, "c1.mp3")
        assert progress_records[1] == (2, 2, "c2.mp3")

    # Test cancellation
    cancel_event = threading.Event()
    cancel_event.set()

    with pytest.raises(LocalMatcherCancelledError):
        service.batch_match(
            candidates=[c1, c2],
            target_databases=[db],
            cancel_event=cancel_event,
        )


def test_match_single_candidate_skips_missing_database(memory_db: DatabaseManager, tmp_path: Path) -> None:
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
        assert result.databases_searched == 1  # Only valid_db was searched
        assert len(checked_dbs) == 2  # Both callbacks fired
        assert checked_dbs[0] == missing_db
        assert checked_dbs[1] == valid_db


def test_local_matcher_error_and_empty_hash_paths(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify LocalMatcherError on missing inputs and empty-hash short-circuit persistence."""
    repo = CandidateRepository(memory_db)
    service = LocalMatcherService(candidate_repo=repo)

    missing_audio = tmp_path / "does_not_exist.mp3"
    with pytest.raises(LocalMatcherError, match="not found"):
        service.extract_hashes(missing_audio)

    with pytest.raises(LocalMatcherError, match="Target database file not found"):
        service.match_hashes_against_database(
            query_hashes=np.array([[1, 2]]),
            database_path=tmp_path / "missing.pklz",
        )

    existing_db = tmp_path / "exists.pklz"
    existing_db.write_bytes(b"PKLZ")
    assert service.match_hashes_against_database(np.empty((0, 2), dtype=np.int32), existing_db) == []

    # Missing candidate file triggers LocalMatcherError during hash extraction
    unsaved_missing = ScanCandidateRecord(
        id=None,
        file_path=missing_audio,
        file_name="does_not_exist.mp3",
        relative_path="does_not_exist.mp3",
        file_size_bytes=10,
    )
    with pytest.raises(LocalMatcherError, match="Candidate audio file not found"):
        service.match_single_candidate(unsaved_missing, [existing_db])

    # Empty extracted hashes should skip database matching but record Quick Scan in SQLite
    empty_audio = tmp_path / "silent.mp3"
    empty_audio.write_bytes(b"SILENCE")
    silent_cand = repo.upsert_candidate(empty_audio, "silent.mp3", "silent.mp3", 7)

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

    # Existing SQLite matches and quick_scanned_at must remain completely untouched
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
    import os

    repo = CandidateRepository(memory_db)
    mock_locator = MagicMock()
    ffmpeg_bin = tmp_path / "bin" / "ffmpeg"
    mock_locator.locate.return_value = ffmpeg_bin

    sep = os.pathsep
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin_extra'}{sep}/usr/bin")
    monkeypatch.delenv("ASTERISMO_FFMPEG_BIN", raising=False)

    LocalMatcherService(candidate_repo=repo, locator=mock_locator)

    assert os.environ["ASTERISMO_FFMPEG_BIN"] == str(ffmpeg_bin)
    assert os.environ["PATH"].split(sep)[0] == str(ffmpeg_bin.parent)


def test_extract_hashes_from_pcm_matches_wavfile2hashes(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify extract_hashes_from_pcm produces identical landmarks to Analyzer.wavfile2hashes."""
    import wave

    repo = CandidateRepository(memory_db)
    service = LocalMatcherService(candidate_repo=repo)

    # Synthesize 3 seconds of rich multi-frequency chirp at 11,025 Hz mono int16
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

    # Empty buffer
    empty_hashes = service.extract_hashes_from_pcm(b"")
    assert empty_hashes.shape == (0, 2)
    assert empty_hashes.dtype == np.int32

    # 1-byte truncated buffer (< 2 bytes)
    one_byte_hashes = service.extract_hashes_from_pcm(b"\x7f")
    assert one_byte_hashes.shape == (0, 2)
    assert one_byte_hashes.dtype == np.int32

    # Odd-byte truncated valid PCM must truncate trailing byte without ValueError
    sr = 11025
    t = np.arange(sr * 2, dtype=np.float64) / sr
    signal = 0.4 * np.sin(2.0 * np.pi * (440.0 + 800.0 * t / 2.0) * t)
    pcm_bytes = np.clip(signal * 32767.0, -32768, 32767).astype("<i2").tobytes()

    even_hashes = service.extract_hashes_from_pcm(pcm_bytes, sample_rate=sr)
    odd_hashes = service.extract_hashes_from_pcm(pcm_bytes + b"\xaa", sample_rate=sr)

    assert len(even_hashes) > 0
    assert np.array_equal(odd_hashes, even_hashes)
