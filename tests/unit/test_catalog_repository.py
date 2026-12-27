"""Unit tests for CatalogRepository."""
from __future__ import annotations

from pathlib import Path
import sqlite3
import pytest

from src.core.config.models import LibrarySourceRecord, LibrarySourceType
from src.core.database.catalog_repository import CatalogRepository
from src.core.database.connection import DatabaseManager


def test_catalog_repository_upsert_list_and_delete(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify pklz_catalog CRUD, upsert replacement, and prefix query filtering."""
    repo = CatalogRepository(memory_db)
    pklz_file = tmp_path / "databases" / "@TestChannel-1.pklz"

    entry = repo.upsert_entry(
        file_path=pklz_file,
        prefix_label="@TestChannel",
        batch_index=1,
        track_count=50,
        total_hashes=25000,
        file_size_bytes=1048576,
        sha256_hash="e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    )

    assert entry.file_name == "@TestChannel-1.pklz"
    assert entry.prefix_label == "@TestChannel"
    assert entry.track_count == 50
    assert entry.file_size_bytes == 1048576

    updated_entry = repo.upsert_entry(
        file_path=pklz_file,
        prefix_label="@TestChannel",
        batch_index=1,
        track_count=52,
        total_hashes=26000,
        file_size_bytes=1055000,
        sha256_hash="updated_sha256_hash",
    )
    assert updated_entry.track_count == 52
    assert updated_entry.total_hashes == 26000

    assert len(repo.list_entries()) == 1
    assert len(repo.list_entries(prefix_label="@OtherChannel")) == 0
    assert len(repo.list_entries(prefix_label="@TestChannel")) == 1

    assert repo.delete_by_path(pklz_file) is True
    assert repo.get_by_path(pklz_file) is None


def test_catalog_repository_track_cache_upsert_get_and_cascade(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify upsert_track_cache / get_track_cache roundtrip, update, and cascade on delete."""
    repo = CatalogRepository(memory_db)

    pklz_file = tmp_path / "databases" / "pack-1.pklz"
    assert repo.get_track_cache(pklz_file) is None

    entry = repo.upsert_entry(
        file_path=pklz_file,
        prefix_label="pack",
        batch_index=1,
        track_count=2,
        total_hashes=100,
        file_size_bytes=4096,
        sha256_hash="sha1",
    )
    assert repo.get_track_cache(pklz_file) is None

    repo.upsert_track_cache(entry.id, ["Track Alpha.mp3", "Canción Beta.flac"])
    assert repo.get_track_cache(pklz_file) == (4096, ["Track Alpha.mp3", "Canción Beta.flac"])

    repo.upsert_track_cache(entry.id, ["Updated Track.wav"])
    assert repo.get_track_cache(pklz_file) == (4096, ["Updated Track.wav"])

    assert repo.delete_by_path(pklz_file) is True
    assert repo.get_track_cache(pklz_file) is None


def test_catalog_repository_source_crud_and_builtin_promotion(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify source CRUD and promoting an external folder to built-in without UNIQUE conflict."""
    repo = CatalogRepository(memory_db)

    builtin_dir = tmp_path / "builtin_db"
    external_dir = tmp_path / "external_db"
    standalone_file = tmp_path / "single.pklz"

    ext_src = repo.upsert_source(external_dir, LibrarySourceType.FOLDER, is_builtin=False)
    file_src = repo.upsert_source(standalone_file, LibrarySourceType.FILE, is_builtin=False)
    assert isinstance(ext_src, LibrarySourceRecord)
    assert ext_src.source_path == external_dir.resolve()
    assert ext_src.source_type == LibrarySourceType.FOLDER
    assert ext_src.is_builtin is False
    assert file_src.source_type == LibrarySourceType.FILE

    builtin_src = repo.set_builtin_source(builtin_dir)
    assert builtin_src.source_path == builtin_dir.resolve()
    assert builtin_src.source_type == LibrarySourceType.FOLDER
    assert builtin_src.is_builtin is True

    all_sources = repo.list_sources()
    assert len(all_sources) == 3
    assert all_sources[0].is_builtin is True
    assert all_sources[0].source_path == builtin_dir.resolve()
    assert len(repo.list_sources(source_type=LibrarySourceType.FOLDER)) == 2
    assert len(repo.list_sources(source_type=LibrarySourceType.FILE)) == 1

    promoted = repo.set_builtin_source(external_dir)
    assert promoted.source_path == external_dir.resolve()
    assert promoted.is_builtin is True

    demoted = repo.get_source_by_path(builtin_dir)
    assert demoted is not None
    assert demoted.is_builtin is False

    assert repo.delete_source_by_path(standalone_file) is True
    assert repo.get_source_by_path(standalone_file) is None
    assert repo.delete_source_by_path(standalone_file) is False


def test_catalog_repository_delete_by_paths(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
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


def test_catalog_repository_delete_by_paths_chunks_over_500_items(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify delete_by_paths deletes >1000 paths cleanly within SQLite variable limits."""
    memory_db.connect().setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 500)
    repo = CatalogRepository(memory_db)

    paths = [tmp_path / f"db_{idx:04d}.pklz" for idx in range(1050)]
    with memory_db.transaction() as conn:
        conn.executemany(
            """
            INSERT INTO pklz_catalog (
                file_path, file_name, prefix_label, batch_index,
                track_count, total_hashes, file_size_bytes, sha256_hash
            ) VALUES (?, ?, ?, 1, 1, 10, 100, 'sha');
            """,
            [(str(p.resolve()), p.name, "bulk") for p in paths],
        )

    assert len(repo.list_entries()) == 1050

    deleted = repo.delete_by_paths(paths)
    assert deleted == 1050
    assert repo.list_entries() == []


def test_catalog_repository_sql_injection_prevented(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify parameterized queries prevent SQL injection in CatalogRepository."""
    repo = CatalogRepository(memory_db)
    malicious_prefix = "prefix'; DROP TABLE pklz_catalog; --"
    malicious_path = tmp_path / "test'; DROP TABLE pklz_catalog; --.pklz"

    entry = repo.upsert_entry(
        file_path=malicious_path,
        prefix_label=malicious_prefix,
        sha256_hash="malicious_sha",
    )
    assert entry.prefix_label == malicious_prefix
    assert repo.get_by_path(malicious_path) is not None


def test_catalog_repository_get_track_cache_without_resolve_performs_zero_disk_io(
    memory_db: DatabaseManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """get_track_cache(file_path, resolve_path=False) queries SQLite without calling Path.resolve/is_file/stat."""
    repo = CatalogRepository(memory_db)
    pklz_file = tmp_path / "offline_pack-1.pklz"
    entry = repo.upsert_entry(
        file_path=pklz_file,
        prefix_label="offline_pack",
        batch_index=1,
        track_count=2,
        total_hashes=200,
        file_size_bytes=8192,
        sha256_hash="sha_offline",
    )
    repo.upsert_track_cache(entry.id, ["Track One.mp3", "Track Two.flac"])

    stored_path = entry.file_path

    def _forbid(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("Disk I/O syscall forbidden when resolve_path=False")

    with monkeypatch.context() as mp:
        mp.setattr(Path, "resolve", _forbid)
        mp.setattr(Path, "is_file", _forbid)
        mp.setattr(Path, "stat", _forbid)
        cached = repo.get_track_cache(stored_path, resolve_path=False)
        missing = repo.get_track_cache(Path("/nonexistent/missing.pklz"), resolve_path=False)

    assert cached == (8192, ["Track One.mp3", "Track Two.flac"])
    assert missing is None

