"""Unit tests for CandidateReconciler explicit ingestion and verification."""
from __future__ import annotations

import os
from pathlib import Path
import threading
from unittest.mock import MagicMock, patch
import pytest

from src.core.config.constants import MEMORY_DB_TARGET
from src.core.config.models import ScanCandidateStatus
from src.core.database.candidate_repository import CandidateRepository
from src.core.database.connection import DatabaseManager
from src.core.database.migrations import ALL_MIGRATIONS, MigrationManager
from src.core.matcher.candidate_reconciler import (
    CandidateIngestionResult,
    CandidateReconciler,
    CandidateReconcilerCancelledError,
    CandidateVerificationResult,
)


@pytest.fixture
def memory_db() -> DatabaseManager:
    """Fixture providing initialized database with all schema migrations."""
    db = DatabaseManager(MEMORY_DB_TARGET)
    manager = MigrationManager(db, migrations=ALL_MIGRATIONS)
    manager.apply_all()
    return db


def test_legacy_reconcile_directory_is_removed(memory_db: DatabaseManager) -> None:
    """Verify legacy directory-bound reconcile_directory API has been retired."""
    reconciler = CandidateReconciler(candidate_repo=CandidateRepository(memory_db))
    assert not hasattr(reconciler, "reconcile_directory")


