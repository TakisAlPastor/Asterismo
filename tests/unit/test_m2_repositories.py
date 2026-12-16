"""Unit tests for Milestone 2 repositories, domain models, and Migration V2."""
from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
import pytest

from src.core.config.constants import (
    MEMORY_DB_TARGET,
    MIGRATION_V1_VERSION,
    MIGRATION_V2_VERSION,
    MIGRATION_V3_VERSION,
    MIGRATION_V4_VERSION,
    MIGRATION_V5_NAME,
    MIGRATION_V5_VERSION,
)
from src.core.config.models import (
    AppSettings,
    BrowserCookieSource,
    ConfigurationError,
    HarvestItemRecord,
    HarvestItemStatus,
    HarvestSourceType,
    HarvestTask,
    HarvestTaskStatus,
    LibrarySourceRecord,
    LibrarySourceType,
    LibrarySyncResult,
    PklzCatalogEntry,
    WorkspacePaths,
)
from unittest.mock import patch

from src.core.database.catalog_repository import CatalogRepository
from src.core.database.connection import DatabaseError, DatabaseManager
from src.core.database.harvest_repository import (
    DuplicateHarvestTaskError,
    HarvestItemUpsertSpec,
    HarvestRepository,
)
from src.core.database.migrations import (
    ALL_MIGRATIONS,
    MIGRATION_V1,
    MIGRATION_V2,
    MIGRATION_V3,
    MIGRATION_V4,
    MIGRATION_V5,
    MigrationManager,
)
from src.core.database.settings_repository import SettingsRepository


@pytest.fixture
def in_memory_db() -> Iterator[DatabaseManager]:
    """Fixture providing an active in-memory DatabaseManager."""
    db = DatabaseManager(MEMORY_DB_TARGET)
    yield db
    db.close()


def test_app_settings_v2_fields_backward_compatibility(tmp_path: Path) -> None:
    """Verify that legacy V1 JSON payloads cleanly deserialize with default V2 settings."""
    # Arrange: Simulate an M1 settings JSON dictionary without V2 fields
    v1_dict = {
        "paths": WorkspacePaths.default(tmp_path).to_dict(),
        "theme": "dark",
        "scan_mode": "quick",
        "split_long_audio": True,
        "split_threshold_seconds": 720,
        "split_segment_seconds": 360,
        "max_concurrent_downloads": 4,
        "fp_worker_count": 4,
        "keep_downloaded_audio": False,
    }

    # Act
    settings = AppSettings.from_dict(v1_dict, base_dir=tmp_path)

    # Assert: V2 fields take default values
    assert settings.cookies_browser == BrowserCookieSource.NONE
    assert settings.skip_already_fingerprinted is True
    assert settings.extra_ytdlp_args == ""

    # Test invalid BrowserCookieSource raises ConfigurationError
    invalid_dict = dict(v1_dict)
    invalid_dict["cookies_browser"] = "unsupported_browser"
    with pytest.raises(ConfigurationError, match="Invalid browser cookie source"):
        AppSettings.from_dict(invalid_dict, base_dir=tmp_path)


def test_migration_v2_apply_and_rollback_to_v1(in_memory_db: DatabaseManager) -> None:
    """Verify applying V1 and V2 migrations, table creation, and selective rollback to V1."""
    # Arrange
    manager = MigrationManager(
        in_memory_db, migrations=(MIGRATION_V1, MIGRATION_V2))

    # Act 1: Apply all migrations (V1 + V2)
    applied = manager.apply_all()
    assert applied == 2
    assert manager.current_version() == MIGRATION_V2_VERSION

    # Assert: All 3 new tables exist
    for table_name in ("harvest_queue", "harvest_items", "pklz_catalog"):
        row = in_memory_db.query_one(
            "SELECT count(*) as cnt FROM sqlite_master WHERE type='table' AND name=?;",
            (table_name,),
        )
        assert row is not None and row["cnt"] == 1, f"Table {table_name} missing"

    # Insert test data into app_settings (V1) and harvest_queue (V2)
    settings_repo = SettingsRepository(in_memory_db, base_dir=Path("."))
    settings_repo.set_value("test_key", json.dumps({"test": 123}))

    harvest_repo = HarvestRepository(in_memory_db)
    task = harvest_repo.enqueue_task(
        raw_url="https://www.youtube.com/@test",
        normalized_url="https://www.youtube.com/@test",
        source_type=HarvestSourceType.YTDLP_URL,
        prefix_label="@test",
    )
    assert task.id is not None

    # Act 2: Rollback to V1
    rolled_back = manager.rollback_to(MIGRATION_V1_VERSION)
    assert rolled_back == 1
    assert manager.current_version() == MIGRATION_V1_VERSION

    # Assert: V2 tables are dropped, but app_settings still contains its data
    for table_name in ("harvest_queue", "harvest_items", "pklz_catalog"):
        row = in_memory_db.query_one(
            "SELECT count(*) as cnt FROM sqlite_master WHERE type='table' AND name=?;",
            (table_name,),
        )
        assert row is not None and row["cnt"] == 0, f"Table {table_name} was not dropped"

    assert settings_repo.get_value("test_key") == json.dumps({"test": 123})


