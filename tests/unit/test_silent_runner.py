"""Unit tests for SilentProcessRunner."""

from __future__ import annotations

import io
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src.core.config.constants import (
    DEFAULT_SUBPROCESS_TIMEOUT_SEC,
    WIN32_CREATE_NO_WINDOW,
    WIN32_SW_HIDE,
)
from src.core.process.runner import BinaryProcessResult, ProcessResult, SilentProcessRunner


class TestSilentProcessRunner:
    """Test suite for SilentProcessRunner execution and process termination."""

    def test_run_simple_python_command_success(self) -> None:
        # Arrange
        runner = SilentProcessRunner()
        cmd = [sys.executable, "-c", "import sys; print('Hello Silent World')"]

        # Act
        result = runner.run(cmd, timeout=10.0)

        # Assert
        assert isinstance(result, ProcessResult)
        assert result.is_success is True
        assert result.returncode == 0
        assert "Hello Silent World" in result.stdout

    def test_run_preserves_unicode_arguments_and_output(self) -> None:
        # Arrange
        runner = SilentProcessRunner()
        test_unicode = "Canción_日本語_★_123"
        cmd = [sys.executable, "-c", f"import sys; print('{test_unicode}')"]

        # Act
        result = runner.run(cmd, timeout=10.0)

        # Assert
        assert result.is_success is True
        assert test_unicode in result.stdout

    @patch("subprocess.Popen")
    def test_spawn_subprocess_injects_utf8_env_overriding_inherited_locale(
        self, mock_popen: MagicMock
    ) -> None:
        """Verify child processes receive UTF-8 env vars even when host env sets a legacy codepage."""
        runner = SilentProcessRunner()
        mock_proc = MagicMock()
        mock_proc.pid = 9998
        mock_proc.communicate.return_value = ("", "")
        mock_proc.returncode = 0
        mock_popen.return_value = mock_proc

        with patch.dict(
            "os.environ",
            {"PYTHONUTF8": "0", "PYTHONIOENCODING": "cp1252"},
            clear=False,
        ):
            runner.run(["dummy_cmd"], timeout=5.0)

        mock_popen.assert_called_once()
        _, kwargs = mock_popen.call_args
        assert kwargs["env"]["PYTHONUTF8"] == "1"
        assert kwargs["env"]["PYTHONIOENCODING"] == "utf-8"

    @patch("subprocess.Popen")
    def test_spawn_subprocess_honors_explicit_caller_env_overrides(
        self, mock_popen: MagicMock
    ) -> None:
        """Verify explicit caller env overrides take precedence over injected UTF-8 defaults."""
        runner = SilentProcessRunner()
        mock_proc = MagicMock()
        mock_proc.pid = 9997
        mock_proc.communicate.return_value = ("", "")
        mock_proc.returncode = 0
        mock_popen.return_value = mock_proc

        runner.run(
            ["dummy_cmd"],
            env={
                "PYTHONUTF8": "0",
                "PYTHONIOENCODING": "latin-1",
                "ASTERISMO_TEST_KEY": "custom_value",
            },
            timeout=5.0,
        )

        mock_popen.assert_called_once()
        _, kwargs = mock_popen.call_args
        assert kwargs["env"]["PYTHONUTF8"] == "0"
        assert kwargs["env"]["PYTHONIOENCODING"] == "latin-1"
        assert kwargs["env"]["ASTERISMO_TEST_KEY"] == "custom_value"

    def test_run_captures_stderr_on_nonzero_exit(self) -> None:
        # Arrange
        runner = SilentProcessRunner()
        cmd = [sys.executable, "-c",
               "import sys; sys.stderr.write('ErrorOccurred\\n'); sys.exit(42)"]

        # Act
        result = runner.run(cmd, timeout=10.0)

        # Assert
        assert result.is_success is False
        assert result.returncode == 42
        assert "ErrorOccurred" in result.stderr

    def test_run_raises_filenotfound_for_missing_binary(self) -> None:
        # Arrange
        runner = SilentProcessRunner()
        missing_bin = "non_existent_binary_xyz_123456"

        # Act & Assert
        with pytest.raises(FileNotFoundError):
            runner.run([missing_bin, "--version"], timeout=5.0)

    def test_run_raises_timeoutexpired_and_cleans_up(self) -> None:
        # Arrange
        runner = SilentProcessRunner()
        # Script that sleeps longer than timeout
        cmd = [sys.executable, "-c", "import time; time.sleep(5)"]

        # Act & Assert
        with pytest.raises(subprocess.TimeoutExpired):
            runner.run(cmd, timeout=0.5)

        # Process registry must be clean
        assert len(runner._active_processes) == 0

    @patch("subprocess.Popen")
    def test_run_applies_win32_stealth_flags(self, mock_popen: MagicMock) -> None:
        # Arrange
        runner = SilentProcessRunner()
        mock_proc = MagicMock()
        mock_proc.pid = 9999
        mock_proc.communicate.return_value = ("stdout_ok", "")
        mock_proc.returncode = 0
        mock_popen.return_value = mock_proc

        class _FakeStartupInfo:
            def __init__(self) -> None:
                self.dwFlags = 0
                self.wShowWindow = 0

        fake_startf_useshowwindow = 0x00000001

        # Act
        with (
            patch("sys.platform", "win32"),
            patch("subprocess.STARTUPINFO", _FakeStartupInfo, create=True),
            patch(
                "subprocess.STARTF_USESHOWWINDOW",
                fake_startf_useshowwindow,
                create=True,
            ),
        ):
            runner.run(["dummy_cmd"], timeout=5.0)

        # Assert
        mock_popen.assert_called_once()
        _, kwargs = mock_popen.call_args
        assert kwargs["creationflags"] == WIN32_CREATE_NO_WINDOW
        startupinfo = kwargs["startupinfo"]
        assert startupinfo is not None
        assert startupinfo.wShowWindow == WIN32_SW_HIDE
        assert startupinfo.dwFlags & fake_startf_useshowwindow

    def test_terminate_all_terminates_registered_processes(self) -> None:
        # Arrange
        runner = SilentProcessRunner()
        mock_proc = MagicMock()
        mock_proc.poll.return_value = None  # Still running
        runner._active_processes[1001] = mock_proc

        # Act
        runner.terminate_all()

        # Assert
        mock_proc.terminate.assert_called_once()
        assert len(runner._active_processes) == 0

    def test_run_streaming_captures_lines_and_stderr(self) -> None:
        """Verify run_streaming streams stdout lines in order while capturing stdout and stderr."""
        runner = SilentProcessRunner()
        streamed: list[str] = []
        cmd = [
            sys.executable,
            "-c",
            "import sys; print('line_one'); print('line_two'); sys.stderr.write('warn_msg\\n')",
        ]

        result = runner.run_streaming(
            cmd, on_stdout_line=streamed.append, timeout=10.0)

        assert result.is_success is True
        assert streamed == ["line_one", "line_two"]
        assert "line_one" in result.stdout
        assert "warn_msg" in result.stderr

    def test_run_streaming_cancellation_terminates_process(self) -> None:
        """Verify setting cancel_event during streaming terminates the subprocess cleanly."""
        import threading

        runner = SilentProcessRunner()
        cancel_event = threading.Event()
        seen: list[str] = []

        def _on_line(line: str) -> None:
            seen.append(line)
            cancel_event.set()

        cmd = [
            sys.executable,
            "-c",
            "import time; print('first', flush=True); time.sleep(5); print('second', flush=True)",
        ]

        result = runner.run_streaming(
            cmd,
            on_stdout_line=_on_line,
            cancel_event=cancel_event,
            timeout=10.0,
        )

        assert seen == ["first"]
        assert "second" not in result.stdout

    def test_run_streaming_wait_timeout_terminates_process(self) -> None:
        """Verify run_streaming kills process and re-raises TimeoutExpired if proc.wait times out."""
        runner = SilentProcessRunner()
        mock_proc = MagicMock()
        mock_proc.pid = 4321
        mock_proc.stdout = iter(["partial\n"])
        mock_proc.stderr = iter([])
        mock_proc.wait.side_effect = subprocess.TimeoutExpired(
            cmd="stub", timeout=0.5)
        mock_proc.poll.return_value = None

        with patch("subprocess.Popen", return_value=mock_proc):
            with pytest.raises(subprocess.TimeoutExpired):
                runner.run_streaming(["stub"], timeout=0.5)

        mock_proc.terminate.assert_called_once()
        assert len(runner._active_processes) == 0

    def test_run_streaming_enforces_timeout_when_stdout_stays_open_silently(self) -> None:
        """Verify timeout terminates a silent subprocess that keeps stdout open without newlines."""
        runner = SilentProcessRunner()
        cmd = [sys.executable, "-c", "import time; time.sleep(5)"]

        started = time.monotonic()
        with pytest.raises(subprocess.TimeoutExpired):
            runner.run_streaming(cmd, timeout=0.3)
        elapsed = time.monotonic() - started

        assert elapsed < 2.0
        assert len(runner._active_processes) == 0

    def test_run_streaming_cancel_event_terminates_silent_subprocess_without_newline(self) -> None:
        """Verify cancel_event terminates a silent subprocess without waiting for stdout newlines or EOF."""
        runner = SilentProcessRunner()
        cancel_event = threading.Event()
        cmd = [sys.executable, "-c", "import time; time.sleep(5)"]

        timer = threading.Timer(0.15, cancel_event.set)
        timer.start()
        started = time.monotonic()
        try:
            result = runner.run_streaming(
                cmd, cancel_event=cancel_event, timeout=5.0)
        finally:
            timer.cancel()
        elapsed = time.monotonic() - started

        assert elapsed < 2.0
        assert result.returncode != 0
        assert len(runner._active_processes) == 0

    def test_terminate_all_releases_lock_uses_shared_grace_and_reaps_survivors(self) -> None:
        """Verify terminate_all releases _lock before waiting, shares one grace deadline, and kills/reaps survivors."""
        runner = SilentProcessRunner()
        lock_was_free_during_wait: list[bool] = []
        terminated_order: list[int] = []

        def _make_stub_proc(pid: int, *, ignores_term: bool) -> MagicMock:
            proc = MagicMock()
            proc.pid = pid
            proc.poll.return_value = None

            def _terminate() -> None:
                terminated_order.append(pid)

            def _wait(timeout: float | None = None) -> int:
                acquired = runner._lock.acquire(blocking=False)
                lock_was_free_during_wait.append(acquired)
                if acquired:
                    runner._lock.release()
                if ignores_term and proc.kill.call_count == 0:
                    time.sleep(min(0.05, timeout or 0.05))
                    raise subprocess.TimeoutExpired(cmd="stub", timeout=timeout or 0.0)
                return -9 if ignores_term else 0

            proc.terminate.side_effect = _terminate
            proc.wait.side_effect = _wait
            return proc

        p1 = _make_stub_proc(101, ignores_term=True)
        p2 = _make_stub_proc(102, ignores_term=True)
        p3 = _make_stub_proc(103, ignores_term=False)
        runner._active_processes[101] = p1
        runner._active_processes[102] = p2
        runner._active_processes[103] = p3

        started = time.monotonic()
        runner.terminate_all(grace_timeout=0.12)
        elapsed = time.monotonic() - started

        assert len(runner._active_processes) == 0
        assert set(terminated_order) == {101, 102, 103}
        assert all(lock_was_free_during_wait), "_lock must be released before waiting on processes"
        assert elapsed < 0.5
        # Survivors were force-killed and reaped via wait(timeout=0.5)
        p1.kill.assert_called_once()
        p2.kill.assert_called_once()
        p3.kill.assert_not_called()
        assert p1.wait.call_count >= 2
        assert p2.wait.call_count >= 2

    @patch("subprocess.Popen")
    def test_frozen_linux_external_binary_restores_ld_library_path_orig(
        self, mock_popen: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Frozen Linux external commands restore LD_LIBRARY_PATH from LD_LIBRARY_PATH_ORIG."""
        runner = SilentProcessRunner()
        mock_proc = MagicMock()
        mock_proc.pid = 7001
        mock_proc.communicate.return_value = ("", "")
        mock_proc.returncode = 0
        mock_popen.return_value = mock_proc

        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/.mount_Asterismo/usr/bin/_internal")
        monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/usr/local/lib")

        runner.run(["/usr/bin/ffmpeg", "-version"], timeout=5.0)

        _, kwargs = mock_popen.call_args
        assert kwargs["env"]["LD_LIBRARY_PATH"] == "/usr/local/lib"

    @patch("subprocess.Popen")
    def test_frozen_linux_external_binary_unsets_ld_library_path_when_no_orig(
        self, mock_popen: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Frozen Linux external commands remove LD_LIBRARY_PATH when LD_LIBRARY_PATH_ORIG is absent."""
        runner = SilentProcessRunner()
        mock_proc = MagicMock()
        mock_proc.pid = 7002
        mock_proc.communicate.return_value = ("", "")
        mock_proc.returncode = 0
        mock_popen.return_value = mock_proc

        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/.mount_Asterismo/usr/bin/_internal")
        monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)

        runner.run(["/usr/bin/ffmpeg", "-version"], timeout=5.0)

        _, kwargs = mock_popen.call_args
        assert "LD_LIBRARY_PATH" not in kwargs["env"]

    @patch("subprocess.Popen")
    def test_frozen_linux_self_executable_keeps_bundled_ld_library_path(
        self, mock_popen: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Frozen Linux child invoking sys.executable preserves PyInstaller LD_LIBRARY_PATH."""
        runner = SilentProcessRunner()
        mock_proc = MagicMock()
        mock_proc.pid = 7003
        mock_proc.communicate.return_value = ("", "")
        mock_proc.returncode = 0
        mock_popen.return_value = mock_proc

        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/.mount_Asterismo/usr/bin/_internal")
        monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)

        runner.run([sys.executable, "--audfprint-worker", "--version"], timeout=5.0)

        _, kwargs = mock_popen.call_args
        assert kwargs["env"]["LD_LIBRARY_PATH"] == "/tmp/.mount_Asterismo/usr/bin/_internal"

    @patch("subprocess.Popen")
    def test_frozen_linux_caller_ld_library_path_override_wins(
        self, mock_popen: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Explicit caller env override for LD_LIBRARY_PATH is preserved after sanitization."""
        runner = SilentProcessRunner()
        mock_proc = MagicMock()
        mock_proc.pid = 7004
        mock_proc.communicate.return_value = ("", "")
        mock_proc.returncode = 0
        mock_popen.return_value = mock_proc

        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/.mount_Asterismo/usr/bin/_internal")
        monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)

        runner.run(
            ["/usr/bin/ffmpeg", "-version"],
            env={"LD_LIBRARY_PATH": "/opt/custom/lib"},
            timeout=5.0,
        )

        _, kwargs = mock_popen.call_args
        assert kwargs["env"]["LD_LIBRARY_PATH"] == "/opt/custom/lib"

    @patch("subprocess.Popen")
    def test_frozen_macos_external_binary_restores_dyld_and_sets_reset_env(
        self, mock_popen: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Frozen macOS external commands restore DYLD_LIBRARY_PATH_ORIG and set PYINSTALLER_RESET_ENVIRONMENT."""
        runner = SilentProcessRunner()
        mock_proc = MagicMock()
        mock_proc.pid = 7005
        mock_proc.communicate.return_value = ("", "")
        mock_proc.returncode = 0
        mock_popen.return_value = mock_proc

        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setenv("DYLD_LIBRARY_PATH", "/bundle/Frameworks")
        monkeypatch.setenv("DYLD_LIBRARY_PATH_ORIG", "/usr/local/lib")

        runner.run(["/usr/local/bin/ffmpeg", "-version"], timeout=5.0)

        _, kwargs = mock_popen.call_args
        assert kwargs["env"]["DYLD_LIBRARY_PATH"] == "/usr/local/lib"
        assert kwargs["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"

    def test_run_binary_captures_large_binary_stdout_and_concurrent_stderr(self) -> None:
        """Verify run_binary drains large raw binary stdout and concurrent stderr without pipe deadlock."""
        runner = SilentProcessRunner()
        script = (
            "import sys\n"
            "chunk = bytes(range(256)) * 64\n"  # 16 KiB per iteration
            "err_line = ('stderr_diag_' + 'x' * 1000 + '\\n').encode('utf-8')\n"
            "for i in range(16):\n"  # 256 KiB binary stdout + ~16 KiB*4 stderr
            "    sys.stdout.buffer.write(chunk)\n"
            "    sys.stdout.buffer.flush()\n"
            "    for _ in range(4):\n"
            "        sys.stderr.buffer.write(err_line)\n"
            "    sys.stderr.buffer.flush()\n"
        )
        expected_stdout = bytes(range(256)) * 64 * 16

        result = runner.run_binary([sys.executable, "-c", script], timeout=10.0)

        assert isinstance(result, BinaryProcessResult)
        assert result.is_success is True
        assert result.returncode == 0
        assert result.stdout == expected_stdout
        assert "stderr_diag_" in result.stderr
        assert len(runner._active_processes) == 0

    def test_run_binary_captures_nonzero_exit_and_stderr(self) -> None:
        """Verify run_binary returns raw stdout bytes and decoded stderr on non-zero exit."""
        runner = SilentProcessRunner()
        script = (
            "import sys\n"
            "sys.stdout.buffer.write(b'\\x00\\xff\\x80\\x7f')\n"
            "sys.stdout.buffer.flush()\n"
            "sys.stderr.write('binary_fail_msg\\n')\n"
            "sys.exit(7)\n"
        )

        result = runner.run_binary([sys.executable, "-c", script], timeout=10.0)

        assert isinstance(result, BinaryProcessResult)
        assert result.is_success is False
        assert result.returncode == 7
        assert result.stdout == b"\x00\xff\x80\x7f"
        assert "binary_fail_msg" in result.stderr
        assert len(runner._active_processes) == 0

    def test_run_binary_cancel_event_terminates_process_promptly(self) -> None:
        """Verify setting cancel_event terminates an active binary subprocess without blocking."""
        runner = SilentProcessRunner()
        cancel_event = threading.Event()
        cmd = [sys.executable, "-c", "import time; time.sleep(5)"]

        timer = threading.Timer(0.15, cancel_event.set)
        timer.start()
        started = time.monotonic()
        try:
            result = runner.run_binary(cmd, cancel_event=cancel_event, timeout=5.0)
        finally:
            timer.cancel()
        elapsed = time.monotonic() - started

        assert isinstance(result, BinaryProcessResult)
        assert elapsed < 2.0
        assert result.is_success is False
        assert result.returncode != 0
        assert len(runner._active_processes) == 0

    def test_run_binary_timeout_raises_and_cleans_up(self) -> None:
        """Verify run_binary raises TimeoutExpired and clears active process registry on timeout."""
        runner = SilentProcessRunner()
        cmd = [sys.executable, "-c", "import time; time.sleep(5)"]

        started = time.monotonic()
        with pytest.raises(subprocess.TimeoutExpired):
            runner.run_binary(cmd, timeout=0.3)
        elapsed = time.monotonic() - started

        assert elapsed < 2.0
        assert len(runner._active_processes) == 0

    @patch("subprocess.Popen")
    def test_run_binary_applies_win32_stealth_flags_and_binary_mode(
        self, mock_popen: MagicMock
    ) -> None:
        """Verify run_binary spawns in binary mode with Win32 CREATE_NO_WINDOW and SW_HIDE flags."""
        runner = SilentProcessRunner()
        mock_proc = MagicMock()
        mock_proc.pid = 8801
        mock_proc.stdout = io.BytesIO(b"\x01\x02\x03\x04")
        mock_proc.stderr = io.BytesIO(b"diag\n")
        mock_proc.returncode = 0
        mock_proc.wait.return_value = 0
        mock_popen.return_value = mock_proc

        class _FakeStartupInfo:
            def __init__(self) -> None:
                self.dwFlags = 0
                self.wShowWindow = 0

        fake_startf_useshowwindow = 0x00000001

        with (
            patch("sys.platform", "win32"),
            patch("subprocess.STARTUPINFO", _FakeStartupInfo, create=True),
            patch(
                "subprocess.STARTF_USESHOWWINDOW",
                fake_startf_useshowwindow,
                create=True,
            ),
        ):
            result = runner.run_binary(["dummy_ffmpeg", "-i", "in.wav"], timeout=5.0)

        assert result.stdout == b"\x01\x02\x03\x04"
        assert "diag" in result.stderr
        mock_popen.assert_called_once()
        _, kwargs = mock_popen.call_args
        assert kwargs.get("text", False) is False
        assert kwargs["creationflags"] == WIN32_CREATE_NO_WINDOW
        startupinfo = kwargs["startupinfo"]
        assert startupinfo is not None
        assert startupinfo.wShowWindow == WIN32_SW_HIDE
        assert startupinfo.dwFlags & fake_startf_useshowwindow

    @patch("subprocess.Popen")
    def test_run_binary_sanitizes_frozen_linux_and_macos_env(
        self, mock_popen: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Verify run_binary sanitizes dynamic-linker env vars for frozen Linux and macOS external binaries."""
        runner = SilentProcessRunner()

        def _make_proc(pid: int) -> MagicMock:
            proc = MagicMock()
            proc.pid = pid
            proc.stdout = io.BytesIO(b"")
            proc.stderr = io.BytesIO(b"")
            proc.returncode = 0
            proc.wait.return_value = 0
            return proc

        mock_popen.side_effect = [_make_proc(8802), _make_proc(8803)]

        # Frozen Linux
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/.mount_Asterismo/usr/bin/_internal")
        monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/usr/local/lib")

        runner.run_binary(["/usr/bin/ffmpeg", "-i", "a.wav"], timeout=5.0)
        _, linux_kwargs = mock_popen.call_args_list[0]
        assert linux_kwargs["env"]["LD_LIBRARY_PATH"] == "/usr/local/lib"

        # Frozen macOS
        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setenv("DYLD_LIBRARY_PATH", "/bundle/Frameworks")
        monkeypatch.setenv("DYLD_LIBRARY_PATH_ORIG", "/usr/local/lib")

        runner.run_binary(["/usr/local/bin/ffmpeg", "-i", "a.wav"], timeout=5.0)
        _, mac_kwargs = mock_popen.call_args_list[1]
        assert mac_kwargs["env"]["DYLD_LIBRARY_PATH"] == "/usr/local/lib"
        assert mac_kwargs["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
