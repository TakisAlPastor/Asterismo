"""Unit tests for CatalogService."""
from __future__ import annotations

from pathlib import Path
import threading
from unittest.mock import MagicMock
import pytest

from src.core.config.constants import MEMORY_DB_TARGET
from src.core.database.catalog_repository import CatalogRepository
from src.core.database.connection import DatabaseManager
from src.core.database.migrations import ALL_MIGRATIONS, MigrationManager
from src.core.fingerprinter.builder import FingerprintBuilderService, PklzInspectionStats
from src.core.fingerprinter.catalog_service import (
    CatalogService,
    CatalogServiceCancelledError,
    CatalogServiceError,
    extract_prefix_and_batch,
)


@pytest.fixture
def memory_db() -> DatabaseManager:
    """Fixture providing initialized database with all schema migrations."""
    db = DatabaseManager(MEMORY_DB_TARGET)
    manager = MigrationManager(db, migrations=ALL_MIGRATIONS)
    manager.apply_all()
    return db


def test_extract_prefix_and_batch() -> None:
    """Verify prefix label and batch index derivation across multiple naming styles."""
    root = Path("/media/databases")
    p1 = root / "ChannelA" / "Music.part3.pklz"
    prefix, batch = extract_prefix_and_batch(p1, root)
    assert prefix == "ChannelA/Music"
    assert batch == 3

    p2 = root / "SingleDB.pklz"
    prefix2, batch2 = extract_prefix_and_batch(p2, root)
    assert prefix2 == "SingleDB"
    assert batch2 == 1

    # Standard audfprint builder hyphen format: <prefix>-<batch>.pklz
    p3 = root / "playlist_rock-1.pklz"
    prefix3, batch3 = extract_prefix_and_batch(p3, root)
    assert prefix3 == "playlist_rock"
    assert batch3 == 1

    # Disambiguated collision format: <prefix>-<batch>_<counter>.pklz
    p4 = root / "playlist_rock-1_2.pklz"
    prefix4, batch4 = extract_prefix_and_batch(p4, root)
    assert prefix4 == "playlist_rock"
    assert batch4 == 1

    # Underscore batch format: <prefix>_<batch>.pklz
    p5 = root / "pop_mix_2.pklz"
    prefix5, batch5 = extract_prefix_and_batch(p5, root)
    assert prefix5 == "pop_mix"
    assert batch5 == 2


def test_catalog_service_reconciliation_and_summary(memory_db: DatabaseManager, tmp_path: Path) -> None:
    """Verify directory reconciliation, metadata upsert into SQLite, and summary computation."""
    repo = CatalogRepository(memory_db)
    mock_builder = MagicMock(spec=FingerprintBuilderService)

    db_dir = tmp_path / "databases"
    db_dir.mkdir()
    db1 = db_dir / "db1.pklz"
    db2 = db_dir / "db2.pklz"
    db1.write_bytes(b"PKLZ1")
    db2.write_bytes(b"PKLZ2")

    mock_builder.inspect_pklz.side_effect = [
        PklzInspectionStats(
            file_path=db1.resolve(),
            track_count=10,
            total_hashes=500,
            stored_hashes=500,
            dropped_hashes=0,
            dropped_percent=0.0,
            sample_rate=11025,
            hashbits=20,
            bucketsize=100,
            maxtime=16384,
            file_size_bytes=len(b"PKLZ1"),
            sha256_hash="hash1",
        ),
        PklzInspectionStats(
            file_path=db2.resolve(),
            track_count=20,
            total_hashes=1200,
            stored_hashes=1200,
            dropped_hashes=0,
            dropped_percent=0.0,
            sample_rate=11025,
            hashbits=20,
            bucketsize=100,
            maxtime=16384,
            file_size_bytes=len(b"PKLZ2"),
            sha256_hash="hash2",
        ),
    ]

    service = CatalogService(catalog_repo=repo, builder=mock_builder)

    progress_events = []

    def on_progress(cur: int, tot: int, name: str) -> None:
        progress_events.append((cur, tot, name))

    res = service.reconcile_directory(db_dir, progress_callback=on_progress)

    assert res.discovered_files == 2
    assert res.new_or_updated == 2
    assert res.total_tracks == 30
    assert res.total_hashes == 1700
    assert len(progress_events) == 2

    summary = service.get_catalog_summary()
    assert summary["total_databases"] == 2
    assert summary["total_tracks"] == 30
    assert summary["total_hashes"] == 1700

    # Test fast path: re-running reconciliation without force_reindex skips inspect_pklz
    mock_builder.inspect_pklz.reset_mock()
    res2 = service.reconcile_directory(db_dir)
    assert res2.discovered_files == 2
    assert res2.new_or_updated == 0
    mock_builder.inspect_pklz.assert_not_called()


