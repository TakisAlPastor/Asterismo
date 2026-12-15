"""Unit tests for stdlib-only frozen subprocess environment and cross-platform path utilities."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from src.core.process.env_utils import (
    extract_crossplatform_filename,
    prepend_path_dir,
    sanitize_frozen_external_env,
)


class TestSanitizeFrozenExternalEnv:
    """Verify frozen PyInstaller dynamic-linker env sanitization across platforms."""

    def test_frozen_linux_restores_ld_library_path_orig(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "platform", "linux")

        original = {
            "LD_LIBRARY_PATH": "/tmp/_MEI123/_internal",
            "LD_LIBRARY_PATH_ORIG": "/usr/lib/custom:/opt/lib",
            "PATH": "/usr/bin",
        }
        sanitized = sanitize_frozen_external_env(original)

        assert sanitized["LD_LIBRARY_PATH"] == "/usr/lib/custom:/opt/lib"
        assert sanitized["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
        # Must not mutate caller dict
        assert original["LD_LIBRARY_PATH"] == "/tmp/_MEI123/_internal"
        assert "PYINSTALLER_RESET_ENVIRONMENT" not in original

    def test_frozen_linux_removes_ld_library_path_when_orig_unset(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "platform", "linux")

        original = {
            "LD_LIBRARY_PATH": "/tmp/_MEI123/_internal",
            "PATH": "/usr/bin",
        }
        sanitized = sanitize_frozen_external_env(original)

        assert "LD_LIBRARY_PATH" not in sanitized
        assert sanitized["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
        assert original["LD_LIBRARY_PATH"] == "/tmp/_MEI123/_internal"

    def test_frozen_macos_restores_dyld_library_path_orig(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "platform", "darwin")

        original = {
            "DYLD_LIBRARY_PATH": "/Applications/Asterismo.app/Contents/Frameworks",
            "DYLD_LIBRARY_PATH_ORIG": "/usr/local/lib",
            "PATH": "/usr/bin",
        }
        sanitized = sanitize_frozen_external_env(original)

        assert sanitized["DYLD_LIBRARY_PATH"] == "/usr/local/lib"
        assert sanitized["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
        assert original["DYLD_LIBRARY_PATH"] == "/Applications/Asterismo.app/Contents/Frameworks"

    def test_frozen_macos_removes_dyld_library_path_when_orig_unset(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "platform", "darwin")

        original = {
            "DYLD_LIBRARY_PATH": "/Applications/Asterismo.app/Contents/Frameworks",
            "PATH": "/usr/bin",
        }
        sanitized = sanitize_frozen_external_env(original)

        assert "DYLD_LIBRARY_PATH" not in sanitized
        assert sanitized["PYINSTALLER_RESET_ENVIRONMENT"] == "1"

    def test_frozen_self_executable_preserves_loader_paths(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "platform", "linux")

        original = {
            "LD_LIBRARY_PATH": "/tmp/_MEI123/_internal",
            "LD_LIBRARY_PATH_ORIG": "/usr/lib/host",
        }
        sanitized = sanitize_frozen_external_env(original, is_self_executable=True)

        assert sanitized["LD_LIBRARY_PATH"] == "/tmp/_MEI123/_internal"
        assert "PYINSTALLER_RESET_ENVIRONMENT" not in sanitized

    def test_unfrozen_runtime_is_noop_returning_copy(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sys, "frozen", False, raising=False)
        monkeypatch.setattr(sys, "platform", "linux")

        original = {
            "LD_LIBRARY_PATH": "/custom/lib",
            "PATH": "/usr/bin",
        }
        sanitized = sanitize_frozen_external_env(original)

        assert sanitized == original
        assert sanitized is not original


class TestPrependPathDir:
    """Verify os.pathsep-delimited PATH prepending and deduplication."""

    def test_prepends_dir_even_when_substring_collision_exists(self) -> None:
        sep = os.pathsep
        env = {"PATH": f"/home/user/bin_extra{sep}/usr/bin"}
        updated = prepend_path_dir(env, Path("/home/user/bin"))

        parts = updated["PATH"].split(sep)
        assert parts[0] == str(Path("/home/user/bin"))
        assert parts[1] == "/home/user/bin_extra"
        assert parts[2] == "/usr/bin"
        # Caller dict is not mutated
        assert env["PATH"] == f"/home/user/bin_extra{sep}/usr/bin"

    def test_deduplicates_existing_directory_and_moves_to_front(self) -> None:
        sep = os.pathsep
        target = Path("/opt/asterismo/bin")
        env = {"PATH": f"/usr/bin{sep}{target}{sep}/usr/local/bin"}
        updated = prepend_path_dir(env, target)

        parts = updated["PATH"].split(sep)
        assert parts == [str(target), "/usr/bin", "/usr/local/bin"]

    def test_handles_missing_or_empty_path(self) -> None:
        target = Path("/opt/asterismo/bin")
        updated = prepend_path_dir({}, target)
        assert updated["PATH"] == str(target)


class TestExtractCrossplatformFilename:
    """Verify cross-platform basename extraction for Windows, POSIX, mixed, and bare names."""

    @pytest.mark.parametrize(
        ("raw_name", "expected"),
        [
            (r"C:\Users\demo\Music\song.mp3", "song.mp3"),
            ("/home/demo/Music/song.mp3", "song.mp3"),
            (r"C:\Users/demo\Music/sub\track 01.flac", "track 01.flac"),
            ("bare_track.wav", "bare_track.wav"),
            (r"C:\Users\demo\Music\song.mp3\\", "song.mp3"),
            ("/home/demo/Music/song.mp3/", "song.mp3"),
            ("", ""),
        ],
    )
    def test_extracts_bare_filename(self, raw_name: str, expected: str) -> None:
        assert extract_crossplatform_filename(raw_name) == expected
