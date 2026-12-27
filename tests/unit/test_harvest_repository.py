"""Unit tests for HarvestRepository."""
from __future__ import annotations

import pytest

from src.core.config.models import (
    ConfigurationError,
    HarvestItemStatus,
    HarvestSourceType,
    HarvestTask,
    HarvestTaskStatus,
)
from src.core.database.connection import DatabaseError, DatabaseManager
from src.core.database.harvest_repository import (
    DuplicateHarvestTaskError,
    HarvestItemUpsertSpec,
    HarvestRepository,
)


def test_harvest_repository_enqueue_and_duplicate_rejection(
    memory_db: DatabaseManager,
) -> None:
    """Verify task enqueueing, retrieval, status filtering, and duplicate rejection."""
    repo = HarvestRepository(memory_db)

    task = repo.enqueue_task(
        raw_url="https://youtube.com/@ArchiveChannel?si=123",
        normalized_url="https://www.youtube.com/@ArchiveChannel",
        source_type=HarvestSourceType.YTDLP_URL,
        prefix_label="@ArchiveChannel",
        title="Archive Channel",
    )

    assert task.id is not None
    assert task.status == HarvestTaskStatus.PENDING
    assert task.prefix_label == "@ArchiveChannel"
    assert task.title == "Archive Channel"

    with pytest.raises(DuplicateHarvestTaskError, match="already queued"):
        repo.enqueue_task(
            raw_url="https://youtube.com/@ArchiveChannel",
            normalized_url="https://www.youtube.com/@ArchiveChannel",
            source_type=HarvestSourceType.YTDLP_URL,
            prefix_label="@ArchiveChannel",
        )

    repo.update_task_metadata(
        task.id, title="Renamed Channel", prefix_label="@Renamed", total_items=25
    )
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

    running_tasks = repo.list_tasks(status=HarvestTaskStatus.RUNNING)
    assert len(running_tasks) == 1
    assert running_tasks[0].id == task.id

    completed_tasks = repo.list_tasks(status=HarvestTaskStatus.COMPLETED)
    assert len(completed_tasks) == 0


def test_harvest_repository_items_cascade_and_deduplication(
    memory_db: DatabaseManager,
) -> None:
    """Verify item upsert, deduplication queries, and foreign key cascade deletion."""
    repo = HarvestRepository(memory_db)

    task = repo.enqueue_task(
        raw_url="https://example.com/audio",
        normalized_url="https://example.com/audio",
        source_type=HarvestSourceType.WEB_DIRECTORY,
        prefix_label="web_audio",
    )
    assert task.id is not None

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

    assert not repo.is_item_fingerprinted("track_001")
    count = repo.mark_items_fingerprinted(
        ["track_001"], pklz_filename="web_audio-1.pklz"
    )
    assert count == 1
    assert repo.is_item_fingerprinted("track_001")
    assert not repo.is_item_fingerprinted("track_002")

    dedup_set = repo.get_fingerprinted_item_keys(
        ["track_001", "track_002", "track_999"]
    )
    assert dedup_set == {"track_001"}

    assert len(repo.list_items_for_task(task.id)) == 2
    assert repo.delete_task(task.id) is True
    assert repo.list_items_for_task(task.id) == []


def test_harvest_repository_upsert_items_batch_atomic_and_rollback(
    memory_db: DatabaseManager,
) -> None:
    """Verify upsert_items_batch persists all items atomically and rolls back on error."""
    repo = HarvestRepository(memory_db)

    task = repo.enqueue_task(
        raw_url="https://example.com/playlist",
        normalized_url="https://example.com/playlist",
        source_type=HarvestSourceType.YTDLP_URL,
        prefix_label="playlist",
    )
    assert task.id is not None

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

    count = repo.upsert_items_batch(specs)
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


def test_harvest_repository_sql_injection_prevented(
    memory_db: DatabaseManager,
) -> None:
    """Verify parameterized queries prevent SQL injection in HarvestRepository."""
    repo = HarvestRepository(memory_db)

    malicious_url = "https://example.com/test'; DROP TABLE harvest_queue; --"
    malicious_title = "Title'; DROP TABLE harvest_items; --"
    malicious_prefix = "prefix'; DROP TABLE harvest_queue; --"
    malicious_key = "key'; DROP TABLE harvest_items; --"

    task = repo.enqueue_task(
        raw_url=malicious_url,
        normalized_url=malicious_url,
        source_type=HarvestSourceType.YTDLP_URL,
        prefix_label=malicious_prefix,
        title=malicious_title,
    )
    assert task.id is not None

    item = repo.upsert_item(
        task_id=task.id,
        item_key=malicious_key,
        title=malicious_title,
        source_url=malicious_url,
    )
    assert item.item_key == malicious_key

    assert repo.get_task_by_id(task.id) is not None
    assert len(repo.list_items_for_task(task.id)) == 1


