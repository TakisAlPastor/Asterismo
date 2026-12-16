"""Unit tests for CandidateRepository and MIGRATION_V3 integration."""
from __future__ import annotations

from pathlib import Path
import sqlite3
import pytest

from unittest.mock import patch

from src.core.config.constants import MEMORY_DB_TARGET
from src.core.config.models import ScanCandidateStatus
from src.core.database.candidate_repository import (
    CandidateRepository,
    CandidateUpsertSpec,
)
from src.core.database.connection import DatabaseError, DatabaseManager
from src.core.database.migrations import ALL_MIGRATIONS, MigrationManager


@pytest.fixture
def db_with_v3() -> DatabaseManager:
    """Fixture providing an active in-memory DatabaseManager with all migrations applied."""
    db = DatabaseManager(MEMORY_DB_TARGET)
    manager = MigrationManager(db, migrations=ALL_MIGRATIONS)
    manager.apply_all()
    return db


def test_candidate_upsert_and_fetch(db_with_v3: DatabaseManager, tmp_path: Path) -> None:
    """Verify upserting and fetching candidates by path and primary key."""
    repo = CandidateRepository(db_with_v3)
    track_path = tmp_path / "song1.mp3"

    # Insert
    candidate = repo.upsert_candidate(
        file_path=track_path,
        file_name="song1.mp3",
        relative_path="lostwave/song1.mp3",
        file_size_bytes=4096,
        duration_seconds=210.5,
    )
    assert candidate.id is not None
    assert candidate.file_name == "song1.mp3"
    assert candidate.status == ScanCandidateStatus.PENDING
    assert candidate.duration_seconds == 210.5

    # Fetch by path
    by_path = repo.get_candidate_by_path(track_path)
    assert by_path is not None
    assert by_path.id == candidate.id

    # Fetch by id
    by_id = repo.get_candidate_by_id(candidate.id)
    assert by_id is not None
    assert by_id.relative_path == "lostwave/song1.mp3"


def test_candidate_upsert_idempotent_and_updates(db_with_v3: DatabaseManager, tmp_path: Path) -> None:
    """Verify upserting an existing candidate updates attributes without overwriting scanned status."""
    repo = CandidateRepository(db_with_v3)
    track_path = tmp_path / "song1.mp3"

    candidate = repo.upsert_candidate(
        file_path=track_path,
        file_name="song1.mp3",
        relative_path="lostwave/song1.mp3",
        file_size_bytes=4096,
        duration_seconds=200.0,
    )
    repo.record_quick_scan(candidate.id)

    # Re-upsert with updated size and duration
    updated = repo.upsert_candidate(
        file_path=track_path,
        file_name="song1.mp3",
        relative_path="lostwave/song1.mp3",
        file_size_bytes=8192,
        duration_seconds=205.0,
    )
    assert updated.file_size_bytes == 8192
    assert updated.duration_seconds == 205.0
    assert updated.status == ScanCandidateStatus.SCANNED
    assert updated.quick_scanned_at is not None


def test_candidate_list_and_filter(db_with_v3: DatabaseManager, tmp_path: Path) -> None:
    """Verify listing candidates and filtering by lifecycle status."""
    repo = CandidateRepository(db_with_v3)
    p1 = tmp_path / "a.mp3"
    p2 = tmp_path / "b.mp3"

    c1 = repo.upsert_candidate(p1, "a.mp3", "a.mp3", 1000)
    c2 = repo.upsert_candidate(p2, "b.mp3", "b.mp3", 2000)

    repo.record_quick_scan(c1.id)

    all_candidates = repo.list_candidates()
    assert len(all_candidates) == 2

    pending = repo.list_candidates(status=ScanCandidateStatus.PENDING)
    assert len(pending) == 1
    assert pending[0].id == c2.id

    scanned = repo.list_candidates(status=ScanCandidateStatus.SCANNED)
    assert len(scanned) == 1
    assert scanned[0].id == c1.id


def test_record_scan_modes_and_mark_missing(db_with_v3: DatabaseManager, tmp_path: Path) -> None:
    """Verify quick scan, long scan, and bulk marking as missing."""
    repo = CandidateRepository(db_with_v3)
    p1 = tmp_path / "track1.mp3"
    p2 = tmp_path / "track2.mp3"

    c1 = repo.upsert_candidate(p1, "track1.mp3", "track1.mp3", 1000)
    c2 = repo.upsert_candidate(p2, "track2.mp3", "track2.mp3", 2000)

    repo.record_quick_scan(c1.id)
    repo.record_long_scan(c1.id)

    fetched = repo.get_candidate_by_id(c1.id)
    assert fetched is not None
    assert fetched.quick_scanned_at is not None
    assert fetched.long_scanned_at is not None

    # Mark c2 missing
    count = repo.mark_missing([c2.id])
    assert count == 1
    c2_fetched = repo.get_candidate_by_id(c2.id)
    assert c2_fetched is not None
    assert c2_fetched.status == ScanCandidateStatus.MISSING


