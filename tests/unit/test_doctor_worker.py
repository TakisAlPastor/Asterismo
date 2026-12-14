"""Unit tests for DoctorWorker background diagnostics and winget provisioning."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from PySide6.QtWidgets import QApplication

from src.core.config.constants import (
    BIN_NAME_FFMPEG,
    BIN_NAME_FFPROBE,
    BIN_NAME_FPCALC,
    BIN_NAME_WINGET,
    DEP_KEY_AUDFPRINT,
    DEP_KEY_FFMPEG,
    DEP_KEY_FFPROBE,
    DEP_KEY_FPCALC,
    DEP_KEY_PYTHON,
    DEP_KEY_WINGET,
)
from src.core.config.models import DependencyState, DependencyStatus
from src.core.process.dependency_doctor import DependencyDoctorService
from src.core.process.runner import ProcessResult
from src.ui.workers.doctor_worker import DoctorWorker


def test_doctor_worker_diagnostics_emits_all_checks_and_handles_exception(
    qapp: QApplication,
) -> None:
    """Verify run_diagnostics sweeps all 6 dependencies, emits logs, and handles service errors."""
    mock_doctor = MagicMock(spec=DependencyDoctorService)
    mock_doctor.check_binary.side_effect = lambda key, exe, arg: DependencyStatus(
        name=key, state=DependencyState.OK, path=Path(f"/bin/{exe}"), version="1.0", details="Operational"
    )
    mock_doctor.check_audfprint.return_value = DependencyStatus(
        name=DEP_KEY_AUDFPRINT, state=DependencyState.OK, details="Patched"
    )
    mock_doctor.check_python_packages.return_value = DependencyStatus(
        name=DEP_KEY_PYTHON, state=DependencyState.OK, details="Installed"
    )

    worker = DoctorWorker(doctor_service=mock_doctor)
    logs: list[str] = []
    completed: list[dict] = []
    finished: list[bool] = []

    worker.log_emitted.connect(logs.append)
    worker.check_completed.connect(completed.append)
    worker.finished.connect(lambda: finished.append(True))

    worker.run_diagnostics()

    assert len(completed) == 1
    results = completed[0]
    assert set(results.keys()) == {
        DEP_KEY_FFMPEG,
        DEP_KEY_FFPROBE,
        DEP_KEY_FPCALC,
        DEP_KEY_AUDFPRINT,
        DEP_KEY_PYTHON,
        DEP_KEY_WINGET,
    }
    assert any("Diagnostic sweep complete." in line for line in logs)
    assert finished == [True]

    # Exception resilience: finished must still emit and error must be logged
    logs.clear()
    completed.clear()
    finished.clear()
    mock_doctor.check_binary.side_effect = RuntimeError("probe crashed")

    worker.run_diagnostics()
    assert completed == []
    assert any("Error during diagnostic check: probe crashed" in line for line in logs)
    assert finished == [True]


def test_doctor_worker_winget_provision_outcomes(qapp: QApplication) -> None:
    """Verify winget provision signal emits success, failure returncode, and exception cleanly."""
    mock_doctor = MagicMock(spec=DependencyDoctorService)
    worker = DoctorWorker(doctor_service=mock_doctor)

    outcomes: list[tuple[bool, str]] = []
    finished: list[bool] = []
    worker.provision_completed.connect(lambda ok, msg: outcomes.append((ok, msg)))
    worker.finished.connect(lambda: finished.append(True))

    # 1. Success
    mock_doctor.provision_via_winget.return_value = ProcessResult(
        returncode=0, stdout="Installed", stderr="", command=("winget",)
    )
    worker.run_winget_provision("Gyan.FFmpeg")
    assert outcomes[-1][0] is True
    assert "installed successfully" in outcomes[-1][1]

    # 2. Non-zero return code
    mock_doctor.provision_via_winget.return_value = ProcessResult(
        returncode=1603, stdout="", stderr="Access denied", command=("winget",)
    )
    worker.run_winget_provision("Gyan.FFmpeg")
    assert outcomes[-1][0] is False
    assert "1603" in outcomes[-1][1]

    # 3. Exception thrown
    mock_doctor.provision_via_winget.side_effect = RuntimeError("winget missing")
    worker.run_winget_provision("Gyan.FFmpeg")
    assert outcomes[-1][0] is False
    assert "winget missing" in outcomes[-1][1]

    assert len(finished) == 3


def test_doctor_worker_uses_extensionless_bin_name_constants(qapp: QApplication) -> None:
    """Verify DoctorWorker invokes check_binary with canonical extensionless BIN_NAME_* constants."""
    mock_doctor = MagicMock(spec=DependencyDoctorService)
    mock_doctor.check_binary.side_effect = lambda key, exe, arg: DependencyStatus(
        name=key, state=DependencyState.OK, path=Path(f"/bin/{exe}"), version="1.0", details="Operational"
    )
    mock_doctor.check_audfprint.return_value = DependencyStatus(
        name=DEP_KEY_AUDFPRINT, state=DependencyState.OK, details="Patched"
    )
    mock_doctor.check_python_packages.return_value = DependencyStatus(
        name=DEP_KEY_PYTHON, state=DependencyState.OK, details="Installed"
    )

    worker = DoctorWorker(doctor_service=mock_doctor)
    worker.run_diagnostics()

    recorded_calls = [call.args for call in mock_doctor.check_binary.call_args_list]
    assert (DEP_KEY_FFMPEG, BIN_NAME_FFMPEG, "-version") in recorded_calls
    assert (DEP_KEY_FFPROBE, BIN_NAME_FFPROBE, "-version") in recorded_calls
    assert (DEP_KEY_FPCALC, BIN_NAME_FPCALC, "-v") in recorded_calls
    assert (DEP_KEY_WINGET, BIN_NAME_WINGET, "--version") in recorded_calls
    assert all(not str(args[1]).lower().endswith(".exe") for args in recorded_calls)


def test_doctor_worker_cancel_aborts_diagnostics_and_winget_provision(qapp: QApplication) -> None:
    """Verify DoctorWorker.cancel() aborts diagnostics and winget provision without emitting completion signals."""
    mock_doctor = MagicMock(spec=DependencyDoctorService)
    worker = DoctorWorker(doctor_service=mock_doctor)

    def _cancel_after_first_probe(key: str, exe: str, arg: str) -> DependencyStatus:
        worker.cancel()
        return DependencyStatus(name=key, state=DependencyState.OK, details="OK")

    mock_doctor.check_binary.side_effect = _cancel_after_first_probe

    completed: list[dict] = []
    finished: list[bool] = []
    worker.check_completed.connect(completed.append)
    worker.finished.connect(lambda: finished.append(True))

    worker.run_diagnostics()
    assert completed == []
    assert finished == [True]
    # Stopped after the first probe
    assert mock_doctor.check_binary.call_count == 1
    mock_doctor.check_audfprint.assert_not_called()

    # Pre-cancelled run_winget_provision skips provision_via_winget and provision_completed
    worker2 = DoctorWorker(doctor_service=mock_doctor)
    outcomes: list[tuple[bool, str]] = []
    finished2: list[bool] = []
    worker2.provision_completed.connect(lambda ok, msg: outcomes.append((ok, msg)))
    worker2.finished.connect(lambda: finished2.append(True))
    worker2.cancel()
    worker2.run_winget_provision("Gyan.FFmpeg")
    mock_doctor.provision_via_winget.assert_not_called()
    assert outcomes == []
    assert finished2 == [True]

    # Cancelled mid-provision skips provision_completed
    worker3 = DoctorWorker(doctor_service=mock_doctor)
    outcomes3: list[tuple[bool, str]] = []
    worker3.provision_completed.connect(lambda ok, msg: outcomes3.append((ok, msg)))

    def _cancel_during_winget(_pkg: str) -> ProcessResult:
        worker3.cancel()
        return ProcessResult(returncode=0, stdout="ok", stderr="", command=("winget",))

    mock_doctor.provision_via_winget.side_effect = _cancel_during_winget
    worker3.run_winget_provision("Gyan.FFmpeg")
    assert outcomes3 == []


def test_doctor_view_shutting_down_blocks_late_thread_spawns(qapp: QApplication) -> None:
    """Verify DependencyDoctorView._shutting_down blocks start_diagnostics, start_winget_provision, and on_provision_completed."""
    from src.ui.views.dependency_doctor_view import DependencyDoctorView

    mock_doctor = MagicMock(spec=DependencyDoctorService)
    view = DependencyDoctorView(doctor_service=mock_doctor)
    try:
        view.shutdown_worker(timeout_ms=500)
        assert view._shutting_down is True

        view.on_provision_completed(True, "ok")
        view.start_diagnostics()
        view.start_winget_provision("Gyan.FFmpeg")
        assert view._worker_thread is None
    finally:
        view.close()
