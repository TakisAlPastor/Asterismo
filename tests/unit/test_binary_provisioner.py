"""Unit tests for src/core/process/binary_provisioner.py."""

from __future__ import annotations

import io
import os
import stat
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from src.core.process import binary_provisioner as bp
from tests.helpers.archive_helpers import (
    create_tar_archive,
    create_zip_archive,
    sha256_bytes,
    write_manifest,
)


REPO_ROOT = Path(__file__).resolve().parents[2]
REAL_MANIFEST_PATH = REPO_ROOT / "packaging" / "binaries.json"


def _write_zip(dest: Path, members: dict[str, bytes]) -> str:
    payload = create_zip_archive(members)
    dest.write_bytes(payload)
    return sha256_bytes(payload)


def _write_tar(dest: Path, members: dict[str, bytes], mode: str = "w:gz") -> str:
    payload = create_tar_archive(members, mode=mode)
    dest.write_bytes(payload)
    return sha256_bytes(payload)


def build_schema_v1_manifest(
    *,
    win_ffmpeg_sha: str = "a" * 64,
    win_fpcalc_sha: str = "b" * 64,
    win_deno_sha: str = "e" * 64,
    linux_ffmpeg_sha: str = "c" * 64,
    linux_fpcalc_sha: str = "d" * 64,
    linux_deno_sha: str = "f" * 64,
) -> dict[str, Any]:
    """Build a valid binaries.json manifest matching packaging/binaries.json schema."""
    return {
        "schema_version": 1,
        "platforms": {
            "win-x64": {
                "archives": [
                    {
                        "name": "ffmpeg",
                        "version": "9.1",
                        "url": "https://example.com/ffmpeg-win64-gpl.zip",
                        "sha256": win_ffmpeg_sha,
                        "format": "zip",
                        "extract": {
                            "bin/ffmpeg.exe": "ffmpeg.exe",
                            "bin/ffprobe.exe": "ffprobe.exe",
                        },
                        "license": "GPL-3.0-or-later",
                        "source_url": "https://github.com/BtbN/FFmpeg-Builds",
                    },
                    {
                        "name": "fpcalc",
                        "version": "1.6.2",
                        "url": "https://example.com/chromaprint-fpcalc-win64.zip",
                        "sha256": win_fpcalc_sha,
                        "format": "zip",
                        "extract": {
                            "fpcalc.exe": "fpcalc.exe",
                        },
                        "license": "LGPL-2.1-or-later / MIT",
                        "source_url": "https://github.com/acoustid/chromaprint",
                    },
                    {
                        "name": "deno",
                        "version": "2.9.10",
                        "url": "https://example.com/deno-x86_64-pc-windows-msvc.zip",
                        "sha256": win_deno_sha,
                        "format": "zip",
                        "extract": {
                            "deno.exe": "deno.exe",
                        },
                        "license": "MIT",
                        "source_url": "https://github.com/denoland/deno/releases/tag/v2.9.10",
                    },
                ]
            },
            "linux-x64": {
                "archives": [
                    {
                        "name": "ffmpeg",
                        "version": "9.1",
                        "url": "https://example.com/ffmpeg-linux64-gpl.tar.xz",
                        "sha256": linux_ffmpeg_sha,
                        "format": "tar.xz",
                        "extract": {
                            "bin/ffmpeg": "ffmpeg",
                            "bin/ffprobe": "ffprobe",
                        },
                        "license": "GPL-3.0-or-later",
                        "source_url": "https://github.com/BtbN/FFmpeg-Builds",
                    },
                    {
                        "name": "fpcalc",
                        "version": "1.6.2",
                        "url": "https://example.com/chromaprint-fpcalc-linux64.tar.gz",
                        "sha256": linux_fpcalc_sha,
                        "format": "tar.gz",
                        "extract": {
                            "fpcalc": "fpcalc",
                        },
                        "license": "LGPL-2.1-or-later / MIT",
                        "source_url": "https://github.com/acoustid/chromaprint",
                    },
                    {
                        "name": "deno",
                        "version": "2.9.10",
                        "url": "https://example.com/deno-x86_64-unknown-linux-gnu.zip",
                        "sha256": linux_deno_sha,
                        "format": "zip",
                        "extract": {
                            "deno": "deno",
                        },
                        "license": "MIT",
                        "source_url": "https://github.com/denoland/deno/releases/tag/v2.9.10",
                    },
                ]
            },
        },
    }