def test_match_crud_and_cascade_delete(db_with_v3: DatabaseManager, tmp_path: Path) -> None:
    """Verify adding matches, querying by candidate, and cascade deletion."""
    repo = CandidateRepository(db_with_v3)
    p = tmp_path / "song.mp3"
    candidate = repo.upsert_candidate(p, "song.mp3", "song.mp3", 1000)

    # Add matches
    m1 = repo.add_match(
        candidate_id=candidate.id,
        matched_track="Reference Track A",
        matched_database="collection_vol1.pklz",
        aligned_hashes=18,
        raw_hashes=50,
        offset_seconds=12.5,
        confidence=0.92,
    )
    m2 = repo.add_match(
        candidate_id=candidate.id,
        matched_track="Reference Track B",
        matched_database="collection_vol2.pklz",
        aligned_hashes=6,
        raw_hashes=25,
        offset_seconds=3.0,
        confidence=0.55,
    )

    matches = repo.get_matches_for_candidate(candidate.id)
    assert len(matches) == 2
    # Ordered by aligned_hashes descending
    assert matches[0].aligned_hashes == 18
    assert matches[1].aligned_hashes == 6

    # Cascade delete on candidate deletion
    deleted = repo.delete_candidate(candidate.id)
    assert deleted is True
    assert repo.get_candidate_by_id(candidate.id) is None
    assert len(repo.get_matches_for_candidate(candidate.id)) == 0


def test_clear_matches_for_candidate(db_with_v3: DatabaseManager, tmp_path: Path) -> None:
    """Verify clear_matches_for_candidate purges previous match history."""
    repo = CandidateRepository(db_with_v3)
    p = tmp_path / "song.mp3"
    candidate = repo.upsert_candidate(p, "song.mp3", "song.mp3", 1000)

    repo.add_match(
        candidate_id=candidate.id,
        matched_track="Old Match",
        matched_database="db.pklz",
        aligned_hashes=15,
    )
    assert len(repo.get_matches_for_candidate(candidate.id)) == 1

    cleared = repo.clear_matches_for_candidate(candidate.id)
    assert cleared == 1
    assert len(repo.get_matches_for_candidate(candidate.id)) == 0


def test_delete_candidates_batch_and_missing(db_with_v3: DatabaseManager, tmp_path: Path) -> None:
    """Verify batch deletion and missing candidates deletion with cascade to scan_matches."""
    repo = CandidateRepository(db_with_v3)
    c1 = repo.upsert_candidate(tmp_path / "1.mp3", "1.mp3", "1.mp3", 100)
    c2 = repo.upsert_candidate(tmp_path / "2.mp3", "2.mp3", "2.mp3", 200)
    c3 = repo.upsert_candidate(tmp_path / "3.mp3", "3.mp3", "3.mp3", 300)

    # Attach match to c2
    repo.add_match(candidate_id=c2.id, matched_track="Ref", matched_database="db.pklz")

    # Mark c2 and c3 missing
    repo.mark_missing([c2.id, c3.id])

    # Delete missing candidates
    deleted_missing = repo.delete_missing_candidates()
    assert deleted_missing == 2
    assert repo.get_candidate_by_id(c2.id) is None
    assert repo.get_candidate_by_id(c3.id) is None
    assert len(repo.get_matches_for_candidate(c2.id)) == 0
    assert repo.get_candidate_by_id(c1.id) is not None

    # Delete batch
    deleted_batch = repo.delete_candidates([c1.id])
    assert deleted_batch == 1
    assert repo.get_candidate_by_id(c1.id) is None


def test_get_match_counts_by_candidate_groups_counts(
    db_with_v3: DatabaseManager, tmp_path: Path
) -> None:
    """Verify get_match_counts_by_candidate aggregates match counts via GROUP BY."""
    repo = CandidateRepository(db_with_v3)
    assert repo.get_match_counts_by_candidate() == {}

    c1 = repo.upsert_candidate(tmp_path / "a.mp3", "a.mp3", "a.mp3", 100)
    c2 = repo.upsert_candidate(tmp_path / "b.mp3", "b.mp3", "b.mp3", 200)
    repo.upsert_candidate(tmp_path / "c.mp3", "c.mp3", "c.mp3", 300)

    repo.add_match(candidate_id=c1.id, matched_track="T1", matched_database="db1.pklz")
    repo.add_match(candidate_id=c1.id, matched_track="T2", matched_database="db2.pklz")
    repo.add_match(candidate_id=c2.id, matched_track="T3", matched_database="db1.pklz")

    counts = repo.get_match_counts_by_candidate()
    assert counts == {c1.id: 2, c2.id: 1}


