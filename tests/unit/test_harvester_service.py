"""Unit tests for HarvesterService queue management, crawling, backoff, and disk compilation."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src.core.config.constants import MAX_QUEUE_LINKS
from src.core.config.models import (
    AppSettings,
    BrowserCookieSource,
    DownloadResilienceConfig,
    HarvestItemStatus,
    HarvestSourceType,
    HarvestTaskStatus,
    PklzCatalogEntry,
    WorkspacePaths,
)
from src.core.database.catalog_repository import CatalogRepository
from src.core.database.connection import DatabaseManager
from src.core.database.harvest_repository import HarvestRepository
from src.core.database.settings_repository import SettingsRepository
from src.core.fingerprinter.builder import (
    FingerprintBatchResult,
    FingerprintBuilderService,
    PklzInspectionStats,
)
from src.core.harvester.audio_splitter import (
    AudioSplitDirectorySummary,
    AudioSplitterService,
)
from src.core.harvester.service import (
    DownloadErrorCategory,
    HarvesterCallbacks,
    HarvesterService,
    HarvestRunSummary,
    classify_download_error,
)
from src.core.harvester.web_crawler import WebDirectoryCrawler
from src.core.harvester.ytdlp_adapter import YtDlpAdapter, YtDlpError


def _make_harvester_service(
    memory_db: DatabaseManager,
    tmp_path: Path,
    *,
    splitter: MagicMock | None = None,
    builder: MagicMock | None = None,
    crawler: MagicMock | None = None,
    ytdlp_adapter: MagicMock | None = None,
    keep_downloaded_audio: bool = False,
    split_long_audio: bool = True,
) -> tuple[HarvesterService, HarvestRepository, SettingsRepository, AppSettings]:
    harvest_repo = HarvestRepository(memory_db)
    catalog_repo = CatalogRepository(memory_db)
    settings_repo = SettingsRepository(memory_db, base_dir=tmp_path)

    paths = WorkspacePaths.default(tmp_path)
    paths.ensure_directories()
    settings = AppSettings(
        paths=paths,
        keep_downloaded_audio=keep_downloaded_audio,
        split_long_audio=split_long_audio,
        max_concurrent_downloads=1,
        download_request_delay_seconds=0.0,
    )
    settings_repo.save(settings)

    mock_splitter = splitter or MagicMock(spec=AudioSplitterService)
    mock_builder = builder or MagicMock(spec=FingerprintBuilderService)
    mock_crawler = crawler or MagicMock(spec=WebDirectoryCrawler)
    mock_ytdlp = ytdlp_adapter or MagicMock(spec=YtDlpAdapter)

    service = HarvesterService(
        harvest_repo=harvest_repo,
        catalog_repo=catalog_repo,
        settings_repo=settings_repo,
        splitter=mock_splitter,
        builder=mock_builder,
        crawler=mock_crawler,
        ytdlp_factory=lambda _cookies, _resilience, _on_log: mock_ytdlp,
    )
    return service, harvest_repo, settings_repo, settings


def _make_batch_result(pklz_path: Path, prefix: str = "archive", track_count: int = 1) -> FingerprintBatchResult:
    pklz_path.parent.mkdir(parents=True, exist_ok=True)
    pklz_path.write_bytes(b"PKLZ")
    return FingerprintBatchResult(
        batch_index=1,
        pklz_path=pklz_path,
        stats=PklzInspectionStats(
            file_path=pklz_path,
            track_count=track_count,
            total_hashes=150,
            stored_hashes=150,
            dropped_hashes=0,
            dropped_percent=0.0,
            sample_rate=11025,
            hashbits=20,
            bucketsize=100,
            maxtime=16384,
            file_size_bytes=4,
            sha256_hash="0" * 64,
        ),
        catalog_entry=PklzCatalogEntry(
            file_path=pklz_path,
            file_name=pklz_path.name,
            prefix_label=prefix,
            batch_index=1,
            track_count=track_count,
            total_hashes=150,
            file_size_bytes=4,
            sha256_hash="0" * 64,
        ),
        unreadable_files=(),
        elapsed_seconds=0.25,
    )


# ==============================================================================
# Lifecycle & Queue CRUD Tests
# ==============================================================================


def test_harvester_pause_resume_stop_lifecycle(memory_db: DatabaseManager, tmp_path: Path) -> None:
    """Verify pause/resume/stop controls manage gate state accurately without hanging."""
    service, _, _, _ = _make_harvester_service(memory_db, tmp_path)

    assert service.is_paused is False
    assert service.is_running is False

    service.pause()
    assert service.is_paused is True

    service.resume()
    assert service.is_paused is False
    service.wait_if_paused()  # Should return immediately when not paused

    # Calling stop while paused unblocks wait_if_paused cleanly
    service.pause()
    service.stop()
    assert service.is_paused is False
    service.wait_if_paused()


def test_harvester_queue_crud_import_export(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify link normalization, deduplication, file import/export, reset, and task removal."""
    service, harvest_repo, _, _ = _make_harvester_service(memory_db, tmp_path)

    added = service.add_links([
        "  @ChannelOne   https://example.com/archive/track.mp3  ",
        "@ChannelOne",  # Duplicate after normalization
        "",
    ])
    assert len(added) == 2
    assert added[0].source_type == HarvestSourceType.YTDLP_URL
    assert added[1].source_type == HarvestSourceType.WEB_DIRECTORY
    assert len(service.list_queue()) == 2

    # Export and verify content
    export_file = tmp_path / "exports" / "queue.txt"
    exported_count = service.export_links_to_file(export_file)
    assert exported_count == 2
    assert "@ChannelOne" in export_file.read_text(encoding="utf-8")

    # Import new link via file (and skip missing file gracefully)
    assert service.import_links_from_file(tmp_path / "missing.txt") == []
    import_file = tmp_path / "import.txt"
    import_file.write_text("https://example.com/audio/\n", encoding="utf-8")
    imported = service.import_links_from_file(import_file)
    assert len(imported) == 1

    # Mark first task completed, second failed, reset second to pending, clear completed
    harvest_repo.update_task_status(added[0].id, HarvestTaskStatus.COMPLETED)
    harvest_repo.update_task_status(
        added[1].id, HarvestTaskStatus.FAILED, error_message="err")
    service.reset_task_to_pending(added[1].id)

    cleared = service.clear_completed_tasks()
    assert cleared == 1
    remaining = service.list_queue()
    assert len(remaining) == 2
    assert {t.id for t in remaining} == {added[1].id, imported[0].id}
    assert next(t for t in remaining if t.id ==
                added[1].id).status == HarvestTaskStatus.PENDING

    assert service.remove_task(imported[0].id) is True
    assert service.remove_task(999999) is False


# ==============================================================================
# Queue Pipeline Execution Tests
# ==============================================================================