def test_harvest_repository_enqueue_and_duplicate_rejection(
    in_memory_db: DatabaseManager,
) -> None:
    """Verify task enqueueing, retrieval, status filtering, and duplicate rejection."""
    # Arrange
    MigrationManager(in_memory_db, migrations=ALL_MIGRATIONS).apply_all()
    repo = HarvestRepository(in_memory_db)

    # Act 1: Enqueue initial task
    task = repo.enqueue_task(
        raw_url="https://youtube.com/@ArchiveChannel?si=123",
        normalized_url="https://www.youtube.com/@ArchiveChannel",
        source_type=HarvestSourceType.YTDLP_URL,
        prefix_label="@ArchiveChannel",
        title="Archive Channel",
    )

    # Assert 1
    assert task.id == 1
    assert task.status == HarvestTaskStatus.PENDING
    assert task.prefix_label == "@ArchiveChannel"
    assert task.title == "Archive Channel"

    # Act 2: Duplicate enqueue must raise DuplicateHarvestTaskError
    with pytest.raises(DuplicateHarvestTaskError, match="already queued"):
        repo.enqueue_task(
            raw_url="https://youtube.com/@ArchiveChannel",
            normalized_url="https://www.youtube.com/@ArchiveChannel",
            source_type=HarvestSourceType.YTDLP_URL,
            prefix_label="@ArchiveChannel",
        )

    # Act 3: Metadata, status, and progress updates
    repo.update_task_metadata(
        task.id, title="Renamed Channel", prefix_label="@Renamed", total_items=25)
    repo.update_task_status(task.id, HarvestTaskStatus.RUNNING)
    repo.update_task_progress(task.id, completed_items=10, skipped_items=2)

    updated = repo.get_task_by_id(task.id)
    assert updated is not None
    assert updated.title == "Renamed Channel"
    assert updated.prefix_label == "@Renamed"
    assert updated.total_items == 25
    assert updated.completed_items == 10
    assert updated.skipped_items == 2
    assert updated.status == HarvestTaskStatus.RUNNING

    # Act 4: Filtering by status
    running_tasks = repo.list_tasks(status=HarvestTaskStatus.RUNNING)
    assert len(running_tasks) == 1
    assert running_tasks[0].id == task.id

    completed_tasks = repo.list_tasks(status=HarvestTaskStatus.COMPLETED)
    assert len(completed_tasks) == 0


