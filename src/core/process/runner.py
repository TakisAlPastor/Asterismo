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
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from src.core.config.constants import (
    BUFFER_CHUNK_SIZE_BYTES,
    DEFAULT_SUBPROCESS_TIMEOUT_SEC,
    ENCODING_ERROR_POLICY,
    ENV_PYTHONIOENCODING,
    ENV_PYTHONUTF8,
    ENV_PYTHONUTF8_ENABLED,
    STREAM_MAX_RETAINED_LINES,
    STREAM_POLL_INTERVAL_SECONDS,
    UTF8_ENCODING,
    WIN32_CREATE_NO_WINDOW,
    WIN32_SW_HIDE,
)
from src.core.process.env_utils import sanitize_frozen_external_env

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


@dataclass(frozen=True, slots=True)
class BinaryProcessResult:
    """Immutable result of a completed or failed binary-stdout subprocess execution."""

    returncode: int
    stdout: bytes | bytearray
    stderr: str
    command: tuple[str, ...]

    @property
    def is_success(self) -> bool:
        """True if the subprocess exited cleanly with returncode 0."""
        return self.returncode == 0


class SilentProcessRunner:
    """Thread-safe runner executing CLI subprocesses without console windows."""

    def __init__(self) -> None:
        self._active_processes: dict[int, subprocess.Popen[Any]] = {}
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
        """Sanitize dynamic-linker paths for external binaries launched from a frozen bundle."""
        sanitized = sanitize_frozen_external_env(
            run_env,
            is_self_executable=cls._is_self_executable(cmd_tuple),
        )
        run_env.clear()
        run_env.update(sanitized)

    def _spawn_subprocess(
        self,
        cmd_tuple: tuple[str, ...],
        env: Mapping[str, str] | None,
        cwd: str | None,
        bufsize: int = -1,
        text: bool = True,
    ) -> subprocess.Popen[Any]:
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

        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "creationflags": creation_flags,
            "startupinfo": startupinfo,
            "env": run_env,
            "cwd": cwd,
            "text": text,
            "bufsize": bufsize,
        }
        if text:
            popen_kwargs["encoding"] = UTF8_ENCODING
            popen_kwargs["errors"] = ENCODING_ERROR_POLICY

        return subprocess.Popen(list(cmd_tuple), **popen_kwargs)

    def _terminate_and_drain(
        self,
        proc: subprocess.Popen[Any],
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
        max_retained_lines: int | None = None,
    ) -> ProcessResult:
        """Execute a CLI command silently, streaming stdout lines in real-time.

        Args:
            command: Command and arguments sequence.
            on_stdout_line: Optional callback invoked for each line of stdout.
            cancel_event: Optional event monitored to trigger premature process termination.
            timeout: Subprocess timeout in seconds.
            env: Optional environment variables dictionary.
            cwd: Working directory.
            max_retained_lines: Optional maximum number of stdout tail lines to retain in
                ``ProcessResult.stdout``. When ``None`` and ``on_stdout_line`` is provided,
                defaults to ``STREAM_MAX_RETAINED_LINES``. When ``None`` and no callback is
                provided, retains full output. ``0`` omits stdout retention while preserving
                bounded stderr diagnostics.

        Returns:
            ProcessResult with captured (or tail-bounded) stdout and stderr.

        Raises:
            ValueError: If ``max_retained_lines`` is negative.
        """
        if max_retained_lines is not None and max_retained_lines < 0:
            raise ValueError(
                f"max_retained_lines must be >= 0 or None, got {max_retained_lines}"
            )

        effective_stdout_limit: int | None
        if max_retained_lines is not None:
            effective_stdout_limit = max_retained_lines
        elif on_stdout_line is not None:
            effective_stdout_limit = STREAM_MAX_RETAINED_LINES
        else:
            effective_stdout_limit = None

        cmd_tuple = tuple(str(arg) for arg in command)
        proc = self._spawn_subprocess(cmd_tuple, env=env, cwd=cwd, bufsize=1)

        with self._lock:
            self._active_processes[proc.pid] = proc

        stdout_lines: list[str] | deque[str]
        stderr_chunks: list[str] | deque[str]
        if effective_stdout_limit is None:
            stdout_lines = []
            stderr_chunks = []
        else:
            stdout_lines = deque(maxlen=effective_stdout_limit)
            stderr_limit = max(effective_stdout_limit, STREAM_MAX_RETAINED_LINES)
            stderr_chunks = deque(maxlen=stderr_limit)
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
                if effective_stdout_limit != 0:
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

    def run_binary(
        self,
        command: Sequence[str],
        timeout: float = DEFAULT_SUBPROCESS_TIMEOUT_SEC,
        env: Mapping[str, str] | None = None,
        cwd: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> BinaryProcessResult:
        """Execute a CLI command silently, capturing raw binary stdout and decoded stderr.

        Uses dual daemon reader threads so large binary stdout streams and concurrent
        stderr diagnostics cannot deadlock OS pipe buffers, while polling for
        cooperative cancellation and timeout deadlines.
        """
        cmd_tuple = tuple(str(arg) for arg in command)
        proc = self._spawn_subprocess(cmd_tuple, env=env, cwd=cwd, text=False)

        with self._lock:
            self._active_processes[proc.pid] = proc

        stdout_buf = bytearray()
        stderr_buf = bytearray()
        stdout_done = threading.Event()

        def _drain_stdout() -> None:
            try:
                if proc.stdout is not None:
                    while True:
                        chunk = proc.stdout.read(BUFFER_CHUNK_SIZE_BYTES)
                        if not chunk:
                            break
                        stdout_buf.extend(chunk)
            finally:
                stdout_done.set()

        def _drain_stderr() -> None:
            if proc.stderr is not None:
                while True:
                    chunk = proc.stderr.read(BUFFER_CHUNK_SIZE_BYTES)
                    if not chunk:
                        break
                    stderr_buf.extend(chunk)

        stdout_thread = threading.Thread(target=_drain_stdout, daemon=True)
        stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
        stdout_thread.start()
        stderr_thread.start()

        deadline = time.monotonic() + timeout if timeout is not None else None

        try:
            while not stdout_done.is_set():
                if cancel_event is not None and cancel_event.is_set():
                    self._terminate_and_drain(proc, stdout_thread, stderr_thread)
                    # Snapshot to immutable bytes if a daemon reader outlived the join timeout
                    stdout_out: bytes | bytearray = (
                        bytes(stdout_buf) if stdout_thread.is_alive() else stdout_buf
                    )
                    stderr_raw: bytes | bytearray = (
                        bytes(stderr_buf) if stderr_thread.is_alive() else stderr_buf
                    )
                    return BinaryProcessResult(
                        returncode=proc.returncode if proc.returncode is not None else -1,
                        stdout=stdout_out,
                        stderr=stderr_raw.decode(
                            UTF8_ENCODING, errors=ENCODING_ERROR_POLICY
                        ),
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

                stdout_done.wait(timeout=wait_slice)

            wait_timeout = (
                max(0.0, deadline - time.monotonic())
                if deadline is not None
                else None
            )
            proc.wait(timeout=wait_timeout)
            stdout_thread.join(timeout=1.0)
            stderr_thread.join(timeout=2.0)
            stdout_out = bytes(stdout_buf) if stdout_thread.is_alive() else stdout_buf
            stderr_raw = bytes(stderr_buf) if stderr_thread.is_alive() else stderr_buf
            return BinaryProcessResult(
                returncode=proc.returncode if proc.returncode is not None else -1,
                stdout=stdout_out,
                stderr=stderr_raw.decode(
                    UTF8_ENCODING, errors=ENCODING_ERROR_POLICY
                ),
                command=cmd_tuple,
            )
        except subprocess.TimeoutExpired as exc:
            self._terminate_and_drain(proc, stdout_thread, stderr_thread)
            raise exc
        finally:
            with self._lock:
                self._active_processes.pop(proc.pid, None)

    def _kill_process(self, proc: subprocess.Popen[Any]) -> None:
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
        alive: list[subprocess.Popen[Any]] = []
        for proc in procs:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    alive.append(proc)
            except OSError:
                pass

        # Wait against a single shared monotonic grace deadline across all alive processes
        deadline = time.monotonic() + max(0.0, grace_timeout)
        survivors: list[subprocess.Popen[Any]] = []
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
