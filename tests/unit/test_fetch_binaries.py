"""Unit tests for packaging/binaries.json and scripts/fetch_binaries.py."""

from __future__ import annotations

import hashlib
import io
import json
import os
import stat
import subprocess
import tarfile
import zipfile
from pathlib import Path
from typing import Any

import pytest

from scripts import fetch_binaries as fb


REPO_ROOT = Path(__file__).resolve().parents[2]
REAL_MANIFEST_PATH = REPO_ROOT / "packaging" / "binaries.json"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _create_zip_archive(dest: Path, members: dict[str, bytes]) -> str:
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in members.items():
            zf.writestr(name, content)
    return _sha256_bytes(dest.read_bytes())


def _create_tar_archive(dest: Path, members: dict[str, bytes], mode: str = "w:gz") -> str:
    with tarfile.open(dest, mode) as tf:
        for name, content in members.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(content)
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(content))
    return _sha256_bytes(dest.read_bytes())


def _build_valid_manifest(
    *,
    win_ffmpeg_sha: str = "a" * 64,
    win_fpcalc_sha: str = "b" * 64,
    linux_ffmpeg_sha: str = "c" * 64,
    linux_fpcalc_sha: str = "d" * 64,
) -> dict[str, Any]:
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
                ]
            },
        },
    }


def _write_manifest(tmp_path: Path, data: dict[str, Any]) -> Path:
    path = tmp_path / "binaries.json"
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path


class TestManifestValidation:
    """Tests for manifest schema validation and the real repository manifest."""

    def test_valid_manifest_passes_for_win_and_linux(self, tmp_path: Path) -> None:
        manifest_path = _write_manifest(tmp_path, _build_valid_manifest())
        win_cfg = fb.load_and_validate_manifest(manifest_path, "win-x64")
        linux_cfg = fb.load_and_validate_manifest(manifest_path, "linux-x64")
        assert len(win_cfg["archives"]) == 2
        assert len(linux_cfg["archives"]) == 2

    def test_real_repository_manifest_is_valid_for_win_and_linux(self) -> None:
        assert REAL_MANIFEST_PATH.is_file(), "packaging/binaries.json must exist"
        win_cfg = fb.load_and_validate_manifest(REAL_MANIFEST_PATH, "win-x64")
        linux_cfg = fb.load_and_validate_manifest(REAL_MANIFEST_PATH, "linux-x64")
        for cfg in (win_cfg, linux_cfg):
            assert len(cfg["archives"]) >= 2
            for archive in cfg["archives"]:
                assert archive["url"].startswith("https://")
                assert len(archive["sha256"]) == 64

    def test_unsupported_platform_fails_fast(self, tmp_path: Path) -> None:
        manifest_path = _write_manifest(tmp_path, _build_valid_manifest())
        bin_dir = tmp_path / "bin"
        with pytest.raises(fb.ManifestError, match="macos-x64"):
            fb.load_and_validate_manifest(manifest_path, "macos-x64")
        assert not bin_dir.exists()

    @pytest.mark.parametrize("missing_field", ["url", "sha256", "version", "format", "extract", "license", "source_url"])
    def test_missing_required_archive_field_raises_manifest_error(
        self, tmp_path: Path, missing_field: str
    ) -> None:
        data = _build_valid_manifest()
        del data["platforms"]["linux-x64"]["archives"][0][missing_field]
        manifest_path = _write_manifest(tmp_path, data)
        with pytest.raises(fb.ManifestError, match=missing_field):
            fb.load_and_validate_manifest(manifest_path, "linux-x64")

    def test_non_https_url_is_rejected(self, tmp_path: Path) -> None:
        data = _build_valid_manifest()
        data["platforms"]["linux-x64"]["archives"][0]["url"] = "http://example.com/ffmpeg.tar.xz"
        manifest_path = _write_manifest(tmp_path, data)
        with pytest.raises(fb.ManifestError, match="https"):
            fb.load_and_validate_manifest(manifest_path, "linux-x64")

    def test_invalid_sha256_format_is_rejected(self, tmp_path: Path) -> None:
        data = _build_valid_manifest(linux_ffmpeg_sha="NOT-A-VALID-SHA")
        manifest_path = _write_manifest(tmp_path, data)
        with pytest.raises(fb.ManifestError, match="sha256"):
            fb.load_and_validate_manifest(manifest_path, "linux-x64")