def test_harvest_repository_items_cascade_and_deduplication(
    in_memory_db: DatabaseManager,
) -> None:
    """Verify item upsert, deduplication queries, and foreign key cascade deletion."""
    # Arrange
    MigrationManager(in_memory_db, migrations=ALL_MIGRATIONS).apply_all()
    repo = HarvestRepository(in_memory_db)

    task = repo.enqueue_task(
        raw_url="https://example.com/audio",
        normalized_url="https://example.com/audio",
        source_type=HarvestSourceType.WEB_DIRECTORY,
        prefix_label="web_audio",
    )
    assert task.id is not None

    # Act 1: Upsert items
    item1 = repo.upsert_item(
        task_id=task.id,
        item_key="track_001",
        title="Track 1",
        source_url="https://example.com/audio/1.mp3",
        duration_seconds=185.5,
    )
    item2 = repo.upsert_item(
        task_id=task.id,
        item_key="track_002",
        title="Track 2",
        source_url="https://example.com/audio/2.mp3",
        duration_seconds=240.0,
    )

    assert item1.status == HarvestItemStatus.PENDING
    assert item2.duration_seconds == 240.0

    # Act 2: Fingerprint item 1
    assert not repo.is_item_fingerprinted("track_001")
    count = repo.mark_items_fingerprinted(
        ["track_001"], pklz_filename="web_audio-1.pklz")
    assert count == 1
    assert repo.is_item_fingerprinted("track_001")
    assert not repo.is_item_fingerprinted("track_002")

    # Act 3: Check batch deduplication set query
    dedup_set = repo.get_fingerprinted_item_keys(
        ["track_001", "track_002", "track_999"])
    assert dedup_set == {"track_001"}

    # Act 4: Cascade deletion
    task_items = repo.list_items_for_task(task.id)
    assert len(task_items) == 2

    deleted = repo.delete_task(task.id)
    assert deleted is True

    # Items must be deleted via ON DELETE CASCADE
    remaining_items = in_memory_db.query_all(
        "SELECT * FROM harvest_items WHERE task_id = ?;", (task.id,))
    assert len(remaining_items) == 0


