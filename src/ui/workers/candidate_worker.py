"""Background QObject worker for non-blocking scanner candidate directory reconciliation."""
from __future__ import annotations

import logging
from pathlib import Path
import threading
from PySide6.QtCore import QObject, Signal, Slot

from src.core.matcher.candidate_reconciler import (
    CandidateReconciler,
    CandidateReconcilerCancelledError,
    CandidateReconciliationResult,
)
from src.ui import strings as ui_strings

logger = logging.getLogger(__name__)


class CandidateReconcileWorker(QObject):
    """QThread worker running CandidateReconciler.reconcile_directory off the Qt main thread."""

    status_changed = Signal(str)
    reconciliation_completed = Signal(object)  # CandidateReconciliationResult | None
    error_occurred = Signal(str)
    finished = Signal()

    def __init__(
        self,
        reconciler: CandidateReconciler,
        input_dir: Path,
        probe_durations: bool = False,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._reconciler = reconciler
        self._input_dir = input_dir
        self._probe_durations = probe_durations
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        """Signal cooperative cancellation before emitting completion."""
        self._cancel_event.set()

    @Slot()
    def run(self) -> None:
        """Execute directory reconciliation on the dedicated background thread."""
        try:
            if self._cancel_event.is_set():
                return
            if not self._input_dir.is_dir():
                self.reconciliation_completed.emit(None)
                return
            self.status_changed.emit(ui_strings.SCANNER_RECONCILING_CANDIDATES)
            result: CandidateReconciliationResult = self._reconciler.reconcile_directory(
                self._input_dir,
                probe_durations=self._probe_durations,
                cancel_event=self._cancel_event,
            )
            if not self._cancel_event.is_set():
                self.reconciliation_completed.emit(result)
        except CandidateReconcilerCancelledError:
            logger.info("CandidateReconcileWorker cancelled.")
        except Exception as exc:
            logger.warning("Error reconciling candidates: %s", exc)
            if not self._cancel_event.is_set():
                self.error_occurred.emit(str(exc))
        finally:
            self.finished.emit()