def test_catalog_service_prune_missing(memory_db: DatabaseManager, tmp_path: Path) -> None:
    """Verify obsolete database entries are pruned during reconciliation."""
    repo = CatalogRepository(memory_db)
    mock_builder = MagicMock(spec=FingerprintBuilderService)
    service = CatalogService(catalog_repo=repo, builder=mock_builder)

    db_dir = tmp_path / "databases"
    db_dir.mkdir()
    f1 = db_dir / "valid.pklz"
    f2 = db_dir / "deleted.pklz"
    f1.write_bytes(b"DATA")

    # Manually register f1 and f2 in repo
    repo.upsert_entry(f1.resolve(), "valid", track_count=5, file_size_bytes=4)
    repo.upsert_entry(f2.resolve(), "deleted",
                      track_count=10, file_size_bytes=4)

    assert len(repo.list_entries()) == 2

    # Reconcile db_dir (f2 does not exist on disk)
    res = service.reconcile_directory(db_dir, prune_missing=True)
    assert res.pruned_entries == 1
    assert len(repo.list_entries()) == 1
    assert repo.get_by_path(f1.resolve()) is not None
    assert repo.get_by_path(f2.resolve()) is None


def test_catalog_service_cancellation(memory_db: DatabaseManager, tmp_path: Path) -> None:
    """Verify reconciliation honours cancellation signal."""
    repo = CatalogRepository(memory_db)
    service = CatalogService(catalog_repo=repo)

    db_dir = tmp_path / "databases"
    db_dir.mkdir()
    (db_dir / "test.pklz").write_bytes(b"DATA")

    cancel_event = threading.Event()
    cancel_event.set()

    with pytest.raises(CatalogServiceCancelledError):
        service.reconcile_directory(db_dir, cancel_event=cancel_event)


def test_catalog_service_missing_dir_raises(memory_db: DatabaseManager, tmp_path: Path) -> None:
    """Verify non-existent directory raises CatalogServiceError."""
    repo = CatalogRepository(memory_db)
    service = CatalogService(catalog_repo=repo)

    with pytest.raises(CatalogServiceError, match="Directory not found"):
        service.reconcile_directory(tmp_path / "non_existent")


def test_catalog_service_global_orphan_pruning(memory_db: DatabaseManager, tmp_path: Path) -> None:
    """Verify missing physical files are pruned globally, even when located outside the reconciled folder."""
    repo = CatalogRepository(memory_db)
    service = CatalogService(catalog_repo=repo)

    folder_a = tmp_path / "folder_a"
    folder_b = tmp_path / "folder_b"
    folder_a.mkdir()
    folder_b.mkdir()

    # File 1 exists in folder A
    file1 = folder_a / "existing.pklz"
    file1.write_bytes(b"DATA1")
    repo.upsert_entry(file_path=file1, prefix_label="existing", track_count=5)

    # File 2 is an orphan in folder B (does not exist physically)
    orphan_file2 = folder_b / "ghost.pklz"
    repo.upsert_entry(file_path=orphan_file2,
                      prefix_label="ghost", track_count=3)

    assert len(repo.list_entries()) == 2

    # Reconciling folder A with global_prune=True should purge orphan_file2
    result = service.reconcile_directory(folder_a, prune_missing=True)
    assert result.pruned_entries == 1

    remaining = repo.list_entries()
    assert len(remaining) == 1
    assert remaining[0].file_path == file1.resolve()


def test_catalog_repository_delete_by_paths(memory_db: DatabaseManager, tmp_path: Path) -> None:
    """Verify batch deletion in CatalogRepository."""
    repo = CatalogRepository(memory_db)
    p1 = tmp_path / "f1.pklz"
    p2 = tmp_path / "f2.pklz"
    p3 = tmp_path / "f3.pklz"

    repo.upsert_entry(file_path=p1, prefix_label="f1")
    repo.upsert_entry(file_path=p2, prefix_label="f2")
    repo.upsert_entry(file_path=p3, prefix_label="f3")
    assert len(repo.list_entries()) == 3

    deleted = repo.delete_by_paths([p1, p3])
    assert deleted == 2
    remaining = repo.list_entries()
    assert len(remaining) == 1
    assert remaining[0].file_path == p2.resolve()


