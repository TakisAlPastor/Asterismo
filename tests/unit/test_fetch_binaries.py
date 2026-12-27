"""Unit tests for packaging/binaries.json and scripts/fetch_binaries.py CLI behavior."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts import fetch_binaries as fb
from tests.helpers.archive_helpers import (
    create_tar_archive,
    create_zip_archive,
    sha256_bytes,
    write_manifest,
)
from tests.unit.test_binary_provisioner import build_schema_v1_manifest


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


class TestRepositoryManifestAndValidation:
    """Tests for the real packaging/binaries.json manifest and script-level guards."""

    def test_real_repository_manifest_is_valid_for_win_and_linux(self) -> None:
        assert REAL_MANIFEST_PATH.is_file(), "packaging/binaries.json must exist"
        win_cfg = fb.load_and_validate_manifest(REAL_MANIFEST_PATH, "win-x64")
        linux_cfg = fb.load_and_validate_manifest(REAL_MANIFEST_PATH, "linux-x64")
        for cfg in (win_cfg, linux_cfg):
            assert len(cfg["archives"]) >= 3
            assert any(a["name"] == "deno" for a in cfg["archives"])
            for archive in cfg["archives"]:
                assert archive["url"].startswith("https://")
                assert len(archive["sha256"]) == 64

    def test_non_https_url_is_rejected(self, tmp_path: Path) -> None:
        data = build_schema_v1_manifest()
        data["platforms"]["linux-x64"]["archives"][0]["url"] = "http://example.com/ffmpeg.tar.xz"
        manifest_path = write_manifest(tmp_path / "binaries.json", data)
        with pytest.raises(fb.ManifestError, match="https"):
            fb.load_and_validate_manifest(manifest_path, "linux-x64")

    def test_invalid_sha256_format_is_rejected(self, tmp_path: Path) -> None:
        data = build_schema_v1_manifest(linux_ffmpeg_sha="NOT-A-VALID-SHA")
        manifest_path = write_manifest(tmp_path / "binaries.json", data)
        with pytest.raises(fb.ManifestError, match="sha256"):
            fb.load_and_validate_manifest(manifest_path, "linux-x64")


class TestScriptProvisioningFlows:
    """Tests for end-to-end script extraction flows across Windows and Linux."""

    def test_windows_provisioning_extracts_verified_binaries_without_licenses_file(
        self, tmp_path: Path
    ) -> None:
        ffmpeg_zip = tmp_path / "ffmpeg.zip"
        fpcalc_zip = tmp_path / "fpcalc.zip"
        deno_zip = tmp_path / "deno.zip"
        ffmpeg_sha = _write_zip(
            ffmpeg_zip,
            {
                "ffmpeg-9.1-win64-gpl/bin/ffmpeg.exe": b"WIN-FFMPEG",
                "ffmpeg-9.1-win64-gpl/bin/ffprobe.exe": b"WIN-FFPROBE",
                "ffmpeg-9.1-win64-gpl/README.txt": b"ignore me",
            },
        )
        fpcalc_sha = _write_zip(
            fpcalc_zip,
            {"chromaprint-fpcalc-1.6.2-windows-x86_64/fpcalc.exe": b"WIN-FPCALC"},
        )
        deno_sha = _write_zip(deno_zip, {"deno.exe": b"WIN-DENO"})
        manifest_path = write_manifest(
            tmp_path / "binaries.json",
            build_schema_v1_manifest(
                win_ffmpeg_sha=ffmpeg_sha,
                win_fpcalc_sha=fpcalc_sha,
                win_deno_sha=deno_sha,
            ),
        )
        bin_dir = tmp_path / "bin"

        def fake_download(url: str, dest: Path) -> None:
            if "ffmpeg" in url:
                src = ffmpeg_zip
            elif "fpcalc" in url:
                src = fpcalc_zip
            else:
                src = deno_zip
            dest.write_bytes(src.read_bytes())

        installed = fb.provision_binaries(
            platform_key="win-x64",
            bin_dir=bin_dir,
            manifest_path=manifest_path,
            downloader=fake_download,
        )

        assert sorted(p.name for p in installed) == [
            "deno.exe",
            "ffmpeg.exe",
            "ffprobe.exe",
            "fpcalc.exe",
        ]
        assert (bin_dir / "ffmpeg.exe").read_bytes() == b"WIN-FFMPEG"
        assert (bin_dir / "ffprobe.exe").read_bytes() == b"WIN-FFPROBE"
        assert (bin_dir / "fpcalc.exe").read_bytes() == b"WIN-FPCALC"
        assert (bin_dir / "deno.exe").read_bytes() == b"WIN-DENO"
        assert not (bin_dir / "README.txt").exists()
        assert not (bin_dir / ".staging").exists()
        assert not (tmp_path / "THIRD_PARTY_LICENSES.txt").exists()

    def test_linux_provisioning_extracts_tar_archives_with_0755_mode(
        self, tmp_path: Path
    ) -> None:
        ffmpeg_tar = tmp_path / "ffmpeg.tar.xz"
        fpcalc_tar = tmp_path / "fpcalc.tar.gz"
        deno_zip = tmp_path / "deno.zip"
        ffmpeg_sha = _write_tar(
            ffmpeg_tar,
            {
                "ffmpeg-9.1-linux64-gpl/bin/ffmpeg": b"#!/bin/sh\necho ffmpeg\n",
                "ffmpeg-9.1-linux64-gpl/bin/ffprobe": b"#!/bin/sh\necho ffprobe\n",
            },
            mode="w:xz",
        )
        fpcalc_sha = _write_tar(
            fpcalc_tar,
            {"chromaprint-fpcalc-1.6.2-linux-x86_64/fpcalc": b"#!/bin/sh\necho fpcalc\n"},
            mode="w:gz",
        )
        deno_sha = _write_zip(deno_zip, {"deno": b"#!/bin/sh\necho deno\n"})
        manifest_path = write_manifest(
            tmp_path / "binaries.json",
            build_schema_v1_manifest(
                linux_ffmpeg_sha=ffmpeg_sha,
                linux_fpcalc_sha=fpcalc_sha,
                linux_deno_sha=deno_sha,
            ),
        )
        bin_dir = tmp_path / "bin"

        def fake_download(url: str, dest: Path) -> None:
            if "ffmpeg" in url:
                src = ffmpeg_tar
            elif "fpcalc" in url:
                src = fpcalc_tar
            else:
                src = deno_zip
            dest.write_bytes(src.read_bytes())

        fb.provision_binaries(
            platform_key="linux-x64",
            bin_dir=bin_dir,
            manifest_path=manifest_path,
            downloader=fake_download,
        )

        for name in ("ffmpeg", "ffprobe", "fpcalc", "deno"):
            target = bin_dir / name
            assert target.is_file()
            if os.name != "nt":
                assert stat.S_IMODE(target.stat().st_mode) == 0o755
                assert os.access(target, os.X_OK)


class TestIdempotencyAndForce:
    """Tests for reusing existing binaries vs --force re-extraction."""

    def test_idempotent_reuse_skips_download_and_force_reextracts(
        self, tmp_path: Path
    ) -> None:
        ffmpeg_tar = tmp_path / "ffmpeg.tar.xz"
        fpcalc_tar = tmp_path / "fpcalc.tar.gz"
        deno_zip = tmp_path / "deno.zip"
        ffmpeg_sha = _write_tar(
            ffmpeg_tar,
            {
                "ffmpeg-9.1-linux64-gpl/bin/ffmpeg": b"FRESH-FFMPEG",
                "ffmpeg-9.1-linux64-gpl/bin/ffprobe": b"FRESH-FFPROBE",
            },
            mode="w:xz",
        )
        fpcalc_sha = _write_tar(
            fpcalc_tar,
            {"chromaprint-fpcalc-1.6.2-linux-x86_64/fpcalc": b"FRESH-FPCALC"},
            mode="w:gz",
        )
        deno_sha = _write_zip(deno_zip, {"deno": b"FRESH-DENO"})
        manifest_path = write_manifest(
            tmp_path / "binaries.json",
            build_schema_v1_manifest(
                linux_ffmpeg_sha=ffmpeg_sha,
                linux_fpcalc_sha=fpcalc_sha,
                linux_deno_sha=deno_sha,
            ),
        )
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        (bin_dir / "ffmpeg").write_bytes(b"EXISTING-FFMPEG")
        (bin_dir / "ffprobe").write_bytes(b"EXISTING-FFPROBE")
        (bin_dir / "fpcalc").write_bytes(b"EXISTING-FPCALC")
        (bin_dir / "deno").write_bytes(b"EXISTING-DENO")

        download_calls: list[str] = []

        def fake_download(url: str, dest: Path) -> None:
            download_calls.append(url)
            if "ffmpeg" in url:
                src = ffmpeg_tar
            elif "fpcalc" in url:
                src = fpcalc_tar
            else:
                src = deno_zip
            dest.write_bytes(src.read_bytes())

        fb.provision_binaries(
            platform_key="linux-x64",
            bin_dir=bin_dir,
            manifest_path=manifest_path,
            force=False,
            downloader=fake_download,
        )
        assert download_calls == []
        assert (bin_dir / "ffmpeg").read_bytes() == b"EXISTING-FFMPEG"

        fb.provision_binaries(
            platform_key="linux-x64",
            bin_dir=bin_dir,
            manifest_path=manifest_path,
            force=True,
            downloader=fake_download,
        )
        assert len(download_calls) == 3
        assert (bin_dir / "ffmpeg").read_bytes() == b"FRESH-FFMPEG"
        assert (bin_dir / "fpcalc").read_bytes() == b"FRESH-FPCALC"
        assert (bin_dir / "deno").read_bytes() == b"FRESH-DENO"


class TestVerifySmokeChecks:
    """Tests for --verify smoke checks including rubberband filter detection."""

    def test_verify_succeeds_when_all_binaries_and_rubberband_present(
        self, tmp_path: Path
    ) -> None:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        for name in ("ffmpeg", "ffprobe", "fpcalc", "deno"):
            (bin_dir / name).write_bytes(b"stub")

        executed: list[list[str]] = []

        def fake_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            executed.append(cmd)
            if "-filters" in cmd:
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=" ... rubberband        A->A      Apply time-stretching\n",
                    stderr="",
                )
            return subprocess.CompletedProcess(cmd, 0, stdout="version 9.1", stderr="")

        fb.verify_binaries(bin_dir, "linux-x64", runner=fake_runner)
        assert any("-filters" in cmd for cmd in executed)
        assert any(cmd[0].endswith("fpcalc") and "-v" in cmd for cmd in executed)
        assert any(cmd[0].endswith("deno") and "--version" in cmd for cmd in executed)

    def test_verify_fails_when_rubberband_filter_is_missing(self, tmp_path: Path) -> None:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        for name in ("ffmpeg", "ffprobe", "fpcalc", "deno"):
            (bin_dir / name).write_bytes(b"stub")

        def fake_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            if "-filters" in cmd:
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=" ... atempo            A->A      Adjust audio tempo\n",
                    stderr="",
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
        for name in ("ffmpeg", "ffprobe", "fpcalc", "deno"):
            (bin_dir / name).write_bytes(b"stub")

        def fake_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            if cmd[0].endswith("fpcalc"):
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="broken binary")
            if "-filters" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="rubberband", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

        with pytest.raises(fb.VerificationError, match="fpcalc"):
            fb.verify_binaries(bin_dir, "linux-x64", runner=fake_runner)
