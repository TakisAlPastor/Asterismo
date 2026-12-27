"""Unit tests for HarvesterWorker bridging HarvesterService to Qt signals."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from PySide6.QtWidgets import QApplication

from src.core.config.models import PklzCatalogEntry
from src.core.harvester.service import (
    HarvesterCallbacks,
    HarvesterService,
    HarvestRunSummary,
)
from src.ui.workers.harvester_worker import HarvesterWorker


def test_harvester_worker_queue_mode_emits_callbacks_and_summary(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify queue mode forwards HarvesterCallbacks to Qt signals and emits queue_completed and finished."""
    mock_service = MagicMock(spec=HarvesterService)
    summary = HarvestRunSummary(
        tasks_completed=1,
        tasks_skipped=0,
        tasks_failed=0,
        pklz_files_created=(tmp_path / "out.pklz",),
        was_stopped=False,
    )

    def _run_queue(callbacks: HarvesterCallbacks) -> HarvestRunSummary:
        callbacks.on_log("Starting harvest")
        callbacks.on_status("Downloading")
        callbacks.on_progress(1, 2, "Downloading")
        callbacks.on_task_updated(42)
        callbacks.on_backoff(5.0, "HTTP 429")
        return summary

    mock_service.run_queue.side_effect = _run_queue

    worker = HarvesterWorker(service=mock_service, mode="queue")
    logs: list[str] = []
    statuses: list[str] = []
    progress: list[tuple[int, int, str]] = []
    tasks: list[int] = []
    backoffs: list[tuple[float, str]] = []
    completed: list[object] = []
    errors: list[str] = []
    finished: list[bool] = []

    worker.log_emitted.connect(logs.append)
    worker.status_changed.connect(statuses.append)
    worker.progress_updated.connect(lambda c, t, m: progress.append((c, t, m)))
    worker.task_updated.connect(tasks.append)
    worker.backoff_triggered.connect(lambda s, r: backoffs.append((s, r)))
    worker.queue_completed.connect(completed.append)
    worker.error_occurred.connect(errors.append)
    worker.finished.connect(lambda: finished.append(True))

    worker.run()

    assert logs == ["Starting harvest"]
    assert statuses == ["Downloading"]
    assert progress == [(1, 2, "Downloading")]
    assert tasks == [42]
    assert backoffs == [(5.0, "HTTP 429")]
    assert completed == [summary]
    assert errors == []
    assert finished == [True]