class TestSecurityAndExtraction:
    """Tests for SHA-256 verification, zip-slip / tar-traversal, and atomic extraction."""

    def test_checksum_mismatch_aborts_before_extraction(self, tmp_path: Path) -> None:
        archive_path = tmp_path / "ffmpeg.zip"
        _create_zip_archive(archive_path, {"pkg/bin/ffmpeg.exe": b"binary"})
        manifest_path = _write_manifest(
            tmp_path,
            _build_valid_manifest(win_ffmpeg_sha="0" * 64),
        )
        bin_dir = tmp_path / "bin"

        def fake_download(url: str, dest: Path) -> None:
            dest.write_bytes(archive_path.read_bytes())

        with pytest.raises(fb.ChecksumMismatchError):
            fb.provision_binaries(
                platform_key="win-x64",
                bin_dir=bin_dir,
                manifest_path=manifest_path,
                licenses_path=tmp_path / "THIRD_PARTY_LICENSES.txt",
                downloader=fake_download,
            )

        assert not (bin_dir / "ffmpeg.exe").exists()
        assert not (bin_dir / "ffprobe.exe").exists()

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
    def test_zip_slip_is_rejected_without_writing_outside_staging(
        self, tmp_path: Path, evil_member: str
    ) -> None:
        archive_path = tmp_path / "evil.zip"
        _create_zip_archive(
            archive_path,
            {
                evil_member: b"pwned",
                "pkg/bin/ffmpeg.exe": b"ok",
            },
        )
        staging = tmp_path / "staging"
        staging.mkdir()
        with pytest.raises(fb.ArchiveSecurityError):
            fb.extract_archive_members(
                archive_path,
                "zip",
                {"bin/ffmpeg.exe": "ffmpeg.exe"},
                staging,
            )
        assert not (tmp_path / "evil.exe").exists()

    @pytest.mark.parametrize(
        "evil_member",
        [
            "../evil",
            "pkg/../../evil",
            "/tmp/evil",
        ],
    )
    def test_tar_path_traversal_is_rejected(self, tmp_path: Path, evil_member: str) -> None:
        archive_path = tmp_path / "evil.tar.gz"
        _create_tar_archive(
            archive_path,
            {
                evil_member: b"pwned",
                "pkg/fpcalc": b"ok",
            },
            mode="w:gz",
        )
        staging = tmp_path / "staging"
        staging.mkdir()
        with pytest.raises(fb.ArchiveSecurityError):
            fb.extract_archive_members(
                archive_path,
                "tar.gz",
                {"fpcalc": "fpcalc"},
                staging,
            )
        assert not (tmp_path / "evil").exists()

    def test_windows_provisioning_extracts_verified_binaries_and_licenses(
        self, tmp_path: Path
    ) -> None:
        ffmpeg_zip = tmp_path / "ffmpeg.zip"
        fpcalc_zip = tmp_path / "fpcalc.zip"
        ffmpeg_sha = _create_zip_archive(
            ffmpeg_zip,
            {
                "ffmpeg-9.1-win64-gpl/bin/ffmpeg.exe": b"WIN-FFMPEG",
                "ffmpeg-9.1-win64-gpl/bin/ffprobe.exe": b"WIN-FFPROBE",
                "ffmpeg-9.1-win64-gpl/README.txt": b"ignore me",
            },
        )
        fpcalc_sha = _create_zip_archive(
            fpcalc_zip,
            {
                "chromaprint-fpcalc-1.6.2-windows-x86_64/fpcalc.exe": b"WIN-FPCALC",
            },
        )
        manifest_path = _write_manifest(
            tmp_path,
            _build_valid_manifest(win_ffmpeg_sha=ffmpeg_sha, win_fpcalc_sha=fpcalc_sha),
        )
        bin_dir = tmp_path / "bin"
        licenses_path = tmp_path / "THIRD_PARTY_LICENSES.txt"

        def fake_download(url: str, dest: Path) -> None:
            src = ffmpeg_zip if "ffmpeg" in url else fpcalc_zip
            dest.write_bytes(src.read_bytes())

        installed = fb.provision_binaries(
            platform_key="win-x64",
            bin_dir=bin_dir,
            manifest_path=manifest_path,
            licenses_path=licenses_path,
            downloader=fake_download,
        )

        assert sorted(p.name for p in installed) == ["ffmpeg.exe", "ffprobe.exe", "fpcalc.exe"]
        assert (bin_dir / "ffmpeg.exe").read_bytes() == b"WIN-FFMPEG"
        assert (bin_dir / "ffprobe.exe").read_bytes() == b"WIN-FFPROBE"
        assert (bin_dir / "fpcalc.exe").read_bytes() == b"WIN-FPCALC"
        assert not (bin_dir / "README.txt").exists()
        assert not (bin_dir / ".staging").exists()
        assert licenses_path.is_file()
        lic_text = licenses_path.read_text(encoding="utf-8")
        assert "GPL-3.0-or-later" in lic_text
        assert "https://github.com/BtbN/FFmpeg-Builds" in lic_text
        assert "https://github.com/acoustid/chromaprint" in lic_text

    def test_linux_provisioning_extracts_tar_archives_with_0755_mode(
        self, tmp_path: Path
    ) -> None:
        ffmpeg_tar = tmp_path / "ffmpeg.tar.xz"
        fpcalc_tar = tmp_path / "fpcalc.tar.gz"
        ffmpeg_sha = _create_tar_archive(
            ffmpeg_tar,
            {
                "ffmpeg-9.1-linux64-gpl/bin/ffmpeg": b"#!/bin/sh\necho ffmpeg\n",
                "ffmpeg-9.1-linux64-gpl/bin/ffprobe": b"#!/bin/sh\necho ffprobe\n",
            },
            mode="w:xz",
        )
        fpcalc_sha = _create_tar_archive(
            fpcalc_tar,
            {
                "chromaprint-fpcalc-1.6.2-linux-x86_64/fpcalc": b"#!/bin/sh\necho fpcalc\n",
            },
            mode="w:gz",
        )
        manifest_path = _write_manifest(
            tmp_path,
            _build_valid_manifest(linux_ffmpeg_sha=ffmpeg_sha, linux_fpcalc_sha=fpcalc_sha),
        )
        bin_dir = tmp_path / "bin"
        licenses_path = tmp_path / "THIRD_PARTY_LICENSES.txt"

        def fake_download(url: str, dest: Path) -> None:
            src = ffmpeg_tar if "ffmpeg" in url else fpcalc_tar
            dest.write_bytes(src.read_bytes())

        fb.provision_binaries(
            platform_key="linux-x64",
            bin_dir=bin_dir,
            manifest_path=manifest_path,
            licenses_path=licenses_path,
            downloader=fake_download,
        )

        for name in ("ffmpeg", "ffprobe", "fpcalc"):
            target = bin_dir / name
            assert target.is_file()
            if os.name != "nt":
                mode = stat.S_IMODE(target.stat().st_mode)
                assert mode == 0o755
                assert os.access(target, os.X_OK)