class _FakeHTTPResponse:
    """Minimal streaming HTTP response stub for testing chunked download & cancellation."""

    def __init__(
        self,
        payload: bytes,
        *,
        content_length: int | None = None,
        on_chunk_read: Any = None,
    ) -> None:
        self._stream = io.BytesIO(payload)
        self.headers: dict[str, str] = {}
        if content_length is not None:
            self.headers["Content-Length"] = str(content_length)
        self._on_chunk_read = on_chunk_read
        self._read_count = 0

    def read(self, size: int = -1) -> bytes:
        chunk = self._stream.read(size)
        if chunk:
            self._read_count += 1
            if self._on_chunk_read is not None:
                self._on_chunk_read(self._read_count, chunk)
        return chunk

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, *args: object) -> None:
        self._stream.close()


class TestManifestPathAndPlatform:
    """Tests for resolve_manifest_path() and detect_platform()."""

    def test_resolve_manifest_path_in_source_mode(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delattr(sys, "frozen", raising=False)
        monkeypatch.delattr(sys, "_MEIPASS", raising=False)
        assert bp.resolve_manifest_path() == REAL_MANIFEST_PATH

    def test_resolve_manifest_path_in_frozen_meipass_mode(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        meipass = tmp_path / "_internal"
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)
        assert bp.resolve_manifest_path() == meipass / "packaging" / "binaries.json"

    def test_detect_platform_windows_x64(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(bp.platform, "machine", lambda: "AMD64")
        assert bp.detect_platform() == "win-x64"

    def test_detect_platform_linux_x64(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setattr(bp.platform, "machine", lambda: "x86_64")
        assert bp.detect_platform() == "linux-x64"

    def test_detect_platform_unsupported_raises_manifest_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setattr(bp.platform, "machine", lambda: "arm64")
        with pytest.raises(bp.ManifestError, match="Unsupported host platform"):
            bp.detect_platform()


class TestManifestValidation:
    """Tests for manifest schema validation."""

    def test_valid_manifest_passes(self, tmp_path: Path) -> None:
        manifest_path = write_manifest(tmp_path / "binaries.json", build_schema_v1_manifest())
        assert len(bp.load_and_validate_manifest(manifest_path, "win-x64")["archives"]) == 3
        assert len(bp.load_and_validate_manifest(manifest_path, "linux-x64")["archives"]) == 3

    @pytest.mark.parametrize("platform_key", ["win-x64", "linux-x64"])
    def test_missing_deno_binary_in_manifest_rejected(
        self, tmp_path: Path, platform_key: str
    ) -> None:
        data = build_schema_v1_manifest()
        data["platforms"][platform_key]["archives"] = [
            a for a in data["platforms"][platform_key]["archives"] if a["name"] != "deno"
        ]
        manifest_path = write_manifest(tmp_path / "binaries.json", data)
        with pytest.raises(bp.ManifestError, match="deno"):
            bp.load_and_validate_manifest(manifest_path, platform_key)

    def test_unsupported_platform_raises_manifest_error(self, tmp_path: Path) -> None:
        manifest_path = write_manifest(tmp_path / "binaries.json", build_schema_v1_manifest())
        with pytest.raises(bp.ManifestError, match="macos-x64"):
            bp.load_and_validate_manifest(manifest_path, "macos-x64")

    @pytest.mark.parametrize(
        "missing_field",
        ["url", "sha256", "version", "format", "extract", "license", "source_url"],
    )
    def test_missing_required_field_rejected(
        self, tmp_path: Path, missing_field: str
    ) -> None:
        data = build_schema_v1_manifest()
        del data["platforms"]["linux-x64"]["archives"][0][missing_field]
        manifest_path = write_manifest(tmp_path / "binaries.json", data)
        with pytest.raises(bp.ManifestError, match=missing_field):
            bp.load_and_validate_manifest(manifest_path, "linux-x64")


class TestSelectiveProvisioningAndStreaming:
    """Tests for selective components, streaming progress callbacks, and cancellation."""

    def test_selective_component_provisioning_downloads_only_requested_archive(
        self, tmp_path: Path
    ) -> None:
        ffmpeg_tar = tmp_path / "ffmpeg.tar.xz"
        fpcalc_tar = tmp_path / "fpcalc.tar.gz"
        ffmpeg_sha = _write_tar(
            ffmpeg_tar,
            {
                "ffmpeg-9.1/bin/ffmpeg": b"FFMPEG-BIN",
                "ffmpeg-9.1/bin/ffprobe": b"FFPROBE-BIN",
            },
            mode="w:xz",
        )
        fpcalc_sha = _write_tar(
            fpcalc_tar,
            {"chromaprint/fpcalc": b"FPCALC-BIN"},
            mode="w:gz",
        )
        manifest_path = write_manifest(
            tmp_path / "binaries.json",
            build_schema_v1_manifest(linux_ffmpeg_sha=ffmpeg_sha, linux_fpcalc_sha=fpcalc_sha),
        )
        bin_dir = tmp_path / "bin"
        downloaded_urls: list[str] = []

        def fake_opener(req: Any, timeout: float | None = None) -> _FakeHTTPResponse:
            url = req.full_url if hasattr(req, "full_url") else str(req)
            downloaded_urls.append(url)
            payload = fpcalc_tar.read_bytes() if "fpcalc" in url else ffmpeg_tar.read_bytes()
            return _FakeHTTPResponse(payload, content_length=len(payload))

        installed = bp.provision_binaries(
            platform_key="linux-x64",
            bin_dir=bin_dir,
            manifest_path=manifest_path,
            components=["fpcalc"],
            opener=fake_opener,
        )

        assert [p.name for p in installed] == ["fpcalc"]
        assert len(downloaded_urls) == 1
        assert "fpcalc" in downloaded_urls[0]
        assert (bin_dir / "fpcalc").read_bytes() == b"FPCALC-BIN"
        assert not (bin_dir / "ffmpeg").exists()
        assert not (bin_dir / "ffprobe").exists()
        assert not (bin_dir / "deno").exists()

    def test_selective_component_provisioning_downloads_only_deno(
        self, tmp_path: Path
    ) -> None:
        deno_zip = tmp_path / "deno.zip"
        deno_sha = _write_zip(deno_zip, {"deno": b"DENO-BIN"})
        manifest_path = write_manifest(
            tmp_path / "binaries.json",
            build_schema_v1_manifest(linux_deno_sha=deno_sha),
        )
        bin_dir = tmp_path / "bin"
        downloaded_urls: list[str] = []

        def fake_opener(req: Any, timeout: float | None = None) -> _FakeHTTPResponse:
            url = req.full_url if hasattr(req, "full_url") else str(req)
            downloaded_urls.append(url)
            payload = deno_zip.read_bytes()
            return _FakeHTTPResponse(payload, content_length=len(payload))

        installed = bp.provision_binaries(
            platform_key="linux-x64",
            bin_dir=bin_dir,
            manifest_path=manifest_path,
            components=["deno"],
            opener=fake_opener,
        )

        assert [p.name for p in installed] == ["deno"]
        assert len(downloaded_urls) == 1
        assert "deno" in downloaded_urls[0]
        assert (bin_dir / "deno").read_bytes() == b"DENO-BIN"
        assert not (bin_dir / "ffmpeg").exists()
        assert not (bin_dir / "ffprobe").exists()
        assert not (bin_dir / "fpcalc").exists()

    def test_streaming_progress_callbacks_report_bytes_and_stages(
        self, tmp_path: Path
    ) -> None:
        fpcalc_tar = tmp_path / "fpcalc.tar.gz"
        fpcalc_sha = _write_tar(
            fpcalc_tar,
            {"chromaprint/fpcalc": b"X" * 4096},
            mode="w:gz",
        )
        payload = fpcalc_tar.read_bytes()
        manifest_path = write_manifest(
            tmp_path / "binaries.json",
            build_schema_v1_manifest(linux_fpcalc_sha=fpcalc_sha),
        )
        bin_dir = tmp_path / "bin"
        progress_events: list[tuple[int, int | None, str]] = []

        def fake_opener(req: Any, timeout: float | None = None) -> _FakeHTTPResponse:
            return _FakeHTTPResponse(payload, content_length=len(payload))

        bp.provision_binaries(
            platform_key="linux-x64",
            bin_dir=bin_dir,
            manifest_path=manifest_path,
            components=["fpcalc"],
            progress_callback=lambda done, total, stage: progress_events.append(
                (done, total, stage)
            ),
            opener=fake_opener,
            chunk_size=64,
        )

        assert len(progress_events) >= 2
        assert any("fpcalc" in stage.lower() for _, _, stage in progress_events)
        assert any(
            done == len(payload) and total == len(payload)
            for done, total, _ in progress_events
        )

    def test_cooperative_cancellation_aborts_cleanly_and_cleans_staging(
        self, tmp_path: Path
    ) -> None:
        fpcalc_tar = tmp_path / "fpcalc.tar.gz"
        fpcalc_sha = _write_tar(
            fpcalc_tar,
            {"chromaprint/fpcalc": b"Z" * 8192},
            mode="w:gz",
        )
        payload = fpcalc_tar.read_bytes()
        manifest_path = write_manifest(
            tmp_path / "binaries.json",
            build_schema_v1_manifest(linux_fpcalc_sha=fpcalc_sha),
        )
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        existing = bin_dir / "existing_keep"
        existing.write_bytes(b"KEEP-ME")

        cancel_event = threading.Event()

        def trigger_cancel(read_count: int, _chunk: bytes) -> None:
            if read_count >= 1:
                cancel_event.set()

        def fake_opener(req: Any, timeout: float | None = None) -> _FakeHTTPResponse:
            return _FakeHTTPResponse(
                payload,
                content_length=len(payload),
                on_chunk_read=trigger_cancel,
            )

        with pytest.raises(bp.ProvisioningCancelledError):
            bp.provision_binaries(
                platform_key="linux-x64",
                bin_dir=bin_dir,
                manifest_path=manifest_path,
                components=["fpcalc"],
                cancel_event=cancel_event,
                opener=fake_opener,
                chunk_size=32,
            )

        assert existing.read_bytes() == b"KEEP-ME"
        assert list(bin_dir.iterdir()) == [existing]


class TestSecurityAndAtomicInstall:
    """Tests for SHA-256 verification, zip-slip/tar traversal, and POSIX 0o755 install."""

    def test_checksum_mismatch_aborts_before_extraction(self, tmp_path: Path) -> None:
        archive_path = tmp_path / "ffmpeg.zip"
        _write_zip(archive_path, {"pkg/bin/ffmpeg.exe": b"binary"})
        manifest_path = write_manifest(
            tmp_path / "binaries.json",
            build_schema_v1_manifest(win_ffmpeg_sha="0" * 64),
        )
        bin_dir = tmp_path / "bin"
        payload = archive_path.read_bytes()

        def fake_opener(req: Any, timeout: float | None = None) -> _FakeHTTPResponse:
            return _FakeHTTPResponse(payload, content_length=len(payload))

        with pytest.raises(bp.ChecksumMismatchError):
            bp.provision_binaries(
                platform_key="win-x64",
                bin_dir=bin_dir,
                manifest_path=manifest_path,
                components=["ffmpeg"],
                opener=fake_opener,
            )

        assert not bin_dir.exists() or list(bin_dir.iterdir()) == []

    @pytest.mark.parametrize(
        "evil_member",
        [
            "../evil.exe",
            "pkg/../../evil.exe",
            "/etc/passwd",
            "C:/Windows/System32/evil.exe",
            r"pkg\..\..\evil.exe",
        ],
    )
    def test_zip_slip_rejected(self, tmp_path: Path, evil_member: str) -> None:
        archive_path = tmp_path / "evil.zip"
        _write_zip(
            archive_path,
            {evil_member: b"pwned", "pkg/bin/ffmpeg.exe": b"ok"},
        )
        staging = tmp_path / "staging"
        staging.mkdir()
        with pytest.raises(bp.ArchiveSecurityError):
            bp.extract_archive_members(
                archive_path,
                "zip",
                {"bin/ffmpeg.exe": "ffmpeg.exe"},
                staging,
            )
        assert not (tmp_path / "evil.exe").exists()

    @pytest.mark.parametrize("evil_member", ["../evil", "pkg/../../evil", "/tmp/evil"])
    def test_tar_traversal_rejected(self, tmp_path: Path, evil_member: str) -> None:
        archive_path = tmp_path / "evil.tar.gz"
        _write_tar(
            archive_path,
            {evil_member: b"pwned", "pkg/fpcalc": b"ok"},
            mode="w:gz",
        )
        staging = tmp_path / "staging"
        staging.mkdir()
        with pytest.raises(bp.ArchiveSecurityError):
            bp.extract_archive_members(
                archive_path,
                "tar.gz",
                {"fpcalc": "fpcalc"},
                staging,
            )
        assert not (tmp_path / "evil").exists()

    def test_atomic_installation_sets_posix_0755_permissions(self, tmp_path: Path) -> None:
        staging = tmp_path / "staging"
        staging.mkdir()
        staged_bin = staging / "fpcalc"
        staged_bin.write_bytes(b"#!/bin/sh\necho ok\n")
        os.chmod(staged_bin, 0o644)

        bin_dir = tmp_path / "bin"
        installed = bp.install_binaries_atomically({"fpcalc": staged_bin}, bin_dir)

        assert installed == [bin_dir / "fpcalc"]
        assert not staged_bin.exists()
        assert (bin_dir / "fpcalc").is_file()
        if os.name != "nt":
            assert stat.S_IMODE((bin_dir / "fpcalc").stat().st_mode) == 0o755
            assert os.access(bin_dir / "fpcalc", os.X_OK)

    def test_verify_binaries_sanitizes_frozen_linux_env(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        for name in ("ffmpeg", "ffprobe", "fpcalc", "deno"):
            (bin_dir / name).write_bytes(b"stub")

        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEI/_internal")
        monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/usr/lib/host")

        captured_calls: list[tuple[list[str], dict[str, Any]]] = []

        def fake_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            captured_calls.append((cmd, kwargs))
            stdout = "rubberband" if "-filters" in cmd else "ok"
            return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

        bp.verify_binaries(bin_dir, "linux-x64", runner=fake_runner)

        assert any(cmd[0].endswith("deno") and "--version" in cmd for cmd, _ in captured_calls)
        for _, kw in captured_calls:
            assert kw["env"]["LD_LIBRARY_PATH"] == "/usr/lib/host"
            assert kw["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"

    def test_verify_binaries_applies_win32_stealth_flags(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        for name in ("ffmpeg.exe", "ffprobe.exe", "fpcalc.exe", "deno.exe"):
            (bin_dir / name).write_bytes(b"stub")

        class _FakeStartupInfo:
            def __init__(self) -> None:
                self.dwFlags = 0
                self.wShowWindow = 0

        fake_startf = 0x00000001
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(subprocess, "STARTUPINFO", _FakeStartupInfo, raising=False)
        monkeypatch.setattr(subprocess, "STARTF_USESHOWWINDOW", fake_startf, raising=False)

        captured_calls: list[tuple[list[str], dict[str, Any]]] = []

        def fake_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            captured_calls.append((cmd, kwargs))
            stdout = "rubberband" if "-filters" in cmd else "ok"
            return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

        bp.verify_binaries(bin_dir, "win-x64", runner=fake_runner)

        expected_create_no_window = 0x08000000
        expected_sw_hide = 0

        assert any(cmd[0].endswith("deno.exe") and "--version" in cmd for cmd, _ in captured_calls)
        for _, kw in captured_calls:
            assert kw["creationflags"] == expected_create_no_window
            assert kw["startupinfo"] is not None
            assert kw["startupinfo"].wShowWindow == expected_sw_hide
            assert kw["startupinfo"].dwFlags & fake_startf

    def test_verify_binaries_fails_when_deno_is_missing(self, tmp_path: Path) -> None:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        for name in ("ffmpeg", "ffprobe", "fpcalc"):
            (bin_dir / name).write_bytes(b"stub")

        with pytest.raises(bp.VerificationError, match="deno"):
            bp.verify_binaries(bin_dir, "linux-x64")

    def test_verify_binaries_fails_when_deno_exits_nonzero(self, tmp_path: Path) -> None:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        for name in ("ffmpeg", "ffprobe", "fpcalc", "deno"):
            (bin_dir / name).write_bytes(b"stub")

        def fake_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            if cmd[0].endswith("deno"):
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="deno broken")
            stdout = "rubberband" if "-filters" in cmd else "ok"
            return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

        with pytest.raises(bp.VerificationError, match="deno"):
            bp.verify_binaries(bin_dir, "linux-x64", runner=fake_runner)
