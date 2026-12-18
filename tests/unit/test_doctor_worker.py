"""Unit tests for DoctorWorker verified binary downloads, cancellation, and QThread teardown."""

from __future__ import annotations

import threading
import urllib.error
from pathlib import Path
from unittest.mock import create_autospec

import pytest
from PySide6.QtCore import QThread
from PySide6.QtWidgets import QApplication

from src.core.process.binary_provisioner import (
    ChecksumMismatchError,
    ProvisioningCancelledError,
)
from src.core.process.dependency_doctor import DependencyDoctorService
from src.ui.workers.doctor_worker import DoctorWorker
from src.ui.workers.lifecycle import shutdown_qthread


class TestDoctorWorkerVerifiedDownload:
    """Tests for DoctorWorker.run_verified_download()."""

    def test_run_verified_download_emits_progress_logs_and_completion(
        self, qapp: QApplication, tmp_path: Path
    ) -> None:
        doctor = create_autospec(DependencyDoctorService, instance=True)

        def fake_provision(**kwargs):
            progress_cb = kwargs.get("progress_callback")
            log_cb = kwargs.get("log_callback")
            if log_cb:
                log_cb("Downloading ffmpeg...")
            if progress_cb:
                progress_cb(512, 1024, "Downloading ffmpeg...")
                progress_cb(1024, None, "Verifying SHA-256...")
            return [tmp_path / "ffmpeg", tmp_path / "ffprobe"]

        doctor.provision_verified_binaries.side_effect = fake_provision

        worker = DoctorWorker(doctor)
        progress_events: list[tuple[int, int, str]] = []
        logs: list[str] = []
        completed: list[tuple[bool, str]] = []
        finished_flag: list[bool] = []

        worker.progress_updated.connect(lambda d, t, s: progress_events.append((d, t, s)))
        worker.log_emitted.connect(logs.append)
        worker.provision_completed.connect(lambda ok, msg: completed.append((ok, msg)))
        worker.finished.connect(lambda: finished_flag.append(True))

        worker.run_verified_download(["ffmpeg"])

        assert progress_events == [
            (512, 1024, "Downloading ffmpeg..."),
            (1024, -1, "Verifying SHA-256..."),
        ]
        assert any("Downloading ffmpeg" in msg for msg in logs)
        assert len(completed) == 1
        assert completed[0][0] is True
        assert "ffmpeg" in completed[0][1]
        assert finished_flag == [True]

    def test_run_verified_download_propagates_cancel_event_and_handles_cancellation(
        self, qapp: QApplication
    ) -> None:
        doctor = create_autospec(DependencyDoctorService, instance=True)
        started = threading.Event()
        cancel_observed: list[bool] = []

        def fake_provision(**kwargs):
            cancel_event: threading.Event = kwargs["cancel_event"]
            started.set()
            cancel_observed.append(cancel_event.wait(timeout=2.0))
            raise ProvisioningCancelledError("cancelled")

        doctor.provision_verified_binaries.side_effect = fake_provision

        thread = QThread()
        worker = DoctorWorker(doctor, download_components=["ffmpeg"])
        worker.moveToThread(thread)

        completed: list[tuple[bool, str]] = []
        worker.provision_completed.connect(lambda ok, msg: completed.append((ok, msg)))
        worker.finished.connect(thread.quit)
        thread.started.connect(worker.run_verified_download)

        thread.start()
        try:
            assert started.wait(timeout=2.0)
            worker.cancel()
        finally:
            stopped = shutdown_qthread(thread, worker, timeout_ms=2000)
            qapp.processEvents()

        assert stopped is True
        assert cancel_observed == [True], "cancel_event was not set"
        assert not thread.isRunning()
        assert len(completed) == 1
        assert completed[0][0] is False
        assert "cancel" in completed[0][1].lower()

    @pytest.mark.parametrize(
        ("exc", "expected_fragment"),
        [
            (
                ChecksumMismatchError("SHA-256 mismatch for ffmpeg.tar.xz"),
                "SHA-256 mismatch",
            ),
            (
                urllib.error.URLError("connection timed out"),
                "connection timed out",
            ),
        ],
        ids=["checksum_mismatch", "network_error"],
    )
    def test_run_verified_download_reports_checksum_or_network_errors(
        self,
        qapp: QApplication,
        exc: Exception,
        expected_fragment: str,
    ) -> None:
        doctor = create_autospec(DependencyDoctorService, instance=True)
        doctor.provision_verified_binaries.side_effect = exc

        worker = DoctorWorker(doctor)
        completed: list[tuple[bool, str]] = []
        logs: list[str] = []
        finished_flag: list[bool] = []

        worker.log_emitted.connect(logs.append)
        worker.provision_completed.connect(lambda ok, msg: completed.append((ok, msg)))
        worker.finished.connect(lambda: finished_flag.append(True))

        worker.run_verified_download(["ffmpeg"])

        assert len(completed) == 1
        assert completed[0][0] is False
        assert expected_fragment in completed[0][1]
        assert any(expected_fragment in line for line in logs)
        assert finished_flag == [True]
