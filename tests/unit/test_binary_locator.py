"""Unit tests for BinaryLocator search priority and platform rules."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from src.core.config.constants import DEP_KEY_FFMPEG
from src.core.process.binary_locator import BinaryLocator


class TestBinaryLocator:
    """Test suite for BinaryLocator search priority."""

    def test_local_bin_has_priority_over_system_path(self, tmp_path: Path) -> None:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        exe_name = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
        fake_ffmpeg = bin_dir / exe_name
        fake_ffmpeg.write_text("#!/bin/sh\necho fake\n", encoding="utf-8")
        if sys.platform != "win32":
            fake_ffmpeg.chmod(0o755)

        locator = BinaryLocator(bin_dir=bin_dir)

        found = locator.locate("ffmpeg")

        assert found is not None
        assert found == fake_ffmpeg.resolve()

    def test_falls_back_to_shutil_which_when_not_in_bin_dir(self, tmp_path: Path) -> None:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        sys_dir = tmp_path / "sysbin"
        sys_dir.mkdir()
        exe_name = "tool.exe" if sys.platform == "win32" else "tool"
        fake_sys_tool = sys_dir / exe_name
        fake_sys_tool.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
        if sys.platform != "win32":
            fake_sys_tool.chmod(0o755)

        locator = BinaryLocator(bin_dir=bin_dir)

        with patch("shutil.which", return_value=str(fake_sys_tool)):
            found = locator.locate("tool")

        assert found is not None
        assert found == fake_sys_tool.resolve()

    def test_returns_none_when_binary_not_found(self, tmp_path: Path) -> None:
        locator = BinaryLocator(bin_dir=tmp_path / "bin")

        with patch("shutil.which", return_value=None):
            found = locator.locate("completely_unknown_binary_12345")

        assert found is None

    def test_skip_if_missing_binaries_skips_when_unavailable(self, tmp_path: Path) -> None:
        from tests.conftest import skip_if_missing_binaries

        locator = BinaryLocator(bin_dir=tmp_path / "bin")

        with patch.object(locator, "locate", return_value=None):
            with pytest.raises(pytest.skip.Exception, match="ffmpeg"):
                skip_if_missing_binaries(DEP_KEY_FFMPEG, locator=locator)

        present_path = tmp_path / "ffmpeg"
        with patch.object(locator, "locate", return_value=present_path):
            skip_if_missing_binaries(DEP_KEY_FFMPEG, locator=locator)

    def test_windows_appends_exe_first_and_falls_back_to_exact_name(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sys, "platform", "win32")
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()

        ffmpeg_exe = bin_dir / "ffmpeg.exe"
        ffmpeg_exe.write_text("exe", encoding="utf-8")
        ffmpeg_exe.chmod(0o755)
        ffmpeg_plain = bin_dir / "ffmpeg"
        ffmpeg_plain.write_text("plain", encoding="utf-8")
        ffmpeg_plain.chmod(0o755)

        fallback_tool = bin_dir / "customtool"
        fallback_tool.write_text("plain", encoding="utf-8")
        fallback_tool.chmod(0o755)

        locator = BinaryLocator(bin_dir=bin_dir)

        with patch("shutil.which", return_value=None):
            assert locator.locate("ffmpeg") == ffmpeg_exe.resolve()
            assert locator.locate("ffmpeg.exe") == ffmpeg_exe.resolve()
            assert locator.locate("customtool") == fallback_tool.resolve()

    def test_posix_strips_exe_and_refuses_windows_exe_files(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sys, "platform", "linux")
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()

        win_fpcalc = bin_dir / "fpcalc.exe"
        win_fpcalc.write_text("MZ", encoding="utf-8")

        non_exec_ffmpeg = bin_dir / "ffmpeg"
        non_exec_ffmpeg.write_text("#!/bin/sh\n", encoding="utf-8")

        executable_paths: set[Path] = {win_fpcalc.resolve()}
        real_access = os.access

        def _fake_access(path: str | bytes | os.PathLike[str], mode: int) -> bool:
            if mode == os.X_OK:
                return Path(os.fsdecode(path)).resolve() in executable_paths
            return real_access(path, mode)

        monkeypatch.setattr(os, "access", _fake_access)

        locator = BinaryLocator(bin_dir=bin_dir)

        with patch("shutil.which", return_value=None):
            assert locator.locate("fpcalc.exe") is None
            assert locator.locate("fpcalc") is None
            assert locator.locate("ffmpeg") is None

        posix_fpcalc = bin_dir / "fpcalc"
        posix_fpcalc.write_text("#!/bin/sh\n", encoding="utf-8")
        executable_paths.add(posix_fpcalc.resolve())

        with patch("shutil.which", return_value=None):
            assert locator.locate("fpcalc.exe") == posix_fpcalc.resolve()
            assert locator.locate("fpcalc") == posix_fpcalc.resolve()

    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="NTFS does not enforce POSIX chmod execute bits for os.access(..., os.X_OK).",
    )
    def test_posix_real_filesystem_execute_bit_permissions(self, tmp_path: Path) -> None:
        """Verify real POSIX chmod(0o644)/chmod(0o755) permissions against real os.access."""
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()

        non_exec_ffmpeg = bin_dir / "ffmpeg"
        non_exec_ffmpeg.write_text("#!/bin/sh\n", encoding="utf-8")
        non_exec_ffmpeg.chmod(0o644)

        locator = BinaryLocator(bin_dir=bin_dir)

        with patch("shutil.which", return_value=None):
            assert locator.locate("ffmpeg") is None

        non_exec_ffmpeg.chmod(0o755)

        with patch("shutil.which", return_value=None):
            assert locator.locate("ffmpeg") == non_exec_ffmpeg.resolve()

    @pytest.mark.parametrize("platform_name", ["win32", "linux"])
    @pytest.mark.parametrize("raw_name", ["", "   ", ".exe", "  .EXE  "])
    def test_empty_whitespace_or_bare_exe_returns_none_without_lookup(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        platform_name: str,
        raw_name: str,
    ) -> None:
        monkeypatch.setattr(sys, "platform", platform_name)
        locator = BinaryLocator(bin_dir=tmp_path / "bin")

        with patch("shutil.which") as mock_which:
            assert locator.locate(raw_name) is None
            mock_which.assert_not_called()

    def test_frozen_meipass_search_priority(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sys, "platform", "linux")

        workspace_bin = tmp_path / "workspace_bin"
        workspace_bin.mkdir()
        meipass_root = tmp_path / "meipass"
        meipass_bin = meipass_root / "bin"
        meipass_bin.mkdir(parents=True)
        cwd_root = tmp_path / "cwd"
        cwd_bin = cwd_root / "bin"
        cwd_bin.mkdir(parents=True)
        path_bin = tmp_path / "path_bin"
        path_bin.mkdir()

        def _make_exec(directory: Path, name: str) -> Path:
            target = directory / name
            target.write_text("#!/bin/sh\n", encoding="utf-8")
            target.chmod(0o755)
            return target

        ws_tool = _make_exec(workspace_bin, "tool")
        mei_tool = _make_exec(meipass_bin, "tool")
        cwd_tool = _make_exec(cwd_bin, "tool")
        sys_tool = _make_exec(path_bin, "tool")

        monkeypatch.chdir(cwd_root)
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "_MEIPASS", str(meipass_root), raising=False)

        locator = BinaryLocator(bin_dir=workspace_bin)

        with patch("shutil.which", return_value=str(sys_tool)):
            assert locator.locate("tool") == ws_tool.resolve()

            ws_tool.unlink()
            assert locator.locate("tool") == mei_tool.resolve()

            mei_tool.unlink()
            assert locator.locate("tool") == cwd_tool.resolve()

            cwd_tool.unlink()
            assert locator.locate("tool") == sys_tool.resolve()

        mei_only = _make_exec(meipass_bin, "mei_only")
        assert mei_only.is_file()
        monkeypatch.setattr(sys, "frozen", False, raising=False)
        with patch("shutil.which", return_value=None):
            assert locator.locate("mei_only") is None

    def test_locate_all_returns_deduplicated_local_to_path_candidates(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """locate_all() returns unique resolved executables in local -> _MEIPASS -> CWD -> PATH order."""
        monkeypatch.setattr(sys, "platform", "linux")

        workspace_bin = tmp_path / "workspace_bin"
        workspace_bin.mkdir()
        meipass_root = tmp_path / "meipass"
        meipass_bin = meipass_root / "bin"
        meipass_bin.mkdir(parents=True)
        cwd_root = tmp_path / "cwd"
        cwd_bin = cwd_root / "bin"
        cwd_bin.mkdir(parents=True)
        path_bin = tmp_path / "path_bin"
        path_bin.mkdir()

        def _make_exec(directory: Path, name: str) -> Path:
            target = directory / name
            target.write_text("#!/bin/sh\n", encoding="utf-8")
            target.chmod(0o755)
            return target

        ws_deno = _make_exec(workspace_bin, "deno")
        mei_deno = _make_exec(meipass_bin, "deno")
        cwd_deno = _make_exec(cwd_bin, "deno")
        sys_deno = _make_exec(path_bin, "deno")

        monkeypatch.chdir(cwd_root)
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "_MEIPASS", str(meipass_root), raising=False)

        locator = BinaryLocator(bin_dir=workspace_bin)

        with patch("shutil.which", return_value=str(sys_deno)):
            assert locator.locate_all("deno") == [
                ws_deno.resolve(),
                mei_deno.resolve(),
                cwd_deno.resolve(),
                sys_deno.resolve(),
            ]

        # When PATH resolves to the same file as workspace_bin, it is deduplicated
        with patch("shutil.which", return_value=str(ws_deno)):
            assert locator.locate_all("deno") == [
                ws_deno.resolve(),
                mei_deno.resolve(),
                cwd_deno.resolve(),
            ]

        # Empty or invalid names return [] without invoking shutil.which
        with patch("shutil.which") as mock_which:
            assert locator.locate_all("   ") == []
            mock_which.assert_not_called()
