"""Unit tests for DoctorWorker verified binary downloads, cancellation, and QThread teardown."""

from __future__ import annotations

import threading
import urllib.error
from pathlib import Path
from unittest.mock import create_autospec

import pytest
from PySide6.QtCore import QThread
from PySide6.QtWidgets import QApplication

from src.core.config.constants import (
    DEP_KEY_AUDFPRINT,
    DEP_KEY_FFMPEG,
    DEP_KEY_FFPROBE,
    DEP_KEY_FPCALC,
    DEP_KEY_JS_RUNTIME,
    DEP_KEY_PYTHON,
    DEP_KEY_WINGET,
)
from src.core.config.models import DependencyState, DependencyStatus
from src.core.process.binary_provisioner import (
    ChecksumMismatchError,
    ProvisioningCancelledError,
)
from src.core.process.dependency_doctor import DependencyDoctorService
from src.ui.views.dependency_doctor_view import DependencyDoctorView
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


class TestDoctorWorkerDiagnostics:
    """Tests for DoctorWorker.run_diagnostics()."""

    def test_run_diagnostics_emits_js_runtime_status(self, qapp: QApplication) -> None:
        doctor = create_autospec(DependencyDoctorService, instance=True)
        doctor.check_binary.side_effect = lambda key, *_args: DependencyStatus(
            name=key, state=DependencyState.OK, version="1.0", details="Operational"
        )
        doctor.check_js_runtime.return_value = DependencyStatus(
            name=DEP_KEY_JS_RUNTIME,
            state=DependencyState.OK,
            path=Path("/usr/bin/node"),
            version="Node.js 22.14.0",
            details="Operational",
        )
        doctor.check_audfprint.return_value = DependencyStatus(
            name=DEP_KEY_AUDFPRINT, state=DependencyState.OK, details="OK"
        )
        doctor.check_python_packages.return_value = DependencyStatus(
            name=DEP_KEY_PYTHON, state=DependencyState.OK, details="OK"
        )

        worker = DoctorWorker(doctor)
        emitted_results: list[dict[str, DependencyStatus]] = []
        logs: list[str] = []
        finished_flag: list[bool] = []

        worker.check_completed.connect(emitted_results.append)
        worker.log_emitted.connect(logs.append)
        worker.finished.connect(lambda: finished_flag.append(True))

        worker.run_diagnostics()

        assert len(emitted_results) == 1
        results = emitted_results[0]
        for key in (
            DEP_KEY_FFMPEG,
            DEP_KEY_FFPROBE,
            DEP_KEY_FPCALC,
            DEP_KEY_JS_RUNTIME,
            DEP_KEY_AUDFPRINT,
            DEP_KEY_PYTHON,
            DEP_KEY_WINGET,
        ):
            assert key in results
        assert results[DEP_KEY_JS_RUNTIME].state == DependencyState.OK
        assert results[DEP_KEY_JS_RUNTIME].version == "Node.js 22.14.0"
        doctor.check_js_runtime.assert_called_once()
        assert any("JS_RUNTIME" in line for line in logs)
        assert finished_flag == [True]


class TestDependencyDoctorViewJsRuntime:
    """Behavioral tests for the 4th JS Runtime card and conditional Deno download."""

    def test_view_omits_deno_download_when_js_runtime_is_ok(
        self, qapp: QApplication
    ) -> None:
        doctor = create_autospec(DependencyDoctorService, instance=True)
        doctor.is_verified_download_supported.return_value = True
        view = DependencyDoctorView(doctor)
        try:
            assert view.get_card(DEP_KEY_JS_RUNTIME) is not None
            view.on_check_completed(
                {
                    DEP_KEY_FFMPEG: DependencyStatus(name=DEP_KEY_FFMPEG, state=DependencyState.OK),
                    DEP_KEY_FFPROBE: DependencyStatus(name=DEP_KEY_FFPROBE, state=DependencyState.OK),
                    DEP_KEY_FPCALC: DependencyStatus(name=DEP_KEY_FPCALC, state=DependencyState.OK),
                    DEP_KEY_JS_RUNTIME: DependencyStatus(
                        name=DEP_KEY_JS_RUNTIME,
                        state=DependencyState.OK,
                        path=Path("/usr/bin/node"),
                        version="Node.js 22.14.0",
                        details="Operational (YouTube EJS ready)",
                    ),
                }
            )
            assert view._missing_components_for_download() == []
            assert view._download_missing_btn.isEnabled() is False
            summary = view.get_card(DEP_KEY_JS_RUNTIME).diagnostic_summary_text()
            assert "OK" in summary
            assert "Node.js 22.14.0" in summary
        finally:
            view.close()

    @pytest.mark.parametrize(
        "js_state",
        [DependencyState.MISSING, DependencyState.BROKEN],
        ids=["missing", "broken"],
    )
    def test_view_includes_deno_download_when_js_runtime_not_ok(
        self, qapp: QApplication, js_state: DependencyState
    ) -> None:
        doctor = create_autospec(DependencyDoctorService, instance=True)
        doctor.is_verified_download_supported.return_value = True
        view = DependencyDoctorView(doctor)
        try:
            view.on_check_completed(
                {
                    DEP_KEY_FFMPEG: DependencyStatus(name=DEP_KEY_FFMPEG, state=DependencyState.OK),
                    DEP_KEY_FFPROBE: DependencyStatus(name=DEP_KEY_FFPROBE, state=DependencyState.OK),
                    DEP_KEY_FPCALC: DependencyStatus(name=DEP_KEY_FPCALC, state=DependencyState.OK),
                    DEP_KEY_JS_RUNTIME: DependencyStatus(
                        name=DEP_KEY_JS_RUNTIME,
                        state=js_state,
                        details="No compatible runtime",
                    ),
                }
            )
            assert view._missing_components_for_download() == ["deno"]
            assert view._download_missing_btn.isEnabled() is True
            summary = view.get_card(DEP_KEY_JS_RUNTIME).diagnostic_summary_text()
            assert js_state.value.upper() in summary
        finally:
            view.close()
