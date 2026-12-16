"""Unit tests for CandidateIngestWorker and CandidateVerifyWorker async contracts."""
from __future__ import annotations

from pathlib import Path
from typing import Iterator

from PySide6.QtCore import QEventLoop, QThread, Qt, QTimer
from PySide6.QtWidgets import QApplication
import pytest

from src.core.config.models import ScanCandidateStatus
from src.core.database.candidate_repository import CandidateRepository
from src.core.database.connection import DatabaseManager
from src.core.database.migrations import ALL_MIGRATIONS, MigrationManager
from src.core.matcher.candidate_reconciler import (
    CandidateIngestionResult,
    CandidateReconciler,
    CandidateVerificationResult,
)
from src.ui import strings as ui_strings
from src.ui.workers.candidate_worker import (
    CandidateIngestWorker,
    CandidateVerifyWorker,
)


def _run_worker_in_qthread(
    qapp: QApplication,
    worker: object,
    *,
    timeout_ms: int = 5000,
) -> None:
    """Move a QObject worker to a real QThread, run it, and wait for clean teardown."""
    thread = QThread()
    worker.moveToThread(thread)  # type: ignore[attr-defined]
    loop = QEventLoop()
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)

    thread.started.connect(worker.run)  # type: ignore[attr-defined]
    worker.finished.connect(thread.quit)  # type: ignore[attr-defined]
    thread.finished.connect(loop.quit)

    timer.start(timeout_ms)
    thread.start()
    loop.exec()
    timer.stop()

    assert thread.wait(timeout_ms), "Worker QThread did not exit within timeout"
    qapp.processEvents()


@pytest.fixture
def candidate_stack(
    tmp_path: Path,
) -> Iterator[tuple[CandidateRepository, CandidateReconciler]]:
    """Real file-backed SQLite database, CandidateRepository, and CandidateReconciler."""
    db = DatabaseManager(tmp_path / "state.db")
    MigrationManager(db, migrations=ALL_MIGRATIONS).apply_all()
    repo = CandidateRepository(db)
    reconciler = CandidateReconciler(candidate_repo=repo)
    yield repo, reconciler
    db.close()


def test_candidate_ingest_worker_ingests_paths_off_main_thread(
    qapp: QApplication,
    tmp_path: Path,
    candidate_stack: tuple[CandidateRepository, CandidateReconciler],
) -> None:
    """Verify CandidateIngestWorker ingests audio files on a background QThread and persists them."""
    repo, reconciler = candidate_stack

    audio_dir = tmp_path / "drops"
    nested = audio_dir / "nested"
    nested.mkdir(parents=True)
    file_a = audio_dir / "alpha.mp3"
    file_b = nested / "beta.mp3"
    file_a.write_bytes(b"ID3alpha")
    file_b.write_bytes(b"ID3beta")

    worker = CandidateIngestWorker(
        reconciler=reconciler,
        paths=[audio_dir],
        probe_durations=False,
    )

    main_thread = qapp.thread()
    emitter_threads: list[QThread] = []
    statuses: list[str] = []
    progress: list[tuple[int, int, str]] = []
    completed: list[CandidateIngestionResult] = []
    errors: list[str] = []
    finished: list[bool] = []

    worker.status_changed.connect(
        lambda msg: (
            emitter_threads.append(QThread.currentThread()),
            statuses.append(msg),
        ),
        Qt.ConnectionType.DirectConnection,
    )
    worker.progress_updated.connect(
        lambda cur, tot, name: progress.append((cur, tot, name))
    )
    worker.ingestion_completed.connect(completed.append)
    worker.error_occurred.connect(errors.append)
    worker.finished.connect(lambda: finished.append(True))

    _run_worker_in_qthread(qapp, worker)

    assert emitter_threads
    assert all(t is not main_thread for t in emitter_threads)
    assert statuses == [ui_strings.SCANNER_INGESTING_CANDIDATES]
    assert len(progress) == 2
    assert progress[0][:2] == (1, 2)
    assert progress[1][:2] == (2, 2)
    assert len(completed) == 1
    assert completed[0].discovered_files == 2
    assert completed[0].new_candidates == 2
    assert completed[0].total_candidates == 2
    assert errors == []
    assert finished == [True]
    assert {c.file_path for c in repo.list_candidates()} == {
        file_a.resolve(),
        file_b.resolve(),
    }