def test_catalog_repository_upsert_list_and_delete(
    in_memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify pklz_catalog CRUD, upsert replacement, and prefix query filtering."""
    # Arrange
    MigrationManager(in_memory_db, migrations=ALL_MIGRATIONS).apply_all()
    repo = CatalogRepository(in_memory_db)

    pklz_file = tmp_path / "databases" / "@TestChannel-1.pklz"

    # Act 1: Upsert initial entry
    entry = repo.upsert_entry(
        file_path=pklz_file,
        prefix_label="@TestChannel",
        batch_index=1,
        track_count=50,
        total_hashes=25000,
        file_size_bytes=1048576,
        sha256_hash="e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    )

    # Assert 1
    assert entry.file_name == "@TestChannel-1.pklz"
    assert entry.prefix_label == "@TestChannel"
    assert entry.track_count == 50
    assert entry.file_size_bytes == 1048576

    # Act 2: Upsert update on same path (e.g., recalculated hashes)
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

    # Act 3: List entries and filter by prefix
    all_entries = repo.list_entries()
    assert len(all_entries) == 1

    filtered = repo.list_entries(prefix_label="@OtherChannel")
    assert len(filtered) == 0

    matching = repo.list_entries(prefix_label="@TestChannel")
    assert len(matching) == 1

    # Act 4: Delete by path
    deleted = repo.delete_by_path(pklz_file)
    assert deleted is True
    assert repo.get_by_path(pklz_file) is None


def test_repositories_sql_injection_prevented(
    in_memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify parameterized queries prevent SQL injection across all repositories."""
    # Arrange
    MigrationManager(in_memory_db, migrations=ALL_MIGRATIONS).apply_all()
    harvest_repo = HarvestRepository(in_memory_db)
    catalog_repo = CatalogRepository(in_memory_db)

    malicious_url = "https://example.com/test'; DROP TABLE harvest_queue; --"
    malicious_title = "Title'; DROP TABLE harvest_items; --"
    malicious_prefix = "prefix'; DROP TABLE pklz_catalog; --"

    # Act: Enqueue and upsert with malicious payloads
    task = harvest_repo.enqueue_task(
        raw_url=malicious_url,
        normalized_url=malicious_url,
        source_type=HarvestSourceType.YTDLP_URL,
        prefix_label=malicious_prefix,
        title=malicious_title,
    )
    assert task.id is not None

    item = harvest_repo.upsert_item(
        task_id=task.id,
        item_key="key'; DROP TABLE harvest_items; --",
        title=malicious_title,
        source_url=malicious_url,
    )
    assert item.item_key == "key'; DROP TABLE harvest_items; --"

    catalog_entry = catalog_repo.upsert_entry(
        file_path=tmp_path / "test'; DROP TABLE pklz_catalog; --.pklz",
        prefix_label=malicious_prefix,
        sha256_hash="malicious_sha",
    )
    assert catalog_entry.prefix_label == malicious_prefix

    # Assert: All tables remain intact
    for table_name in ("harvest_queue", "harvest_items", "pklz_catalog"):
        row = in_memory_db.query_one(
            "SELECT count(*) as cnt FROM sqlite_master WHERE type='table' AND name=?;",
            (table_name,),
        )
        assert row is not None and row["cnt"] == 1


def test_migration_v3_apply_and_rollback_to_v2(in_memory_db: DatabaseManager) -> None:
    """Verify applying V1-V3 migrations, creating scan tables, and rollback to V2."""
    manager = MigrationManager(
        in_memory_db, migrations=(MIGRATION_V1, MIGRATION_V2, MIGRATION_V3)
    )
    applied = manager.apply_all()
    assert applied == 3
    assert manager.current_version() == MIGRATION_V3_VERSION

    # Assert: scan tables exist
    for table_name in ("scan_candidates", "scan_matches"):
        row = in_memory_db.query_one(
            "SELECT count(*) as cnt FROM sqlite_master WHERE type='table' AND name=?;",
            (table_name,),
        )
        assert row is not None and row["cnt"] == 1, f"Table {table_name} missing"

    # Rollback to V2
    rolled_back = manager.rollback_to(MIGRATION_V2_VERSION)
    assert rolled_back == 1
    assert manager.current_version() == MIGRATION_V2_VERSION

    for table_name in ("scan_candidates", "scan_matches"):
        row = in_memory_db.query_one(
            "SELECT count(*) as cnt FROM sqlite_master WHERE type='table' AND name=?;",
            (table_name,),
        )
        assert row is not None and row["cnt"] == 0, f"Table {table_name} was not dropped"


def test_catalog_repository_track_cache_upsert_get_and_cascade(
    in_memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify upsert_track_cache / get_track_cache roundtrip, update, and ON DELETE CASCADE."""
    MigrationManager(in_memory_db, migrations=ALL_MIGRATIONS).apply_all()
    repo = CatalogRepository(in_memory_db)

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
    cached = repo.get_track_cache(pklz_file)
    assert cached == (4096, ["Track Alpha.mp3", "Canción Beta.flac"])

    # Update replaces cached list in place
    repo.upsert_track_cache(entry.id, ["Updated Track.wav"])
    assert repo.get_track_cache(pklz_file) == (4096, ["Updated Track.wav"])

    # Deleting catalog entry cascades to pklz_track_cache
    assert repo.delete_by_path(pklz_file) is True
    assert repo.get_track_cache(pklz_file) is None
    orphan_row = in_memory_db.query_one(
        "SELECT count(*) AS cnt FROM pklz_track_cache WHERE catalog_id = ?;",
        (entry.id,),
    )
    assert orphan_row is not None
    assert orphan_row["cnt"] == 0


def test_harvest_repository_upsert_items_batch_atomic_and_rollback(
    in_memory_db: DatabaseManager,
) -> None:
    """Verify upsert_items_batch persists all items in one transaction and rolls back on error."""
    MigrationManager(in_memory_db, migrations=ALL_MIGRATIONS).apply_all()
    repo = HarvestRepository(in_memory_db)

    task = repo.enqueue_task(
        raw_url="https://example.com/playlist",
        normalized_url="https://example.com/playlist",
        source_type=HarvestSourceType.YTDLP_URL,
        prefix_label="playlist",
    )

    specs = [
        HarvestItemUpsertSpec(
            task_id=task.id,
            item_key="yt:track_1",
            title="Track 1",
            source_url="https://example.com/1",
            duration_seconds=120.0,
        ),
        HarvestItemUpsertSpec(
            task_id=task.id,
            item_key="yt:track_2",
            title="Track 2",
            source_url="https://example.com/2",
            duration_seconds=None,
        ),
    ]

    with patch.object(
        in_memory_db, "transaction", wraps=in_memory_db.transaction
    ) as tx_spy:
        count = repo.upsert_items_batch(specs)

    assert tx_spy.call_count == 1
    assert count == 2
    items = repo.list_items_for_task(task.id)
    assert len(items) == 2
    assert items[0].item_key == "yt:track_1"
    assert items[1].duration_seconds is None

    # Conflict update preserves existing non-empty fields and fills missing duration
    repo.upsert_items_batch(
        [
            HarvestItemUpsertSpec(
                task_id=task.id,
                item_key="yt:track_2",
                title="",
                source_url="",
                duration_seconds=245.5,
            )
        ]
    )
    updated_items = {it.item_key: it for it in repo.list_items_for_task(task.id)}
    assert updated_items["yt:track_2"].title == "Track 2"
    assert updated_items["yt:track_2"].duration_seconds == 245.5

    # Foreign key failure on second item rolls back first item in the same batch
    with pytest.raises(DatabaseError):
        repo.upsert_items_batch(
            [
                HarvestItemUpsertSpec(
                    task_id=task.id,
                    item_key="yt:should_rollback",
                    title="Rollback Me",
                    source_url="https://example.com/rb",
                ),
                HarvestItemUpsertSpec(
                    task_id=999999,
                    item_key="yt:bad_fk",
                    title="Invalid Task",
                    source_url="https://example.com/bad",
                ),
            ]
        )

    final_keys = {it.item_key for it in repo.list_items_for_task(task.id)}
    assert "yt:should_rollback" not in final_keys


def test_migration_v5_upgrade_from_v4_constraints_and_rollback(
    in_memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify V4->V5 upgrade enforces library_sources invariants and V5->V4 rollback preserves catalog data."""
    assert MIGRATION_V5.version == MIGRATION_V5_VERSION == 5
    assert MIGRATION_V5.name == MIGRATION_V5_NAME == "005_pklz_library_sources"
    assert MIGRATION_V5 in ALL_MIGRATIONS

    # Start at V4 with existing pklz_catalog and pklz_track_cache data
    v4_manager = MigrationManager(
        in_memory_db,
        migrations=(MIGRATION_V1, MIGRATION_V2, MIGRATION_V3, MIGRATION_V4),
    )
    assert v4_manager.apply_all() == 4
    assert v4_manager.current_version() == MIGRATION_V4_VERSION

    repo = CatalogRepository(in_memory_db)
    pklz_file = tmp_path / "existing.pklz"
    entry = repo.upsert_entry(
        file_path=pklz_file,
        prefix_label="legacy",
        track_count=2,
        total_hashes=100,
        file_size_bytes=2048,
        sha256_hash="sha_v4",
    )
    assert entry.id is not None
    repo.upsert_track_cache(entry.id, ["Track 1", "Track 2"])

    # Upgrade to V5
    v5_manager = MigrationManager(in_memory_db, migrations=ALL_MIGRATIONS)
    assert v5_manager.apply_all() == 1
    assert v5_manager.current_version() == MIGRATION_V5_VERSION

    # Existing V4 catalog and track cache data remain intact
    assert repo.get_by_path(pklz_file) is not None
    assert repo.get_track_cache(pklz_file) == (2048, ["Track 1", "Track 2"])

    # Schema CHECK constraints: invalid source_type rejected
    with pytest.raises(DatabaseError):
        in_memory_db.execute(
            "INSERT INTO library_sources (source_path, source_type, is_builtin) VALUES (?, ?, ?);",
            (str(tmp_path / "bad_type"), "archive", 0),
        )

    # Schema CHECK constraint: builtin source must be a folder, never a file
    with pytest.raises(DatabaseError):
        in_memory_db.execute(
            "INSERT INTO library_sources (source_path, source_type, is_builtin) VALUES (?, ?, ?);",
            (str(tmp_path / "builtin_file.pklz"), "file", 1),
        )

    # Partial unique index: at most one row may have is_builtin = 1
    in_memory_db.execute(
        "INSERT INTO library_sources (source_path, source_type, is_builtin) VALUES (?, ?, ?);",
        (str(tmp_path / "builtin_a"), "folder", 1),
    )
    with pytest.raises(DatabaseError):
        in_memory_db.execute(
            "INSERT INTO library_sources (source_path, source_type, is_builtin) VALUES (?, ?, ?);",
            (str(tmp_path / "builtin_b"), "folder", 1),
        )

    # Multiple non-builtin folders and files are allowed
    in_memory_db.execute(
        "INSERT INTO library_sources (source_path, source_type, is_builtin) VALUES (?, ?, ?);",
        (str(tmp_path / "ext_1"), "folder", 0),
    )
    in_memory_db.execute(
        "INSERT INTO library_sources (source_path, source_type, is_builtin) VALUES (?, ?, ?);",
        (str(tmp_path / "standalone.pklz"), "file", 0),
    )

    # Rollback to V4 drops library_sources and preserves pklz_catalog + pklz_track_cache
    assert v5_manager.rollback_to(MIGRATION_V4_VERSION) == 1
    assert v5_manager.current_version() == MIGRATION_V4_VERSION

    table_row = in_memory_db.query_one(
        "SELECT count(*) AS cnt FROM sqlite_master WHERE type='table' AND name='library_sources';"
    )
    assert table_row is not None and table_row["cnt"] == 0
    assert repo.get_by_path(pklz_file) is not None
    assert repo.get_track_cache(pklz_file) == (2048, ["Track 1", "Track 2"])


def test_catalog_repository_source_crud_and_builtin_promotion(
    in_memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify CatalogRepository source CRUD and promoting an external folder to built-in without UNIQUE conflict."""
    MigrationManager(in_memory_db, migrations=ALL_MIGRATIONS).apply_all()
    repo = CatalogRepository(in_memory_db)

    builtin_dir = tmp_path / "builtin_db"
    external_dir = tmp_path / "external_db"
    standalone_file = tmp_path / "single.pklz"

    # Upsert external folder and standalone file
    ext_src = repo.upsert_source(external_dir, LibrarySourceType.FOLDER, is_builtin=False)
    file_src = repo.upsert_source(standalone_file, LibrarySourceType.FILE, is_builtin=False)
    assert isinstance(ext_src, LibrarySourceRecord)
    assert ext_src.source_path == external_dir.resolve()
    assert ext_src.source_type == LibrarySourceType.FOLDER
    assert ext_src.is_builtin is False
    assert file_src.source_type == LibrarySourceType.FILE

    # Set initial built-in source
    builtin_src = repo.set_builtin_source(builtin_dir)
    assert builtin_src.source_path == builtin_dir.resolve()
    assert builtin_src.source_type == LibrarySourceType.FOLDER
    assert builtin_src.is_builtin is True

    # list_sources returns built-in first and supports type filtering
    all_sources = repo.list_sources()
    assert len(all_sources) == 3
    assert all_sources[0].is_builtin is True
    assert all_sources[0].source_path == builtin_dir.resolve()
    assert len(repo.list_sources(source_type=LibrarySourceType.FOLDER)) == 2
    assert len(repo.list_sources(source_type=LibrarySourceType.FILE)) == 1

    # Promote an already-linked external folder to built-in without UNIQUE conflict
    promoted = repo.set_builtin_source(external_dir)
    assert promoted.source_path == external_dir.resolve()
    assert promoted.is_builtin is True

    demoted = repo.get_source_by_path(builtin_dir)
    assert demoted is not None
    assert demoted.is_builtin is False

    # Delete source by path
    assert repo.delete_source_by_path(standalone_file) is True
    assert repo.get_source_by_path(standalone_file) is None
    assert repo.delete_source_by_path(standalone_file) is False

    # Verify LibrarySyncResult domain model constructs with sensible defaults
    sync_result = LibrarySyncResult()
    assert sync_result.discovered_files == 0
    assert sync_result.failed_files == ()
    assert sync_result.availability_map == {}


def test_catalog_repository_delete_by_paths_chunks_over_500_items(
    in_memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify delete_by_paths deletes >1000 paths cleanly in 500-item chunks without hitting SQLite variable limits."""
    MigrationManager(in_memory_db, migrations=ALL_MIGRATIONS).apply_all()
    repo = CatalogRepository(in_memory_db)

    paths = [tmp_path / f"db_{idx:04d}.pklz" for idx in range(1050)]
    with in_memory_db.transaction() as conn:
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
