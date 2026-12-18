"""Shared manifest and archive builder helpers for binary provisioning tests."""
from __future__ import annotations

import hashlib
import io
import json
import tarfile
import zipfile
from pathlib import Path
from typing import Any


def sha256_bytes(data: bytes) -> str:
    """Return lowercase hexadecimal SHA-256 digest for raw bytes."""
    return hashlib.sha256(data).hexdigest()


def create_zip_archive(entries: dict[str, bytes]) -> bytes:
    """Build an in-memory ZIP archive from a mapping of member names to payloads."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buf.getvalue()


def create_tar_archive(entries: dict[str, bytes], mode: str = "w:xz") -> bytes:
    """Build an in-memory TAR archive from a mapping of member names to payloads."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=mode) as tf:  # type: ignore[call-overload]
        for name, content in entries.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(content)
            info.mode = 0o755
            tf.addfile(info, io.BytesIO(content))
    return buf.getvalue()


def write_manifest(path: Path, data: dict[str, Any]) -> Path:
    """Write a manifest dict as UTF-8 JSON and return its path."""
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path
