"""Frozen-safe runtime resolution and headless CLI worker dispatch for vendored audfprint."""
from __future__ import annotations

from pathlib import Path
import sys
from typing import Sequence

from src.core.config.constants import AUDFPRINT_WORKER_FLAG, UTF8_ENCODING


def resolve_audfprint_dir() -> Path:
    """Resolve the vendored audfprint directory for both source and frozen PyInstaller runtimes."""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return (Path(meipass) / "src" / "core" / "fingerprinter" / "audfprint").resolve()
    return (Path(__file__).resolve().parent / "audfprint").resolve()


def ensure_audfprint_importable() -> Path:
    """Ensure the vendored audfprint directory is registered on sys.path and return it."""
    audfprint_dir = resolve_audfprint_dir()
    dir_str = str(audfprint_dir)
    if dir_str not in sys.path:
        sys.path.insert(0, dir_str)
    return audfprint_dir


def build_audfprint_command(
    args: Sequence[str],
    *,
    audfprint_dir: Path | None = None,
    unbuffered: bool = False,
) -> list[str]:
    """Construct a subprocess command for audfprint compatible with source and frozen builds."""
    if getattr(sys, "frozen", False):
        return [sys.executable, AUDFPRINT_WORKER_FLAG, *args]

    script_path = (audfprint_dir or resolve_audfprint_dir()) / "audfprint.py"
    if unbuffered:
        return [sys.executable, "-u", str(script_path), *args]
    return [sys.executable, str(script_path), *args]


def _safe_reconfigure_streams() -> None:
    """Apply UTF-8 line-buffered output on available stdio streams without raising."""
    for stream in (sys.stdout, sys.stderr):
        if stream is None:
            continue
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding=UTF8_ENCODING, line_buffering=True)
            except (OSError, ValueError, AttributeError):
                pass


def _safe_flush_streams() -> None:
    """Flush available stdio streams without raising on closed or detached pipes."""
    for stream in (sys.stdout, sys.stderr):
        if stream is None:
            continue
        try:
            stream.flush()
        except (OSError, ValueError, AttributeError):
            pass


def _safe_write_stderr(message: str) -> None:
    """Write a diagnostic message to sys.stderr if available, ignoring stream errors."""
    if sys.stderr is None:
        return
    try:
        sys.stderr.write(f"{message}\n")
    except (OSError, ValueError, AttributeError):
        pass


def run_audfprint_worker(worker_args: Sequence[str]) -> int:
    """Execute vendored audfprint CLI in-process as an isolated headless worker."""
    try:
        ensure_audfprint_importable()
        # Import audfprint BEFORE reconfiguring streams so its win32 import-time
        # reconfigure(encoding="utf-8") does not override line_buffering=True.
        import audfprint  # type: ignore[import-not-found]

        _safe_reconfigure_streams()
        audfprint.main(["audfprint.py", *worker_args])
        return 0
    except SystemExit as exc:
        code = exc.code
        if code is None or code == 0:
            return 0
        if isinstance(code, int):
            return int(code)
        _safe_write_stderr(str(code))
        return 1
    except Exception as exc:
        _safe_write_stderr(f"audfprint worker failed: {exc}")
        return 1
    finally:
        _safe_flush_streams()