class TestIdempotencyAndForce:
    """Tests for reusing existing binaries vs --force re-extraction."""

    def test_idempotent_reuse_skips_download_and_force_reextracts(
        self, tmp_path: Path
    ) -> None:
        ffmpeg_tar = tmp_path / "ffmpeg.tar.xz"
        fpcalc_tar = tmp_path / "fpcalc.tar.gz"
        ffmpeg_sha = _create_tar_archive(
            ffmpeg_tar,
            {
                "ffmpeg-9.1-linux64-gpl/bin/ffmpeg": b"FRESH-FFMPEG",
                "ffmpeg-9.1-linux64-gpl/bin/ffprobe": b"FRESH-FFPROBE",
            },
            mode="w:xz",
        )
        fpcalc_sha = _create_tar_archive(
            fpcalc_tar,
            {"chromaprint-fpcalc-1.6.2-linux-x86_64/fpcalc": b"FRESH-FPCALC"},
            mode="w:gz",
        )
        manifest_path = _write_manifest(
            tmp_path,
            _build_valid_manifest(linux_ffmpeg_sha=ffmpeg_sha, linux_fpcalc_sha=fpcalc_sha),
        )
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        (bin_dir / "ffmpeg").write_bytes(b"EXISTING-FFMPEG")
        (bin_dir / "ffprobe").write_bytes(b"EXISTING-FFPROBE")
        (bin_dir / "fpcalc").write_bytes(b"EXISTING-FPCALC")
        licenses_path = tmp_path / "THIRD_PARTY_LICENSES.txt"

        download_calls: list[str] = []

        def fake_download(url: str, dest: Path) -> None:
            download_calls.append(url)
            src = ffmpeg_tar if "ffmpeg" in url else fpcalc_tar
            dest.write_bytes(src.read_bytes())

        fb.provision_binaries(
            platform_key="linux-x64",
            bin_dir=bin_dir,
            manifest_path=manifest_path,
            licenses_path=licenses_path,
            force=False,
            downloader=fake_download,
        )
        assert download_calls == []
        assert (bin_dir / "ffmpeg").read_bytes() == b"EXISTING-FFMPEG"

        fb.provision_binaries(
            platform_key="linux-x64",
            bin_dir=bin_dir,
            manifest_path=manifest_path,
            licenses_path=licenses_path,
            force=True,
            downloader=fake_download,
        )
        assert len(download_calls) == 2
        assert (bin_dir / "ffmpeg").read_bytes() == b"FRESH-FFMPEG"
        assert (bin_dir / "fpcalc").read_bytes() == b"FRESH-FPCALC"