def test_catalog_service_track_names_cache_hit_skips_disk_unpickle(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Cached track names with matching file size are served from SQLite without loading HashTable."""
    from unittest.mock import patch
    from src.core.fingerprinter.builder import ensure_audfprint_importable

    ensure_audfprint_importable()
    import hash_table as bare_hash_table  # type: ignore[import-not-found]

    repo = CatalogRepository(memory_db)
    db_file = tmp_path / "cached_db.pklz"
    db_file.write_bytes(b"CACHED_CONTENT")

    entry = repo.upsert_entry(
        file_path=db_file,
        prefix_label="cached_db",
        track_count=2,
        total_hashes=100,
        file_size_bytes=db_file.stat().st_size,
        sha256_hash="sha_cached",
    )
    repo.upsert_track_cache(entry.id, ["Track One.mp3", "Track Two.mp3"])

    service = CatalogService(catalog_repo=repo)

    with patch.object(
        bare_hash_table,
        "HashTable",
        side_effect=AssertionError("HashTable must not be opened on cache hit"),
    ):
        assert service.get_cached_database_track_names(db_file) == [
            "Track One.mp3",
            "Track Two.mp3",
        ]
        assert service.get_database_track_names(db_file) == [
            "Track One.mp3",
            "Track Two.mp3",
        ]


def test_catalog_service_track_names_cache_miss_loads_from_disk_and_backfills(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Uncached or size-changed .pklz falls back to disk HashTable and backfills pklz_track_cache."""
    from unittest.mock import patch
    from src.core.fingerprinter.builder import ensure_audfprint_importable

    ensure_audfprint_importable()
    import hash_table as bare_hash_table  # type: ignore[import-not-found]

    repo = CatalogRepository(memory_db)
    db_file = tmp_path / "uncached_db.pklz"
    ht = bare_hash_table.HashTable(hashbits=6, depth=4, maxtime=1024)
    ht.store("Song Alpha.wav", [(10, 12), (20, 30)])
    ht.store("Song Beta.wav", [(5, 15)])
    ht.save(str(db_file))

    # Catalog entry exists (e.g. upgraded from V3) without track cache row
    repo.upsert_entry(
        file_path=db_file,
        prefix_label="uncached_db",
        track_count=2,
        total_hashes=3,
        file_size_bytes=db_file.stat().st_size,
        sha256_hash="sha_uncached",
    )

    service = CatalogService(catalog_repo=repo)
    assert service.get_cached_database_track_names(db_file) is None

    # First call loads from disk and backfills SQLite cache
    names = service.get_database_track_names(db_file)
    assert names == ["Song Alpha.wav", "Song Beta.wav"]
    assert repo.get_track_cache(db_file) == (
        db_file.stat().st_size,
        ["Song Alpha.wav", "Song Beta.wav"],
    )

    # Second call hits SQLite cache without opening HashTable
    with patch.object(
        bare_hash_table,
        "HashTable",
        side_effect=AssertionError("HashTable must not be opened after backfill"),
    ):
        assert service.get_database_track_names(db_file) == [
            "Song Alpha.wav",
            "Song Beta.wav",
        ]


def test_reconcile_and_register_in_catalog_populate_track_cache(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Both CatalogService.reconcile_directory() and FingerprintBuilderService.register_in_catalog() populate pklz_track_cache."""
    from src.core.process.binary_locator import BinaryLocator
    from src.core.process.runner import SilentProcessRunner

    repo = CatalogRepository(memory_db)
    db_dir = tmp_path / "databases"
    db_dir.mkdir()
    db1 = db_dir / "reconciled-1.pklz"
    db1.write_bytes(b"PKLZ_REC")

    mock_builder = MagicMock(spec=FingerprintBuilderService)
    mock_builder.inspect_pklz.return_value = PklzInspectionStats(
        file_path=db1.resolve(),
        track_count=2,
        total_hashes=50,
        stored_hashes=50,
        dropped_hashes=0,
        dropped_percent=0.0,
        sample_rate=11025,
        hashbits=20,
        bucketsize=100,
        maxtime=16384,
        file_size_bytes=db1.stat().st_size,
        sha256_hash="hash_rec",
        track_names=("Rec Track 1.mp3", "Rec Track 2.mp3"),
    )

    service = CatalogService(catalog_repo=repo, builder=mock_builder)
    service.reconcile_directory(db_dir)
    assert repo.get_track_cache(db1) == (
        db1.stat().st_size,
        ["Rec Track 1.mp3", "Rec Track 2.mp3"],
    )

    # Also test FingerprintBuilderService.register_in_catalog()
    db2 = db_dir / "built-1.pklz"
    db2.write_bytes(b"PKLZ_BUILT")
    real_builder = FingerprintBuilderService(
        runner=SilentProcessRunner(),
        locator=BinaryLocator(),
        catalog_repo=repo,
    )
    built_stats = PklzInspectionStats(
        file_path=db2.resolve(),
        track_count=2,
        total_hashes=80,
        stored_hashes=80,
        dropped_hashes=0,
        dropped_percent=0.0,
        sample_rate=11025,
        hashbits=20,
        bucketsize=100,
        maxtime=16384,
        file_size_bytes=db2.stat().st_size,
        sha256_hash="hash_built",
        track_names=("Built 1.flac", "Built 2.flac"),
    )
    real_builder.register_in_catalog(built_stats, prefix_label="built", batch_index=1)
    assert repo.get_track_cache(db2) == (
        db2.stat().st_size,
        ["Built 1.flac", "Built 2.flac"],
    )
