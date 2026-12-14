"""Silent Subprocess Runner.

Enforces stealth execution on Windows:
- Win32 CREATE_NO_WINDOW and STARTF_USESHOWWINDOW / SW_HIDE flags.
- Complete stdin/stdout/stderr pipe capture.
- Active PID registration with graceful termination and force-kill fallback.
- Standardized ProcessResult return structure.
"""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Sequence

from src.core.config.constants import (
    DEFAULT_SUBPROCESS_TIMEOUT_SEC,
    ENCODING_ERROR_POLICY,
    ENV_LD_LIBRARY_PATH,
    ENV_LD_LIBRARY_PATH_ORIG,
    ENV_PYTHONIOENCODING,
    ENV_PYTHONUTF8,
    ENV_PYTHONUTF8_ENABLED,
    STREAM_POLL_INTERVAL_SECONDS,
    UTF8_ENCODING,
    WIN32_CREATE_NO_WINDOW,
    WIN32_SW_HIDE,
)

_EOF_SENTINEL = object()


@dataclass(frozen=True, slots=True)
class ProcessResult:
    """Immutable result of a completed or failed subprocess execution."""

    returncode: int
    stdout: str
    stderr: str
    command: tuple[str, ...]

    @property
    def is_success(self) -> bool:
        """True if the subprocess exited cleanly with returncode 0."""
        return self.returncode == 0


