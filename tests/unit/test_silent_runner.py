"""Unit tests for SilentProcessRunner."""

from __future__ import annotations

import io
import subprocess
import sys
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from src.core.config import STREAM_MAX_RETAINED_LINES
from src.core.config.constants import (
    WIN32_CREATE_NO_WINDOW,
    WIN32_SW_HIDE,
)
from src.core.process.runner import BinaryProcessResult, ProcessResult, SilentProcessRunner


class TestSilentProcessRunner:
    """Test suite for SilentProcessRunner execution and process termination."""

    def test_run_simple_python_command_success(self) -> None:
        runner = SilentProcessRunner()
        cmd = [sys.executable, "-c", "import sys; print('Hello Silent World')"]

        result = runner.run(cmd, timeout=10.0)

        assert isinstance(result, ProcessResult)
        assert result.is_success is True
        assert result.returncode == 0
        assert "Hello Silent World" in result.stdout

    def test_run_preserves_unicode_arguments_and_output(self) -> None:
        runner = SilentProcessRunner()
        test_unicode = "Canción_日本語_★_123"
        cmd = [sys.executable, "-c", f"import sys; print('{test_unicode}')"]

        result = runner.run(cmd, timeout=10.0)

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
        runner = SilentProcessRunner()
        cmd = [
            sys.executable,
            "-c",
            "import sys; sys.stderr.write('ErrorOccurred\\n'); sys.exit(42)",
        ]

        result = runner.run(cmd, timeout=10.0)

        assert result.is_success is False
        assert result.returncode == 42
        assert "ErrorOccurred" in result.stderr

    def test_run_raises_filenotfound_for_missing_binary(self) -> None:
        runner = SilentProcessRunner()

        with pytest.raises(FileNotFoundError):
            runner.run(["non_existent_binary_xyz_123456", "--version"], timeout=5.0)

    def test_run_raises_timeoutexpired_and_cleans_up(self) -> None:
        runner = SilentProcessRunner()
        cmd = [sys.executable, "-c", "import time; time.sleep(2)"]

        with pytest.raises(subprocess.TimeoutExpired):
            runner.run(cmd, timeout=0.4)

        assert len(runner._active_processes) == 0

    @patch("subprocess.Popen")
    def test_run_applies_win32_stealth_flags(self, mock_popen: MagicMock) -> None:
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

        mock_popen.assert_called_once()
        _, kwargs = mock_popen.call_args
        assert kwargs["creationflags"] == WIN32_CREATE_NO_WINDOW
        startupinfo = kwargs["startupinfo"]
        assert startupinfo is not None
        assert startupinfo.wShowWindow == WIN32_SW_HIDE
        assert startupinfo.dwFlags & fake_startf_useshowwindow

    def test_terminate_all_terminates_registered_processes(self) -> None:
        runner = SilentProcessRunner()
        mock_proc = MagicMock()
        mock_proc.poll.return_value = None
        runner._active_processes[1001] = mock_proc

        runner.terminate_all()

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

        result = runner.run_streaming(cmd, on_stdout_line=streamed.append, timeout=10.0)

        assert result.is_success is True
        assert streamed == ["line_one", "line_two"]
        assert "line_one" in result.stdout
        assert "warn_msg" in result.stderr

    def test_run_streaming_cancellation_terminates_process(self) -> None:
        """Verify setting cancel_event during streaming terminates the subprocess cleanly."""
        runner = SilentProcessRunner()
        cancel_event = threading.Event()
        seen: list[str] = []

        def _on_line(line: str) -> None:
            seen.append(line)
            cancel_event.set()

        cmd = [
            sys.executable,
            "-c",
            "import time; print('first', flush=True); time.sleep(2); print('second', flush=True)",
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
        mock_proc.wait.side_effect = subprocess.TimeoutExpired(cmd="stub", timeout=0.5)
        mock_proc.poll.return_value = None

        with patch("subprocess.Popen", return_value=mock_proc):
            with pytest.raises(subprocess.TimeoutExpired):
                runner.run_streaming(["stub"], timeout=0.5)

        mock_proc.terminate.assert_called_once()
        assert len(runner._active_processes) == 0

    def test_run_streaming_enforces_timeout_when_stdout_stays_open_silently(self) -> None:
        """Verify timeout terminates a silent subprocess that keeps stdout open without newlines."""
        runner = SilentProcessRunner()
        cmd = [sys.executable, "-c", "import time; time.sleep(2)"]

        started = time.monotonic()
        with pytest.raises(subprocess.TimeoutExpired):
            runner.run_streaming(cmd, timeout=0.3)
        elapsed = time.monotonic() - started

        assert elapsed < 1.5
        assert len(runner._active_processes) == 0

    def test_run_streaming_cancel_event_terminates_silent_subprocess_without_newline(self) -> None:
        """Verify cancel_event terminates a silent subprocess without waiting for stdout newlines or EOF."""
        runner = SilentProcessRunner()
        cancel_event = threading.Event()
        cmd = [sys.executable, "-c", "import time; time.sleep(2)"]

        timer = threading.Timer(0.15, cancel_event.set)
        timer.start()
        started = time.monotonic()
        try:
            result = runner.run_streaming(cmd, cancel_event=cancel_event, timeout=5.0)
        finally:
            timer.cancel()
        elapsed = time.monotonic() - started

        assert elapsed < 1.5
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
        p1.kill.assert_called_once()
        p2.kill.assert_called_once()
        p3.kill.assert_not_called()
        assert p1.wait.call_count >= 2
        assert p2.wait.call_count >= 2

    @patch("subprocess.Popen")
    def test_run_sanitizes_frozen_env_smoke(
        self, mock_popen: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Smoke test verifying run() wires frozen dynamic-linker env sanitization."""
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
        assert kwargs["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"

    def test_run_binary_captures_large_binary_stdout_and_concurrent_stderr(self) -> None:
        """Verify run_binary drains large raw binary stdout and concurrent stderr without pipe deadlock."""
        runner = SilentProcessRunner()
        script = (
            "import sys\n"
            "chunk = bytes(range(256)) * 64\n"
            "err_line = ('stderr_diag_' + 'x' * 1000 + '\\n').encode('utf-8')\n"
            "for i in range(16):\n"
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
        cmd = [sys.executable, "-c", "import time; time.sleep(2)"]

        timer = threading.Timer(0.15, cancel_event.set)
        timer.start()
        started = time.monotonic()
        try:
            result = runner.run_binary(cmd, cancel_event=cancel_event, timeout=5.0)
        finally:
            timer.cancel()
        elapsed = time.monotonic() - started

        assert isinstance(result, BinaryProcessResult)
        assert elapsed < 1.5
        assert result.is_success is False
        assert result.returncode != 0
        assert len(runner._active_processes) == 0

    def test_run_binary_timeout_raises_and_cleans_up(self) -> None:
        """Verify run_binary raises TimeoutExpired and clears active process registry on timeout."""
        runner = SilentProcessRunner()
        cmd = [sys.executable, "-c", "import time; time.sleep(2)"]

        started = time.monotonic()
        with pytest.raises(subprocess.TimeoutExpired):
            runner.run_binary(cmd, timeout=0.3)
        elapsed = time.monotonic() - started

        assert elapsed < 1.5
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
    def test_run_binary_sanitizes_frozen_env_smoke(
        self, mock_popen: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Smoke test verifying run_binary() wires frozen dynamic-linker env sanitization."""
        runner = SilentProcessRunner()
        mock_proc = MagicMock()
        mock_proc.pid = 8802
        mock_proc.stdout = io.BytesIO(b"")
        mock_proc.stderr = io.BytesIO(b"")
        mock_proc.returncode = 0
        mock_proc.wait.return_value = 0
        mock_popen.return_value = mock_proc

        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/.mount_Asterismo/usr/bin/_internal")
        monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/usr/local/lib")

        runner.run_binary(["/usr/bin/ffmpeg", "-i", "a.wav"], timeout=5.0)

        _, kwargs = mock_popen.call_args
        assert kwargs["env"]["LD_LIBRARY_PATH"] == "/usr/local/lib"
        assert kwargs["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"

    def test_run_binary_returns_bytearray_directly_without_join_duplication(self) -> None:
        """Verify run_binary accumulates stdout into a bytearray and returns it directly."""
        runner = SilentProcessRunner()
        script = (
            "import sys\n"
            "chunk = bytes(range(256)) * 256\n"
            "for _ in range(4):\n"
            "    sys.stdout.buffer.write(chunk)\n"
            "sys.stdout.buffer.flush()\n"
            "sys.stderr.write('diag_line\\n')\n"
        )
        expected = bytes(range(256)) * 256 * 4

        result = runner.run_binary([sys.executable, "-c", script], timeout=10.0)

        assert isinstance(result, BinaryProcessResult)
        assert result.is_success is True
        assert isinstance(result.stdout, bytearray)
        assert result.stdout == expected
        assert "diag_line" in result.stderr
        assert len(runner._active_processes) == 0

    @patch("subprocess.Popen")
    def test_run_binary_cancel_returns_bytearray_when_reader_thread_finished(
        self, mock_popen: MagicMock
    ) -> None:
        """Verify cancelled run_binary returns bytearray directly once stdout reader has unwound."""
        runner = SilentProcessRunner()
        cancel_event = threading.Event()
        unblock_read = threading.Event()
        first_chunk_sent = threading.Event()

        class _ClosableStdout:
            def __init__(self) -> None:
                self._calls = 0

            def read(self, _size: int = -1) -> bytes:
                self._calls += 1
                if self._calls == 1:
                    first_chunk_sent.set()
                    return b"prefix_pcm"
                unblock_read.wait(timeout=2.0)
                return b""

        mock_proc = MagicMock()
        mock_proc.pid = 8810
        mock_proc.stdout = _ClosableStdout()
        mock_proc.stderr = io.BytesIO(b"stderr_before_cancel\n")
        mock_proc.returncode = -15
        mock_proc.terminate.side_effect = unblock_read.set
        mock_popen.return_value = mock_proc

        def _trigger_cancel() -> None:
            first_chunk_sent.wait(timeout=2.0)
            cancel_event.set()

        canceller = threading.Thread(target=_trigger_cancel, daemon=True)
        canceller.start()
        try:
            result = runner.run_binary(
                ["dummy_ffmpeg"], cancel_event=cancel_event, timeout=5.0
            )
        finally:
            unblock_read.set()
            canceller.join(timeout=2.0)

        assert isinstance(result.stdout, bytearray)
        assert result.stdout == b"prefix_pcm"
        assert "stderr_before_cancel" in result.stderr
        assert len(runner._active_processes) == 0

    @patch("subprocess.Popen")
    def test_run_binary_cancel_copies_to_bytes_if_reader_thread_still_alive(
        self, mock_popen: MagicMock
    ) -> None:
        """Verify cancelled run_binary snapshots bytes when stdout reader thread outlives join timeout."""
        runner = SilentProcessRunner()
        cancel_event = threading.Event()
        release_stuck_read = threading.Event()
        first_chunk_sent = threading.Event()
        late_chunk_returned = threading.Event()

        class _StuckStdout:
            def __init__(self) -> None:
                self._calls = 0

            def read(self, _size: int = -1) -> bytes:
                self._calls += 1
                if self._calls == 1:
                    first_chunk_sent.set()
                    return b"safe_prefix"
                if self._calls == 2:
                    release_stuck_read.wait(timeout=2.0)
                    late_chunk_returned.set()
                    return b"_late_mutation"
                return b""

        mock_proc = MagicMock()
        mock_proc.pid = 8811
        mock_proc.stdout = _StuckStdout()
        mock_proc.stderr = io.BytesIO(b"")
        mock_proc.returncode = -9
        mock_popen.return_value = mock_proc

        def _fast_terminate_and_drain(
            proc: MagicMock,
            stdout_thread: threading.Thread,
            stderr_thread: threading.Thread,
        ) -> None:
            runner._kill_process(proc)
            stdout_thread.join(timeout=0.05)
            stderr_thread.join(timeout=0.05)

        def _trigger_cancel() -> None:
            first_chunk_sent.wait(timeout=2.0)
            cancel_event.set()

        canceller = threading.Thread(target=_trigger_cancel, daemon=True)
        canceller.start()
        try:
            with patch.object(
                runner, "_terminate_and_drain", side_effect=_fast_terminate_and_drain
            ):
                result = runner.run_binary(
                    ["dummy_ffmpeg"], cancel_event=cancel_event, timeout=5.0
                )
            assert isinstance(result.stdout, bytes)
            assert result.stdout == b"safe_prefix"
            # Unblock the stuck reader and confirm late writes cannot mutate returned stdout
            release_stuck_read.set()
            late_chunk_returned.wait(timeout=2.0)
            time.sleep(0.02)
            assert result.stdout == b"safe_prefix"
        finally:
            release_stuck_read.set()
            canceller.join(timeout=2.0)

        assert len(runner._active_processes) == 0

    def test_run_streaming_caps_retained_tails_by_default_when_callback_provided(self) -> None:
        """Verify run_streaming delivers all stdout lines to callback while capping retained stdout/stderr tails."""
        assert STREAM_MAX_RETAINED_LINES == 200
        runner = SilentProcessRunner()
        total_lines = STREAM_MAX_RETAINED_LINES + 60
        streamed: list[str] = []
        script = (
            "import sys\n"
            f"for i in range({total_lines}):\n"
            "    print(f'out_{i}')\n"
            "    sys.stderr.write(f'err_{i}\\n')\n"
            "sys.exit(3)\n"
        )

        result = runner.run_streaming(
            [sys.executable, "-c", script],
            on_stdout_line=streamed.append,
            timeout=10.0,
        )

        assert result.returncode == 3
        assert result.is_success is False
        assert streamed == [f"out_{i}" for i in range(total_lines)]
        expected_stdout_tail = [
            f"out_{i}" for i in range(total_lines - STREAM_MAX_RETAINED_LINES, total_lines)
        ]
        expected_stderr_tail = [
            f"err_{i}" for i in range(total_lines - STREAM_MAX_RETAINED_LINES, total_lines)
        ]
        assert result.stdout.splitlines() == expected_stdout_tail
        assert result.stderr.splitlines() == expected_stderr_tail

    def test_run_streaming_explicit_positive_max_retained_lines_cap(self) -> None:
        """Verify explicit positive max_retained_lines bounds stdout while keeping stderr diagnostics bounded."""
        runner = SilentProcessRunner()
        total_lines = STREAM_MAX_RETAINED_LINES + 50
        streamed: list[str] = []
        script = (
            "import sys\n"
            f"for i in range({total_lines}):\n"
            "    print(f'out_{i}')\n"
            "    sys.stderr.write(f'err_{i}\\n')\n"
        )

        result = runner.run_streaming(
            [sys.executable, "-c", script],
            on_stdout_line=streamed.append,
            max_retained_lines=10,
            timeout=10.0,
        )

        assert result.is_success is True
        assert streamed == [f"out_{i}" for i in range(total_lines)]
        assert result.stdout.splitlines() == [
            f"out_{i}" for i in range(total_lines - 10, total_lines)
        ]
        assert result.stderr.splitlines() == [
            f"err_{i}" for i in range(total_lines - STREAM_MAX_RETAINED_LINES, total_lines)
        ]

        # Explicit positive cap without callback also bounds stdout and stderr
        result_no_cb = runner.run_streaming(
            [sys.executable, "-c", script],
            max_retained_lines=5,
            timeout=10.0,
        )
        assert result_no_cb.is_success is True
        assert result_no_cb.stdout.splitlines() == [
            f"out_{i}" for i in range(total_lines - 5, total_lines)
        ]
        assert result_no_cb.stderr.splitlines() == [
            f"err_{i}" for i in range(total_lines - STREAM_MAX_RETAINED_LINES, total_lines)
        ]

    def test_run_streaming_zero_max_retained_lines_omits_stdout_keeps_callback_and_stderr(self) -> None:
        """Verify max_retained_lines=0 returns empty stdout without suppressing callback or stderr diagnostics."""
        runner = SilentProcessRunner()
        total_lines = STREAM_MAX_RETAINED_LINES + 40
        streamed: list[str] = []
        script = (
            "import sys\n"
            f"for i in range({total_lines}):\n"
            "    print(f'out_{i}')\n"
            "    sys.stderr.write(f'err_{i}\\n')\n"
        )

        result = runner.run_streaming(
            [sys.executable, "-c", script],
            on_stdout_line=streamed.append,
            max_retained_lines=0,
            timeout=10.0,
        )

        assert result.is_success is True
        assert streamed == [f"out_{i}" for i in range(total_lines)]
        assert result.stdout == ""
        assert result.stderr.splitlines() == [
            f"err_{i}" for i in range(total_lines - STREAM_MAX_RETAINED_LINES, total_lines)
        ]

    def test_run_streaming_without_callback_or_cap_preserves_full_output(self) -> None:
        """Verify run_streaming retains full stdout and stderr when on_stdout_line and max_retained_lines are None."""
        runner = SilentProcessRunner()
        total_lines = STREAM_MAX_RETAINED_LINES + 60
        script = (
            "import sys\n"
            f"for i in range({total_lines}):\n"
            "    print(f'out_{i}')\n"
            "    sys.stderr.write(f'err_{i}\\n')\n"
        )

        result = runner.run_streaming(
            [sys.executable, "-c", script],
            timeout=10.0,
        )

        assert result.is_success is True
        assert result.stdout.splitlines() == [f"out_{i}" for i in range(total_lines)]
        assert result.stderr.splitlines() == [f"err_{i}" for i in range(total_lines)]

    @patch("subprocess.Popen")
    def test_run_streaming_negative_max_retained_lines_raises_before_spawning(
        self, mock_popen: MagicMock
    ) -> None:
        """Verify negative max_retained_lines raises ValueError without spawning a subprocess."""
        runner = SilentProcessRunner()

        with pytest.raises(ValueError, match="max_retained_lines"):
            runner.run_streaming(["dummy_cmd"], max_retained_lines=-1)

        mock_popen.assert_not_called()
