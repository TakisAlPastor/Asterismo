"""Background QObject worker for non-blocking Harvester queue and disk processing."""
from __future__ import annotations

import logging
from pathlib import Path
from PySide6.QtCore import QObject, Signal, Slot

from src.core.harvester.service import (
    HarvesterCallbacks,
    HarvesterService,
    HarvestRunSummary,
)

logger = logging.getLogger(__name__)


class HarvesterWorker(QObject):
    """QThread worker executing HarvesterService pipelines without blocking the UI."""

    log_emitted = Signal(str)
    status_changed = Signal(str)
    progress_updated = Signal(int, int, str)
    task_updated = Signal(int)
    task_progress_updated = Signal(int, int, int, int)
    phase_changed = Signal(int, str, str, int, int)
    backoff_triggered = Signal(float, str)
    retry_banner_changed = Signal(str, bool)
    catalog_entry_added = Signal(object)  # PklzCatalogEntry
    queue_completed = Signal(object)  # HarvestRunSummary
    disk_completed = Signal(list)  # list[FingerprintBatchResult]
    error_occurred = Signal(str)
    finished = Signal()

    def __init__(
        self,
        service: HarvesterService,
        mode: str = "queue",
        disk_folder: Path | None = None,
        disk_prefix: str = "",
        disk_split: bool | None = None,
        retry_failed_only: bool = False,
        task_ids: tuple[int, ...] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._mode = mode
        self._disk_folder = disk_folder
        self._disk_prefix = disk_prefix
        self._disk_split = disk_split
        self._retry_failed_only = retry_failed_only
        self._task_ids = tuple(task_ids) if task_ids is not None else None

    @Slot()
    def run(self) -> None:
        """Execute the configured harvest operation on the dedicated worker thread."""
        callbacks = HarvesterCallbacks(
            on_log=self.log_emitted.emit,
            on_status=self.status_changed.emit,
            on_progress=self.progress_updated.emit,
            on_task_updated=self.task_updated.emit,
            on_task_progress=self.task_progress_updated.emit,
            on_phase_changed=self.phase_changed.emit,
            on_backoff=self.backoff_triggered.emit,
            on_catalog_entry_added=self.catalog_entry_added.emit,
            on_retry_banner=self.retry_banner_changed.emit,
        )

        try:
            if self._mode == "queue":
                run_kwargs: dict[str, object] = {"callbacks": callbacks}
                if self._task_ids is not None:
                    run_kwargs["task_ids"] = self._task_ids
                if self._retry_failed_only:
                    run_kwargs["retry_failed_only"] = True
                summary: HarvestRunSummary = self._service.run_queue(**run_kwargs)  # type: ignore[arg-type]
                self.queue_completed.emit(summary)
            elif self._mode == "disk":
                if self._disk_folder is None or not self._disk_folder.is_dir():
                    raise ValueError(
                        f"Invalid disk source folder: {self._disk_folder}")

                results = self._service.run_local_disk_folder(
                    source_folder=self._disk_folder,
                    prefix_label=self._disk_prefix,
                    split_override=self._disk_split,
                    callbacks=callbacks,
                )
                self.disk_completed.emit(results)
            else:
                raise ValueError(
                    f"Unknown harvester worker mode: '{self._mode}'")

        except Exception as exc:
            logger.error("Unhandled error in HarvesterWorker: %s",
                         exc, exc_info=True)
            self.error_occurred.emit(str(exc))
        finally:
            self.finished.emit()
