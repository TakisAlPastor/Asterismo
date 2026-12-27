"""Unit tests for CatalogService."""
from __future__ import annotations

from pathlib import Path
import threading
from unittest.mock import MagicMock
import pytest

from src.core.config.models import LibrarySourceType, LibrarySyncResult, PklzCatalogEntry
from src.core.database.catalog_repository import CatalogRepository
from src.core.database.connection import DatabaseManager
from src.core.fingerprinter.builder import (
    FingerprintBuilderError,
    FingerprintBuilderService,
    PklzInspectionStats,
)
from src.core.fingerprinter.catalog_service import (
    CatalogService,
    CatalogServiceCancelledError,
    CatalogServiceError,
    extract_prefix_and_batch,
)


def _make_stats(
    file_path: Path,
    *,
    track_count: int = 3,
    total_hashes: int = 120,
    sha256_hash: str = "sha_stub",
    track_names: tuple[str, ...] = ("Track A.mp3", "Track B.mp3"),
) -> PklzInspectionStats:
    return PklzInspectionStats(
        file_path=file_path.resolve(),
        track_count=track_count,
        total_hashes=total_hashes,
        stored_hashes=total_hashes,
        dropped_hashes=0,
        dropped_percent=0.0,
        sample_rate=11025,
        hashbits=20,
        bucketsize=100,
        maxtime=16384,
        file_size_bytes=file_path.stat().st_size,
        sha256_hash=sha256_hash,
        track_names=track_names,
    )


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
        _make_stats(db1, track_count=10, total_hashes=500, sha256_hash="hash1", track_names=()),
        _make_stats(db2, track_count=20, total_hashes=1200, sha256_hash="hash2", track_names=()),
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

    # Replacing the archive with a different size invalidates cache and reloads from disk
    old_size = db_file.stat().st_size
    updated_ht = bare_hash_table.HashTable(hashbits=6, depth=4, maxtime=1024)
    updated_ht.store("Song Gamma Updated Extended Title.wav", [(1, 2), (3, 4), (5, 6)])
    updated_ht.store("Song Delta Updated Extended Title.wav", [(7, 8), (9, 10)])
    updated_ht.store("Song Epsilon Updated Extended Title.wav", [(11, 12)])
    updated_ht.save(str(db_file))
    new_size = db_file.stat().st_size
    assert new_size != old_size

    updated_names = [
        "Song Gamma Updated Extended Title.wav",
        "Song Delta Updated Extended Title.wav",
        "Song Epsilon Updated Extended Title.wav",
    ]
    assert service.get_cached_database_track_names(db_file) is None
    assert service.get_database_track_names(db_file) == updated_names
    cached_after = repo.get_track_cache(db_file)
    assert cached_after is not None
    assert cached_after[1] == updated_names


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
    mock_builder.inspect_pklz.return_value = _make_stats(
        db1,
        track_count=2,
        total_hashes=50,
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
    built_stats = _make_stats(
        db2,
        track_count=2,
        total_hashes=80,
        sha256_hash="hash_built",
        track_names=("Built 1.flac", "Built 2.flac"),
    )
    real_builder.register_in_catalog(built_stats, prefix_label="built", batch_index=1)
    assert repo.get_track_cache(db2) == (
        db2.stat().st_size,
        ["Built 1.flac", "Built 2.flac"],
    )


def test_ensure_builtin_source_and_refuse_builtin_unlink(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify ensure_builtin_source registers built-in folder idempotently and unlink_source rejects it."""
    repo = CatalogRepository(memory_db)
    service = CatalogService(catalog_repo=repo)
    builtin_dir = tmp_path / "databases"
    builtin_dir.mkdir()

    src1 = service.ensure_builtin_source(builtin_dir)
    src2 = service.ensure_builtin_source(builtin_dir)

    assert src1.source_path == builtin_dir.resolve()
    assert src1.source_type == LibrarySourceType.FOLDER
    assert src1.is_builtin is True
    assert src2.id == src1.id

    with pytest.raises(CatalogServiceError, match="built-in"):
        service.unlink_source(builtin_dir)


def test_add_pklz_files_zero_copy_and_enclosing_folder_prefix_parity(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify add_pklz_files links in place without copying and uses enclosing linked folder for prefix_label."""
    repo = CatalogRepository(memory_db)
    mock_builder = MagicMock(spec=FingerprintBuilderService)
    mock_builder.inspect_pklz.side_effect = lambda p, **kw: _make_stats(p)
    service = CatalogService(catalog_repo=repo, builder=mock_builder)

    builtin_dir = tmp_path / "builtin"
    builtin_dir.mkdir()
    service.ensure_builtin_source(builtin_dir)

    ext_root = tmp_path / "external_packs"
    nested = ext_root / "80s_synth"
    nested.mkdir(parents=True)
    nested_pklz = nested / "mix-1.pklz"
    nested_pklz.write_bytes(b"NESTED_PKLZ")

    standalone_dir = tmp_path / "loose"
    standalone_dir.mkdir()
    standalone_pklz = standalone_dir / "solo-2.pklz"
    standalone_pklz.write_bytes(b"SOLO_PKLZ")
    not_pklz = standalone_dir / "notes.txt"
    not_pklz.write_text("nope", encoding="utf-8")

    # Link ext_root as a folder source first
    repo.upsert_source(ext_root, LibrarySourceType.FOLDER, is_builtin=False)

    res = service.add_pklz_files([nested_pklz, standalone_pklz, not_pklz])

    assert isinstance(res, LibrarySyncResult)
    assert res.new_or_updated == 2
    assert not_pklz in res.failed_files
    # Zero bytes copied into built-in dir
    assert list(builtin_dir.iterdir()) == []

    # Prefix for file inside linked folder matches enclosing folder relative prefix
    nested_entry = repo.get_by_path(nested_pklz)
    assert nested_entry is not None
    assert nested_entry.prefix_label == "80s_synth/mix"
    assert nested_entry.batch_index == 1
    # Should NOT create redundant standalone FILE source for file covered by folder source
    assert repo.get_source_by_path(nested_pklz) is None

    # Standalone file registers as FILE source
    standalone_source = repo.get_source_by_path(standalone_pklz)
    assert standalone_source is not None
    assert standalone_source.source_type == LibrarySourceType.FILE
    assert repo.get_track_cache(standalone_pklz) is not None


def test_link_folder_prunes_hidden_dirs_and_unlink_preserves_disk_and_shared_entries(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify link_folder prunes .-dirs and unlink_source preserves disk files and entries covered by other sources."""
    repo = CatalogRepository(memory_db)
    mock_builder = MagicMock(spec=FingerprintBuilderService)
    mock_builder.inspect_pklz.side_effect = lambda p, **kw: _make_stats(p)
    service = CatalogService(catalog_repo=repo, builder=mock_builder)

    folder = tmp_path / "linked_drive"
    sub = folder / "sub"
    hidden = folder / ".hidden_cache"
    sub.mkdir(parents=True)
    hidden.mkdir(parents=True)

    f_main = folder / "alpha-1.pklz"
    f_sub = sub / "beta-1.pklz"
    f_hidden = hidden / "secret.pklz"
    for f in (f_main, f_sub, f_hidden):
        f.write_bytes(b"PKLZ_DATA")

    # Also register sub/beta-1.pklz as an independent standalone file source
    repo.upsert_source(f_sub, LibrarySourceType.FILE, is_builtin=False)

    res = service.link_folder(folder)
    assert res.discovered_files == 2
    assert res.new_or_updated == 2
    assert repo.get_by_path(f_main) is not None
    assert repo.get_by_path(f_sub) is not None
    assert repo.get_by_path(f_hidden) is None

    # Unlinking folder removes f_main from catalog, keeps f_sub (covered by standalone FILE source),
    # and never deletes physical files from disk.
    removed = service.unlink_source(folder, remove_entries=True)
    assert removed == 1
    assert repo.get_by_path(f_main) is None
    assert repo.get_by_path(f_sub) is not None
    assert f_main.is_file()
    assert f_sub.is_file()


def test_sync_all_sources_preserves_offline_isolates_corrupt_and_reports_availability(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify sync_all_sources never auto-prunes offline entries, isolates corrupt archives, and returns availability."""
    repo = CatalogRepository(memory_db)

    builtin_dir = tmp_path / "builtin"
    builtin_dir.mkdir()
    good_db = builtin_dir / "good-1.pklz"
    corrupt_db = builtin_dir / "corrupt-1.pklz"
    good_db.write_bytes(b"GOOD_BYTES")
    corrupt_db.write_bytes(b"CORRUPT_BYTES")

    offline_dir = tmp_path / "disconnected_usb"
    offline_dir.mkdir()
    offline_db = offline_dir / "usb_pack-1.pklz"
    offline_db.write_bytes(b"USB_BYTES")

    def fake_inspect(path: Path, **kw) -> PklzInspectionStats:
        if path.name == "corrupt-1.pklz":
            raise FingerprintBuilderError("corrupt gzip header")
        return _make_stats(path, track_names=("Offline Song.mp3",))

    mock_builder = MagicMock(spec=FingerprintBuilderService)
    mock_builder.inspect_pklz.side_effect = fake_inspect
    service = CatalogService(catalog_repo=repo, builder=mock_builder)

    service.ensure_builtin_source(builtin_dir)
    service.link_folder(offline_dir)

    # Disconnect the USB drive (delete file and folder)
    offline_db.unlink()
    offline_dir.rmdir()

    res = service.sync_all_sources(builtin_dir)
    assert corrupt_db.resolve() in res.failed_files
    assert repo.get_by_path(good_db) is not None
    # Offline entry is preserved in SQLite (not pruned!)
    assert repo.get_by_path(offline_db) is not None
    assert res.offline_entries == 1
    assert res.availability_map[good_db.resolve()] is True
    assert res.availability_map[offline_db.resolve()] is False

    # Offline cached track names remain readable when allow_offline=True
    assert service.get_cached_database_track_names(offline_db, allow_offline=False) is None
    assert service.get_cached_database_track_names(offline_db, allow_offline=True) == [
        "Offline Song.mp3"
    ]


def test_remove_entry_deletes_catalog_and_standalone_file_source_only(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify remove_entry removes metadata and standalone file source without touching disk."""
    repo = CatalogRepository(memory_db)
    mock_builder = MagicMock(spec=FingerprintBuilderService)
    mock_builder.inspect_pklz.side_effect = lambda p, **kw: _make_stats(p)
    service = CatalogService(catalog_repo=repo, builder=mock_builder)

    f = tmp_path / "standalone-1.pklz"
    f.write_bytes(b"PKLZ")
    service.add_pklz_files([f])
    assert repo.get_by_path(f) is not None
    assert repo.get_source_by_path(f) is not None

    removed = service.remove_entry(f)
    assert removed is True
    assert repo.get_by_path(f) is None
    assert repo.get_source_by_path(f) is None
    assert f.is_file()


def test_mutation_gate_is_non_blocking_and_reacquirable(memory_db: DatabaseManager) -> None:
    """Verify try_acquire_mutation rejects overlapping callers without blocking and releases cleanly."""
    service = CatalogService(catalog_repo=CatalogRepository(memory_db))

    assert service.try_acquire_mutation() is True
    assert service.try_acquire_mutation() is False
    service.release_mutation()
    assert service.try_acquire_mutation() is True
    service.release_mutation()


def test_copy_to_library_handles_collision_atomically_and_replaces_standalone_source(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify copy_to_library handles name collisions via .tmp+os.replace, replaces standalone file link, and preserves disk source."""
    repo = CatalogRepository(memory_db)
    mock_builder = MagicMock(spec=FingerprintBuilderService)
    mock_builder.inspect_pklz.side_effect = lambda p, **kw: _make_stats(
        p, track_names=("Copied Track.mp3",)
    )
    service = CatalogService(catalog_repo=repo, builder=mock_builder)

    builtin_dir = tmp_path / "builtin"
    builtin_dir.mkdir()
    service.ensure_builtin_source(builtin_dir)
    # Pre-existing collision in built-in library
    existing_in_builtin = builtin_dir / "pack-1.pklz"
    existing_in_builtin.write_bytes(b"EXISTING_BUILTIN_DATA")

    ext_dir = tmp_path / "external"
    ext_dir.mkdir()
    ext_file = ext_dir / "pack-1.pklz"
    ext_file.write_bytes(b"EXTERNAL_ARCHIVE_PAYLOAD")

    service.add_pklz_files([ext_file])
    assert repo.get_source_by_path(ext_file) is not None
    assert repo.get_by_path(ext_file) is not None

    copied_entry = service.copy_to_library(ext_file, builtin_dir)

    expected_dest = (builtin_dir / "pack-1_2.pklz").resolve()
    assert copied_entry.file_path == expected_dest
    assert expected_dest.read_bytes() == b"EXTERNAL_ARCHIVE_PAYLOAD"
    assert existing_in_builtin.read_bytes() == b"EXISTING_BUILTIN_DATA"
    # No leftover .tmp files
    assert not list(builtin_dir.glob("*.tmp"))
    # Track cache populated for the new built-in copy
    assert repo.get_track_cache(expected_dest) == (
        len(b"EXTERNAL_ARCHIVE_PAYLOAD"),
        ["Copied Track.mp3"],
    )
    # Standalone external file source AND old pklz_catalog row deleted atomically
    assert repo.get_source_by_path(ext_file) is None
    assert repo.get_by_path(ext_file) is None
    # Original external file on disk remains untouched
    assert ext_file.is_file()
    assert ext_file.read_bytes() == b"EXTERNAL_ARCHIVE_PAYLOAD"


def test_copy_to_library_preserves_folder_linked_entry_and_rejects_already_builtin(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify folder-linked entries coexist after copy and files already inside builtin_db_dir are rejected."""
    repo = CatalogRepository(memory_db)
    mock_builder = MagicMock(spec=FingerprintBuilderService)
    mock_builder.inspect_pklz.side_effect = lambda p, **kw: _make_stats(p)
    service = CatalogService(catalog_repo=repo, builder=mock_builder)

    builtin_dir = tmp_path / "builtin"
    builtin_dir.mkdir()
    service.ensure_builtin_source(builtin_dir)

    # Reject file already inside builtin_db_dir
    already_inside = builtin_dir / "local-1.pklz"
    already_inside.write_bytes(b"LOCAL")
    with pytest.raises(CatalogServiceError, match="already inside"):
        service.copy_to_library(already_inside, builtin_dir)

    # Folder-linked external entry coexists after copy
    ext_folder = tmp_path / "ext_folder"
    ext_folder.mkdir()
    folder_file = ext_folder / "album-1.pklz"
    folder_file.write_bytes(b"ALBUM_DATA")
    service.link_folder(ext_folder)

    copied = service.copy_to_library(folder_file, builtin_dir)
    assert copied.file_path == (builtin_dir / "album-1.pklz").resolve()
    assert repo.get_by_path(folder_file) is not None
    assert repo.get_by_path(copied.file_path) is not None
    assert folder_file.is_file()


def test_copy_to_library_cleans_up_tmp_on_cancellation_and_io_error(
    memory_db: DatabaseManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify cancelled or failing copy removes partial .tmp files and leaves catalog unmodified."""
    import os

    repo = CatalogRepository(memory_db)
    mock_builder = MagicMock(spec=FingerprintBuilderService)
    mock_builder.inspect_pklz.side_effect = lambda p, **kw: _make_stats(p)
    service = CatalogService(catalog_repo=repo, builder=mock_builder)

    builtin_dir = tmp_path / "builtin"
    builtin_dir.mkdir()
    service.ensure_builtin_source(builtin_dir)

    ext_file = tmp_path / "big-1.pklz"
    ext_file.write_bytes(b"X" * 1024)
    service.add_pklz_files([ext_file])

    # Cancellation before/during copy
    cancel_event = threading.Event()
    cancel_event.set()
    with pytest.raises(CatalogServiceCancelledError):
        service.copy_to_library(ext_file, builtin_dir, cancel_event=cancel_event)

    assert list(builtin_dir.iterdir()) == []
    assert repo.get_by_path(ext_file) is not None
    assert repo.get_source_by_path(ext_file) is not None

    # Simulated I/O error during os.replace
    def fail_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(CatalogServiceError, match="disk full"):
        service.copy_to_library(ext_file, builtin_dir)

    assert not list(builtin_dir.glob("*.tmp"))
    assert repo.get_by_path(ext_file) is not None
    assert repo.get_source_by_path(ext_file) is not None


def test_add_pklz_files_on_entry_indexed_fires_after_persistence_and_skips_unchanged_or_corrupt(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify add_pklz_files invokes on_entry_indexed after SQLite + source persistence only for new/updated files."""
    repo = CatalogRepository(memory_db)

    def fake_inspect(path: Path, **kw) -> PklzInspectionStats:
        if path.name.startswith("corrupt"):
            raise FingerprintBuilderError("corrupt archive")
        return _make_stats(path)

    mock_builder = MagicMock(spec=FingerprintBuilderService)
    mock_builder.inspect_pklz.side_effect = fake_inspect
    service = CatalogService(catalog_repo=repo, builder=mock_builder)

    linked_folder = tmp_path / "linked_folder"
    linked_folder.mkdir()
    in_folder_file = linked_folder / "folder_pack-1.pklz"
    in_folder_file.write_bytes(b"FOLDER_PACK")
    repo.upsert_source(linked_folder, LibrarySourceType.FOLDER, is_builtin=False)

    loose_dir = tmp_path / "loose"
    loose_dir.mkdir()
    standalone_file = loose_dir / "solo-1.pklz"
    standalone_file.write_bytes(b"SOLO_DATA")
    corrupt_file = loose_dir / "corrupt-1.pklz"
    corrupt_file.write_bytes(b"BAD_DATA")

    observed: list[tuple[PklzCatalogEntry, bool, bool]] = []

    def on_entry_indexed(entry: PklzCatalogEntry) -> None:
        in_catalog = repo.get_by_path(entry.file_path) is not None
        has_source = repo.get_source_by_path(entry.file_path) is not None
        observed.append((entry, in_catalog, has_source))

    res = service.add_pklz_files(
        [standalone_file, in_folder_file, corrupt_file],
        on_entry_indexed=on_entry_indexed,
    )

    assert res.new_or_updated == 2
    assert len(observed) == 2
    assert observed[0][0].file_path == standalone_file.resolve()
    assert observed[0][1] is True
    assert observed[0][2] is True  # standalone FILE source already persisted before callback
    assert observed[1][0].file_path == in_folder_file.resolve()
    assert observed[1][1] is True
    assert observed[1][2] is False  # covered by enclosing folder source

    # Unchanged re-run fires zero callbacks
    observed.clear()
    res_unchanged = service.add_pklz_files(
        [standalone_file, in_folder_file],
        on_entry_indexed=on_entry_indexed,
    )
    assert res_unchanged.skipped_unchanged == 2
    assert observed == []

    # Resized archive triggers callback with updated byte size
    standalone_file.write_bytes(b"SOLO_DATA_EXPANDED_V2")
    res_updated = service.add_pklz_files(
        [standalone_file, in_folder_file],
        on_entry_indexed=on_entry_indexed,
    )
    assert res_updated.new_or_updated == 1
    assert len(observed) == 1
    assert observed[0][0].file_path == standalone_file.resolve()
    assert observed[0][0].file_size_bytes == len(b"SOLO_DATA_EXPANDED_V2")


def test_link_folder_on_entry_indexed_skips_unchanged_corrupt_and_halts_on_cancel(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify link_folder streams only new/updated entries and halts callbacks on cancellation."""
    repo = CatalogRepository(memory_db)

    def fake_inspect(path: Path, **kw) -> PklzInspectionStats:
        if path.name.startswith("corrupt"):
            raise FingerprintBuilderError("bad gzip")
        return _make_stats(path)

    mock_builder = MagicMock(spec=FingerprintBuilderService)
    mock_builder.inspect_pklz.side_effect = fake_inspect
    service = CatalogService(catalog_repo=repo, builder=mock_builder)

    folder = tmp_path / "pack_dir"
    folder.mkdir()
    unchanged = folder / "a_unchanged-1.pklz"
    corrupt = folder / "corrupt-1.pklz"
    new_file = folder / "z_new-1.pklz"
    unchanged.write_bytes(b"UNCHANGED")
    corrupt.write_bytes(b"CORRUPT")
    new_file.write_bytes(b"NEW_FILE")

    # Pre-index unchanged file
    repo.upsert_entry(
        file_path=unchanged,
        prefix_label="a_unchanged",
        batch_index=1,
        track_count=3,
        total_hashes=120,
        file_size_bytes=unchanged.stat().st_size,
        sha256_hash="sha_old",
    )

    indexed_entries: list[PklzCatalogEntry] = []

    def on_entry_indexed(entry: PklzCatalogEntry) -> None:
        assert repo.get_by_path(entry.file_path) is not None
        indexed_entries.append(entry)

    res = service.link_folder(folder, on_entry_indexed=on_entry_indexed)
    assert res.new_or_updated == 1
    assert res.skipped_unchanged == 1
    assert [e.file_path for e in indexed_entries] == [new_file.resolve()]

    # Cooperative cancellation mid-folder halts further callbacks while preserving persisted entries
    cancel_dir = tmp_path / "cancel_dir"
    cancel_dir.mkdir()
    f1 = cancel_dir / "01-1.pklz"
    f2 = cancel_dir / "02-1.pklz"
    f3 = cancel_dir / "03-1.pklz"
    for f in (f1, f2, f3):
        f.write_bytes(b"CANCEL_DATA")

    cancel_event = threading.Event()
    cancelled_seen: list[Path] = []

    def cancel_after_first(entry: PklzCatalogEntry) -> None:
        cancelled_seen.append(entry.file_path)
        cancel_event.set()

    with pytest.raises(CatalogServiceCancelledError):
        service.link_folder(
            cancel_dir,
            cancel_event=cancel_event,
            on_entry_indexed=cancel_after_first,
        )

    assert cancelled_seen == [f1.resolve()]
    assert repo.get_by_path(f1) is not None
    assert repo.get_by_path(f2) is None
    assert repo.get_by_path(f3) is None


def test_sync_all_sources_and_reconcile_directory_on_entry_indexed(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify sync_all_sources and reconcile_directory fire on_entry_indexed only for new/updated entries."""
    repo = CatalogRepository(memory_db)

    def fake_inspect(path: Path, **kw) -> PklzInspectionStats:
        if path.name.startswith("corrupt"):
            raise FingerprintBuilderError("corrupt pklz")
        return _make_stats(path)

    mock_builder = MagicMock(spec=FingerprintBuilderService)
    mock_builder.inspect_pklz.side_effect = fake_inspect
    service = CatalogService(catalog_repo=repo, builder=mock_builder)

    builtin_dir = tmp_path / "builtin"
    builtin_dir.mkdir()
    b1 = builtin_dir / "builtin-1.pklz"
    b_corrupt = builtin_dir / "corrupt-1.pklz"
    b1.write_bytes(b"BUILTIN_1")
    b_corrupt.write_bytes(b"BAD")

    ext_dir = tmp_path / "ext"
    ext_dir.mkdir()
    e1 = ext_dir / "ext-1.pklz"
    e1.write_bytes(b"EXT_1")
    repo.upsert_source(ext_dir, LibrarySourceType.FOLDER, is_builtin=False)

    synced: list[Path] = []

    def on_sync_entry(entry: PklzCatalogEntry) -> None:
        assert repo.get_by_path(entry.file_path) is not None
        synced.append(entry.file_path)

    res1 = service.sync_all_sources(builtin_dir, on_entry_indexed=on_sync_entry)
    assert res1.new_or_updated == 2
    assert set(synced) == {b1.resolve(), e1.resolve()}

    # Second sync with no changes emits zero callbacks
    synced.clear()
    res2 = service.sync_all_sources(builtin_dir, on_entry_indexed=on_sync_entry)
    assert res2.skipped_unchanged == 2
    assert synced == []

    # Resized file emits callback on sync_all_sources
    e1.write_bytes(b"EXT_1_RESIZED")
    res3 = service.sync_all_sources(builtin_dir, on_entry_indexed=on_sync_entry)
    assert res3.new_or_updated == 1
    assert synced == [e1.resolve()]

    # reconcile_directory streams new/updated entries and skips unchanged/corrupt
    rec_dir = tmp_path / "reconcile_dir"
    rec_dir.mkdir()
    r1 = rec_dir / "r1-1.pklz"
    r_bad = rec_dir / "corrupt-2.pklz"
    r1.write_bytes(b"REC_1")
    r_bad.write_bytes(b"BAD")

    reconciled: list[Path] = []

    def on_reconcile_entry(entry: PklzCatalogEntry) -> None:
        assert repo.get_by_path(entry.file_path) is not None
        reconciled.append(entry.file_path)

    rec_res = service.reconcile_directory(rec_dir, on_entry_indexed=on_reconcile_entry)
    assert rec_res.new_or_updated == 1
    assert reconciled == [r1.resolve()]

    reconciled.clear()
    rec_res2 = service.reconcile_directory(rec_dir, on_entry_indexed=on_reconcile_entry)
    assert rec_res2.new_or_updated == 0
    assert reconciled == []


def test_get_database_track_names_uses_lightweight_metadata_without_hashtable_or_coordinator(
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Uncached get_database_track_names uses load_pkl_metadata without full HashTable or heavy slot."""
    from unittest.mock import patch
    import numpy as np

    from src.core.fingerprinter.audfprint_runtime import ensure_audfprint_importable
    from src.core.fingerprinter.memory_coordinator import PklzMemoryCoordinator

    ensure_audfprint_importable()
    import hash_table  # type: ignore[import-not-found]

    pklz_path = tmp_path / "tracks-1.pklz"
    ht = hash_table.HashTable(hashbits=8, depth=4, maxtime=1024)
    ht.params["samplerate"] = 11025
    ht.params["table"] = "preserve_me"
    ht.store("Alpha.mp3", np.array([[10, 1], [20, 2]], dtype=np.int32))
    ht.store("Beta.mp3", np.array([[30, 3]], dtype=np.int32))
    ht.save(str(pklz_path))

    repo = CatalogRepository(memory_db)
    entry = repo.upsert_entry(
        file_path=pklz_path.resolve(),
        prefix_label="tracks",
        batch_index=1,
        track_count=2,
        total_hashes=3,
        file_size_bytes=pklz_path.stat().st_size,
        sha256_hash="sha_tracks",
    )

    coordinator = PklzMemoryCoordinator(poll_interval=0.01)
    service = CatalogService(catalog_repo=repo, memory_coordinator=coordinator)

    slot_held = threading.Event()
    release_slot = threading.Event()

    def _hold_slot() -> None:
        with coordinator.acquire_heavy_load(owner="test_blocker"):
            slot_held.set()
            release_slot.wait(timeout=5.0)

    holder = threading.Thread(target=_hold_slot, daemon=True)
    holder.start()
    assert slot_held.wait(timeout=2.0)

    try:
        with (
            patch(
                "hash_table.HashTable.__init__",
                side_effect=AssertionError("Full HashTable must not be instantiated"),
            ),
            patch(
                "hash_table.HashTable.load_pkl",
                side_effect=AssertionError("Full HashTable.load_pkl must not be called"),
            ),
        ):
            names = service.get_database_track_names(pklz_path)
    finally:
        release_slot.set()
        holder.join(timeout=2.0)

    assert names == ["Alpha.mp3", "Beta.mp3"]
    # SQLite track cache was backfilled
    cached = repo.get_track_cache(entry.file_path)
    assert cached is not None
    assert cached[1] == ["Alpha.mp3", "Beta.mp3"]


def test_get_database_track_names_fallback_uses_coordinator_and_rejects_security_error(
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Fallback acquires coordinator and cancels cleanly; UnpicklingError never falls back."""
    import pickle
    from unittest.mock import patch
    import numpy as np

    from src.core.fingerprinter.audfprint_runtime import ensure_audfprint_importable
    from src.core.fingerprinter.memory_coordinator import PklzMemoryCoordinator

    ensure_audfprint_importable()
    import hash_table  # type: ignore[import-not-found]

    pklz_path = tmp_path / "fallback_tracks-1.pklz"
    ht = hash_table.HashTable(hashbits=8, depth=4, maxtime=1024)
    ht.store("Gamma.mp3", np.array([[10, 1]], dtype=np.int32))
    ht.save(str(pklz_path))

    repo = CatalogRepository(memory_db)
    coordinator = PklzMemoryCoordinator(poll_interval=0.01)
    service = CatalogService(catalog_repo=repo, memory_coordinator=coordinator)

    # 1. Security rejection never triggers fallback
    with (
        patch(
            "hash_table.load_pkl_metadata",
            side_effect=pickle.UnpicklingError("Forbidden global: builtins.eval"),
        ),
        patch(
            "hash_table.HashTable",
            side_effect=AssertionError("Must not fall back on security rejection"),
        ),
    ):
        with pytest.raises(CatalogServiceError, match="Forbidden global"):
            service.get_database_track_names(pklz_path)

    # 2. _MetadataFallbackRequired acquires coordinator slot
    observed_active: list[int] = []
    real_load_pkl = hash_table.HashTable.load_pkl

    def _tracking_load_pkl(self_ht, path: str, file_object=None):
        observed_active.append(coordinator.active_holders)
        return real_load_pkl(self_ht, path, file_object=file_object)

    with (
        patch(
            "hash_table.load_pkl_metadata",
            side_effect=hash_table._MetadataFallbackRequired("fallback needed"),
        ),
        patch.object(hash_table.HashTable, "load_pkl", _tracking_load_pkl),
    ):
        names = service.get_database_track_names(pklz_path)

    assert names == ["Gamma.mp3"]
    assert observed_active == [1]
    assert coordinator.active_holders == 0

    # 3. Cancelled wait during fallback translates to CatalogServiceCancelledError
    slot_held = threading.Event()
    release_slot = threading.Event()

    def _hold_slot() -> None:
        with coordinator.acquire_heavy_load(owner="test_blocker"):
            slot_held.set()
            release_slot.wait(timeout=5.0)

    holder = threading.Thread(target=_hold_slot, daemon=True)
    holder.start()
    assert slot_held.wait(timeout=2.0)

    cancel_ev = threading.Event()
    timer = threading.Timer(0.05, cancel_ev.set)
    timer.start()
    try:
        with patch(
            "hash_table.load_pkl_metadata",
            side_effect=hash_table._MetadataFallbackRequired("fallback needed"),
        ):
            with pytest.raises(CatalogServiceCancelledError):
                service.get_database_track_names(pklz_path, cancel_event=cancel_ev)
    finally:
        timer.cancel()
        release_slot.set()
        holder.join(timeout=2.0)


def test_catalog_service_inherits_builder_coordinator_and_forwards_cancel_event_safely(
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """CatalogService inherits builder.memory_coordinator and forwards cancel_event based on signature."""
    from src.core.fingerprinter.builder import FingerprintBuilderCancelledError
    from src.core.fingerprinter.memory_coordinator import PklzMemoryCoordinator
    from src.core.process.binary_locator import BinaryLocator
    from src.core.process.runner import SilentProcessRunner

    repo = CatalogRepository(memory_db)
    coordinator = PklzMemoryCoordinator(poll_interval=0.01)
    real_builder = FingerprintBuilderService(
        runner=MagicMock(spec=SilentProcessRunner),
        locator=MagicMock(spec=BinaryLocator),
        catalog_repo=repo,
        memory_coordinator=coordinator,
    )
    service = CatalogService(catalog_repo=repo, builder=real_builder)
    assert service.memory_coordinator is coordinator

    # Legacy stub builder without cancel_event parameter still works during add_pklz_files
    class _LegacyStubBuilder:
        def inspect_pklz(self, file_path: Path, compute_sha256: bool = True) -> PklzInspectionStats:
            return _make_stats(file_path)

    legacy_file = tmp_path / "legacy_stub-1.pklz"
    legacy_file.write_bytes(b"PKLZ")
    legacy_service = CatalogService(
        catalog_repo=repo,
        builder=_LegacyStubBuilder(),  # type: ignore[arg-type]
    )
    cancel_ev = threading.Event()
    res = legacy_service.add_pklz_files([legacy_file], cancel_event=cancel_ev)
    assert res.new_or_updated == 1

    # Modern builder accepting cancel_event receives it and cancellation propagates as CatalogServiceCancelledError
    received_events: list[threading.Event | None] = []

    class _CancelAwareBuilder:
        def inspect_pklz(
            self,
            file_path: Path,
            compute_sha256: bool = True,
            cancel_event: threading.Event | None = None,
        ) -> PklzInspectionStats:
            received_events.append(cancel_event)
            raise FingerprintBuilderCancelledError("cancelled in builder")

    cancel_file = tmp_path / "cancel_aware-1.pklz"
    cancel_file.write_bytes(b"PKLZ")
    cancel_service = CatalogService(
        catalog_repo=repo,
        builder=_CancelAwareBuilder(),  # type: ignore[arg-type]
    )
    with pytest.raises(CatalogServiceCancelledError):
        cancel_service.add_pklz_files([cancel_file], cancel_event=cancel_ev)
    assert received_events == [cancel_ev]


def test_get_cached_database_track_names_offline_skip_disk_check_performs_zero_io(
    memory_db: DatabaseManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """get_cached_database_track_names(..., allow_offline=True, skip_disk_check=True) avoids all disk syscalls."""
    repo = CatalogRepository(memory_db)
    mock_builder = MagicMock(spec=FingerprintBuilderService)
    service = CatalogService(catalog_repo=repo, builder=mock_builder)

    pklz_file = tmp_path / "disconnected" / "archive-1.pklz"
    entry = repo.upsert_entry(
        file_path=pklz_file,
        prefix_label="archive",
        batch_index=1,
        track_count=2,
        total_hashes=150,
        file_size_bytes=4096,
        sha256_hash="sha_offline_svc",
    )
    repo.upsert_track_cache(entry.id, ["C:\\rips\\Unknown 1986.mp3", "/home/user/Demo.flac"])
    stored_path = entry.file_path

    def _forbid(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("Disk I/O syscall forbidden when skip_disk_check=True")

    with monkeypatch.context() as mp:
        mp.setattr(Path, "resolve", _forbid)
        mp.setattr(Path, "is_file", _forbid)
        mp.setattr(Path, "stat", _forbid)
        tracks = service.get_cached_database_track_names(
            stored_path,
            allow_offline=True,
            skip_disk_check=True,
        )
        missing = service.get_cached_database_track_names(
            Path("/missing/nowhere.pklz"),
            allow_offline=True,
            skip_disk_check=True,
        )

    assert tracks == ["C:\\rips\\Unknown 1986.mp3", "/home/user/Demo.flac"]
    assert missing is None