def test_harvester_worker_disk_mode_emits_results_and_finished(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify valid disk mode delegates to run_local_disk_folder and emits disk_completed and finished."""
    mock_service = MagicMock(spec=HarvesterService)
    mock_service.run_local_disk_folder.return_value = ["batch_1"]

    folder = tmp_path / "audio"
    folder.mkdir()
    worker = HarvesterWorker(
        service=mock_service,
        mode="disk",
        disk_folder=folder,
        disk_prefix="radio",
        disk_split=False,
    )
    disk_results: list[list] = []
    errors: list[str] = []
    finished: list[bool] = []
    worker.disk_completed.connect(disk_results.append)
    worker.error_occurred.connect(errors.append)
    worker.finished.connect(lambda: finished.append(True))
    worker.run()

    assert disk_results == [["batch_1"]]
    assert errors == []
    assert finished == [True]
    mock_service.run_local_disk_folder.assert_called_once()


def test_harvester_worker_disk_mode_invalid_folder_emits_error_and_finished(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify missing disk folder emits error_occurred and finished."""
    mock_service = MagicMock(spec=HarvesterService)
    worker = HarvesterWorker(
        service=mock_service,
        mode="disk",
        disk_folder=tmp_path / "nonexistent",
    )
    errors: list[str] = []
    finished: list[bool] = []
    worker.error_occurred.connect(errors.append)
    worker.finished.connect(lambda: finished.append(True))
    worker.run()

    assert len(errors) == 1
    assert "Invalid disk source folder" in errors[0]
    assert finished == [True]


def test_harvester_worker_unknown_mode_emits_error_and_finished(
    qapp: QApplication,
) -> None:
    """Verify unknown harvester worker mode emits error_occurred and finished."""
    mock_service = MagicMock(spec=HarvesterService)
    worker = HarvesterWorker(service=mock_service, mode="invalid_mode")
    errors: list[str] = []
    finished: list[bool] = []
    worker.error_occurred.connect(errors.append)
    worker.finished.connect(lambda: finished.append(True))
    worker.run()

    assert len(errors) == 1
    assert "Unknown harvester worker mode" in errors[0]
    assert finished == [True]


def test_harvester_worker_forwards_catalog_entry_added_in_queue_and_disk_modes(
    qapp: QApplication, tmp_path: Path
) -> None:
    """HarvesterWorker.catalog_entry_added forwards on_catalog_entry_added in queue and disk modes."""
    entry_queue = PklzCatalogEntry(
        file_path=tmp_path / "queue-1.pklz",
        file_name="queue-1.pklz",
        prefix_label="queue",
        batch_index=1,
        track_count=2,
        total_hashes=100,
        file_size_bytes=512,
        sha256_hash="a" * 64,
    )
    entry_disk = PklzCatalogEntry(
        file_path=tmp_path / "disk-1.pklz",
        file_name="disk-1.pklz",
        prefix_label="disk",
        batch_index=1,
        track_count=3,
        total_hashes=200,
        file_size_bytes=1024,
        sha256_hash="b" * 64,
    )

    mock_service = MagicMock(spec=HarvesterService)
    summary = HarvestRunSummary(
        tasks_completed=1,
        tasks_skipped=0,
        tasks_failed=0,
        pklz_files_created=(entry_queue.file_path,),
        was_stopped=False,
    )

    def _run_queue(callbacks: HarvesterCallbacks) -> HarvestRunSummary:
        assert callbacks.on_catalog_entry_added is not None
        callbacks.on_catalog_entry_added(entry_queue)
        return summary

    mock_service.run_queue.side_effect = _run_queue

    queue_worker = HarvesterWorker(service=mock_service, mode="queue")
    queue_entries: list[PklzCatalogEntry] = []
    queue_worker.catalog_entry_added.connect(queue_entries.append)
    queue_worker.run()
    assert queue_entries == [entry_queue]

    # Disk mode
    folder = tmp_path / "audio_src"
    folder.mkdir()

    def _run_disk(**kwargs: object) -> list[object]:
        callbacks = kwargs["callbacks"]
        assert isinstance(callbacks, HarvesterCallbacks)
        assert callbacks.on_catalog_entry_added is not None
        callbacks.on_catalog_entry_added(entry_disk)
        return []

    mock_service.run_local_disk_folder.side_effect = _run_disk

    disk_worker = HarvesterWorker(
        service=mock_service,
        mode="disk",
        disk_folder=folder,
        disk_prefix="disk",
    )
    disk_entries: list[PklzCatalogEntry] = []
    disk_worker.catalog_entry_added.connect(disk_entries.append)
    disk_worker.run()
    assert disk_entries == [entry_disk]


def test_harvester_worker_forwards_retry_failed_only_task_ids_and_retry_banner(
    qapp: QApplication, tmp_path: Path
) -> None:
    """HarvesterWorker dispatches retry_failed_only/task_ids to run_queue and emits retry_banner_changed."""
    mock_service = MagicMock(spec=HarvesterService)
    summary = HarvestRunSummary(
        tasks_completed=1,
        tasks_skipped=0,
        tasks_failed=0,
        tasks_partial=0,
        pklz_files_created=(tmp_path / "retry-1.pklz",),
        was_stopped=False,
    )
    captured_kwargs: dict[str, object] = {}

    def _run_queue(**kwargs: object) -> HarvestRunSummary:
        captured_kwargs.update(kwargs)
        callbacks = kwargs["callbacks"]
        assert isinstance(callbacks, HarvesterCallbacks)
        assert callbacks.on_retry_banner is not None
        callbacks.on_retry_banner("Retrying 2 timed-out track(s)...", True)
        callbacks.on_retry_banner("", False)
        return summary

    mock_service.run_queue.side_effect = _run_queue

    worker = HarvesterWorker(
        service=mock_service,
        mode="queue",
        retry_failed_only=True,
        task_ids=(7, 9),
    )
    banner_events: list[tuple[str, bool]] = []
    completed: list[object] = []
    worker.retry_banner_changed.connect(lambda msg, vis: banner_events.append((msg, vis)))
    worker.queue_completed.connect(completed.append)

    worker.run()

    assert captured_kwargs["retry_failed_only"] is True
    assert captured_kwargs["task_ids"] == (7, 9)
    assert banner_events == [
        ("Retrying 2 timed-out track(s)...", True),
        ("", False),
    ]
    assert completed == [summary]


def test_harvester_worker_forwards_phase_changed_and_task_progress_signals(
    qapp: QApplication, tmp_path: Path
) -> None:
    """HarvesterWorker forwards on_phase_changed and on_task_progress in queue and disk modes."""
    mock_service = MagicMock(spec=HarvesterService)
    summary = HarvestRunSummary(
        tasks_completed=1,
        tasks_skipped=0,
        tasks_failed=0,
        pklz_files_created=(),
        was_stopped=False,
    )

    def _run_queue(callbacks: HarvesterCallbacks) -> HarvestRunSummary:
        assert callbacks.on_phase_changed is not None
        assert callbacks.on_task_progress is not None
        callbacks.on_phase_changed(5, "discovering", "@chan", 1, 2)
        callbacks.on_phase_changed(5, "downloading", "chan", 1, 2)
        callbacks.on_task_progress(5, 3, 10, 1)
        callbacks.on_phase_changed(0, "idle", "", 0, 2)
        return summary

    mock_service.run_queue.side_effect = _run_queue

    worker = HarvesterWorker(service=mock_service, mode="queue")
    phases: list[tuple[int, str, str, int, int]] = []
    task_progress: list[tuple[int, int, int, int]] = []
    worker.phase_changed.connect(
        lambda tid, ph, det, idx, tot: phases.append((tid, ph, det, idx, tot))
    )
    worker.task_progress_updated.connect(
        lambda tid, comp, tot, fail: task_progress.append((tid, comp, tot, fail))
    )
    worker.run()

    assert phases == [
        (5, "discovering", "@chan", 1, 2),
        (5, "downloading", "chan", 1, 2),
        (0, "idle", "", 0, 2),
    ]
    assert task_progress == [(5, 3, 10, 1)]

    # Disk mode also forwards phase_changed
    folder = tmp_path / "disk_audio"
    folder.mkdir()

    def _run_disk(**kwargs: object) -> list[object]:
        cb = kwargs["callbacks"]
        assert isinstance(cb, HarvesterCallbacks)
        assert cb.on_phase_changed is not None
        cb.on_phase_changed(0, "splitting", "disk_audio", 1, 1)
        cb.on_phase_changed(0, "building", "disk_audio", 1, 1)
        cb.on_phase_changed(0, "idle", "", 0, 1)
        return []

    mock_service.run_local_disk_folder.side_effect = _run_disk
    disk_worker = HarvesterWorker(
        service=mock_service,
        mode="disk",
        disk_folder=folder,
        disk_prefix="disk_audio",
    )
    disk_phases: list[tuple[int, str, str, int, int]] = []
    disk_worker.phase_changed.connect(
        lambda tid, ph, det, idx, tot: disk_phases.append((tid, ph, det, idx, tot))
    )
    disk_worker.run()

    assert disk_phases == [
        (0, "splitting", "disk_audio", 1, 1),
        (0, "building", "disk_audio", 1, 1),
        (0, "idle", "", 0, 1),
    ]