def test_run_queue_ytdlp_vertical_slice(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify full YTDLP task execution, fingerprinting, callbacks, and staging cleanup."""
    mock_ytdlp = MagicMock(spec=YtDlpAdapter)
    mock_splitter = MagicMock(spec=AudioSplitterService)
    mock_builder = MagicMock(spec=FingerprintBuilderService)

    service, _, _, settings = _make_harvester_service(
        memory_db,
        tmp_path,
        splitter=mock_splitter,
        builder=mock_builder,
        ytdlp_adapter=mock_ytdlp,
    )

    tasks = service.add_links(["https://www.youtube.com/watch?v=abc123XYZ"])
    assert len(tasks) == 1

    mock_ytdlp.extract_info.return_value = {
        "title": "Sample Broadcast",
        "entries": [
            {"id": "track_1", "title": "Track One",
                "webpage_url": "https://www.youtube.com/watch?v=track_1", "duration": 95},
        ],
    }

    captured_staging_dirs: list[Path] = []

    def _fake_download(url: str, output_dir: Path, **kwargs: object) -> Path:
        captured_staging_dirs.append(output_dir)
        dl = output_dir / "track_1.mp3"
        dl.write_bytes(b"MP3DATA")
        return dl

    mock_ytdlp.download_track.side_effect = _fake_download

    def _fake_split(folder: Path, **kwargs: object) -> AudioSplitDirectorySummary:
        audio_files = tuple(sorted(folder.rglob("*.mp3")))
        return AudioSplitDirectorySummary(
            total_audio_files=len(audio_files),
            files_split=0,
            pieces_created=0,
            unreadable_files=0,
            resulting_files=audio_files,
            source_map={p: (p,) for p in audio_files},
        )

    mock_splitter.process_directory.side_effect = _fake_split
    expected_pklz = settings.paths.db_dir / "sample_broadcast_01.pklz"
    mock_builder.build_batches.side_effect = lambda audio_files, **_kw: [
        replace(_make_batch_result(expected_pklz), compiled_files=tuple(audio_files))
    ]

    logs: list[str] = []
    statuses: list[str] = []
    progress_calls: list[tuple[int, int, str]] = []
    task_updates: list[int] = []
    callbacks = HarvesterCallbacks(
        on_log=logs.append,
        on_status=statuses.append,
        on_progress=lambda c, t, m: progress_calls.append((c, t, m)),
        on_task_updated=task_updates.append,
    )

    summary = service.run_queue(callbacks=callbacks)

    assert isinstance(summary, HarvestRunSummary)
    assert summary.tasks_completed == 1
    assert summary.tasks_skipped == 0
    assert summary.tasks_failed == 0
    assert summary.was_stopped is False
    assert summary.pklz_files_created == (expected_pklz,)

    refreshed = service.list_queue()[0]
    assert refreshed.status == HarvestTaskStatus.COMPLETED
    assert refreshed.id in task_updates
    assert any("Created sample_broadcast_01.pklz" in m for m in logs)
    assert len(captured_staging_dirs) == 1
    assert captured_staging_dirs[0].parent.parent == settings.paths.archive_dir
    assert captured_staging_dirs[0].parent.name == f".staging_task_{tasks[0].id}"
    assert not any(p.name.startswith(".staging_task_")
                   for p in settings.paths.archive_dir.iterdir())


def test_run_queue_web_directory_direct_file_and_audio_retention(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify WEB_DIRECTORY direct audio download skips crawl and retains originals when configured."""
    mock_crawler = MagicMock(spec=WebDirectoryCrawler)
    mock_splitter = MagicMock(spec=AudioSplitterService)
    mock_builder = MagicMock(spec=FingerprintBuilderService)

    service, _, _, settings = _make_harvester_service(
        memory_db,
        tmp_path,
        splitter=mock_splitter,
        builder=mock_builder,
        crawler=mock_crawler,
        keep_downloaded_audio=True,
    )

    service.add_links(["https://archive.example.org/radio/show_part1.mp3"])

    def _fake_web_dl(url: str, target_path: Path, **kwargs: object) -> Path:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_bytes(b"RAW_AUDIO_BYTES")
        return target_path

    mock_crawler.download_file.side_effect = _fake_web_dl
    mock_splitter.process_directory.side_effect = lambda folder, **kw: AudioSplitDirectorySummary(
        total_audio_files=1,
        files_split=0,
        pieces_created=0,
        unreadable_files=0,
        resulting_files=tuple(folder.rglob("*.mp3")),
        source_map={p: (p,) for p in folder.rglob("*.mp3")},
    )
    mock_builder.build_batches.side_effect = lambda audio_files, **_kw: [
        replace(
            _make_batch_result(settings.paths.db_dir / "web_01.pklz"),
            compiled_files=tuple(audio_files),
        )
    ]

    summary = service.run_queue()

    assert summary.tasks_completed == 1
    mock_crawler.crawl.assert_not_called()
    mock_crawler.download_file.assert_called_once()

    # Original file must be copied to archive_dir/<prefix> prior to splitting/staging cleanup
    archived_files = list(settings.paths.archive_dir.rglob("show_part1.mp3"))
    assert len(archived_files) == 1
    assert archived_files[0].read_bytes() == b"RAW_AUDIO_BYTES"


def test_run_queue_ytdlp_fallback_to_web_crawler_and_rate_limit_backoff(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify yt-dlp extraction failure falls back to web crawler and 429 triggers backoff recovery."""
    mock_ytdlp = MagicMock(spec=YtDlpAdapter)
    mock_crawler = MagicMock(spec=WebDirectoryCrawler)
    mock_splitter = MagicMock(spec=AudioSplitterService)
    mock_builder = MagicMock(spec=FingerprintBuilderService)

    service, _, _, settings = _make_harvester_service(
        memory_db,
        tmp_path,
        splitter=mock_splitter,
        builder=mock_builder,
        crawler=mock_crawler,
        ytdlp_adapter=mock_ytdlp,
    )

    service.add_links(["https://files.example.org/vault/page"])
    mock_ytdlp.extract_info.side_effect = YtDlpError("Unsupported URL")
    mock_crawler.crawl.return_value = [
        ("https://files.example.org/vault/track.mp3", "20250101")]

    attempts = {"count": 0}

    def _flaky_download(url: str, target_path: Path, **kwargs: object) -> Path:
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("HTTP 429 Too Many Requests")
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_bytes(b"RECOVERED")
        return target_path

    mock_crawler.download_file.side_effect = _flaky_download
    mock_splitter.process_directory.side_effect = lambda folder, **kw: AudioSplitDirectorySummary(
        total_audio_files=1,
        files_split=0,
        pieces_created=0,
        unreadable_files=0,
        resulting_files=tuple(folder.rglob("*.mp3")),
        source_map={p: (p,) for p in folder.rglob("*.mp3")},
    )
    mock_builder.build_batches.side_effect = lambda audio_files, **_kw: [
        replace(
            _make_batch_result(settings.paths.db_dir / "vault_01.pklz"),
            compiled_files=tuple(audio_files),
        )
    ]

    backoff_events: list[tuple[float, str]] = []
    callbacks = HarvesterCallbacks(
        on_backoff=lambda secs, msg: backoff_events.append((secs, msg)))

    with patch.object(HarvesterService, "_cooperative_sleep", return_value=False):
        summary = service.run_queue(callbacks=callbacks)

    assert summary.tasks_completed == 1
    assert attempts["count"] == 2
    assert len(backoff_events) == 1
    assert "429" in backoff_events[0][1]


def test_run_queue_skip_stop_and_task_failure_resilience(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify skip_current skips active link cleanly, task errors mark FAILED, and stop aborts loop."""
    mock_ytdlp = MagicMock(spec=YtDlpAdapter)
    service, _, _, _ = _make_harvester_service(
        memory_db, tmp_path, ytdlp_adapter=mock_ytdlp
    )

    tasks = service.add_links([
        "https://www.youtube.com/watch?v=skip_me",
        "https://www.youtube.com/watch?v=fail_me",
        "https://www.youtube.com/watch?v=stop_me",
    ])
    assert len(tasks) == 3

    def _extract_side_effect(url: str, **kwargs: object) -> dict:
        if "skip_me" in url:
            service.skip_current()
            return {"id": "s1", "title": "Skip", "entries": [{"id": "s1", "title": "S"}]}
        if "fail_me" in url:
            raise RuntimeError("Fatal extractor failure")
        service.stop()
        return {"id": "st1", "title": "Stop", "entries": []}

    mock_ytdlp.extract_info.side_effect = _extract_side_effect

    summary = service.run_queue()

    assert summary.tasks_skipped == 1
    assert summary.tasks_failed == 1
    assert summary.was_stopped is True

    by_url = {t.normalized_url: t for t in service.list_queue()}
    assert by_url["https://www.youtube.com/watch?v=skip_me"].status == HarvestTaskStatus.SKIPPED
    failed_task = by_url["https://www.youtube.com/watch?v=fail_me"]
    assert failed_task.status == HarvestTaskStatus.FAILED
    assert "Fatal extractor failure" in (failed_task.error_message or "")


# ==============================================================================
# Standalone Local Disk Folder ("Audio on Disk") Tests
# ==============================================================================


def test_run_local_disk_folder_builds_and_handles_empty_folder(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify run_local_disk_folder handles empty folders, split_override, and batch compilation."""
    mock_splitter = MagicMock(spec=AudioSplitterService)
    mock_builder = MagicMock(spec=FingerprintBuilderService)

    service, _, _, settings = _make_harvester_service(
        memory_db,
        tmp_path,
        splitter=mock_splitter,
        builder=mock_builder,
        split_long_audio=True,
    )

    source_dir = tmp_path / "radio_tapes"
    source_dir.mkdir()

    # 1. Empty folder returns [] without invoking builder
    mock_splitter.process_directory.return_value = AudioSplitDirectorySummary(
        total_audio_files=0,
        files_split=0,
        pieces_created=0,
        unreadable_files=0,
        resulting_files=(),
    )
    assert service.run_local_disk_folder(source_dir) == []
    mock_builder.build_batches.assert_not_called()

    # 2. Populated folder respects split_override=False and prefix slugification
    audio_file = source_dir / "tape_01.wav"
    audio_file.write_bytes(b"RIFF")
    mock_splitter.process_directory.return_value = AudioSplitDirectorySummary(
        total_audio_files=1,
        files_split=0,
        pieces_created=0,
        unreadable_files=0,
        resulting_files=(audio_file,),
    )
    expected_batch = _make_batch_result(
        settings.paths.db_dir / "custom_label_01.pklz")
    mock_builder.build_batches.return_value = [expected_batch]

    results = service.run_local_disk_folder(
        source_folder=source_dir,
        prefix_label="Custom Label!",
        split_override=False,
    )

    assert len(results) == 1
    assert results[0].pklz_path == expected_batch.pklz_path
    assert mock_splitter.process_directory.call_args.kwargs["split_enabled"] is False
    assert mock_builder.build_batches.call_args.kwargs["archive_prefix"] == "Custom_Label"


def test_harvester_add_links_strips_comments_preserves_fragments_and_enforces_cap(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify full-line and space-delimited inline # comments are ignored while #fragments and capacity hold."""
    service, harvest_repo, _, _ = _make_harvester_service(memory_db, tmp_path)

    links_file = tmp_path / "batch_links.txt"
    links_file.write_text(
        "\n".join([
            "   # full line multi word comment should never enqueue",
            "https://archive.org/details/sample # inline comment ignored words",
            "https://example.com/files/#track-list",
            "",
        ]),
        encoding="utf-8",
    )

    imported = service.import_links_from_file(links_file)
    assert [t.raw_url for t in imported] == [
        "https://archive.org/details/sample",
        "https://example.com/files/#track-list",
    ]

    # Multiline raw_inputs string containing inline & leading comments
    direct = service.add_links([
        "# multiline comment header\nhttps://example.org/a.mp3 # trailing note ignored"
    ])
    assert [t.raw_url for t in direct] == ["https://example.org/a.mp3"]

    # Fill queue up to MAX_QUEUE_LINKS - 1 and verify comments do not consume remaining capacity
    current_count = len(harvest_repo.list_tasks())
    for idx in range(MAX_QUEUE_LINKS - 1 - current_count):
        harvest_repo.enqueue_task(
            raw_url=f"https://fill.example/{idx}",
            normalized_url=f"https://fill.example/{idx}",
            source_type=HarvestSourceType.WEB_DIRECTORY,
            prefix_label=f"fill_{idx}",
            title=f"fill_{idx}",
        )

    capped = service.add_links([
        "# comment must not use slot",
        "https://keep-me.example/one # trailing comment",
        "https://overflow.example/two",
    ])
    assert [t.raw_url for t in capped] == ["https://keep-me.example/one"]
    assert len(service.list_queue()) == MAX_QUEUE_LINKS


def test_harvester_default_ytdlp_factory_propagates_bundled_ffmpeg_location(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Default run_queue() passes BinaryLocator-resolved FFmpeg parent dir to yt-dlp, or omits it when absent."""
    from src.core.process.binary_locator import BinaryLocator
    from src.core.process.runner import SilentProcessRunner

    harvest_repo = HarvestRepository(memory_db)
    catalog_repo = CatalogRepository(memory_db)
    settings_repo = SettingsRepository(memory_db, base_dir=tmp_path)
    paths = WorkspacePaths.default(tmp_path)
    paths.ensure_directories()
    settings_repo.save(
        AppSettings(paths=paths, max_concurrent_downloads=1, split_long_audio=False)
    )

    mock_locator = MagicMock(spec=BinaryLocator)
    resolved_ffmpeg = tmp_path / "_internal" / "bin" / "ffmpeg"
    mock_locator.locate.return_value = resolved_ffmpeg
    splitter = AudioSplitterService(runner=SilentProcessRunner(), locator=mock_locator)
    builder = MagicMock(spec=FingerprintBuilderService)

    service = HarvesterService(
        harvest_repo=harvest_repo,
        catalog_repo=catalog_repo,
        settings_repo=settings_repo,
        splitter=splitter,
        builder=builder,
    )
    task = service.add_links(["https://www.youtube.com/watch?v=ffmpegLoc1"])[0]

    captured_opts: list[dict[str, object]] = []

    def _fake_ydl_init(opts: dict[str, object]) -> MagicMock:
        captured_opts.append(dict(opts))
        mock_ydl = MagicMock()
        mock_ydl.__enter__.return_value = mock_ydl
        mock_ydl.extract_info.return_value = {"id": "ffmpegLoc1", "title": "T", "entries": []}
        return mock_ydl

    with patch("yt_dlp.YoutubeDL", side_effect=_fake_ydl_init):
        service.run_queue()
    assert len(captured_opts) == 1
    assert captured_opts[0]["ffmpeg_location"] == str(resolved_ffmpeg.parent)

    # When BinaryLocator cannot find ffmpeg, ffmpeg_location is omitted without error
    captured_opts.clear()
    mock_locator.locate.return_value = None
    service.reset_task_to_pending(task.id)
    with patch("yt_dlp.YoutubeDL", side_effect=_fake_ydl_init):
        service.run_queue()
    assert len(captured_opts) == 1
    assert "ffmpeg_location" not in captured_opts[0]


def test_run_local_disk_folder_logs_per_batch_stats_and_unreadable_count(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """run_local_disk_folder logs per-batch pklz name, track count, hash count, and unreadable count."""
    mock_splitter = MagicMock(spec=AudioSplitterService)
    mock_builder = MagicMock(spec=FingerprintBuilderService)

    service, _, _, settings = _make_harvester_service(
        memory_db,
        tmp_path,
        splitter=mock_splitter,
        builder=mock_builder,
        split_long_audio=False,
    )

    source_dir = tmp_path / "local_tracks"
    source_dir.mkdir()
    good_file = source_dir / "good.mp3"
    bad_file = source_dir / "bad.mp3"
    good_file.write_bytes(b"GOOD")
    bad_file.write_bytes(b"BAD")

    mock_splitter.process_directory.return_value = AudioSplitDirectorySummary(
        total_audio_files=2,
        files_split=0,
        pieces_created=0,
        unreadable_files=0,
        resulting_files=(good_file, bad_file),
    )
    batch_res = replace(
        _make_batch_result(
            settings.paths.db_dir / "local_tracks-1.pklz",
            prefix="local_tracks",
            track_count=1,
        ),
        unreadable_files=(bad_file,),
    )
    mock_builder.build_batches.return_value = [batch_res]

    logs: list[str] = []
    service.run_local_disk_folder(
        source_folder=source_dir,
        callbacks=HarvesterCallbacks(on_log=logs.append),
    )

    assert any(
        "local_tracks-1.pklz" in line and "1 tracks" in line and "150 hashes" in line
        for line in logs
    )
    assert any("1 unreadable" in line for line in logs)


def test_run_queue_honors_skip_already_fingerprinted_setting(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify run_queue skips fingerprinted items when setting is True and re-downloads when False."""
    mock_ytdlp = MagicMock(spec=YtDlpAdapter)
    mock_splitter = MagicMock(spec=AudioSplitterService)
    mock_builder = MagicMock(spec=FingerprintBuilderService)
    mock_crawler = MagicMock(spec=WebDirectoryCrawler)

    service, harvest_repo, settings_repo, settings = _make_harvester_service(
        memory_db,
        tmp_path,
        splitter=mock_splitter,
        builder=mock_builder,
        crawler=mock_crawler,
        ytdlp_adapter=mock_ytdlp,
    )

    task = service.add_links(["https://www.youtube.com/watch?v=skipTest123"])[0]
    mock_ytdlp.extract_info.return_value = {
        "title": "Skip Test",
        "entries": [
            {
                "id": "track_dup",
                "title": "Duplicate Track",
                "webpage_url": "https://www.youtube.com/watch?v=track_dup",
                "duration": 60,
            }
        ],
    }

    def _fake_download(url: str, output_dir: Path, **kwargs: object) -> Path:
        dl = output_dir / "track_dup.mp3"
        dl.write_bytes(b"MP3DATA")
        return dl

    mock_ytdlp.download_track.side_effect = _fake_download
    mock_splitter.process_directory.side_effect = lambda folder, **kw: AudioSplitDirectorySummary(
        total_audio_files=len(list(folder.rglob("*.mp3"))),
        files_split=0,
        pieces_created=0,
        unreadable_files=0,
        resulting_files=tuple(sorted(folder.rglob("*.mp3"))),
        source_map={p: (p,) for p in folder.rglob("*.mp3")},
    )
    mock_builder.build_batches.side_effect = lambda audio_files, **_kw: [
        replace(
            _make_batch_result(settings.paths.db_dir / "skip_test-1.pklz"),
            compiled_files=tuple(audio_files),
        )
    ]

    # First run fingerprints track_dup
    service.run_queue()
    assert mock_ytdlp.download_track.call_count == 1

    # Second run with skip_already_fingerprinted=True skips download
    mock_ytdlp.download_track.reset_mock()
    service.reset_task_to_pending(task.id)
    settings_repo.save(replace(settings, skip_already_fingerprinted=True))
    service.run_queue()
    mock_ytdlp.download_track.assert_not_called()

    # Third run with skip_already_fingerprinted=False re-downloads and re-fingerprints
    service.reset_task_to_pending(task.id)
    settings_repo.save(replace(settings, skip_already_fingerprinted=False))
    service.run_queue()
    assert mock_ytdlp.download_track.call_count == 1


def test_run_queue_closes_crawler_in_finally(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify run_queue closes WebDirectoryCrawler in finally after completing tasks."""
    mock_ytdlp = MagicMock(spec=YtDlpAdapter)
    mock_crawler = MagicMock(spec=WebDirectoryCrawler)
    mock_splitter = MagicMock(spec=AudioSplitterService)
    mock_builder = MagicMock(spec=FingerprintBuilderService)

    service, _, _, _ = _make_harvester_service(
        memory_db,
        tmp_path,
        splitter=mock_splitter,
        builder=mock_builder,
        crawler=mock_crawler,
        ytdlp_adapter=mock_ytdlp,
    )

    service.add_links(["https://www.youtube.com/playlist?list=PLbatch123"])
    mock_ytdlp.extract_info.return_value = {
        "title": "Batch Playlist",
        "entries": [
            {"id": "b1", "title": "Song 1", "webpage_url": "https://youtu.be/b1"},
            {"id": "b2", "title": "Song 2", "webpage_url": "https://youtu.be/b2"},
        ],
    }
    mock_ytdlp.download_track.side_effect = lambda url, output_dir, **kw: (
        (output_dir / f"{url.rsplit('/', 1)[-1]}.mp3").write_bytes(b"MP3")
        or (output_dir / f"{url.rsplit('/', 1)[-1]}.mp3")
    )
    mock_splitter.process_directory.side_effect = lambda folder, **kw: AudioSplitDirectorySummary(
        total_audio_files=0,
        files_split=0,
        pieces_created=0,
        unreadable_files=0,
        resulting_files=(),
    )

    service.run_queue()
    mock_crawler.close.assert_called_once()


def test_run_queue_stages_in_archive_dir_and_preserves_staging_on_stop(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify Harvester stages tasks under archive_dir/.staging_task_{id}/{hash}/ and preserves staging on stop()."""
    mock_ytdlp = MagicMock(spec=YtDlpAdapter)
    mock_splitter = MagicMock(spec=AudioSplitterService)
    mock_builder = MagicMock(spec=FingerprintBuilderService)

    service, harvest_repo, _, settings = _make_harvester_service(
        memory_db,
        tmp_path,
        splitter=mock_splitter,
        builder=mock_builder,
        ytdlp_adapter=mock_ytdlp,
    )

    task = service.add_links(["https://www.youtube.com/watch?v=stopMidTask"])[0]
    mock_ytdlp.extract_info.return_value = {
        "title": "Stop Mid Task",
        "entries": [
            {
                "id": "stop_1",
                "title": "Stop Track",
                "webpage_url": "https://www.youtube.com/watch?v=stop_1",
            }
        ],
    }

    captured_dirs: list[Path] = []

    def _download_then_stop(url: str, output_dir: Path, **kwargs: object) -> Path:
        captured_dirs.append(output_dir)
        staged = output_dir / "stop_1.mp3"
        staged.write_bytes(b"PARTIAL_AUDIO")
        service.stop()
        return staged

    mock_ytdlp.download_track.side_effect = _download_then_stop

    summary = service.run_queue()

    assert summary.was_stopped is True
    assert len(captured_dirs) == 1
    assert captured_dirs[0].parent.parent == settings.paths.archive_dir
    assert captured_dirs[0].parent.name == f".staging_task_{task.id}"
    assert captured_dirs[0].exists()
    refreshed = harvest_repo.get_task_by_id(task.id)
    assert refreshed is not None
    assert refreshed.status == HarvestTaskStatus.STOPPED


def test_run_local_disk_folder_streams_catalog_entries_per_batch_and_skips_none(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """run_local_disk_folder forwards non-None batch catalog entries via on_catalog_entry_added."""
    mock_splitter = MagicMock(spec=AudioSplitterService)
    mock_builder = MagicMock(spec=FingerprintBuilderService)

    service, _, _, settings = _make_harvester_service(
        memory_db,
        tmp_path,
        splitter=mock_splitter,
        builder=mock_builder,
        split_long_audio=False,
    )

    source_dir = tmp_path / "multi_batch_disk"
    source_dir.mkdir()
    audio = source_dir / "track.wav"
    audio.write_bytes(b"RIFF")

    mock_splitter.process_directory.return_value = AudioSplitDirectorySummary(
        total_audio_files=1,
        files_split=0,
        pieces_created=0,
        unreadable_files=0,
        resulting_files=(audio,),
    )

    b1 = _make_batch_result(settings.paths.db_dir / "disk-1.pklz", prefix="disk")
    b2_none = replace(
        _make_batch_result(settings.paths.db_dir / "disk-2.pklz", prefix="disk"),
        batch_index=2,
        catalog_entry=None,
    )
    b3 = replace(
        _make_batch_result(settings.paths.db_dir / "disk-3.pklz", prefix="disk"),
        batch_index=3,
    )

    def _fake_build_batches(**kwargs: object) -> list[FingerprintBatchResult]:
        on_batch_built = kwargs.get("on_batch_built")
        assert callable(on_batch_built)
        for batch in (b1, b2_none, b3):
            on_batch_built(batch)
        return [b1, b2_none, b3]

    mock_builder.build_batches.side_effect = _fake_build_batches

    streamed: list[PklzCatalogEntry] = []
    callbacks = HarvesterCallbacks(on_catalog_entry_added=streamed.append)

    results = service.run_local_disk_folder(
        source_folder=source_dir,
        prefix_label="disk",
        callbacks=callbacks,
    )

    assert len(results) == 3
    assert streamed == [b1.catalog_entry, b3.catalog_entry]


def test_run_queue_streams_catalog_entries_across_multiple_tasks_and_skips_none(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """run_queue streams catalog entries per batch before subsequent queue tasks execute."""
    mock_ytdlp = MagicMock(spec=YtDlpAdapter)
    mock_splitter = MagicMock(spec=AudioSplitterService)
    mock_builder = MagicMock(spec=FingerprintBuilderService)

    service, _, _, settings = _make_harvester_service(
        memory_db,
        tmp_path,
        splitter=mock_splitter,
        builder=mock_builder,
        ytdlp_adapter=mock_ytdlp,
    )

    tasks = service.add_links([
        "https://www.youtube.com/watch?v=taskOne111",
        "https://www.youtube.com/watch?v=taskTwo222",
    ])
    assert len(tasks) == 2

    def _fake_extract(url: str, **kwargs: object) -> dict[str, object]:
        if "taskOne111" in url:
            return {
                "title": "Task One",
                "entries": [{"id": "t1", "title": "T1", "webpage_url": url}],
            }
        return {
            "title": "Task Two",
            "entries": [{"id": "t2", "title": "T2", "webpage_url": url}],
        }

    mock_ytdlp.extract_info.side_effect = _fake_extract

    def _fake_download(url: str, output_dir: Path, **kwargs: object) -> Path:
        f = output_dir / "track.mp3"
        f.write_bytes(b"MP3")
        return f

    mock_ytdlp.download_track.side_effect = _fake_download
    mock_splitter.process_directory.side_effect = lambda folder, **kw: AudioSplitDirectorySummary(
        total_audio_files=1,
        files_split=0,
        pieces_created=0,
        unreadable_files=0,
        resulting_files=tuple(sorted(folder.rglob("*.mp3"))),
        source_map={p: (p,) for p in folder.rglob("*.mp3")},
    )

    b_task1 = _make_batch_result(settings.paths.db_dir / "Task_One-1.pklz", prefix="Task_One")
    b_task1_none = replace(
        _make_batch_result(settings.paths.db_dir / "Task_One-2.pklz", prefix="Task_One"),
        batch_index=2,
        catalog_entry=None,
    )
    b_task2 = _make_batch_result(settings.paths.db_dir / "Task_Two-1.pklz", prefix="Task_Two")

    def _fake_build_batches(**kwargs: object) -> list[FingerprintBatchResult]:
        prefix = kwargs["archive_prefix"]
        audio_files = tuple(kwargs["audio_files"])
        on_batch_built = kwargs.get("on_batch_built")
        assert callable(on_batch_built)
        batches = (
            [replace(b_task1, compiled_files=audio_files), b_task1_none]
            if prefix == "Task_One"
            else [replace(b_task2, compiled_files=audio_files)]
        )
        for batch in batches:
            on_batch_built(batch)
        return batches

    mock_builder.build_batches.side_effect = _fake_build_batches

    timeline: list[str] = []
    streamed: list[PklzCatalogEntry] = []

    callbacks = HarvesterCallbacks(
        on_task_updated=lambda tid: timeline.append(f"task:{tid}"),
        on_catalog_entry_added=lambda entry: (
            streamed.append(entry),
            timeline.append(f"entry:{entry.file_name}"),
        ),
    )

    summary = service.run_queue(callbacks=callbacks)

    assert summary.tasks_completed == 2
    assert streamed == [b_task1.catalog_entry, b_task2.catalog_entry]
    # Task 1's entry must arrive before Task 2 even starts running
    assert timeline.index("entry:Task_One-1.pklz") < timeline.index(f"task:{tasks[1].id}")


# ==============================================================================
# Task 4.1: Error Classification, Resilience Wiring, Backoff & Deferred Pass
# ==============================================================================


def test_classify_download_error_anchored_and_immune_to_embedded_urls() -> None:
    """Verify anchored regex classification ignores URLs/IDs containing robot/404/403/429."""
    assert (
        classify_download_error(
            YtDlpError(
                "Failed downloading https://example.com/robot-404-video?id=429: socket timed out"
            )
        )
        == DownloadErrorCategory.TRANSIENT_NETWORK
    )
    assert (
        classify_download_error(YtDlpError("ERROR: HTTP Error 429: Too Many Requests"))
        == DownloadErrorCategory.RATE_LIMIT
    )
    assert (
        classify_download_error(YtDlpError("Sign in to confirm you're not a bot"))
        == DownloadErrorCategory.RATE_LIMIT
    )
    assert (
        classify_download_error(YtDlpError("HTTP Error 403: Forbidden"))
        == DownloadErrorCategory.FORBIDDEN
    )
    assert (
        classify_download_error(YtDlpError("HTTP Error 404: Not Found"))
        == DownloadErrorCategory.PERMANENT
    )
    assert (
        classify_download_error(YtDlpError("Video unavailable: Private video"))
        == DownloadErrorCategory.PERMANENT
    )
    assert (
        classify_download_error(YtDlpError("HTTP Error 503: Service Unavailable"))
        == DownloadErrorCategory.TRANSIENT_NETWORK
    )


def test_harvester_wires_resilience_config_into_ytdlp_and_crawler_factories(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify run_queue passes DownloadResilienceConfig and on_log to ytdlp_factory and crawler_factory."""
    harvest_repo = HarvestRepository(memory_db)
    catalog_repo = CatalogRepository(memory_db)
    settings_repo = SettingsRepository(memory_db, base_dir=tmp_path)
    paths = WorkspacePaths.default(tmp_path)
    paths.ensure_directories()
    settings_repo.save(
        AppSettings(
            paths=paths,
            max_concurrent_downloads=2,
            download_socket_timeout_seconds=45,
            download_max_retries=3,
            download_force_ipv4=False,
            download_request_delay_seconds=0.0,
            split_long_audio=False,
        )
    )

    seen_ytdlp_configs: list[DownloadResilienceConfig] = []
    seen_crawler_configs: list[DownloadResilienceConfig] = []
    mock_ytdlp = MagicMock(spec=YtDlpAdapter)
    mock_ytdlp.extract_info.return_value = {"id": "v1", "title": "Empty", "entries": []}
    mock_crawler = MagicMock(spec=WebDirectoryCrawler)

    service = HarvesterService(
        harvest_repo=harvest_repo,
        catalog_repo=catalog_repo,
        settings_repo=settings_repo,
        splitter=MagicMock(spec=AudioSplitterService),
        builder=MagicMock(spec=FingerprintBuilderService),
        ytdlp_factory=lambda _c, res, _log: (seen_ytdlp_configs.append(res) or mock_ytdlp),
        crawler_factory=lambda res: (seen_crawler_configs.append(res) or mock_crawler),
    )
    service.add_links(["https://www.youtube.com/watch?v=cfgTest1"])
    service.run_queue()

    expected = DownloadResilienceConfig(
        socket_timeout_seconds=45,
        max_retries=3,
        force_ipv4=False,
        request_delay_seconds=0.0,
    )
    assert seen_ytdlp_configs == [expected]
    assert seen_crawler_configs == [expected]
    mock_crawler.close.assert_called_once()


def test_discovery_retries_transient_timeout_without_crawler_fallback(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Discovery retries transient timeouts up to max_retries and never falls back to web crawler."""
    mock_ytdlp = MagicMock(spec=YtDlpAdapter)
    mock_crawler = MagicMock(spec=WebDirectoryCrawler)
    service, _, settings_repo, settings = _make_harvester_service(
        memory_db, tmp_path, crawler=mock_crawler, ytdlp_adapter=mock_ytdlp
    )
    settings_repo.save(
        replace(settings, download_max_retries=2, download_request_delay_seconds=0.0)
    )
    service.add_links(["https://www.youtube.com/playlist?list=PL_TIMEOUT"])

    attempts = {"count": 0}

    def _flaky_extract(url: str, **kwargs: object) -> dict:
        attempts["count"] += 1
        if attempts["count"] <= 2:
            raise YtDlpError("socket timed out")
        return {"id": "ok", "title": "Recovered", "entries": []}

    mock_ytdlp.extract_info.side_effect = _flaky_extract

    with patch.object(HarvesterService, "_cooperative_sleep", return_value=False):
        summary = service.run_queue()

    assert attempts["count"] == 3
    assert summary.tasks_completed == 1
    mock_crawler.crawl.assert_not_called()


def test_rate_limit_429_bounded_to_three_cycles_and_fails_without_deferral(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """429 rate-limit pauses at most 3 cycles (capped at 120s) then marks FAILED without deferred pass."""
    mock_ytdlp = MagicMock(spec=YtDlpAdapter)
    mock_splitter = MagicMock(spec=AudioSplitterService)
    mock_builder = MagicMock(spec=FingerprintBuilderService)
    service, harvest_repo, settings_repo, settings = _make_harvester_service(
        memory_db,
        tmp_path,
        splitter=mock_splitter,
        builder=mock_builder,
        ytdlp_adapter=mock_ytdlp,
    )
    settings_repo.save(
        replace(settings, download_request_delay_seconds=0.0, max_concurrent_downloads=1)
    )
    task = service.add_links(["https://www.youtube.com/watch?v=rateLimit429"])[0]
    mock_ytdlp.extract_info.return_value = {
        "title": "Rate Limited",
        "entries": [{"id": "rl1", "title": "Track RL", "webpage_url": "https://youtu.be/rl1"}],
    }
    mock_ytdlp.download_track.side_effect = YtDlpError("HTTP Error 429: Too Many Requests")

    backoff_delays: list[float] = []
    banners: list[tuple[str, bool]] = []
    callbacks = HarvesterCallbacks(
        on_backoff=lambda secs, _msg: backoff_delays.append(secs),
        on_retry_banner=lambda msg, vis: banners.append((msg, vis)),
    )

    with patch.object(
        HarvesterService, "_cooperative_sleep", return_value=False
    ):
        summary = service.run_queue(callbacks=callbacks)

    # 1 initial attempt + 3 backoff retries = 4 total attempts, then FAILED (never deferred)
    assert mock_ytdlp.download_track.call_count == 4
    assert len(backoff_delays) == 3
    assert all(d <= 120.0 for d in backoff_delays)
    assert summary.tasks_failed == 1
    refreshed = harvest_repo.get_task_by_id(task.id)
    assert refreshed is not None
    assert refreshed.status == HarvestTaskStatus.FAILED
    assert refreshed.failed_items == 1
    items = harvest_repo.list_items_for_task(task.id)
    assert items[0].status == HarvestItemStatus.FAILED
    assert not any("Retrying" in msg for msg, _ in banners)


def test_forbidden_403_retries_per_track_without_extending_global_backoff(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """HTTP 403 retries bounded per-track without touching global _backoff_until for sibling tracks."""
    mock_ytdlp = MagicMock(spec=YtDlpAdapter)
    mock_splitter = MagicMock(spec=AudioSplitterService)
    mock_builder = MagicMock(spec=FingerprintBuilderService)
    service, harvest_repo, settings_repo, settings = _make_harvester_service(
        memory_db,
        tmp_path,
        splitter=mock_splitter,
        builder=mock_builder,
        ytdlp_adapter=mock_ytdlp,
    )
    settings_repo.save(
        replace(settings, download_request_delay_seconds=0.0, max_concurrent_downloads=2)
    )
    task = service.add_links(["https://www.youtube.com/playlist?list=PL403"])[0]
    mock_ytdlp.extract_info.return_value = {
        "title": "Forbidden Mix",
        "entries": [
            {"id": "f403", "title": "Forbidden Track", "webpage_url": "https://youtu.be/f403"},
            {"id": "ok1", "title": "Good Track", "webpage_url": "https://youtu.be/ok1"},
        ],
    }

    def _download(url: str, output_dir: Path, **kwargs: object) -> Path:
        if "f403" in url:
            raise YtDlpError("HTTP Error 403: Forbidden")
        out = output_dir / "ok1.mp3"
        out.write_bytes(b"OK")
        return out

    mock_ytdlp.download_track.side_effect = _download
    mock_splitter.process_directory.side_effect = lambda folder, **kw: AudioSplitDirectorySummary(
        total_audio_files=1,
        files_split=0,
        pieces_created=0,
        unreadable_files=0,
        resulting_files=tuple(sorted(folder.rglob("*.mp3"))),
        source_map={p: (p,) for p in folder.rglob("*.mp3")},
    )
    mock_builder.build_batches.side_effect = lambda audio_files, output_dir, archive_prefix, **kw: [
        replace(
            _make_batch_result(output_dir / f"{archive_prefix}-1.pklz", prefix=archive_prefix),
            compiled_files=tuple(audio_files),
        )
    ]

    backoff_events: list[tuple[float, str]] = []
    with patch.object(HarvesterService, "_cooperative_sleep", return_value=False):
        summary = service.run_queue(
            callbacks=HarvesterCallbacks(
                on_backoff=lambda s, m: backoff_events.append((s, m))
            )
        )

    assert backoff_events == []
    assert service._backoff_until == 0.0
    assert summary.tasks_partial == 1
    items_by_id = {it.title: it for it in harvest_repo.list_items_for_task(task.id)}
    assert items_by_id["Forbidden Track"].status == HarvestItemStatus.FAILED
    assert items_by_id["Good Track"].status == HarvestItemStatus.FINGERPRINTED


def test_transient_timeout_defers_to_sequential_pass_with_expanded_timeout_and_banner(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Transient network failure defers to concurrency-1 pass with expanded timeout up to 120s."""
    harvest_repo = HarvestRepository(memory_db)
    catalog_repo = CatalogRepository(memory_db)
    settings_repo = SettingsRepository(memory_db, base_dir=tmp_path)
    paths = WorkspacePaths.default(tmp_path)
    paths.ensure_directories()
    settings_repo.save(
        AppSettings(
            paths=paths,
            max_concurrent_downloads=2,
            download_socket_timeout_seconds=70,  # 70 * 2 = 140 -> capped at 120
            download_max_retries=1,
            download_request_delay_seconds=0.0,
            split_long_audio=False,
        )
    )

    seen_timeouts: list[int] = []
    attempts_by_url: dict[str, int] = {}

    def _make_adapter(
        _cookies: BrowserCookieSource,
        resilience: DownloadResilienceConfig,
        _on_log: object,
    ) -> MagicMock:
        seen_timeouts.append(resilience.socket_timeout_seconds)
        adapter = MagicMock(spec=YtDlpAdapter)
        adapter.extract_info.return_value = {
            "title": "Deferred Album",
            "entries": [
                {"id": "t_ok", "title": "Fast", "webpage_url": "https://youtu.be/t_ok"},
                {"id": "t_slow", "title": "Slow", "webpage_url": "https://youtu.be/t_slow"},
            ],
        }

        def _dl(url: str, output_dir: Path, **kwargs: object) -> Path:
            attempts_by_url[url] = attempts_by_url.get(url, 0) + 1
            if "t_slow" in url and attempts_by_url[url] == 1:
                raise YtDlpError("socket timed out")
            out = output_dir / f"{url.rsplit('/', 1)[-1]}.mp3"
            out.write_bytes(b"AUDIO")
            return out

        adapter.download_track.side_effect = _dl
        return adapter

    mock_splitter = MagicMock(spec=AudioSplitterService)
    mock_splitter.process_directory.side_effect = lambda folder, **kw: AudioSplitDirectorySummary(
        total_audio_files=len(list(folder.rglob("*.mp3"))),
        files_split=0,
        pieces_created=0,
        unreadable_files=0,
        resulting_files=tuple(sorted(folder.rglob("*.mp3"))),
        source_map={p: (p,) for p in folder.rglob("*.mp3")},
    )
    mock_builder = MagicMock(spec=FingerprintBuilderService)
    mock_builder.build_batches.side_effect = lambda audio_files, output_dir, archive_prefix, **kw: [
        replace(
            _make_batch_result(
                output_dir / f"{archive_prefix}-1.pklz",
                prefix=archive_prefix,
                track_count=len(audio_files),
            ),
            compiled_files=tuple(audio_files),
        )
    ]

    service = HarvesterService(
        harvest_repo=harvest_repo,
        catalog_repo=catalog_repo,
        settings_repo=settings_repo,
        splitter=mock_splitter,
        builder=mock_builder,
        crawler=MagicMock(spec=WebDirectoryCrawler),
        ytdlp_factory=_make_adapter,
    )
    service.add_links(["https://www.youtube.com/playlist?list=PL_DEFER"])

    banners: list[tuple[str, bool]] = []
    summary = service.run_queue(
        callbacks=HarvesterCallbacks(
            on_retry_banner=lambda msg, vis: banners.append((msg, vis))
        )
    )

    assert summary.tasks_completed == 1
    assert attempts_by_url["https://youtu.be/t_slow"] == 2
    assert 120 in seen_timeouts
    assert any("Retrying 1 timed-out track" in msg and vis for msg, vis in banners)
    assert banners[-1] == ("", False)


# ==============================================================================
# Task 4.2: Isolated Staging, Attribution, Cumulative PARTIAL, Resume & Cancel
# ==============================================================================


def test_partial_retry_preserves_partial_status_skips_fingerprinted_and_uses_overwrite_false(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify PARTIAL retry passes overwrite=False, skips already-fingerprinted even when setting is False, and never downgrades PARTIAL to FAILED."""
    mock_ytdlp = MagicMock(spec=YtDlpAdapter)
    mock_splitter = MagicMock(spec=AudioSplitterService)
    mock_builder = MagicMock(spec=FingerprintBuilderService)
    service, harvest_repo, settings_repo, settings = _make_harvester_service(
        memory_db,
        tmp_path,
        splitter=mock_splitter,
        builder=mock_builder,
        ytdlp_adapter=mock_ytdlp,
    )
    settings_repo.save(replace(settings, skip_already_fingerprinted=False))

    task = service.add_links(["https://www.youtube.com/playlist?list=PL_PARTIAL"])[0]
    mock_ytdlp.extract_info.return_value = {
        "title": "Partial Pack",
        "entries": [
            {"id": "p_ok", "title": "Good Track", "webpage_url": "https://youtu.be/p_ok"},
            {"id": "p_bad", "title": "Bad Track", "webpage_url": "https://youtu.be/p_bad"},
        ],
    }

    fail_p_bad = {"flag": True}

    def _download(url: str, output_dir: Path, **kwargs: object) -> Path:
        if "p_bad" in url and fail_p_bad["flag"]:
            raise YtDlpError("HTTP Error 404: Not Found")
        out = output_dir / f"{url.rsplit('/', 1)[-1]}.mp3"
        out.write_bytes(b"MP3")
        return out

    mock_ytdlp.download_track.side_effect = _download
    mock_splitter.process_directory.side_effect = lambda folder, **kw: AudioSplitDirectorySummary(
        total_audio_files=len(list(folder.rglob("*.mp3"))),
        files_split=0,
        pieces_created=0,
        unreadable_files=0,
        resulting_files=tuple(sorted(folder.rglob("*.mp3"))),
        source_map={p: (p,) for p in folder.rglob("*.mp3")},
    )

    overwrite_flags: list[bool] = []

    def _build(**kwargs: object) -> list[FingerprintBatchResult]:
        overwrite_flags.append(bool(kwargs.get("overwrite", True)))
        audio_files = tuple(kwargs["audio_files"])
        pklz_name = f"Partial_Pack-1_{len(overwrite_flags)}.pklz"
        return [
            replace(
                _make_batch_result(
                    settings.paths.db_dir / pklz_name,
                    prefix="Partial_Pack",
                    track_count=len(audio_files),
                ),
                compiled_files=audio_files,
            )
        ]

    mock_builder.build_batches.side_effect = _build

    # First run: 1 succeeds, 1 fails -> PARTIAL
    summary1 = service.run_queue()
    assert summary1.tasks_partial == 1
    assert summary1.tasks_completed == 0
    assert overwrite_flags == [False]
    t1 = harvest_repo.get_task_by_id(task.id)
    assert t1 is not None
    assert t1.status == HarvestTaskStatus.PARTIAL
    assert t1.completed_items == 1
    assert t1.failed_items == 1

    # Second run (Retry Failed): p_bad fails AGAIN, skip_already_fingerprinted=False
    # Must skip p_ok and KEEP status PARTIAL (never downgrade to FAILED)
    mock_ytdlp.download_track.reset_mock()
    summary2 = service.run_queue(retry_failed_only=True)
    assert mock_ytdlp.download_track.call_count == 1
    assert "p_bad" in mock_ytdlp.download_track.call_args.kwargs["url"]
    assert summary2.tasks_partial == 1
    assert summary2.tasks_failed == 0
    t2 = harvest_repo.get_task_by_id(task.id)
    assert t2 is not None
    assert t2.status == HarvestTaskStatus.PARTIAL
    assert t2.completed_items == 1
    assert t2.failed_items == 1

    # Third run (Retry Failed): p_bad succeeds -> COMPLETED with error_message cleared
    fail_p_bad["flag"] = False
    summary3 = service.run_queue(retry_failed_only=True)
    assert summary3.tasks_completed == 1
    assert overwrite_flags == [False, False]
    t3 = harvest_repo.get_task_by_id(task.id)
    assert t3 is not None
    assert t3.status == HarvestTaskStatus.COMPLETED
    assert t3.completed_items == 2
    assert t3.failed_items == 0
    items_by_title = {it.title: it for it in harvest_repo.list_items_for_task(task.id)}
    assert items_by_title["Bad Track"].status == HarvestItemStatus.FINGERPRINTED
    assert items_by_title["Bad Track"].error_message == ""


def test_split_and_unreadable_attribution_marks_only_compiled_items_fingerprinted(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify split pieces attribute to their source item_key and unreadable tracks are marked FAILED."""
    mock_ytdlp = MagicMock(spec=YtDlpAdapter)
    mock_splitter = MagicMock(spec=AudioSplitterService)
    mock_builder = MagicMock(spec=FingerprintBuilderService)
    service, harvest_repo, _, settings = _make_harvester_service(
        memory_db,
        tmp_path,
        splitter=mock_splitter,
        builder=mock_builder,
        ytdlp_adapter=mock_ytdlp,
    )

    task = service.add_links(["https://www.youtube.com/playlist?list=PL_ATTR"])[0]
    mock_ytdlp.extract_info.return_value = {
        "title": "Split Attr",
        "entries": [
            {"id": "long1", "title": "Long Track", "webpage_url": "https://youtu.be/long1"},
            {"id": "bad1", "title": "Corrupt Track", "webpage_url": "https://youtu.be/bad1"},
        ],
    }

    def _download(url: str, output_dir: Path, **kwargs: object) -> Path:
        out = output_dir / f"{url.rsplit('/', 1)[-1]}.mp3"
        out.write_bytes(b"MP3")
        return out

    mock_ytdlp.download_track.side_effect = _download

    def _fake_split(folder: Path, **kwargs: object) -> AudioSplitDirectorySummary:
        long_src = next(folder.rglob("long1.mp3"))
        bad_src = next(folder.rglob("bad1.mp3"))
        p1 = long_src.with_name("long1_split_000m-006m.mp3")
        p2 = long_src.with_name("long1_split_006m-012m.mp3")
        p1.write_bytes(b"P1")
        p2.write_bytes(b"P2")
        long_src.unlink()
        return AudioSplitDirectorySummary(
            total_audio_files=2,
            files_split=1,
            pieces_created=2,
            unreadable_files=0,
            resulting_files=(p1, p2, bad_src),
            source_map={long_src: (p1, p2), bad_src: (bad_src,)},
        )

    mock_splitter.process_directory.side_effect = _fake_split

    def _fake_build(**kwargs: object) -> list[FingerprintBatchResult]:
        files = list(kwargs["audio_files"])
        compiled = tuple(f for f in files if "long1" in f.name)
        unreadable = tuple(f for f in files if "bad1" in f.name)
        return [
            replace(
                _make_batch_result(
                    settings.paths.db_dir / "Split_Attr-1.pklz",
                    prefix="Split_Attr",
                    track_count=len(compiled),
                ),
                compiled_files=compiled,
                unreadable_files=unreadable,
            )
        ]

    mock_builder.build_batches.side_effect = _fake_build

    summary = service.run_queue()
    assert summary.tasks_partial == 1
    items_by_title = {it.title: it for it in harvest_repo.list_items_for_task(task.id)}
    assert items_by_title["Long Track"].status == HarvestItemStatus.FINGERPRINTED
    assert items_by_title["Long Track"].pklz_filename == "Split_Attr-1.pklz"
    assert items_by_title["Corrupt Track"].status == HarvestItemStatus.FAILED
    assert "Unreadable" in items_by_title["Corrupt Track"].error_message


def test_stopped_resume_reuses_staged_files_and_clear_completed_protects_partial(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify STOPPED resume reuses intact staged files, Clear Completed keeps PARTIAL, and remove_task cleans staging."""
    mock_ytdlp = MagicMock(spec=YtDlpAdapter)
    mock_splitter = MagicMock(spec=AudioSplitterService)
    mock_builder = MagicMock(spec=FingerprintBuilderService)
    service, harvest_repo, _, settings = _make_harvester_service(
        memory_db,
        tmp_path,
        splitter=mock_splitter,
        builder=mock_builder,
        ytdlp_adapter=mock_ytdlp,
    )

    task_resume = service.add_links(["https://www.youtube.com/playlist?list=PL_RESUME"])[0]
    task_partial = service.add_links(["https://www.youtube.com/watch?v=keepPartial"])[0]
    task_done = service.add_links(["https://www.youtube.com/watch?v=clearDone"])[0]
    task_remove = service.add_links(["https://www.youtube.com/watch?v=removeWithStaging"])[0]

    harvest_repo.update_task_status(task_partial.id, HarvestTaskStatus.PARTIAL)
    harvest_repo.update_task_status(task_done.id, HarvestTaskStatus.COMPLETED)

    # Clear Completed deletes COMPLETED/SKIPPED but retains PARTIAL
    cleared = service.clear_completed_tasks()
    assert cleared == 1
    assert harvest_repo.get_task_by_id(task_partial.id) is not None
    assert harvest_repo.get_task_by_id(task_done.id) is None

    # remove_task cleans up preserved .staging_task_{id} directory
    orphan_staging = settings.paths.archive_dir / f".staging_task_{task_remove.id}"
    orphan_staging.mkdir(parents=True, exist_ok=True)
    (orphan_staging / "leftover.part").write_bytes(b"PART")
    assert service.remove_task(task_remove.id) is True
    assert not orphan_staging.exists()

    # Stop mid-batch after downloading track 1, then resume and verify track 1 is NOT re-downloaded
    mock_ytdlp.extract_info.return_value = {
        "title": "Resume Pack",
        "entries": [
            {"id": "r1", "title": "R1", "webpage_url": "https://youtu.be/r1"},
            {"id": "r2", "title": "R2", "webpage_url": "https://youtu.be/r2"},
        ],
    }
    downloaded_urls: list[str] = []

    def _download(url: str, output_dir: Path, **kwargs: object) -> Path:
        downloaded_urls.append(url)
        out = output_dir / f"{url.rsplit('/', 1)[-1]}.mp3"
        out.write_bytes(b"MP3")
        if "r1" in url:
            service.stop()
        return out

    mock_ytdlp.download_track.side_effect = _download
    mock_splitter.process_directory.side_effect = lambda folder, **kw: AudioSplitDirectorySummary(
        total_audio_files=len(list(folder.rglob("*.mp3"))),
        files_split=0,
        pieces_created=0,
        unreadable_files=0,
        resulting_files=tuple(sorted(folder.rglob("*.mp3"))),
        source_map={p: (p,) for p in folder.rglob("*.mp3")},
    )
    mock_builder.build_batches.side_effect = lambda audio_files, output_dir, archive_prefix, **kw: [
        replace(
            _make_batch_result(
                output_dir / f"{archive_prefix}-1.pklz",
                prefix=archive_prefix,
                track_count=len(audio_files),
            ),
            compiled_files=tuple(audio_files),
        )
    ]

    stop_summary = service.run_queue(task_ids=[task_resume.id])
    assert stop_summary.was_stopped is True
    assert downloaded_urls == ["https://youtu.be/r1"]
    assert harvest_repo.get_task_by_id(task_resume.id).status == HarvestTaskStatus.STOPPED
    assert (settings.paths.archive_dir / f".staging_task_{task_resume.id}").is_dir()

    # Resume: r1 is already staged on disk -> only r2 is downloaded
    resume_summary = service.run_queue(task_ids=[task_resume.id])
    assert resume_summary.tasks_completed == 1
    assert downloaded_urls == ["https://youtu.be/r1", "https://youtu.be/r2"]
    assert not (settings.paths.archive_dir / f".staging_task_{task_resume.id}").exists()


def test_targeted_retry_failed_only_ignores_pending_and_cancel_teardown_is_non_blocking(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify retry_failed_only skips PENDING tasks and concurrent stop teardown does not block on stuck worker."""
    import threading
    import time

    mock_ytdlp = MagicMock(spec=YtDlpAdapter)
    service, harvest_repo, settings_repo, settings = _make_harvester_service(
        memory_db, tmp_path, ytdlp_adapter=mock_ytdlp
    )
    settings_repo.save(replace(settings, max_concurrent_downloads=2))

    pending_task = service.add_links(["https://www.youtube.com/watch?v=stayPending"])[0]
    failed_task = service.add_links(["https://www.youtube.com/playlist?list=PL_STUCK"])[0]
    harvest_repo.update_task_status(failed_task.id, HarvestTaskStatus.FAILED)

    mock_ytdlp.extract_info.return_value = {
        "title": "Stuck Pack",
        "entries": [
            {"id": "fast1", "title": "Fast", "webpage_url": "https://youtu.be/fast1"},
            {"id": "stuck2", "title": "Stuck", "webpage_url": "https://youtu.be/stuck2"},
        ],
    }

    stuck_started = threading.Event()
    release_stuck = threading.Event()

    def _download(url: str, output_dir: Path, **kwargs: object) -> Path:
        if "stuck2" in url:
            stuck_started.set()
            release_stuck.wait(timeout=3.0)
            out = output_dir / "stuck2.mp3"
            out.write_bytes(b"LATE")
            return out
        stuck_started.wait(timeout=1.0)
        service.stop()
        out = output_dir / "fast1.mp3"
        out.write_bytes(b"FAST")
        return out

    mock_ytdlp.download_track.side_effect = _download

    start = time.monotonic()
    try:
        summary = service.run_queue(retry_failed_only=True)
        elapsed = time.monotonic() - start
    finally:
        release_stuck.set()

    assert summary.was_stopped is True
    assert elapsed < 1.0
    # PENDING task was untouched by retry_failed_only=True
    assert harvest_repo.get_task_by_id(pending_task.id).status == HarvestTaskStatus.PENDING
    assert harvest_repo.get_task_by_id(failed_task.id).status == HarvestTaskStatus.STOPPED


# ==============================================================================
# YouTube Channel Normalization, Legacy Dedup, Fallback & Recursive Flattening
# ==============================================================================


def test_add_links_deduplicates_against_legacy_bare_youtube_channel_row(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Re-adding @handle or .../videos deduplicates against legacy bare-channel SQLite rows."""
    service, harvest_repo, _, _ = _make_harvester_service(memory_db, tmp_path)

    # Simulate pre-existing SQLite row saved before /videos canonicalization
    legacy_task = harvest_repo.enqueue_task(
        raw_url="@LegacyChan",
        normalized_url="https://www.youtube.com/@legacychan",
        source_type=HarvestSourceType.YTDLP_URL,
        prefix_label="@legacychan",
        title="@legacychan",
    )
    assert legacy_task.id is not None

    # Equivalent bare handle and /videos URLs must deduplicate against the legacy row
    dup_added = service.add_links([
        "@LegacyChan",
        "https://www.youtube.com/@legacychan/videos",
        "https://www.youtube.com/@legacychan/",
    ])
    assert dup_added == []
    assert len(service.list_queue()) == 1

    # Explicit non-videos tab (e.g., /shorts/) is a distinct target and must still enqueue
    shorts_added = service.add_links(["https://www.youtube.com/@LegacyChan/shorts/"])
    assert len(shorts_added) == 1
    assert shorts_added[0].normalized_url == "https://www.youtube.com/@legacychan/shorts"
    assert shorts_added[0].source_type == HarvestSourceType.YTDLP_URL


def test_discover_items_resolves_legacy_bare_channel_to_videos_tab(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Legacy persisted bare-channel tasks query .../videos during discovery."""
    mock_ytdlp = MagicMock(spec=YtDlpAdapter)
    mock_splitter = MagicMock(spec=AudioSplitterService)
    mock_builder = MagicMock(spec=FingerprintBuilderService)
    service, harvest_repo, _, _ = _make_harvester_service(
        memory_db,
        tmp_path,
        ytdlp_adapter=mock_ytdlp,
        splitter=mock_splitter,
        builder=mock_builder,
    )

    legacy_task = harvest_repo.enqueue_task(
        raw_url="@LegacyChan",
        normalized_url="https://www.youtube.com/@legacychan",
        source_type=HarvestSourceType.YTDLP_URL,
        prefix_label="@legacychan",
        title="@legacychan",
    )

    extracted_urls: list[str] = []

    def _extract(url: str, **_kwargs: object) -> dict[str, object]:
        extracted_urls.append(url)
        return {
            "_type": "playlist",
            "title": "Legacy Chan",
            "entries": [
                {"id": "vid1", "title": "Track 1", "webpage_url": "https://www.youtube.com/watch?v=vid1"},
            ],
        }

    mock_ytdlp.extract_info.side_effect = _extract
    mock_ytdlp.download_track.side_effect = lambda url, output_dir, **kw: (
        (output_dir / "vid1.mp3").write_bytes(b"AUDIO") and None
    ) or (output_dir / "vid1.mp3")
    mock_splitter.process_directory.side_effect = lambda folder, **kw: AudioSplitDirectorySummary(
        total_audio_files=1,
        files_split=0,
        pieces_created=0,
        unreadable_files=0,
        resulting_files=tuple(sorted(folder.rglob("*.mp3"))),
        source_map={p: (p,) for p in folder.rglob("*.mp3")},
    )
    mock_builder.build_batches.side_effect = lambda audio_files, output_dir, archive_prefix, **kw: [
        replace(
            _make_batch_result(output_dir / f"{archive_prefix}-1.pklz", prefix=archive_prefix, track_count=len(audio_files)),
            compiled_files=tuple(audio_files),
        )
    ]

    summary = service.run_queue(task_ids=[legacy_task.id])
    assert summary.tasks_completed == 1
    assert extracted_urls == ["https://www.youtube.com/@legacychan/videos"]


def test_discover_items_falls_back_to_root_url_on_missing_videos_tab_with_remaining_retry_budget(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Missing /videos tab falls back once to root channel URL and re-enters transient retry loop."""
    mock_ytdlp = MagicMock(spec=YtDlpAdapter)
    mock_splitter = MagicMock(spec=AudioSplitterService)
    mock_builder = MagicMock(spec=FingerprintBuilderService)
    service, harvest_repo, settings_repo, settings = _make_harvester_service(
        memory_db,
        tmp_path,
        ytdlp_adapter=mock_ytdlp,
        splitter=mock_splitter,
        builder=mock_builder,
    )
    settings_repo.save(replace(settings, download_max_retries=2))

    task = service.add_links(["@ShortsOnly"])[0]
    assert task.normalized_url == "https://www.youtube.com/@shortsonly/videos"

    extracted_urls: list[str] = []

    def _extract(url: str, **_kwargs: object) -> dict[str, object]:
        extracted_urls.append(url)
        if len(extracted_urls) == 1:
            raise YtDlpError("ERROR: [youtube:tab] This channel does not have a Videos tab")
        if len(extracted_urls) == 2:
            raise YtDlpError("HTTP Error 503: Service Unavailable")
        return {
            "_type": "playlist",
            "title": "Shorts Only",
            "entries": [
                {
                    "_type": "playlist",
                    "id": "UC_SHORTS",
                    "webpage_url": "https://www.youtube.com/@shortsonly/shorts",
                    "entries": [
                        {"id": "sh1", "title": "Short 1", "webpage_url": "https://www.youtube.com/shorts/sh1"},
                    ],
                }
            ],
        }

    mock_ytdlp.extract_info.side_effect = _extract
    mock_ytdlp.download_track.side_effect = lambda url, output_dir, **kw: (
        (output_dir / "sh1.mp3").write_bytes(b"SHORT") and None
    ) or (output_dir / "sh1.mp3")
    mock_splitter.process_directory.side_effect = lambda folder, **kw: AudioSplitDirectorySummary(
        total_audio_files=1,
        files_split=0,
        pieces_created=0,
        unreadable_files=0,
        resulting_files=tuple(sorted(folder.rglob("*.mp3"))),
        source_map={p: (p,) for p in folder.rglob("*.mp3")},
    )
    mock_builder.build_batches.side_effect = lambda audio_files, output_dir, archive_prefix, **kw: [
        replace(
            _make_batch_result(output_dir / f"{archive_prefix}-1.pklz", prefix=archive_prefix, track_count=len(audio_files)),
            compiled_files=tuple(audio_files),
        )
    ]

    with patch.object(service, "_cooperative_sleep", return_value=False):
        summary = service.run_queue(task_ids=[task.id])

    assert summary.tasks_completed == 1
    assert extracted_urls == [
        "https://www.youtube.com/@shortsonly/videos",
        "https://www.youtube.com/@shortsonly",
        "https://www.youtube.com/@shortsonly",
    ]
    assert harvest_repo.get_task_by_id(task.id).status == HarvestTaskStatus.COMPLETED


def test_discover_items_flattens_nested_playlists_skips_tab_stubs_and_guards_cycles_and_depth(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Nested playlists flatten recursively with item_key dedup, stub skipping, and cycle/depth guards."""
    mock_ytdlp = MagicMock(spec=YtDlpAdapter)
    mock_splitter = MagicMock(spec=AudioSplitterService)
    mock_builder = MagicMock(spec=FingerprintBuilderService)
    service, harvest_repo, _, _ = _make_harvester_service(
        memory_db,
        tmp_path,
        ytdlp_adapter=mock_ytdlp,
        splitter=mock_splitter,
        builder=mock_builder,
    )

    task = service.add_links(["https://www.youtube.com/playlist?list=PL_NESTED"])[0]

    # Build a cyclic playlist node to verify cycle protection
    cyclic_node: dict[str, object] = {
        "_type": "playlist",
        "id": "PL_CYCLE",
        "webpage_url": "https://www.youtube.com/playlist?list=PL_CYCLE",
        "entries": [],
    }
    cyclic_node["entries"] = [
        {"id": "v3", "title": "Cycle Track", "webpage_url": "https://www.youtube.com/watch?v=v3"},
        cyclic_node,
    ]

    # Build a deep chain exceeding max_depth=5
    deep_leaf = {"id": "too_deep", "title": "Too Deep", "webpage_url": "https://www.youtube.com/watch?v=too_deep"}
    deep_node: dict[str, object] = deep_leaf
    for level in range(7):
        deep_node = {
            "_type": "playlist",
            "id": f"PL_DEPTH_{level}",
            "webpage_url": f"https://www.youtube.com/playlist?list=PL_DEPTH_{level}",
            "entries": [deep_node],
        }

    mock_ytdlp.extract_info.return_value = {
        "_type": "playlist",
        "id": "UC_MULTI",
        "title": "Multi Tab Channel",
        "webpage_url": "https://www.youtube.com/@multitab",
        "entries": [
            {
                "_type": "playlist",
                "id": "UC_MULTI",
                "webpage_url": "https://www.youtube.com/@multitab/videos",
                "entries": [
                    {"id": "v1", "title": "Video 1", "webpage_url": "https://www.youtube.com/watch?v=v1"},
                    {"id": "v2", "title": "Video 2", "webpage_url": "https://www.youtube.com/watch?v=v2"},
                ],
            },
            {
                "_type": "multi_video",
                "id": "UC_MULTI",
                "webpage_url": "https://www.youtube.com/@multitab/shorts",
                "entries": [
                    # Duplicate of v2 must be deduplicated
                    {"id": "v2", "title": "Video 2 Dup", "webpage_url": "https://www.youtube.com/watch?v=v2"},
                    {"id": "s1", "title": "Short 1", "webpage_url": "https://www.youtube.com/shorts/s1"},
                ],
            },
            # Unresolved YoutubeTab stubs must never be dispatched as leaf tracks
            {
                "_type": "url",
                "ie_key": "YoutubeTab",
                "id": "UC_MULTI",
                "url": "https://www.youtube.com/@multitab/streams",
            },
            {
                "_type": "url_transparent",
                "ie_key": "YoutubeTab",
                "id": "UC_MULTI_RELEASES",
                "url": "https://www.youtube.com/@multitab/releases",
            },
            cyclic_node,
            deep_node,
        ],
    }

    downloaded_urls: list[str] = []

    def _download(url: str, output_dir: Path, **_kwargs: object) -> Path:
        downloaded_urls.append(url)
        fname = f"{url.rsplit('/', 1)[-1].split('=')[-1]}.mp3"
        out = output_dir / fname
        out.write_bytes(b"TRACK")
        return out

    mock_ytdlp.download_track.side_effect = _download
    mock_splitter.process_directory.side_effect = lambda folder, **kw: AudioSplitDirectorySummary(
        total_audio_files=len(list(folder.rglob("*.mp3"))),
        files_split=0,
        pieces_created=0,
        unreadable_files=0,
        resulting_files=tuple(sorted(folder.rglob("*.mp3"))),
        source_map={p: (p,) for p in folder.rglob("*.mp3")},
    )
    mock_builder.build_batches.side_effect = lambda audio_files, output_dir, archive_prefix, **kw: [
        replace(
            _make_batch_result(output_dir / f"{archive_prefix}-1.pklz", prefix=archive_prefix, track_count=len(audio_files)),
            compiled_files=tuple(audio_files),
        )
    ]

    summary = service.run_queue(task_ids=[task.id])
    assert summary.tasks_completed == 1
    assert downloaded_urls == [
        "https://www.youtube.com/watch?v=v1",
        "https://www.youtube.com/watch?v=v2",
        "https://www.youtube.com/shorts/s1",
        "https://www.youtube.com/watch?v=v3",
    ]
    persisted_items = harvest_repo.list_items_for_task(task.id)
    assert [item.item_key for item in persisted_items] == [
        "ytdlp:v1",
        "ytdlp:v2",
        "ytdlp:s1",
        "ytdlp:v3",
    ]


# ==============================================================================
# JS Runtime Caching & Actionable YouTube Warning Tests
# ==============================================================================


def test_run_queue_caches_detected_js_runtimes_for_default_factory_and_clears_after_run(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """run_queue() caches detected js_runtimes for _default_ytdlp_factory and clears it on exit."""
    from src.core.process.js_runtime import DetectedJsRuntime, JsRuntimeProbeResult

    harvest_repo = HarvestRepository(memory_db)
    catalog_repo = CatalogRepository(memory_db)
    settings_repo = SettingsRepository(memory_db, base_dir=tmp_path)
    paths = WorkspacePaths.default(tmp_path)
    paths.ensure_directories()
    settings = AppSettings(
        paths=paths,
        max_concurrent_downloads=1,
        download_request_delay_seconds=0.0,
    )
    settings_repo.save(settings)

    mock_splitter = MagicMock(spec=AudioSplitterService)
    mock_builder = MagicMock(spec=FingerprintBuilderService)
    service = HarvesterService(
        harvest_repo=harvest_repo,
        catalog_repo=catalog_repo,
        settings_repo=settings_repo,
        splitter=mock_splitter,
        builder=mock_builder,
    )
    task = service.add_links(["https://www.youtube.com/watch?v=jsTest1"])[0]

    node_path = tmp_path / "node"
    detected_probe = JsRuntimeProbeResult(
        detected=DetectedJsRuntime(
            runtime_key="node",
            display_name="Node.js",
            path=node_path,
            version="22.14.0",
        )
    )
    created_adapters: list[dict[str, object]] = []

    class _RecordingAdapter:
        def __init__(self, **kwargs: object) -> None:
            created_adapters.append(dict(kwargs))

        def extract_info(self, url: str, **_kwargs: object) -> dict[str, object]:
            return {
                "id": "jsTest1",
                "title": "JS Track",
                "webpage_url": url,
            }

        def download_track(self, url: str, output_dir: Path, **_kwargs: object) -> Path:
            out = output_dir / "jsTest1.mp3"
            out.write_bytes(b"AUDIO")
            return out

    mock_splitter.process_directory.side_effect = lambda folder, **kw: AudioSplitDirectorySummary(
        total_audio_files=1,
        files_split=0,
        pieces_created=0,
        unreadable_files=0,
        resulting_files=tuple(sorted(folder.rglob("*.mp3"))),
        source_map={p: (p,) for p in folder.rglob("*.mp3")},
    )
    mock_builder.build_batches.side_effect = lambda audio_files, output_dir, archive_prefix, **kw: [
        replace(
            _make_batch_result(output_dir / f"{archive_prefix}-1.pklz", prefix=archive_prefix, track_count=len(audio_files)),
            compiled_files=tuple(audio_files),
        )
    ]

    with (
        patch("src.core.harvester.service.detect_js_runtime", return_value=detected_probe) as mock_detect,
        patch("src.core.harvester.service.YtDlpAdapter", side_effect=_RecordingAdapter),
    ):
        summary = service.run_queue(task_ids=[task.id])

    assert summary.tasks_completed == 1
    assert mock_detect.call_count == 1
    assert len(created_adapters) >= 1
    assert all(
        call["js_runtimes"] == {"node": {"path": str(node_path)}}
        for call in created_adapters
    )
    # Active js_runtimes cache must be cleared once run_queue() finishes
    assert service._active_js_runtimes is None


def test_run_queue_warns_once_per_run_for_youtube_when_no_js_runtime_detected(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Missing JS runtime emits a single actionable Activity Log warning per run for YouTube tasks."""
    from src.core.process.js_runtime import JsRuntimeProbeResult

    mock_ytdlp = MagicMock(spec=YtDlpAdapter)
    mock_splitter = MagicMock(spec=AudioSplitterService)
    mock_builder = MagicMock(spec=FingerprintBuilderService)
    service, _, _, _ = _make_harvester_service(
        memory_db,
        tmp_path,
        ytdlp_adapter=mock_ytdlp,
        splitter=mock_splitter,
        builder=mock_builder,
    )

    # Enqueue two YouTube tasks in the same run
    tasks = service.add_links([
        "https://www.youtube.com/watch?v=ytWarn1",
        "https://www.youtube.com/watch?v=ytWarn2",
    ])
    assert len(tasks) == 2

    mock_ytdlp.extract_info.side_effect = lambda url, **kw: {
        "id": url.split("=")[-1],
        "title": "YT Track",
        "webpage_url": url,
    }
    mock_ytdlp.download_track.side_effect = lambda url, output_dir, **kw: (
        (output_dir / f"{url.split('=')[-1]}.mp3").write_bytes(b"YT") and None
    ) or (output_dir / f"{url.split('=')[-1]}.mp3")
    mock_splitter.process_directory.side_effect = lambda folder, **kw: AudioSplitDirectorySummary(
        total_audio_files=1,
        files_split=0,
        pieces_created=0,
        unreadable_files=0,
        resulting_files=tuple(sorted(folder.rglob("*.mp3"))),
        source_map={p: (p,) for p in folder.rglob("*.mp3")},
    )
    mock_builder.build_batches.side_effect = lambda audio_files, output_dir, archive_prefix, **kw: [
        replace(
            _make_batch_result(output_dir / f"{archive_prefix}-1.pklz", prefix=archive_prefix, track_count=len(audio_files)),
            compiled_files=tuple(audio_files),
        )
    ]

    logs: list[str] = []
    empty_probe = JsRuntimeProbeResult(detected=None)

    with patch("src.core.harvester.service.detect_js_runtime", return_value=empty_probe):
        summary = service.run_queue(callbacks=HarvesterCallbacks(on_log=logs.append))

    assert summary.tasks_completed == 2
    js_warnings = [
        line for line in logs if "javascript runtime" in line.lower() and "dependency doctor" in line.lower()
    ]
    assert len(js_warnings) == 1

    # Non-YouTube task should NOT emit a YouTube JS runtime warning
    non_yt_task = service.add_links(["https://archive.org/details/non_yt_item"])[0]
    non_yt_logs: list[str] = []
    with patch("src.core.harvester.service.detect_js_runtime", return_value=empty_probe):
        service.run_queue(
            callbacks=HarvesterCallbacks(on_log=non_yt_logs.append),
            task_ids=[non_yt_task.id],
        )
    assert not any("javascript runtime" in line.lower() for line in non_yt_logs)


# ==============================================================================
# Live Phase, Metadata Refresh & Cumulative Progress Callback Tests
# ==============================================================================


def test_run_queue_emits_phase_changed_and_immediate_metadata_task_updated(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """run_queue() emits ordered phase transitions with i/N and refreshes task immediately after metadata."""
    mock_ytdlp = MagicMock(spec=YtDlpAdapter)
    mock_splitter = MagicMock(spec=AudioSplitterService)
    mock_builder = MagicMock(spec=FingerprintBuilderService)
    service, harvest_repo, _, _ = _make_harvester_service(
        memory_db,
        tmp_path,
        ytdlp_adapter=mock_ytdlp,
        splitter=mock_splitter,
        builder=mock_builder,
    )

    tasks = service.add_links([
        "https://www.youtube.com/watch?v=phase1",
        "https://www.youtube.com/watch?v=phase2",
    ])
    t1, t2 = tasks[0], tasks[1]

    mock_ytdlp.extract_info.side_effect = lambda url, **kw: {
        "id": url.split("=")[-1],
        "title": f"Title {url.split('=')[-1]}",
        "entries": [
            {"id": f"{url.split('=')[-1]}_a", "title": "A", "webpage_url": f"{url}&a=1"},
            {"id": f"{url.split('=')[-1]}_b", "title": "B", "webpage_url": f"{url}&b=2"},
        ],
    }

    observed_events: list[tuple[str, object]] = []

    def _download_track(url: str, output_dir: Path, **kw: object) -> Path:
        observed_events.append(("download_start", url))
        out = output_dir / f"{url.split('=')[-1]}.mp3"
        out.write_bytes(b"MP3")
        return out

    mock_ytdlp.download_track.side_effect = _download_track
    mock_splitter.process_directory.side_effect = lambda folder, **kw: AudioSplitDirectorySummary(
        total_audio_files=2,
        files_split=0,
        pieces_created=0,
        unreadable_files=0,
        resulting_files=tuple(sorted(folder.rglob("*.mp3"))),
        source_map={p: (p,) for p in folder.rglob("*.mp3")},
    )
    mock_builder.build_batches.side_effect = lambda audio_files, output_dir, archive_prefix, **kw: [
        replace(
            _make_batch_result(
                output_dir / f"{archive_prefix}-1.pklz",
                prefix=archive_prefix,
                track_count=len(audio_files),
            ),
            compiled_files=tuple(audio_files),
        )
    ]

    phases: list[tuple[int, str, str, int, int]] = []
    metadata_update_snapshots: list[tuple[int, int, str]] = []

    def _on_phase(task_id: int, phase: str, detail: str, idx: int, total: int) -> None:
        phases.append((task_id, phase, detail, idx, total))
        observed_events.append(("phase", (task_id, phase, idx, total)))

    def _on_task_updated(task_id: int) -> None:
        refreshed = harvest_repo.get_task_by_id(task_id)
        if refreshed is not None:
            metadata_update_snapshots.append((task_id, refreshed.total_items, refreshed.prefix_label))
            observed_events.append(("task_updated", (task_id, refreshed.total_items)))

    callbacks = HarvesterCallbacks(
        on_phase_changed=_on_phase,
        on_task_updated=_on_task_updated,
    )
    summary = service.run_queue(callbacks=callbacks)
    assert summary.tasks_completed == 2

    # Check ordered phases across both tasks and final idle transition
    phase_tuples = [(tid, ph, idx, tot) for tid, ph, _detail, idx, tot in phases]
    assert phase_tuples == [
        (t1.id, "discovering", 1, 2),
        (t1.id, "downloading", 1, 2),
        (t1.id, "splitting", 1, 2),
        (t1.id, "building", 1, 2),
        (t2.id, "discovering", 2, 2),
        (t2.id, "downloading", 2, 2),
        (t2.id, "splitting", 2, 2),
        (t2.id, "building", 2, 2),
        (0, "idle", 0, 2),
    ]

    # on_task_updated with total_items=2 must fire before the first download_start for task 1
    first_meta_idx = observed_events.index(("task_updated", (t1.id, 2)))
    first_dl_idx = next(i for i, ev in enumerate(observed_events) if ev[0] == "download_start")
    assert first_meta_idx < first_dl_idx


def test_run_local_disk_folder_emits_phase_changed(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """run_local_disk_folder() emits splitting, building, and idle phases with task_id=0 and 1/1."""
    mock_splitter = MagicMock(spec=AudioSplitterService)
    mock_builder = MagicMock(spec=FingerprintBuilderService)
    service, _, _, _ = _make_harvester_service(
        memory_db,
        tmp_path,
        splitter=mock_splitter,
        builder=mock_builder,
    )

    audio_dir = tmp_path / "local_music"
    audio_dir.mkdir()
    sample = audio_dir / "track.mp3"
    sample.write_bytes(b"MP3")

    mock_splitter.process_directory.return_value = AudioSplitDirectorySummary(
        total_audio_files=1,
        files_split=0,
        pieces_created=0,
        unreadable_files=0,
        resulting_files=(sample,),
        source_map={sample: (sample,)},
    )
    mock_builder.build_batches.side_effect = lambda audio_files, output_dir, archive_prefix, **kw: [
        replace(
            _make_batch_result(
                output_dir / f"{archive_prefix}-1.pklz",
                prefix=archive_prefix,
                track_count=1,
            ),
            compiled_files=tuple(audio_files),
        )
    ]

    phases: list[tuple[int, str, str, int, int]] = []
    results = service.run_local_disk_folder(
        source_folder=audio_dir,
        prefix_label="my_disk",
        callbacks=HarvesterCallbacks(
            on_phase_changed=lambda tid, ph, detail, idx, tot: phases.append(
                (tid, ph, detail, idx, tot)
            )
        ),
    )

    assert len(results) == 1
    assert phases == [
        (0, "splitting", "my_disk", 1, 1),
        (0, "building", "my_disk", 1, 1),
        (0, "idle", "", 0, 1),
    ]


def test_partial_retry_emits_cumulative_task_progress_without_double_counting_failures(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """PARTIAL retry preserves already_fingerprinted_count and never counts failed tracks as completed."""
    mock_ytdlp = MagicMock(spec=YtDlpAdapter)
    mock_splitter = MagicMock(spec=AudioSplitterService)
    mock_builder = MagicMock(spec=FingerprintBuilderService)
    service, harvest_repo, _, _ = _make_harvester_service(
        memory_db,
        tmp_path,
        ytdlp_adapter=mock_ytdlp,
        splitter=mock_splitter,
        builder=mock_builder,
    )

    task = service.add_links(["https://www.youtube.com/playlist?list=PLpartial"])[0]
    assert task.id is not None

    # Pre-seed 1 already-fingerprinted track and mark task PARTIAL
    harvest_repo.upsert_item(
        task_id=task.id,
        item_key="ytdlp:done1",
        title="Done Track",
        source_url="https://www.youtube.com/watch?v=done1",
    )
    harvest_repo.mark_items_fingerprinted(["ytdlp:done1"], pklz_filename="prev-1.pklz")
    harvest_repo.update_task_status(task.id, HarvestTaskStatus.PARTIAL)

    mock_ytdlp.extract_info.return_value = {
        "id": "PLpartial",
        "title": "Partial Playlist",
        "entries": [
            {"id": "done1", "title": "Done Track", "webpage_url": "https://www.youtube.com/watch?v=done1"},
            {"id": "ok2", "title": "Good Track", "webpage_url": "https://www.youtube.com/watch?v=ok2"},
            {"id": "bad3", "title": "Removed Track", "webpage_url": "https://www.youtube.com/watch?v=bad3"},
        ],
    }

    def _download_track(url: str, output_dir: Path, **kw: object) -> Path:
        if "bad3" in url:
            raise YtDlpError("ERROR: Video unavailable")
        out = output_dir / "ok2.mp3"
        out.write_bytes(b"MP3")
        return out

    mock_ytdlp.download_track.side_effect = _download_track
    mock_splitter.process_directory.side_effect = lambda folder, **kw: AudioSplitDirectorySummary(
        total_audio_files=1,
        files_split=0,
        pieces_created=0,
        unreadable_files=0,
        resulting_files=tuple(sorted(folder.rglob("*.mp3"))),
        source_map={p: (p,) for p in folder.rglob("*.mp3")},
    )
    mock_builder.build_batches.side_effect = lambda audio_files, output_dir, archive_prefix, **kw: [
        replace(
            _make_batch_result(
                output_dir / f"{archive_prefix}-1.pklz",
                prefix=archive_prefix,
                track_count=len(audio_files),
            ),
            compiled_files=tuple(audio_files),
        )
    ]

    progress_events: list[tuple[int, int, int, int]] = []
    callbacks = HarvesterCallbacks(
        on_task_progress=lambda tid, comp, tot, fail: progress_events.append(
            (tid, comp, tot, fail)
        )
    )

    summary = service.run_queue(callbacks=callbacks, task_ids=[task.id], retry_failed_only=True)
    assert summary.tasks_partial == 1
    assert progress_events == [
        (task.id, 2, 3, 0),
        (task.id, 2, 3, 1),
    ]
    refreshed = harvest_repo.get_task_by_id(task.id)
    assert refreshed is not None
    assert refreshed.completed_items == 2
    assert refreshed.failed_items == 1


def test_concurrent_downloads_serialize_update_task_progress_under_state_lock(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Concurrent worker threads serialize update_task_progress calls without overlap or regressions."""
    import threading
    import time

    mock_ytdlp = MagicMock(spec=YtDlpAdapter)
    mock_splitter = MagicMock(spec=AudioSplitterService)
    mock_builder = MagicMock(spec=FingerprintBuilderService)
    service, harvest_repo, settings_repo, settings = _make_harvester_service(
        memory_db,
        tmp_path,
        ytdlp_adapter=mock_ytdlp,
        splitter=mock_splitter,
        builder=mock_builder,
    )
    settings_repo.save(replace(settings, max_concurrent_downloads=4))

    task = service.add_links(["https://www.youtube.com/playlist?list=PLconcurrent"])[0]
    assert task.id is not None

    mock_ytdlp.extract_info.return_value = {
        "id": "PLconcurrent",
        "title": "Concurrent Playlist",
        "entries": [
            {"id": f"c{i}", "title": f"Track {i}", "webpage_url": f"https://www.youtube.com/watch?v=c{i}"}
            for i in range(1, 5)
        ],
    }

    def _download_track(url: str, output_dir: Path, **kw: object) -> Path:
        vid = url.split("=")[-1]
        out = output_dir / f"{vid}.mp3"
        out.write_bytes(b"MP3")
        return out

    mock_ytdlp.download_track.side_effect = _download_track
    mock_splitter.process_directory.side_effect = lambda folder, **kw: AudioSplitDirectorySummary(
        total_audio_files=4,
        files_split=0,
        pieces_created=0,
        unreadable_files=0,
        resulting_files=tuple(sorted(folder.rglob("*.mp3"))),
        source_map={p: (p,) for p in folder.rglob("*.mp3")},
    )
    mock_builder.build_batches.side_effect = lambda audio_files, output_dir, archive_prefix, **kw: [
        replace(
            _make_batch_result(
                output_dir / f"{archive_prefix}-1.pklz",
                prefix=archive_prefix,
                track_count=len(audio_files),
            ),
            compiled_files=tuple(audio_files),
        )
    ]

    orig_update = harvest_repo.update_task_progress
    concurrency_guard = threading.Lock()
    active_calls = 0
    max_overlap = 0
    recorded_totals: list[int] = []

    def _spy_update(
        task_id: int,
        completed_items: int = 0,
        skipped_items: int = 0,
        failed_items: int = 0,
    ) -> None:
        nonlocal active_calls, max_overlap
        with concurrency_guard:
            active_calls += 1
            if active_calls > max_overlap:
                max_overlap = active_calls
        try:
            time.sleep(0.01)
            orig_update(
                task_id,
                completed_items=completed_items,
                skipped_items=skipped_items,
                failed_items=failed_items,
            )
            recorded_totals.append(completed_items + failed_items)
        finally:
            with concurrency_guard:
                active_calls -= 1

    with patch.object(harvest_repo, "update_task_progress", side_effect=_spy_update):
        summary = service.run_queue(task_ids=[task.id])

    assert summary.tasks_completed == 1
    assert max_overlap == 1
    assert recorded_totals == [1, 2, 3, 4, 4]