def test_apply_reconciliation_batch_commits_all_changes_atomically(
    db_with_v3: DatabaseManager, tmp_path: Path
) -> None:
    """Verify apply_reconciliation_batch performs upserts, restores, missing marks, and deletes in one transaction."""
    repo = CandidateRepository(db_with_v3)
    existing_missing = repo.upsert_candidate(
        tmp_path / "restored.mp3", "restored.mp3", "restored.mp3", 100
    )
    repo.mark_missing([existing_missing.id])
    to_mark_missing = repo.upsert_candidate(
        tmp_path / "gone.mp3", "gone.mp3", "gone.mp3", 200
    )
    to_delete = repo.upsert_candidate(
        tmp_path / "prune.mp3", "prune.mp3", "prune.mp3", 300
    )

    new_path = tmp_path / "brand_new.mp3"
    upserts = [
        CandidateUpsertSpec(
            file_path=new_path,
            file_name="brand_new.mp3",
            relative_path="brand_new.mp3",
            file_size_bytes=512,
            duration_seconds=95.0,
            status=ScanCandidateStatus.PENDING,
        )
    ]

    with patch.object(
        db_with_v3, "transaction", wraps=db_with_v3.transaction
    ) as tx_spy:
        result = repo.apply_reconciliation_batch(
            upserts=upserts,
            restore_ids=[existing_missing.id],
            mark_missing_ids=[to_mark_missing.id],
            delete_ids=[to_delete.id],
        )

    assert tx_spy.call_count == 1
    assert result.missing_marked == 1
    assert result.pruned == 1
    assert result.total_candidates == 3

    inserted = repo.get_candidate_by_path(new_path)
    assert inserted is not None
    assert inserted.duration_seconds == 95.0

    restored = repo.get_candidate_by_id(existing_missing.id)
    assert restored is not None
    assert restored.status == ScanCandidateStatus.PENDING

    marked = repo.get_candidate_by_id(to_mark_missing.id)
    assert marked is not None
    assert marked.status == ScanCandidateStatus.MISSING

    assert repo.get_candidate_by_id(to_delete.id) is None


def test_apply_reconciliation_batch_rolls_back_on_error(
    db_with_v3: DatabaseManager, tmp_path: Path
) -> None:
    """Verify SQLite error mid-batch rolls back earlier upserts in the same transaction."""
    repo = CandidateRepository(db_with_v3)
    target = repo.upsert_candidate(tmp_path / "existing.mp3", "existing.mp3", "existing.mp3", 100)

    # Install a trigger that aborts when status transitions to 'missing'
    db_with_v3.execute(
        """
        CREATE TRIGGER fail_on_missing
        BEFORE UPDATE OF status ON scan_candidates
        WHEN NEW.status = 'missing'
        BEGIN
            SELECT RAISE(ABORT, 'simulated failure');
        END;
        """
    )

    new_path = tmp_path / "should_rollback.mp3"
    with pytest.raises(DatabaseError):
        repo.apply_reconciliation_batch(
            upserts=[
                CandidateUpsertSpec(
                    file_path=new_path,
                    file_name="should_rollback.mp3",
                    relative_path="should_rollback.mp3",
                    file_size_bytes=999,
                    duration_seconds=12.0,
                )
            ],
            mark_missing_ids=[target.id],
        )

    # Upsert must have been rolled back atomically
    assert repo.get_candidate_by_path(new_path) is None
    still_pending = repo.get_candidate_by_id(target.id)
    assert still_pending is not None
    assert still_pending.status == ScanCandidateStatus.PENDING


def test_delete_scanned_and_all_candidates_cascade_matches(
    db_with_v3: DatabaseManager, tmp_path: Path
) -> None:
    """Verify delete_scanned_candidates and delete_all_candidates remove metadata and cascade matches."""
    repo = CandidateRepository(db_with_v3)
    pending = repo.upsert_candidate(tmp_path / "pending.mp3", "pending.mp3", "pending.mp3", 100)
    scanned = repo.upsert_candidate(tmp_path / "scanned.mp3", "scanned.mp3", "scanned.mp3", 200)
    missing = repo.upsert_candidate(tmp_path / "missing.mp3", "missing.mp3", "missing.mp3", 300)

    repo.record_quick_scan(scanned.id)
    repo.mark_missing([missing.id])
    repo.add_match(candidate_id=scanned.id, matched_track="Hit A", matched_database="db.pklz")
    repo.add_match(candidate_id=pending.id, matched_track="Hit B", matched_database="db.pklz")

    removed_scanned = repo.delete_scanned_candidates()
    assert removed_scanned == 1
    assert repo.get_candidate_by_id(scanned.id) is None
    assert repo.get_matches_for_candidate(scanned.id) == []
    assert repo.get_candidate_by_id(pending.id) is not None
    assert repo.get_candidate_by_id(missing.id) is not None

    removed_all = repo.delete_all_candidates()
    assert removed_all == 2
    assert repo.list_candidates() == []
    assert repo.get_matches_for_candidate(pending.id) == []