def test_candidate_verify_worker_checks_availability_off_main_thread(
    qapp: QApplication,
    tmp_path: Path,
    candidate_stack: tuple[CandidateRepository, CandidateReconciler],
) -> None:
    """Verify CandidateVerifyWorker runs off the main thread and marks absent files MISSING."""
    repo, reconciler = candidate_stack

    present = tmp_path / "present.mp3"
    absent = tmp_path / "absent.mp3"
    present.write_bytes(b"ID3present")
    absent.write_bytes(b"ID3absent")
    reconciler.ingest_paths([present, absent])
    absent.unlink()

    worker = CandidateVerifyWorker(reconciler=reconciler)

    main_thread = qapp.thread()
    emitter_threads: list[QThread] = []
    statuses: list[str] = []
    completed: list[CandidateVerificationResult] = []
    errors: list[str] = []
    finished: list[bool] = []

    worker.status_changed.connect(
        lambda msg: (
            emitter_threads.append(QThread.currentThread()),
            statuses.append(msg),
        ),
        Qt.ConnectionType.DirectConnection,
    )
    worker.verification_completed.connect(completed.append)
    worker.error_occurred.connect(errors.append)
    worker.finished.connect(lambda: finished.append(True))

    _run_worker_in_qthread(qapp, worker)

    assert emitter_threads
    assert all(t is not main_thread for t in emitter_threads)
    assert statuses == [ui_strings.SCANNER_VERIFYING_CANDIDATES]
    assert len(completed) == 1
    assert completed[0] == CandidateVerificationResult(
        checked_candidates=2,
        missing_candidates=1,
        restored_candidates=0,
        total_candidates=2,
    )
    assert errors == []
    assert finished == [True]

    by_name = {c.file_name: c.status for c in repo.list_candidates()}
    assert by_name == {
        "present.mp3": ScanCandidateStatus.PENDING,
        "absent.mp3": ScanCandidateStatus.MISSING,
    }


def test_candidate_ingest_worker_mid_flight_cancellation(
    qapp: QApplication,
    tmp_path: Path,
    candidate_stack: tuple[CandidateRepository, CandidateReconciler],
) -> None:
    """Verify cooperative cancel during ingestion stops cleanly without completion or error signals."""
    repo, reconciler = candidate_stack

    file_a = tmp_path / "01_first.mp3"
    file_b = tmp_path / "02_second.mp3"
    file_a.write_bytes(b"ID3a")
    file_b.write_bytes(b"ID3b")

    worker = CandidateIngestWorker(
        reconciler=reconciler,
        paths=[file_a, file_b],
        probe_durations=False,
    )

    completed: list[object] = []
    errors: list[str] = []
    finished: list[bool] = []

    # Cancel synchronously from the worker thread as soon as the first file starts processing.
    worker.progress_updated.connect(
        lambda _cur, _tot, _name: worker.cancel(),
        Qt.ConnectionType.DirectConnection,
    )
    worker.ingestion_completed.connect(completed.append)
    worker.error_occurred.connect(errors.append)
    worker.finished.connect(lambda: finished.append(True))

    _run_worker_in_qthread(qapp, worker)

    assert completed == []
    assert errors == []
    assert finished == [True]
    assert repo.list_candidates() == []


def test_candidate_verify_worker_pre_cancelled_emits_only_finished(
    qapp: QApplication,
    candidate_stack: tuple[CandidateRepository, CandidateReconciler],
) -> None:
    """Verify pre-cancelled CandidateVerifyWorker exits cleanly emitting only finished."""
    _repo, reconciler = candidate_stack
    worker = CandidateVerifyWorker(reconciler=reconciler)
    worker.cancel()

    statuses: list[str] = []
    completed: list[object] = []
    errors: list[str] = []
    finished: list[bool] = []

    worker.status_changed.connect(statuses.append)
    worker.verification_completed.connect(completed.append)
    worker.error_occurred.connect(errors.append)
    worker.finished.connect(lambda: finished.append(True))

    _run_worker_in_qthread(qapp, worker)

    assert statuses == []
    assert completed == []
    assert errors == []
    assert finished == [True]


def test_candidate_workers_propagate_errors_and_emit_finished(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    """Verify unexpected failures in both candidate workers emit error_occurred and finished."""
    # Unmigrated database lacks scan_candidates, causing real SQLite OperationalError off-thread.
    db = DatabaseManager(tmp_path / "unmigrated.db")
    try:
        repo = CandidateRepository(db)
        reconciler = CandidateReconciler(candidate_repo=repo)

        audio = tmp_path / "song.mp3"
        audio.write_bytes(b"ID3song")

        ingest_worker = CandidateIngestWorker(reconciler=reconciler, paths=[audio])
        ingest_completed: list[object] = []
        ingest_errors: list[str] = []
        ingest_finished: list[bool] = []
        ingest_worker.ingestion_completed.connect(ingest_completed.append)
        ingest_worker.error_occurred.connect(ingest_errors.append)
        ingest_worker.finished.connect(lambda: ingest_finished.append(True))

        _run_worker_in_qthread(qapp, ingest_worker)

        assert ingest_completed == []
        assert len(ingest_errors) == 1
        assert "scan_candidates" in ingest_errors[0]
        assert ingest_finished == [True]

        verify_worker = CandidateVerifyWorker(reconciler=reconciler)
        verify_completed: list[object] = []
        verify_errors: list[str] = []
        verify_finished: list[bool] = []
        verify_worker.verification_completed.connect(verify_completed.append)
        verify_worker.error_occurred.connect(verify_errors.append)
        verify_worker.finished.connect(lambda: verify_finished.append(True))

        _run_worker_in_qthread(qapp, verify_worker)

        assert verify_completed == []
        assert len(verify_errors) == 1
        assert "scan_candidates" in verify_errors[0]
        assert verify_finished == [True]
    finally:
        db.close()
