"""Stdlib-only helpers for frozen subprocess environments and cross-platform paths.

Strictly decoupled from PySide6 and third-party dependencies so both the
application runtime, ``binary_provisioner.py``, and vendored ``audfprint``
can share one canonical implementation.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path

_ENV_LD_LIBRARY_PATH: str = "LD_LIBRARY_PATH"
_ENV_LD_LIBRARY_PATH_ORIG: str = "LD_LIBRARY_PATH_ORIG"
_ENV_DYLD_LIBRARY_PATH: str = "DYLD_LIBRARY_PATH"
_ENV_DYLD_LIBRARY_PATH_ORIG: str = "DYLD_LIBRARY_PATH_ORIG"
_ENV_PYINSTALLER_RESET_ENVIRONMENT: str = "PYINSTALLER_RESET_ENVIRONMENT"
_PYINSTALLER_RESET_ENABLED: str = "1"
_PATH_SPLIT_RE = re.compile(r"[\\/]+")


def sanitize_frozen_external_env(
    env: Mapping[str, str],
    *,
    is_self_executable: bool = False,
) -> dict[str, str]:
    """Return a copy of ``env`` sanitized for launching external binaries from a frozen bundle.

    PyInstaller's bootloader points ``LD_LIBRARY_PATH`` (Linux) or ``DYLD_LIBRARY_PATH``
    (macOS) at its bundled ``_internal``/Frameworks directory and saves the host value in
    ``*_ORIG``. External host tools (such as ``/usr/bin/ffmpeg``) must not inherit the
    bundled dynamic libraries, whereas self-executable spawns (e.g. ``--audfprint-worker``)
    need the bundled loader path to boot Python.

    Args:
        env: Source environment mapping (never mutated).
        is_self_executable: When True, preserve PyInstaller's loader variables.

    Returns:
        A new ``dict[str, str]`` safe to pass as ``env=`` to ``subprocess``.
    """
    sanitized = dict(env)
    if not getattr(sys, "frozen", False) or is_self_executable:
        return sanitized

    if sys.platform.startswith("linux"):
        orig_ld = sanitized.get(_ENV_LD_LIBRARY_PATH_ORIG)
        if orig_ld is not None:
            sanitized[_ENV_LD_LIBRARY_PATH] = orig_ld
        else:
            sanitized.pop(_ENV_LD_LIBRARY_PATH, None)
        sanitized[_ENV_PYINSTALLER_RESET_ENVIRONMENT] = _PYINSTALLER_RESET_ENABLED
    elif sys.platform == "darwin":
        orig_dyld = sanitized.get(_ENV_DYLD_LIBRARY_PATH_ORIG)
        if orig_dyld is not None:
            sanitized[_ENV_DYLD_LIBRARY_PATH] = orig_dyld
        else:
            sanitized.pop(_ENV_DYLD_LIBRARY_PATH, None)
        sanitized[_ENV_PYINSTALLER_RESET_ENVIRONMENT] = _PYINSTALLER_RESET_ENABLED

    return sanitized


def prepend_path_dir(env: Mapping[str, str], directory: Path) -> dict[str, str]:
    """Return a copy of ``env`` with ``directory`` prepended to ``PATH`` without duplicates.

    Uses ``os.pathsep``-delimited entry comparison instead of substring checks so sibling
    directories sharing a prefix (e.g. ``/home/user/bin_extra`` vs ``/home/user/bin``)
    cannot suppress prepending.

    Args:
        env: Source environment mapping (never mutated).
        directory: Directory to place at index 0 of ``PATH``.

    Returns:
        A new ``dict[str, str]`` with updated ``PATH``.
    """
    updated = dict(env)
    dir_str = str(directory)
    target_norm = os.path.normcase(os.path.normpath(dir_str))

    existing_raw = updated.get("PATH", "")
    existing_entries = [entry for entry in existing_raw.split(os.pathsep) if entry]
    deduped_entries = [
        entry
        for entry in existing_entries
        if os.path.normcase(os.path.normpath(entry)) != target_norm
    ]
    updated["PATH"] = os.pathsep.join([dir_str, *deduped_entries])
    return updated


def extract_crossplatform_filename(raw_name: str) -> str:
    """Extract the bare filename from a POSIX, Windows, or mixed-separator path string.

    Args:
        raw_name: Raw track path or filename string.

    Returns:
        The final non-empty path component, or ``raw_name`` if none exist.
    """
    if not raw_name:
        return raw_name
    segments = [segment for segment in _PATH_SPLIT_RE.split(raw_name) if segment]
    return segments[-1] if segments else raw_name