class SilentProcessRunner:
    """Thread-safe runner executing CLI subprocesses without console windows."""

    def __init__(self) -> None:
        self._active_processes: dict[int, subprocess.Popen[str]] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _is_self_executable(cmd_tuple: tuple[str, ...]) -> bool:
        """Return True if the command invokes the current frozen/Python executable itself."""
        if not cmd_tuple:
            return False
        exe = cmd_tuple[0]
        if exe == sys.executable:
            return True
        try:
            return Path(exe).resolve() == Path(sys.executable).resolve()
        except (OSError, ValueError):
            return False

    @classmethod
    def _sanitize_frozen_linux_env(
        cls,
        cmd_tuple: tuple[str, ...],
        run_env: dict[str, str],
    ) -> None:
        """Restore original LD_LIBRARY_PATH for external binaries launched from a frozen Linux bundle.

        PyInstaller's bootloader sets LD_LIBRARY_PATH to its bundled `_internal/` directory and
        preserves the host value in LD_LIBRARY_PATH_ORIG. External system binaries (such as
        /usr/bin/ffmpeg) must not inherit the bundled libstdc++ path, or they fail with GLIBCXX
        version mismatches on newer Linux distributions.
        """
        if not (getattr(sys, "frozen", False) and sys.platform.startswith("linux")):
            return
        if cls._is_self_executable(cmd_tuple):
            return

        orig_ld_path = run_env.get(ENV_LD_LIBRARY_PATH_ORIG)
        if orig_ld_path is not None:
            run_env[ENV_LD_LIBRARY_PATH] = orig_ld_path
        else:
            run_env.pop(ENV_LD_LIBRARY_PATH, None)

    def _spawn_subprocess(
        self,
        cmd_tuple: tuple[str, ...],
        env: Mapping[str, str] | None,
        cwd: str | None,
        bufsize: int = -1,
    ) -> subprocess.Popen[str]:
        """Launch subprocess with platform stealth flags and merged environment."""
        creation_flags = 0
        startupinfo = None

        if sys.platform == "win32":
            creation_flags = WIN32_CREATE_NO_WINDOW
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = WIN32_SW_HIDE

        run_env = os.environ.copy()
        self._sanitize_frozen_linux_env(cmd_tuple, run_env)
        run_env[ENV_PYTHONUTF8] = ENV_PYTHONUTF8_ENABLED
        run_env[ENV_PYTHONIOENCODING] = UTF8_ENCODING
        if env:
            run_env.update(env)

        return subprocess.Popen(
            list(cmd_tuple),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=creation_flags,
            startupinfo=startupinfo,
            env=run_env,
            cwd=cwd,
            text=True,
            bufsize=bufsize,
            encoding=UTF8_ENCODING,
            errors=ENCODING_ERROR_POLICY,
        )

    def _terminate_and_drain(
        self,
        proc: subprocess.Popen[str],
        stdout_thread: threading.Thread,
        stderr_thread: threading.Thread,
    ) -> None:
        """Terminate running subprocess and wait briefly for pipe reader threads to unwind."""
        self._kill_process(proc)
        stdout_thread.join(timeout=1.0)
        stderr_thread.join(timeout=1.0)

    def run(
        self,
        command: Sequence[str],
        timeout: float = DEFAULT_SUBPROCESS_TIMEOUT_SEC,
        env: Mapping[str, str] | None = None,
        cwd: str | None = None,
    ) -> ProcessResult:
        """Execute a CLI command silently, returning captured output.

        Raises:
            FileNotFoundError: If the binary command does not exist.
            TimeoutExpired: If execution exceeds the specified timeout.
            PermissionError: If execution permissions are denied.
        """
        cmd_tuple = tuple(str(arg) for arg in command)
        proc = self._spawn_subprocess(cmd_tuple, env=env, cwd=cwd)

        with self._lock:
            self._active_processes[proc.pid] = proc

        try:
            stdout_str, stderr_str = proc.communicate(timeout=timeout)
            return ProcessResult(
                returncode=proc.returncode,
                stdout=stdout_str,
                stderr=stderr_str,
                command=cmd_tuple,
            )
        except subprocess.TimeoutExpired as exc:
            self._kill_process(proc)
            proc.communicate()  # drain pipes
            raise exc
        finally:
            with self._lock:
                self._active_processes.pop(proc.pid, None)

    def run_streaming(
        self,
        command: Sequence[str],
        on_stdout_line: Callable[[str], None] | None = None,
        cancel_event: threading.Event | None = None,
        timeout: float = DEFAULT_SUBPROCESS_TIMEOUT_SEC,
        env: Mapping[str, str] | None = None,
        cwd: str | None = None,
    ) -> ProcessResult:
        """Execute a CLI command silently, streaming stdout lines in real-time.

        Args:
            command: Command and arguments sequence.
            on_stdout_line: Optional callback invoked for each line of stdout.
            cancel_event: Optional event monitored to trigger premature process termination.
            timeout: Subprocess timeout in seconds.
            env: Optional environment variables dictionary.
            cwd: Working directory.

        Returns:
            ProcessResult with complete captured stdout and stderr.
        """
        cmd_tuple = tuple(str(arg) for arg in command)
        proc = self._spawn_subprocess(cmd_tuple, env=env, cwd=cwd, bufsize=1)

        with self._lock:
            self._active_processes[proc.pid] = proc

        stdout_lines: list[str] = []
        stderr_chunks: list[str] = []
        stdout_queue: queue.Queue[str | object] = queue.Queue()

        def _drain_stdout() -> None:
            try:
                if proc.stdout is not None:
                    for raw_line in proc.stdout:
                        stdout_queue.put(raw_line.rstrip("\r\n"))
            finally:
                stdout_queue.put(_EOF_SENTINEL)

        def _drain_stderr() -> None:
            if proc.stderr is not None:
                for line in proc.stderr:
                    stderr_chunks.append(line)

        stdout_thread = threading.Thread(target=_drain_stdout, daemon=True)
        stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
        stdout_thread.start()
        stderr_thread.start()

        deadline = time.monotonic() + timeout if timeout is not None else None
        stdout_eof = proc.stdout is None

        try:
            while not stdout_eof:
                if cancel_event is not None and cancel_event.is_set():
                    self._terminate_and_drain(
                        proc, stdout_thread, stderr_thread)
                    return ProcessResult(
                        returncode=proc.returncode if proc.returncode is not None else -1,
                        stdout="\n".join(stdout_lines),
                        stderr="".join(stderr_chunks),
                        command=cmd_tuple,
                    )

                wait_slice = STREAM_POLL_INTERVAL_SECONDS
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(
                            cmd=list(cmd_tuple), timeout=timeout
                        )
                    wait_slice = min(wait_slice, remaining)

                try:
                    item = stdout_queue.get(timeout=wait_slice)
                except queue.Empty:
                    continue

                if item is _EOF_SENTINEL:
                    stdout_eof = True
                    continue

                line = str(item)
                stdout_lines.append(line)
                if on_stdout_line is not None:
                    on_stdout_line(line)

            wait_timeout = (
                max(0.0, deadline - time.monotonic())
                if deadline is not None
                else None
            )
            proc.wait(timeout=wait_timeout)
            stdout_thread.join(timeout=1.0)
            stderr_thread.join(timeout=2.0)
            return ProcessResult(
                returncode=proc.returncode if proc.returncode is not None else -1,
                stdout="\n".join(stdout_lines),
                stderr="".join(stderr_chunks),
                command=cmd_tuple,
            )
        except subprocess.TimeoutExpired as exc:
            self._terminate_and_drain(proc, stdout_thread, stderr_thread)
            raise exc
        finally:
            with self._lock:
                self._active_processes.pop(proc.pid, None)

    def _kill_process(self, proc: subprocess.Popen[str]) -> None:
        """Attempt graceful termination before force killing."""
        try:
            proc.terminate()
            proc.wait(timeout=1.0)
        except (subprocess.TimeoutExpired, OSError):
            try:
                proc.kill()
            except OSError:
                pass

    def terminate_all(self, grace_timeout: float = 1.0) -> None:
        """Terminate all currently active processes managed by this runner without holding _lock."""
        with self._lock:
            procs = list(self._active_processes.values())
            self._active_processes.clear()

        # Pass 1: send graceful termination signal to all running processes
        alive: list[subprocess.Popen[str]] = []
        for proc in procs:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    alive.append(proc)
            except OSError:
                pass

        # Wait against a single shared monotonic grace deadline across all alive processes
        deadline = time.monotonic() + max(0.0, grace_timeout)
        survivors: list[subprocess.Popen[str]] = []
        for proc in alive:
            try:
                if proc.poll() is not None:
                    continue
                remaining = max(0.0, deadline - time.monotonic())
                proc.wait(timeout=remaining)
            except (subprocess.TimeoutExpired, OSError):
                survivors.append(proc)

        # Pass 2: force-kill and reap any processes that survived the grace period
        for proc in survivors:
            try:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=0.5)
            except (subprocess.TimeoutExpired, OSError):
                pass