class TestVerifySmokeChecks:
    """Tests for --verify smoke checks including rubberband filter detection."""

    def test_verify_succeeds_when_all_binaries_and_rubberband_present(
        self, tmp_path: Path
    ) -> None:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        for name in ("ffmpeg", "ffprobe", "fpcalc"):
            (bin_dir / name).write_bytes(b"stub")

        executed: list[list[str]] = []

        def fake_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            executed.append(cmd)
            if "-filters" in cmd:
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=" ... rubberband        A->A      Apply time-stretching\n", stderr=""
                )
            return subprocess.CompletedProcess(cmd, 0, stdout="version 9.1", stderr="")

        fb.verify_binaries(bin_dir, "linux-x64", runner=fake_runner)
        assert len(executed) == 4
        assert any("-filters" in cmd for cmd in executed)
        assert any(cmd[0].endswith("fpcalc") and "-v" in cmd for cmd in executed)

    def test_verify_fails_when_rubberband_filter_is_missing(self, tmp_path: Path) -> None:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        for name in ("ffmpeg", "ffprobe", "fpcalc"):
            (bin_dir / name).write_bytes(b"stub")

        def fake_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            if "-filters" in cmd:
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=" ... atempo            A->A      Adjust audio tempo\n", stderr=""
                )
            return subprocess.CompletedProcess(cmd, 0, stdout="version 9.1", stderr="")

        with pytest.raises(fb.VerificationError, match="rubberband"):
            fb.verify_binaries(bin_dir, "linux-x64", runner=fake_runner)

    def test_verify_fails_when_binary_is_missing(self, tmp_path: Path) -> None:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        (bin_dir / "ffmpeg").write_bytes(b"stub")

        with pytest.raises(fb.VerificationError, match="ffprobe"):
            fb.verify_binaries(bin_dir, "linux-x64")

    def test_verify_fails_when_subprocess_returns_nonzero(self, tmp_path: Path) -> None:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        for name in ("ffmpeg", "ffprobe", "fpcalc"):
            (bin_dir / name).write_bytes(b"stub")

        def fake_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            if cmd[0].endswith("fpcalc"):
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="broken binary")
            if "-filters" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="rubberband", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

        with pytest.raises(fb.VerificationError, match="fpcalc"):
            fb.verify_binaries(bin_dir, "linux-x64", runner=fake_runner)
