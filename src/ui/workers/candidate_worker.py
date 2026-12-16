"""Background QObject workers for non-blocking candidate ingestion and verification."""
from __future__ import annotations

from collections.abc import Sequence
import logging
from pathlib import Path
import threading
from PySide6.QtCore import QObject, Signal, Slot

from src.core.matcher.candidate_reconciler import (
    CandidateIngestionResult,
    CandidateReconciler,
    CandidateReconcilerCancelledError,
    CandidateVerificationResult,
)
from src.ui import strings as ui_strings

logger = logging.getLogger(__name__)


class CandidateIngestWorker(QObject):
    """QThread worker running CandidateReconciler.ingest_paths off the Qt main thread."""

    progress_updated = Signal(int, int, str)
    status_changed = Signal(str)
    ingestion_completed = Signal(object)  # CandidateIngestionResult
    error_occurred = Signal(str)
    finished = Signal()

    def __init__(
        self,
        reconciler: CandidateReconciler,
        paths: Sequence[Path],
        probe_durations: bool = False,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._reconciler = reconciler
        self._paths = tuple(Path(p) for p in paths)
        self._probe_durations = probe_durations
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        """Signal cooperative cancellation before emitting completion."""
        self._cancel_event.set()

    @Slot()
    def run(self) -> None:
        """Execute explicit path ingestion on the dedicated background thread."""
        try:
            if self._cancel_event.is_set():
                return
            self.status_changed.emit(ui_strings.SCANNER_INGESTING_CANDIDATES)
            result: CandidateIngestionResult = self._reconciler.ingest_paths(
                self._paths,
                probe_durations=self._probe_durations,
                cancel_event=self._cancel_event,
                progress_callback=self.progress_updated.emit,
            )
            if not self._cancel_event.is_set():
                self.ingestion_completed.emit(result)
        except CandidateReconcilerCancelledError:
            logger.info("CandidateIngestWorker cancelled.")
        except Exception as exc:
            logger.warning("Error ingesting candidates: %s", exc)
            if not self._cancel_event.is_set():
                self.error_occurred.emit(str(exc))
        finally:
            self.finished.emit()


class CandidateVerifyWorker(QObject):
    """QThread worker running CandidateReconciler.verify_existing_candidates off the Qt main thread."""

    status_changed = Signal(str)
    verification_completed = Signal(object)  # CandidateVerificationResult
    error_occurred = Signal(str)
    finished = Signal()

    def __init__(
        self,
        reconciler: CandidateReconciler,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._reconciler = reconciler
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        """Signal cooperative cancellation before emitting completion."""
        self._cancel_event.set()

    @Slot()
    def run(self) -> None:
        """Execute non-destructive candidate existence verification off the main thread."""
        try:
            if self._cancel_event.is_set():
                return
            self.status_changed.emit(ui_strings.SCANNER_VERIFYING_CANDIDATES)
            result: CandidateVerificationResult = (
                self._reconciler.verify_existing_candidates(
                    cancel_event=self._cancel_event,
                )
            )
            if not self._cancel_event.is_set():
                self.verification_completed.emit(result)
        except CandidateReconcilerCancelledError:
            logger.info("CandidateVerifyWorker cancelled.")
        except Exception as exc:
            logger.warning("Error verifying candidates: %s", exc)
            if not self._cancel_event.is_set():
                self.error_occurred.emit(str(exc))
        finally:
            self.finished.emit()