def test_harvest_task_partial_status_and_failed_items_validation() -> None:
    """Verify HarvestTaskStatus.PARTIAL and HarvestTask.failed_items bounds."""
    task = HarvestTask(
        id=1,
        raw_url="https://example.com/list",
        normalized_url="https://example.com/list",
        source_type=HarvestSourceType.YTDLP_URL,
        prefix_label="list",
        status=HarvestTaskStatus.PARTIAL,
        total_items=10,
        completed_items=8,
        failed_items=2,
    )
    assert task.status == HarvestTaskStatus.PARTIAL
    assert task.status.value == "partial"
    assert task.failed_items == 2

    with pytest.raises(ConfigurationError, match="failed_items must be >= 0"):
        HarvestTask(
            id=2,
            raw_url="https://example.com/list",
            normalized_url="https://example.com/list",
            source_type=HarvestSourceType.YTDLP_URL,
            prefix_label="list",
            failed_items=-1,
        )


def test_harvest_repository_resilience_lifecycle_and_reset(
    memory_db: DatabaseManager,
) -> None:
    """Verify PARTIAL status, failed_items, mark_items_downloaded/failed/fingerprinted, and reset."""
    repo = HarvestRepository(memory_db)

    task = repo.enqueue_task(
        raw_url="https://example.com/album",
        normalized_url="https://example.com/album",
        source_type=HarvestSourceType.YTDLP_URL,
        prefix_label="album",
        title="Album",
    )
    assert task.id is not None
    assert task.failed_items == 0

    repo.upsert_items_batch(
        [
            HarvestItemUpsertSpec(
                task_id=task.id,
                item_key="yt:track_ok",
                title="Track OK",
                source_url="https://example.com/ok",
            ),
            HarvestItemUpsertSpec(
                task_id=task.id,
                item_key="yt:track_fail",
                title="Track Fail",
                source_url="https://example.com/fail",
            ),
            HarvestItemUpsertSpec(
                task_id=task.id,
                item_key="yt:track_staged",
                title="Track Staged",
                source_url="https://example.com/staged",
            ),
        ]
    )

    # Mark downloaded with staged local_path
    downloaded_count = repo.mark_items_downloaded(
        {
            "yt:track_ok": "/tmp/.staging_task_1/aaa/ok.m4a",
            "yt:track_staged": "/tmp/.staging_task_1/ccc/staged.m4a",
        }
    )
    assert downloaded_count == 2
    assert repo.mark_items_downloaded({}) == 0

    items_by_key = {it.item_key: it for it in repo.list_items_for_task(task.id)}
    assert items_by_key["yt:track_ok"].status == HarvestItemStatus.DOWNLOADED
    assert items_by_key["yt:track_ok"].local_path == "/tmp/.staging_task_1/aaa/ok.m4a"
    assert items_by_key["yt:track_ok"].error_message == ""

    # Mark failed keyed by item_key
    failed_count = repo.mark_items_failed(
        {"yt:track_fail": "HTTP Error 404: Not Found"}
    )
    assert failed_count == 1
    assert repo.mark_items_failed({}) == 0

    items_by_key = {it.item_key: it for it in repo.list_items_for_task(task.id)}
    assert items_by_key["yt:track_fail"].status == HarvestItemStatus.FAILED
    assert items_by_key["yt:track_fail"].error_message == "HTTP Error 404: Not Found"

    # Mark fingerprinted clears error_message and local_path
    repo.mark_items_failed({"yt:track_ok": "previous transient timeout"})
    fp_count = repo.mark_items_fingerprinted(
        ["yt:track_ok"], pklz_filename="album-1.pklz"
    )
    assert fp_count == 1
    items_by_key = {it.item_key: it for it in repo.list_items_for_task(task.id)}
    assert items_by_key["yt:track_ok"].status == HarvestItemStatus.FINGERPRINTED
    assert items_by_key["yt:track_ok"].pklz_filename == "album-1.pklz"
    assert items_by_key["yt:track_ok"].error_message == ""
    assert items_by_key["yt:track_ok"].local_path == ""

    # Update task progress with failed_items and PARTIAL status
    repo.update_task_progress(task.id, completed_items=1, skipped_items=0, failed_items=1)
    repo.update_task_status(
        task.id, HarvestTaskStatus.PARTIAL, error_message="1 track failed"
    )
    partial_task = repo.get_task_by_id(task.id)
    assert partial_task is not None
    assert partial_task.status == HarvestTaskStatus.PARTIAL
    assert partial_task.completed_items == 1
    assert partial_task.failed_items == 1
    assert partial_task.error_message == "1 track failed"
    assert [t.id for t in repo.list_tasks(status=HarvestTaskStatus.PARTIAL)] == [task.id]

    # Reset task to pending resets failed_items, task error_message, and FAILED items only
    repo.reset_task_to_pending(task.id)
    reset_task = repo.get_task_by_id(task.id)
    assert reset_task is not None
    assert reset_task.status == HarvestTaskStatus.PENDING
    assert reset_task.failed_items == 0
    assert reset_task.error_message == ""

    items_after_reset = {it.item_key: it for it in repo.list_items_for_task(task.id)}
    assert items_after_reset["yt:track_fail"].status == HarvestItemStatus.PENDING
    assert items_after_reset["yt:track_fail"].error_message == ""
    assert items_after_reset["yt:track_ok"].status == HarvestItemStatus.FINGERPRINTED
    assert items_after_reset["yt:track_staged"].status == HarvestItemStatus.DOWNLOADED