def test_ingest_paths_mixed_files_and_folders_deduplicates_and_prunes_hidden(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify ingest_paths handles arbitrary files, nested folders, .mp4/.webm parity, deduplication, and hidden dirs."""
    repo = CandidateRepository(memory_db)
    reconciler = CandidateReconciler(candidate_repo=repo)

    standalone = tmp_path / "loose_clip.mp3"
    standalone.write_bytes(b"MP3_DATA")

    folder = tmp_path / "tapes"
    nested = folder / "side_b"
    hidden_staging = folder / ".staging_task_1_channel"
    hidden_cache = nested / ".cache"
    nested.mkdir(parents=True)
    hidden_staging.mkdir(parents=True)
    hidden_cache.mkdir(parents=True)

    f_wav = folder / "clip.wav"
    f_mp4 = folder / "video_audio.MP4"
    f_webm = nested / "stream.webm"
    f_txt = folder / "readme.txt"
    f_staged = hidden_staging / "temp.m4a"
    f_hidden = hidden_cache / "ignored.mp3"

    for f in (f_wav, f_mp4, f_webm, f_txt, f_staged, f_hidden):
        f.write_bytes(b"DATA")

    # Pass standalone file twice and folder once (also pass f_wav directly to test deduplication)
    result = reconciler.ingest_paths([standalone, standalone, folder, f_wav])

    assert isinstance(result, CandidateIngestionResult)
    assert result.discovered_files == 4
    assert result.new_candidates == 4
    assert result.total_candidates == 4
    assert result.failed_paths == ()

    by_name = {c.file_name: c for c in repo.list_candidates()}
    assert set(by_name.keys()) == {
        "loose_clip.mp3",
        "clip.wav",
        "video_audio.MP4",
        "stream.webm",
    }
    assert by_name["loose_clip.mp3"].relative_path == "loose_clip.mp3"
    assert by_name["stream.webm"].relative_path == "tapes/side_b/stream.webm"


def test_ingest_paths_reports_nonexistent_and_unreadable_without_aborting_valid(
    memory_db: DatabaseManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify nonexistent paths and os.walk onerror unreadable directories are reported without aborting."""
    repo = CandidateRepository(memory_db)
    reconciler = CandidateReconciler(candidate_repo=repo)

    valid_dir = tmp_path / "valid"
    valid_dir.mkdir()
    valid_file = valid_dir / "good.mp3"
    valid_file.write_bytes(b"AUDIO")
    missing_path = tmp_path / "ghost_path.mp3"
    unreadable_sub = valid_dir / "locked"

    real_walk = os.walk

    def walk_with_permission_error(top, *, followlinks=False, onerror=None):
        assert followlinks is False
        if onerror is not None:
            err = PermissionError(13, "Permission denied", str(unreadable_sub))
            onerror(err)
        yield from real_walk(top, followlinks=followlinks, onerror=onerror)

    monkeypatch.setattr(os, "walk", walk_with_permission_error)

    result = reconciler.ingest_paths([missing_path, valid_dir])

    assert result.discovered_files == 1
    assert result.new_candidates == 1
    assert missing_path in result.failed_paths
    assert unreadable_sub in result.failed_paths
    assert repo.get_candidate_by_path(valid_file) is not None


def test_ingest_paths_handles_external_symlink_and_filesystem_root_relative_path(
    memory_db: DatabaseManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify logical relative_path works for symlinks pointing outside dropped folders and root drops."""
    repo = CandidateRepository(memory_db)
    reconciler = CandidateReconciler(candidate_repo=repo)

    external_dir = tmp_path / "external"
    external_dir.mkdir()
    target_audio = external_dir / "outside.flac"
    target_audio.write_bytes(b"FLAC")

    dropped_dir = tmp_path / "drop_root"
    sub = dropped_dir / "links"
    sub.mkdir(parents=True)
    symlink_file = sub / "linked.flac"
    symlink_file.symlink_to(target_audio)

    result = reconciler.ingest_paths([dropped_dir])
    assert result.discovered_files == 1
    cand = repo.get_candidate_by_path(target_audio)
    assert cand is not None
    assert cand.relative_path == "drop_root/links/linked.flac"

    # Simulate a filesystem-root drop where Path.name == "" (e.g. "/" or "C:\\")
    root_audio = tmp_path / "root_song.wav"
    root_audio.write_bytes(b"WAV")
    fake_root = Path("/")

    def fake_walk(top, *, followlinks=False, onerror=None):
        yield (str(fake_root), [], ["root_song.wav"])

    real_resolve = Path.resolve

    def fake_resolve(self: Path, strict: bool = False) -> Path:
        if self == fake_root / "root_song.wav":
            return real_resolve(root_audio, strict=strict)
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(os, "walk", fake_walk)
    monkeypatch.setattr(Path, "resolve", fake_resolve)

    root_result = reconciler.ingest_paths([fake_root])
    assert root_result.discovered_files == 1
    root_cand = repo.get_candidate_by_path(root_audio)
    assert root_cand is not None
    assert root_cand.relative_path == "root_song.wav"


def test_ingest_paths_probes_durations_in_parallel_and_batches_atomically(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify single-query preload, parallel duration probing, and single atomic batch upsert."""
    repo = CandidateRepository(memory_db)
    mock_splitter = MagicMock()
    mock_splitter.probe_durations_parallel.side_effect = (
        lambda files, **kwargs: {f: 180.0 for f in files}
    )
    reconciler = CandidateReconciler(candidate_repo=repo, splitter=mock_splitter)

    folder = tmp_path / "batch"
    folder.mkdir()
    for name in ("a.mp3", "b.mp3", "c.mp3"):
        (folder / name).write_bytes(b"AUDIO_BYTES")

    with (
        patch.object(repo, "list_candidates", wraps=repo.list_candidates) as list_spy,
        patch.object(
            repo, "get_candidate_by_path", wraps=repo.get_candidate_by_path
        ) as get_by_path_spy,
        patch.object(
            repo,
            "apply_reconciliation_batch",
            wraps=repo.apply_reconciliation_batch,
        ) as batch_spy,
    ):
        res1 = reconciler.ingest_paths([folder], probe_durations=True)

    assert res1.discovered_files == 3
    assert res1.new_candidates == 3
    assert res1.total_candidates == 3
    assert list_spy.call_count == 1
    assert get_by_path_spy.call_count == 0
    assert batch_spy.call_count == 1
    mock_splitter.probe_durations_parallel.assert_called_once()
    assert len(mock_splitter.probe_durations_parallel.call_args[0][0]) == 3

    # Re-ingesting with durations already cached should not re-probe
    mock_splitter.probe_durations_parallel.reset_mock()
    res2 = reconciler.ingest_paths([folder], probe_durations=True)
    assert res2.new_candidates == 0
    assert res2.updated_candidates == 0
    mock_splitter.probe_durations_parallel.assert_not_called()


def test_ingest_paths_reingesting_missing_scanned_candidate_preserves_scanned(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify re-ingesting a MISSING previously scanned candidate restores SCANNED."""
    repo = CandidateRepository(memory_db)
    reconciler = CandidateReconciler(candidate_repo=repo)

    audio = tmp_path / "returned.mp3"
    audio.write_bytes(b"DATA")
    reconciler.ingest_paths([audio])

    cand = repo.get_candidate_by_path(audio)
    assert cand is not None
    repo.record_quick_scan(cand.id)
    repo.mark_missing([cand.id])

    reconciler.ingest_paths([audio])
    restored = repo.get_candidate_by_path(audio)
    assert restored is not None
    assert restored.status == ScanCandidateStatus.SCANNED


def test_verify_existing_candidates_marks_missing_and_restores_status(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify verify_existing_candidates marks vanished files MISSING and restores SCANNED vs PENDING."""
    repo = CandidateRepository(memory_db)
    reconciler = CandidateReconciler(candidate_repo=repo)

    scanned_file = tmp_path / "scanned.mp3"
    pending_file = tmp_path / "pending.mp3"
    scanned_file.write_bytes(b"S")
    pending_file.write_bytes(b"P")

    reconciler.ingest_paths([scanned_file, pending_file])
    c_scanned = repo.get_candidate_by_path(scanned_file)
    c_pending = repo.get_candidate_by_path(pending_file)
    assert c_scanned is not None and c_pending is not None
    repo.record_quick_scan(c_scanned.id)

    # Remove both files from disk
    scanned_file.unlink()
    pending_file.unlink()

    res_missing = reconciler.verify_existing_candidates()
    assert isinstance(res_missing, CandidateVerificationResult)
    assert res_missing.checked_candidates == 2
    assert res_missing.missing_candidates == 2
    assert res_missing.restored_candidates == 0
    assert repo.get_candidate_by_id(c_scanned.id).status == ScanCandidateStatus.MISSING
    assert repo.get_candidate_by_id(c_pending.id).status == ScanCandidateStatus.MISSING

    # Restore both files to disk
    scanned_file.write_bytes(b"S")
    pending_file.write_bytes(b"P")

    res_restored = reconciler.verify_existing_candidates()
    assert res_restored.checked_candidates == 2
    assert res_restored.missing_candidates == 0
    assert res_restored.restored_candidates == 2
    assert repo.get_candidate_by_id(c_scanned.id).status == ScanCandidateStatus.SCANNED
    assert repo.get_candidate_by_id(c_pending.id).status == ScanCandidateStatus.PENDING


def test_ingest_and_verify_respect_cancellation(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify cancel_event raises CandidateReconcilerCancelledError for both operations."""
    repo = CandidateRepository(memory_db)
    reconciler = CandidateReconciler(candidate_repo=repo)

    audio = tmp_path / "cancel.mp3"
    audio.write_bytes(b"DATA")

    cancel_event = threading.Event()
    cancel_event.set()

    with pytest.raises(CandidateReconcilerCancelledError):
        reconciler.ingest_paths([audio], cancel_event=cancel_event)

    repo.upsert_candidate(audio, "cancel.mp3", "cancel.mp3", 4)
    with pytest.raises(CandidateReconcilerCancelledError):
        reconciler.verify_existing_candidates(cancel_event=cancel_event)