def test_reingesting_missing_scanned_candidate_preserves_scanned_status(
    db_with_v3: DatabaseManager, tmp_path: Path
) -> None:
    """Verify ON CONFLICT restores SCANNED when quick or long scan timestamps exist."""
    repo = CandidateRepository(db_with_v3)
    quick_path = tmp_path / "quick.mp3"
    long_path = tmp_path / "long.mp3"
    never_path = tmp_path / "never.mp3"

    c_quick = repo.upsert_candidate(quick_path, "quick.mp3", "quick.mp3", 100)
    c_long = repo.upsert_candidate(long_path, "long.mp3", "long.mp3", 200)
    c_never = repo.upsert_candidate(never_path, "never.mp3", "never.mp3", 300)

    repo.record_quick_scan(c_quick.id)
    repo.record_long_scan(c_long.id)
    repo.mark_missing([c_quick.id, c_long.id, c_never.id])

    # Re-ingest quick via single upsert_candidate
    restored_quick = repo.upsert_candidate(
        quick_path, "quick.mp3", "quick.mp3", 100, status=ScanCandidateStatus.PENDING
    )
    assert restored_quick.status == ScanCandidateStatus.SCANNED

    # Re-ingest long & never via apply_reconciliation_batch
    repo.apply_reconciliation_batch(
        upserts=[
            CandidateUpsertSpec(
                file_path=long_path,
                file_name="long.mp3",
                relative_path="long.mp3",
                file_size_bytes=200,
                status=ScanCandidateStatus.PENDING,
            ),
            CandidateUpsertSpec(
                file_path=never_path,
                file_name="never.mp3",
                relative_path="never.mp3",
                file_size_bytes=300,
                status=ScanCandidateStatus.PENDING,
            ),
        ]
    )

    fetched_long = repo.get_candidate_by_id(c_long.id)
    fetched_never = repo.get_candidate_by_id(c_never.id)
    assert fetched_long is not None and fetched_long.status == ScanCandidateStatus.SCANNED
    assert fetched_never is not None and fetched_never.status == ScanCandidateStatus.PENDING


def test_apply_reconciliation_batch_restores_scanned_ids(
    db_with_v3: DatabaseManager, tmp_path: Path
) -> None:
    """Verify apply_reconciliation_batch supports restore_scanned_ids alongside restore_ids."""
    repo = CandidateRepository(db_with_v3)
    c_pending = repo.upsert_candidate(tmp_path / "p.mp3", "p.mp3", "p.mp3", 100)
    c_scanned = repo.upsert_candidate(tmp_path / "s.mp3", "s.mp3", "s.mp3", 200)
    repo.record_quick_scan(c_scanned.id)
    repo.mark_missing([c_pending.id, c_scanned.id])

    repo.apply_reconciliation_batch(
        restore_ids=[c_pending.id],
        restore_scanned_ids=[c_scanned.id],
    )

    p_after = repo.get_candidate_by_id(c_pending.id)
    s_after = repo.get_candidate_by_id(c_scanned.id)
    assert p_after is not None and p_after.status == ScanCandidateStatus.PENDING
    assert s_after is not None and s_after.status == ScanCandidateStatus.SCANNED


def test_in_clause_operations_chunk_over_500_ids(
    db_with_v3: DatabaseManager, tmp_path: Path
) -> None:
    """Verify mark_missing, delete_candidates, and apply_reconciliation_batch chunk IN clauses to <=500."""
    db_with_v3.connect().setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 500)
    repo = CandidateRepository(db_with_v3)
    total = 1050
    specs = [
        CandidateUpsertSpec(
            file_path=tmp_path / f"track_{i:04d}.mp3",
            file_name=f"track_{i:04d}.mp3",
            relative_path=f"track_{i:04d}.mp3",
            file_size_bytes=100 + i,
        )
        for i in range(total)
    ]
    repo.apply_reconciliation_batch(upserts=specs)
    all_ids = [cand.id for cand in repo.list_candidates()]
    assert len(all_ids) == total

    marked = repo.mark_missing(all_ids)
    assert marked == total
    assert len(repo.list_candidates(status=ScanCandidateStatus.MISSING)) == total

    batch_result = repo.apply_reconciliation_batch(
        restore_ids=all_ids[:525],
        mark_missing_ids=all_ids[525:],
        delete_ids=all_ids[:525],
    )
    assert batch_result.pruned == 525
    assert batch_result.missing_marked == 525
    assert batch_result.total_candidates == 525

    deleted_rest = repo.delete_candidates(all_ids[525:])
    assert deleted_rest == 525
    assert repo.list_candidates() == []
