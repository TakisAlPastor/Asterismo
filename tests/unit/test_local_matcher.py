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


def test_match_batch_against_databases_loads_each_pklz_once_and_no_gc_collect(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify match_batch_against_databases loads each .pklz once across all items without gc.collect()."""
    from src.core.matcher.local_matcher import BatchQueryItem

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
        patch("gc.collect") as mock_gc_collect,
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
    mock_gc_collect.assert_not_called()
    assert len(matches_by_item["c1"]) == 1
    assert matches_by_item["c1"][0].matched_track == "Track A"
    assert len(matches_by_item["c2"]) == 1
    assert matches_by_item["c2"][0].matched_track == "Track B"
    assert matches_by_item["c3"] == []


def test_match_batch_against_databases_per_candidate_early_stop(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Early stop skips remaining variations and databases only for the matched candidate."""
    from src.core.matcher.local_matcher import BatchQueryItem

    repo = CandidateRepository(memory_db)
    service = LocalMatcherService(candidate_repo=repo)

    db1 = tmp_path / "db1.pklz"
    db2 = tmp_path / "db2.pklz"
    db1.write_bytes(b"DB1")
    db2.write_bytes(b"DB2")

    # Candidate A has two variations; Candidate B has one variation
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
            return [[0, 20, 0.0, 25]]  # Conclusive hit for A:v1 (>= 15)
        if ht is ht2 and tag == 3:
            return [[0, 18, 0.0, 22]]  # Conclusive hit for B:v1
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
    # A:v2 must be skipped on db1 AND db2; A:v1 must be skipped on db2; B:v1 runs on both
    assert matched_queries == [(ht1, 1), (ht1, 3), (ht2, 3)]
    assert len(result["A:v1"]) == 1
    assert result["A:v2"] == []
    assert len(result["B:v1"]) == 1
    assert result["B:v1"][0].matched_track == "Hit B in DB2"


def test_match_batch_against_databases_skips_missing_and_corrupt_pklz(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Missing and corrupt .pklz databases are skipped without aborting batch matching."""
    from src.core.matcher.local_matcher import BatchQueryItem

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

    # missing_db is skipped before HashTable(), corrupt_db raises and is skipped, valid_db succeeds
    assert mock_ht_cls.call_count == 2
    assert len(result["c1"]) == 1
    assert result["c1"][0].matched_track == "Recovered Track"


def test_batch_match_outer_db_inversion_and_thread_safe_env_setup(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """batch_match loads each .pklz once across all candidates and prepares env before worker threads."""
    repo = CandidateRepository(memory_db)
    candidates = []
    for idx in range(3):
        f = tmp_path / f"track_{idx}.mp3"
        f.write_bytes(f"AUDIO_{idx}".encode())
        candidates.append(repo.upsert_candidate(f, f.name, f.name, len(f.read_bytes())))

    db1 = tmp_path / "lib1.pklz"
    db2 = tmp_path / "lib2.pklz"
    db1.write_bytes(b"L1")
    db2.write_bytes(b"L2")

    service = LocalMatcherService(candidate_repo=repo)
    env_caller_threads: list[int] = []
    orig_ensure_env = service._ensure_environment

    def _tracked_ensure_env() -> None:
        env_caller_threads.append(threading.get_ident())
        orig_ensure_env()

    main_tid = threading.get_ident()
    ht1 = MagicMock(names=["Lib1 Song"])
    ht2 = MagicMock(names=["Lib2 Song"])

    with (
        patch.object(service, "_ensure_environment", side_effect=_tracked_ensure_env),
        patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
        patch("hash_table.HashTable", side_effect=[ht1, ht2]) as mock_ht_cls,
        patch("audfprint_match.Matcher") as mock_matcher_cls,
        patch("gc.collect") as mock_gc_collect,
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
    mock_gc_collect.assert_not_called()
    # _ensure_environment must only have run on the calling thread, never inside worker threads
    assert env_caller_threads == [main_tid]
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
    import time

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

        assert elapsed < 1.5, f"Cancellation blocked for {elapsed:.2f}s waiting on ThreadPoolExecutor"
        mock_term_ffmpeg.assert_called_once()
        mock_ht_cls.assert_not_called()
