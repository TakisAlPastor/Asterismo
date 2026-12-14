"""Unit tests for CatalogWorker signal, cancellation, and error contracts."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import create_autospec

from PySide6.QtWidgets import QApplication

from src.core.fingerprinter.catalog_service import (
    CatalogService,
    CatalogServiceCancelledError,
    ReconciliationResult,
)
from src.ui.workers.catalog_worker import CatalogWorker


def test_catalog_worker_signals(tmp_path: Path) -> None:
    """Verify CatalogWorker emits reconciliation_completed with the service result."""
    mock_service = create_autospec(CatalogService, instance=True)
    expected_result = ReconciliationResult(
        discovered_files=3,
        new_or_updated=2,
        pruned_entries=1,
        failed_files=(),
        total_tracks=100,
        total_hashes=5000,
        total_size_bytes=2048,
    )
    mock_service.reconcile_directory.return_value = expected_result

    worker = CatalogWorker(catalog_service=mock_service, root_dir=tmp_path)

    completed_payload: list[object] = []
    worker.reconciliation_completed.connect(completed_payload.append)

    worker.run()
    assert len(completed_payload) == 1
    assert completed_payload[0] == expected_result


def test_catalog_worker_reconciliation_cancel_and_error(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify CatalogWorker emits completion, cancellation status, and error signals properly."""
    mock_service = create_autospec(CatalogService, instance=True)
    expected_result = ReconciliationResult(
        discovered_files=2,
        new_or_updated=2,
        pruned_entries=0,
        failed_files=(),
        total_tracks=10,
        total_hashes=500,
        total_size_bytes=4096,
    )

    def _reconcile_ok(*, progress_callback=None, **kwargs):
        if progress_callback is not None:
            progress_callback(1, 2, "lib1.pklz")
        return expected_result

    mock_service.reconcile_directory.side_effect = _reconcile_ok

    worker = CatalogWorker(catalog_service=mock_service, root_dir=tmp_path)
    progress: list[tuple[int, int, str]] = []
    statuses: list[str] = []
    completed: list[object] = []
    errors: list[str] = []
    finished: list[bool] = []

    worker.progress_updated.connect(lambda c, t, m: progress.append((c, t, m)))
    worker.status_changed.connect(statuses.append)
    worker.reconciliation_completed.connect(completed.append)
    worker.error_occurred.connect(errors.append)
    worker.finished.connect(lambda: finished.append(True))

    worker.run()
    assert progress == [(1, 2, "lib1.pklz")]
    assert completed == [expected_result]
    assert errors == []
    assert finished == [True]

    # Cancellation path
    statuses.clear()
    finished.clear()
    mock_service.reconcile_directory.side_effect = CatalogServiceCancelledError("aborted")
    worker.cancel()
    worker.run()
    assert "Reconciliation cancelled." in statuses
    assert finished == [True]

    # Unexpected error path
    errors.clear()
    finished.clear()
    mock_service.reconcile_directory.side_effect = RuntimeError("disk io error")
    worker.run()
    assert errors == ["disk io error"]
    assert finished == [True]
