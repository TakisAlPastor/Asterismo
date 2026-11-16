"""Unit tests for HarvesterWorker bridging HarvesterService to Qt signals."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from PySide6.QtWidgets import QApplication

from src.core.harvester.service import (
    HarvesterCallbacks,
    HarvesterService,
    HarvestRunSummary,
)
from src.ui.workers.harvester_worker import HarvesterWorker


def test_harvester_worker_queue_mode_emits_callbacks_and_summary(qapp: QApplication, tmp_path: Path) -> None:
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
        assert callbacks.on_log is not None
        assert callbacks.on_status is not None
        assert callbacks.on_progress is not None
        assert callbacks.on_task_updated is not None
        assert callbacks.on_backoff is not None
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


def test_harvester_worker_disk_mode_and_error_handling(qapp: QApplication, tmp_path: Path) -> None:
    """Verify disk mode, invalid folder guard, and unknown mode emit error_occurred and finished."""
    mock_service = MagicMock(spec=HarvesterService)
    mock_service.run_local_disk_folder.return_value = ["batch_1"]

    # 1. Valid disk folder
    folder = tmp_path / "audio"
    folder.mkdir()
    worker_ok = HarvesterWorker(
        service=mock_service,
        mode="disk",
        disk_folder=folder,
        disk_prefix="radio",
        disk_split=False,
    )
    disk_results: list[list] = []
    finished_ok: list[bool] = []
    worker_ok.disk_completed.connect(disk_results.append)
    worker_ok.finished.connect(lambda: finished_ok.append(True))
    worker_ok.run()

    assert disk_results == [["batch_1"]]
    assert finished_ok == [True]
    mock_service.run_local_disk_folder.assert_called_once()

    # 2. Missing folder emits error_occurred
    worker_bad_dir = HarvesterWorker(
        service=mock_service,
        mode="disk",
        disk_folder=tmp_path / "nonexistent",
    )
    errors_dir: list[str] = []
    finished_dir: list[bool] = []
    worker_bad_dir.error_occurred.connect(errors_dir.append)
    worker_bad_dir.finished.connect(lambda: finished_dir.append(True))
    worker_bad_dir.run()

    assert len(errors_dir) == 1
    assert "Invalid disk source folder" in errors_dir[0]
    assert finished_dir == [True]

    # 3. Unknown mode emits error_occurred
    worker_unknown = HarvesterWorker(service=mock_service, mode="invalid_mode")
    errors_mode: list[str] = []
    worker_unknown.error_occurred.connect(errors_mode.append)
    worker_unknown.run()

    assert len(errors_mode) == 1
    assert "Unknown harvester worker mode" in errors_mode[0]
