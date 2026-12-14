"""Unit tests for DependencyDoctorService, BinaryLocator, and audfprint integrity."""

from __future__ import annotations

import hashlib
import io
import os
import pickle
import sys
import warnings
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from src.core.config.constants import (
    AUDFPRINT_INTEGRITY_MARKERS,
    AUDFPRINT_REQUIRED_FILES,
    BIN_NAME_FFMPEG,
    BIN_NAME_FFPROBE,
    BIN_NAME_FPCALC,
    BIN_NAME_WINGET,
    DEP_KEY_AUDFPRINT,
    DEP_KEY_FFMPEG,
    DEP_KEY_FPCALC,
    DEP_KEY_PYTHON,
    DEP_KEY_WINGET,
    MEMORY_DB_TARGET,
    NUMPY_CORE_LEGACY_PREFIX,
    NUMPY_CORE_MODERN_PREFIX,
)
from src.core.config.models import DependencyState, DependencyStatus
from src.core.database.candidate_repository import CandidateRepository
from src.core.database.connection import DatabaseManager
from src.core.database.migrations import ALL_MIGRATIONS, MigrationManager
from src.core.fingerprinter.builder import (
    FingerprintBuilderService,
    ensure_audfprint_importable,
)
from src.core.matcher.local_matcher import LocalMatcherService
from src.core.process.binary_locator import BinaryLocator
from src.core.process.dependency_doctor import DependencyDoctorService
from src.core.process.runner import ProcessResult, SilentProcessRunner


class TestBinaryLocator:
    """Test suite for BinaryLocator search priority."""

    def test_local_bin_has_priority_over_system_path(self, tmp_path: Path) -> None:
        # Arrange
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        exe_name = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
        fake_ffmpeg = bin_dir / exe_name
        fake_ffmpeg.write_text("#!/bin/sh\necho fake\n", encoding="utf-8")
        if sys.platform != "win32":
            fake_ffmpeg.chmod(0o755)

        locator = BinaryLocator(bin_dir=bin_dir)

        # Act
        found = locator.locate("ffmpeg")

        # Assert
        assert found is not None
        assert found == fake_ffmpeg.resolve()

    def test_falls_back_to_shutil_which_when_not_in_bin_dir(self, tmp_path: Path) -> None:
        # Arrange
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

        # Act
        with patch("shutil.which", return_value=str(fake_sys_tool)):
            found = locator.locate("tool")

        # Assert
        assert found is not None
        assert found == fake_sys_tool.resolve()

    def test_returns_none_when_binary_not_found(self, tmp_path: Path) -> None:
        # Arrange
        locator = BinaryLocator(bin_dir=tmp_path / "bin")

        # Act
        with patch("shutil.which", return_value=None):
            found = locator.locate("completely_unknown_binary_12345")

        # Assert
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

    def test_bin_name_constants_are_extensionless(self) -> None:
        assert BIN_NAME_FFMPEG == "ffmpeg"
        assert BIN_NAME_FFPROBE == "ffprobe"
        assert BIN_NAME_FPCALC == "fpcalc"
        assert BIN_NAME_WINGET == "winget"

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

        # Even if a Windows PE binary has executable bits (e.g., WSL/NTFS), POSIX must ignore it
        win_fpcalc = bin_dir / "fpcalc.exe"
        win_fpcalc.write_text("MZ", encoding="utf-8")

        # Non-executable POSIX file must also be skipped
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

        # Once an executable POSIX binary exists, both "fpcalc.exe" and "fpcalc" resolve to it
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
            # 1. bin_dir overrides _MEIPASS/bin
            assert locator.locate("tool") == ws_tool.resolve()

            # 2. _MEIPASS/bin overrides CWD bin/ and PATH
            ws_tool.unlink()
            assert locator.locate("tool") == mei_tool.resolve()

            # 3. CWD bin/ overrides PATH when _MEIPASS/bin lacks tool
            mei_tool.unlink()
            assert locator.locate("tool") == cwd_tool.resolve()

            # 4. PATH fallback when all local dirs lack tool
            cwd_tool.unlink()
            assert locator.locate("tool") == sys_tool.resolve()

        # Non-frozen mode ignores _MEIPASS/bin even if present
        mei_only = _make_exec(meipass_bin, "mei_only")
        assert mei_only.is_file()
        monkeypatch.setattr(sys, "frozen", False, raising=False)
        with patch("shutil.which", return_value=None):
            assert locator.locate("mei_only") is None


class TestAudfprintIntegrityAndCompatibility:
    """Validate vendored audfprint modules, patches, and unpickler."""

    def test_audfprint_files_exist_and_contain_integrity_markers(self) -> None:
        # Arrange
        audfprint_dir = (
            Path(__file__).resolve().parent.parent.parent
            / "src"
            / "core"
            / "fingerprinter"
            / "audfprint"
        )

        # Assert required files
        for fname in AUDFPRINT_REQUIRED_FILES:
            assert (audfprint_dir / fname).is_file(), f"Missing {fname}"

        # Assert Asterismo patches
        for fname, marker in AUDFPRINT_INTEGRITY_MARKERS.items():
            content = (audfprint_dir / fname).read_text(encoding="utf-8")
            assert marker in content, f"Marker '{marker}' missing in {fname}"

    def test_numpy_core_compat_unpickler_rewrites_module_cleanly(self) -> None:
        # Arrange
        from src.core.fingerprinter.audfprint.hash_table import _rewrite_numpy_core_module, _NumpyCoreCompatUnpickler

        # Act & Assert rewrite helper (active NumPy >= 2.0 prefers numpy._core, fallback supports NumPy 1.x)
        assert _rewrite_numpy_core_module(
            f"{NUMPY_CORE_LEGACY_PREFIX}.multiarray") == f"{NUMPY_CORE_MODERN_PREFIX}.multiarray"
        assert _rewrite_numpy_core_module(
            NUMPY_CORE_LEGACY_PREFIX) == NUMPY_CORE_MODERN_PREFIX
        assert _rewrite_numpy_core_module(
            f"{NUMPY_CORE_MODERN_PREFIX}.multiarray") == f"{NUMPY_CORE_MODERN_PREFIX}.multiarray"
        assert _rewrite_numpy_core_module(
            NUMPY_CORE_MODERN_PREFIX) == NUMPY_CORE_MODERN_PREFIX
        assert _rewrite_numpy_core_module(
            f"{NUMPY_CORE_MODERN_PREFIX}.multiarray", prefer_modern=False) == f"{NUMPY_CORE_LEGACY_PREFIX}.multiarray"
        assert _rewrite_numpy_core_module(
            NUMPY_CORE_MODERN_PREFIX, prefer_modern=False) == NUMPY_CORE_LEGACY_PREFIX
        assert _rewrite_numpy_core_module("other_module") == "other_module"

        # Test unpickler instantiation
        bio = io.BytesIO(pickle.dumps({"key": "val"}))
        unpickler = _NumpyCoreCompatUnpickler(bio)
        loaded = unpickler.load()
        assert loaded == {"key": "val"}

    def test_pklz_load_paths_emit_zero_numpy_core_deprecation_warnings(self, tmp_path: Path) -> None:
        """Verify inspect_pklz and match_hashes_against_database load .pklz without numpy.core deprecation warnings."""
        ensure_audfprint_importable()
        import hash_table  # type: ignore[import-not-found]

        pklz_path = tmp_path / "compat_test.pklz"
        ht = hash_table.HashTable(hashbits=8, depth=8)
        sample_pairs = [(10 + i * 3, 20 + i * 7) for i in range(6)]
        ht.store("Compat Track", sample_pairs)
        ht.save(str(pklz_path))

        locator = BinaryLocator()
        runner = SilentProcessRunner()
        builder = FingerprintBuilderService(runner=runner, locator=locator)

        db = DatabaseManager(MEMORY_DB_TARGET)
        try:
            MigrationManager(db, migrations=ALL_MIGRATIONS).apply_all()
            local_matcher = LocalMatcherService(
                candidate_repo=CandidateRepository(db))
            query_hashes = np.array(sample_pairs, dtype=np.int32)

            with warnings.catch_warnings(record=True) as recorded:
                warnings.simplefilter("always", DeprecationWarning)
                stats = builder.inspect_pklz(pklz_path, compute_sha256=False)
                matches = local_matcher.match_hashes_against_database(
                    query_hashes=query_hashes,
                    database_path=pklz_path,
                    candidate_id=1,
                    min_aligned_hashes=3,
                )

            numpy_core_warnings = [
                w for w in recorded
                if issubclass(w.category, DeprecationWarning)
                and NUMPY_CORE_LEGACY_PREFIX in str(w.message)
            ]
            assert numpy_core_warnings == []
            assert stats.track_count == 1
            assert stats.total_hashes == 6
            assert len(matches) == 1
            assert matches[0].matched_track == "Compat Track"
        finally:
            db.close()


class TestDependencyDoctorService:
    """Test suite for DependencyDoctorService health checks and provisioning."""

    def test_check_python_packages_returns_ok_in_active_env(self) -> None:
        # Arrange
        runner = SilentProcessRunner()
        locator = BinaryLocator()
        doctor = DependencyDoctorService(
            binary_locator=locator, process_runner=runner)

        # Act
        status = doctor.check_python_packages()

        # Assert
        assert status.name == DEP_KEY_PYTHON
        assert status.state == DependencyState.OK
        assert status.is_ok is True

    def test_check_python_packages_reports_missing_package(self) -> None:
        # Arrange
        runner = SilentProcessRunner()
        locator = BinaryLocator()
        doctor = DependencyDoctorService(
            binary_locator=locator, process_runner=runner)

        # Act
        with patch("importlib.util.find_spec", return_value=None):
            status = doctor.check_python_packages()

        # Assert
        assert status.state == DependencyState.MISSING
        assert "Missing required python packages" in status.details

    def test_check_audfprint_real_environment(self) -> None:
        # Arrange
        runner = SilentProcessRunner()
        locator = BinaryLocator()
        doctor = DependencyDoctorService(
            binary_locator=locator, process_runner=runner)

        # Act
        status = doctor.check_audfprint()

        # Assert
        assert status.name == DEP_KEY_AUDFPRINT
        assert status.state == DependencyState.OK
        assert status.is_ok is True

    def test_check_binary_reports_missing_when_not_found(self) -> None:
        # Arrange
        runner = SilentProcessRunner()
        locator = BinaryLocator()
        doctor = DependencyDoctorService(
            binary_locator=locator, process_runner=runner)

        # Act
        with patch.object(locator, "locate", return_value=None):
            status = doctor.check_binary("custom_bin", "custom_bin.exe")

        # Assert
        assert status.state == DependencyState.MISSING

    def test_check_binary_reports_broken_when_runner_errors(self, tmp_path: Path) -> None:
        # Arrange
        runner = SilentProcessRunner()
        locator = BinaryLocator()
        doctor = DependencyDoctorService(
            binary_locator=locator, process_runner=runner)
        dummy_exe = tmp_path / "dummy.exe"
        dummy_exe.write_text("executable")

        # Act
        with patch.object(locator, "locate", return_value=dummy_exe):
            with patch.object(
                runner,
                "run",
                return_value=ProcessResult(
                    returncode=1, stdout="", stderr="Crash", command=("cmd",)),
            ):
                status = doctor.check_binary("custom_bin", "custom_bin.exe")

        # Assert
        assert status.state == DependencyState.BROKEN
        assert "Crash" in status.details

    def test_extract_verified_zip_succeeds_with_matching_sha256(self, tmp_path: Path) -> None:
        # Arrange
        runner = SilentProcessRunner()
        locator = BinaryLocator()
        doctor = DependencyDoctorService(
            binary_locator=locator, process_runner=runner)

        # Create a real zip file
        zip_path = tmp_path / "test.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("test_file.txt", "Asterismo Payload")

        # Compute its actual SHA-256
        sha256 = hashlib.sha256(zip_path.read_bytes()).hexdigest()
        dest_dir = tmp_path / "extracted"

        # Act
        extracted = doctor.extract_verified_zip(zip_path, sha256, dest_dir)

        # Assert
        assert extracted is True
        assert (dest_dir / "test_file.txt").is_file()
        assert (dest_dir / "test_file.txt").read_text() == "Asterismo Payload"

    def test_extract_verified_zip_rejects_checksum_mismatch(self, tmp_path: Path) -> None:
        # Arrange
        runner = SilentProcessRunner()
        locator = BinaryLocator()
        doctor = DependencyDoctorService(
            binary_locator=locator, process_runner=runner)

        zip_path = tmp_path / "corrupted.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("payload.bin", "data")

        # Act & Assert
        with pytest.raises(ValueError, match="SHA-256 checksum mismatch"):
            doctor.extract_verified_zip(
                zip_path, "bad_sha256_hash", tmp_path / "dest")

    def test_extract_verified_zip_rejects_zip_slip_traversal(self, tmp_path: Path) -> None:
        # Arrange
        runner = SilentProcessRunner()
        locator = BinaryLocator()
        doctor = DependencyDoctorService(
            binary_locator=locator, process_runner=runner)

        zip_path = tmp_path / "malicious.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("../../escape.txt", "malicious payload")

        sha256 = hashlib.sha256(zip_path.read_bytes()).hexdigest()

        # Act & Assert
        with pytest.raises(RuntimeError, match="Zip slip security violation"):
            doctor.extract_verified_zip(zip_path, sha256, tmp_path / "dest")

    def test_provision_via_winget_raises_if_winget_missing(self) -> None:
        # Arrange
        runner = SilentProcessRunner()
        locator = BinaryLocator()
        doctor = DependencyDoctorService(
            binary_locator=locator, process_runner=runner)

        # Act & Assert
        with patch.object(locator, "locate", return_value=None):
            with pytest.raises(FileNotFoundError, match="Microsoft winget CLI is not available"):
                doctor.provision_via_winget("Dummy.Package")

    def test_provision_via_winget_invokes_silent_runner_with_proper_flags(self) -> None:
        # Arrange
        runner = SilentProcessRunner()
        locator = BinaryLocator()
        doctor = DependencyDoctorService(
            binary_locator=locator, process_runner=runner)
        mock_winget = Path(
            r"C:\Users\User\AppData\Local\Microsoft\WindowsApps\winget.exe")

        # Act
        with patch.object(locator, "locate", return_value=mock_winget):
            with patch.object(
                runner,
                "run",
                return_value=ProcessResult(
                    returncode=0, stdout="Success", stderr="", command=("winget",)),
            ) as mock_run:
                result = doctor.provision_via_winget("Gyan.FFmpeg")

        # Assert
        assert result.is_success is True
        mock_run.assert_called_once()
        args, _ = mock_run.call_args
        cmd = args[0]
        assert cmd[0] == str(mock_winget)
        assert "Gyan.FFmpeg" in cmd
        assert "--silent" in cmd
        assert "--accept-source-agreements" in cmd

    def test_check_binary_ok_and_exception_paths(self, tmp_path: Path) -> None:
        # Arrange
        runner = SilentProcessRunner()
        locator = BinaryLocator()
        doctor = DependencyDoctorService(
            binary_locator=locator, process_runner=runner)
        dummy_exe = tmp_path / "tool.exe"
        dummy_exe.write_text("exe", encoding="utf-8")

        # OK with version string
        with patch.object(locator, "locate", return_value=dummy_exe):
            with patch.object(
                runner,
                "run",
                return_value=ProcessResult(
                    returncode=0,
                    stdout="\n  tool v1.2.3\nextra",
                    stderr="",
                    command=("tool",),
                ),
            ):
                ok_status = doctor.check_binary("tool", "tool.exe")

        assert ok_status.state == DependencyState.OK
        assert ok_status.version == "tool v1.2.3"
        assert ok_status.path == dummy_exe

        # Runner exception -> BROKEN
        with patch.object(locator, "locate", return_value=dummy_exe):
            with patch.object(runner, "run", side_effect=OSError("launch failed")):
                broken_status = doctor.check_binary("tool", "tool.exe")

        assert broken_status.state == DependencyState.BROKEN
        assert "launch failed" in broken_status.details

    def test_check_audfprint_missing_corrupt_markers_and_probe_failure(self, tmp_path: Path) -> None:
        runner = SilentProcessRunner()
        locator = BinaryLocator()

        # 1. Missing directory -> MISSING
        missing_doctor = DependencyDoctorService(
            binary_locator=locator,
            process_runner=runner,
            audfprint_dir=tmp_path / "does_not_exist",
        )
        assert missing_doctor.check_audfprint().state == DependencyState.MISSING

        # 2. Directory present, missing a required file -> MISSING
        af_dir = tmp_path / "audfprint"
        af_dir.mkdir()
        incomplete_doctor = DependencyDoctorService(
            binary_locator=locator,
            process_runner=runner,
            audfprint_dir=af_dir,
        )
        assert incomplete_doctor.check_audfprint().state == DependencyState.MISSING

        # 3. All required files present, but missing integrity marker -> BROKEN
        for req_file in AUDFPRINT_REQUIRED_FILES:
            (af_dir / req_file).write_text("# empty stub", encoding="utf-8")
        assert incomplete_doctor.check_audfprint().state == DependencyState.BROKEN

        # 4. Integrity markers present, verify `--version` probe exit codes and exceptions
        for req_file in AUDFPRINT_REQUIRED_FILES:
            marker = AUDFPRINT_INTEGRITY_MARKERS.get(req_file)
            content = marker if marker else "# valid"
            (af_dir / req_file).write_text(content, encoding="utf-8")

        # 4a. Zero exit code -> OK with extracted version
        with patch.object(
            runner,
            "run",
            return_value=ProcessResult(
                returncode=0, stdout="20150406\n", stderr="", command=("python",)
            ),
        ) as mock_run_ok:
            probe_ok = incomplete_doctor.check_audfprint()
        mock_run_ok.assert_called_once()
        assert probe_ok.state == DependencyState.OK
        assert probe_ok.version == "20150406"

        # 4b. Non-zero exit code with stderr -> BROKEN with code and stderr
        with patch.object(
            runner,
            "run",
            return_value=ProcessResult(
                returncode=1, stdout="", stderr="ImportError: broken", command=("python",)
            ),
        ) as mock_run_err:
            probe_failed = incomplete_doctor.check_audfprint()
        mock_run_err.assert_called_once()
        assert probe_failed.state == DependencyState.BROKEN
        assert "1" in probe_failed.details
        assert "ImportError: broken" in probe_failed.details

        # 4c. Non-zero exit code with empty stderr -> BROKEN with stdout fallback
        with patch.object(
            runner,
            "run",
            return_value=ProcessResult(
                returncode=2, stdout="usage error", stderr="", command=("python",)
            ),
        ) as mock_run_stdout:
            probe_stdout_err = incomplete_doctor.check_audfprint()
        mock_run_stdout.assert_called_once()
        assert probe_stdout_err.state == DependencyState.BROKEN
        assert "2" in probe_stdout_err.details
        assert "usage error" in probe_stdout_err.details

        # 4d. Non-zero exit code with empty stderr and stdout -> BROKEN with non-empty details
        with patch.object(
            runner,
            "run",
            return_value=ProcessResult(
                returncode=3, stdout="", stderr="", command=("python",)
            ),
        ) as mock_run_empty:
            probe_empty_err = incomplete_doctor.check_audfprint()
        mock_run_empty.assert_called_once()
        assert probe_empty_err.state == DependencyState.BROKEN
        assert "3" in probe_empty_err.details
        assert probe_empty_err.details.strip() != ""

        # 4e. Subprocess exception -> BROKEN
        with patch.object(runner, "run", side_effect=RuntimeError("probe crashed")) as mock_run_exc:
            probe_crashed = incomplete_doctor.check_audfprint()
        mock_run_exc.assert_called_once()
        assert probe_crashed.state == DependencyState.BROKEN
        assert "probe crashed" in probe_crashed.details

    def test_check_audfprint_frozen_meipass_resolution_and_probe_dispatch(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Verify frozen DependencyDoctorService resolves _MEIPASS audfprint dir and uses worker flag."""
        runner = SilentProcessRunner()
        locator = BinaryLocator()

        meipass = tmp_path / "meipass"
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)

        # 1. Missing bundled audfprint dir under _MEIPASS -> MISSING
        missing_doctor = DependencyDoctorService(binary_locator=locator, process_runner=runner)
        expected_af_dir = (meipass / "src" / "core" / "fingerprinter" / "audfprint").resolve()
        assert missing_doctor.audfprint_dir == expected_af_dir
        assert missing_doctor.check_audfprint().state == DependencyState.MISSING

        # 2. Populated bundled audfprint dir -> probe runs [sys.executable, "--audfprint-worker", "--version"]
        expected_af_dir.mkdir(parents=True)
        for req_file in AUDFPRINT_REQUIRED_FILES:
            marker = AUDFPRINT_INTEGRITY_MARKERS.get(req_file)
            (expected_af_dir / req_file).write_text(marker or "# valid", encoding="utf-8")

        with patch.object(
            runner,
            "run",
            return_value=ProcessResult(returncode=0, stdout="20150406\n", stderr="", command=("exe",)),
        ) as mock_run:
            status = missing_doctor.check_audfprint()

        assert status.state == DependencyState.OK
        cmd = mock_run.call_args.args[0]
        assert cmd == [sys.executable, "--audfprint-worker", "--version"]

    def test_check_binary_ffmpeg_reports_rubberband_supported_and_fallback_as_ok(
        self, tmp_path: Path
    ) -> None:
        """Operational FFmpeg reports OK with rubberband supported or fallback pitch-shift details."""
        runner = SilentProcessRunner()
        locator = BinaryLocator()
        doctor = DependencyDoctorService(binary_locator=locator, process_runner=runner)
        dummy_ffmpeg = tmp_path / "ffmpeg"
        dummy_ffmpeg.write_text("#!/bin/sh\n", encoding="utf-8")

        def _fake_run_with_rb(cmd, timeout=None):
            if "-filters" in cmd:
                return ProcessResult(
                    returncode=0,
                    stdout=" ... rubberband        A->A      Apply time-stretching\n",
                    stderr="",
                    command=tuple(cmd),
                )
            return ProcessResult(
                returncode=0,
                stdout="ffmpeg version 9.1\n",
                stderr="",
                command=tuple(cmd),
            )

        with patch.object(locator, "locate", return_value=dummy_ffmpeg):
            with patch.object(runner, "run", side_effect=_fake_run_with_rb):
                status_rb = doctor.check_binary(DEP_KEY_FFMPEG, BIN_NAME_FFMPEG, "-version")

        assert status_rb.state == DependencyState.OK
        assert status_rb.version == "ffmpeg version 9.1"
        assert "rubberband supported" in status_rb.details.lower()

        def _fake_run_without_rb(cmd, timeout=None):
            if "-filters" in cmd:
                return ProcessResult(
                    returncode=0,
                    stdout=" ... atempo            A->A      Adjust audio tempo\n",
                    stderr="",
                    command=tuple(cmd),
                )
            return ProcessResult(
                returncode=0,
                stdout="ffmpeg version 7.1\n",
                stderr="",
                command=tuple(cmd),
            )

        with patch.object(locator, "locate", return_value=dummy_ffmpeg):
            with patch.object(runner, "run", side_effect=_fake_run_without_rb):
                status_fb = doctor.check_binary(DEP_KEY_FFMPEG, BIN_NAME_FFMPEG, "-version")

        assert status_fb.state == DependencyState.OK
        assert status_fb.version == "ffmpeg version 7.1"
        assert "fallback" in status_fb.details.lower()
        assert "rubberband" in status_fb.details.lower()

    def test_is_verified_download_supported_and_provision_delegation(
        self, tmp_path: Path
    ) -> None:
        """DependencyDoctorService delegates verified binary downloads and platform checks."""
        bin_dir = tmp_path / "bin"
        locator = BinaryLocator(bin_dir=bin_dir)
        runner = SilentProcessRunner()
        doctor = DependencyDoctorService(binary_locator=locator, process_runner=runner)

        with patch(
            "src.core.process.dependency_doctor.is_platform_supported",
            return_value=True,
        ) as mock_supported:
            assert doctor.is_verified_download_supported() is True
            mock_supported.assert_called_once()

        expected_installed = [bin_dir / "ffmpeg", bin_dir / "ffprobe"]
        with (
            patch(
                "src.core.process.dependency_doctor.detect_platform",
                return_value="linux-x64",
            ),
            patch(
                "src.core.process.dependency_doctor.provision_binaries",
                return_value=expected_installed,
            ) as mock_provision,
        ):
            installed = doctor.provision_verified_binaries(components=["ffmpeg"])

        assert installed == expected_installed
        mock_provision.assert_called_once()
        kwargs = mock_provision.call_args.kwargs
        assert kwargs["platform_key"] == "linux-x64"
        assert kwargs["bin_dir"] == bin_dir.resolve()
        assert kwargs["components"] == ["ffmpeg"]


class TestDependencyDoctorViewUI:
    """UI tests for DependencyDoctorView actions, platform fallback hints, and progress controls."""

    def test_supported_linux_enables_download_and_hides_native_command_bar(
        self, qapp, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from src.ui.views.dependency_doctor_view import DependencyDoctorView

        monkeypatch.setattr(sys, "platform", "linux")
        doctor = MagicMock(spec=DependencyDoctorService)
        doctor.is_verified_download_supported.return_value = True

        view = DependencyDoctorView(doctor)
        try:
            view.on_check_completed(
                {
                    DEP_KEY_FFMPEG: DependencyStatus(
                        name=DEP_KEY_FFMPEG, state=DependencyState.MISSING
                    ),
                    "ffprobe": DependencyStatus(
                        name="ffprobe", state=DependencyState.MISSING
                    ),
                    DEP_KEY_FPCALC: DependencyStatus(
                        name=DEP_KEY_FPCALC, state=DependencyState.OK
                    ),
                }
            )

            assert view._download_missing_btn.isEnabled() is True
            assert view._cancel_download_btn.isHidden() is True
            assert view._native_cmd_bar.isHidden() is True
            assert not hasattr(view, "_winget_ffmpeg_btn")
            assert not hasattr(view, "_winget_fpcalc_btn")
        finally:
            view.close()

    def test_supported_windows_enables_download_without_winget_or_native_bar(
        self, qapp, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from src.ui.views.dependency_doctor_view import DependencyDoctorView

        monkeypatch.setattr(sys, "platform", "win32")
        doctor = MagicMock(spec=DependencyDoctorService)
        doctor.is_verified_download_supported.return_value = True

        view = DependencyDoctorView(doctor)
        try:
            view.on_check_completed(
                {
                    DEP_KEY_FFMPEG: DependencyStatus(
                        name=DEP_KEY_FFMPEG, state=DependencyState.MISSING
                    ),
                    "ffprobe": DependencyStatus(
                        name="ffprobe", state=DependencyState.MISSING
                    ),
                    DEP_KEY_FPCALC: DependencyStatus(
                        name=DEP_KEY_FPCALC, state=DependencyState.MISSING
                    ),
                }
            )

            assert view._download_missing_btn.isEnabled() is True
            assert view._native_cmd_bar.isHidden() is True
            assert not hasattr(view, "_winget_ffmpeg_btn")
            assert not hasattr(view, "_winget_fpcalc_btn")
        finally:
            view.close()

    def test_unsupported_linux_disables_download_and_shows_native_command_bar(
        self, qapp, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from src.ui.views.dependency_doctor_view import DependencyDoctorView

        monkeypatch.setattr(sys, "platform", "linux")
        doctor = MagicMock(spec=DependencyDoctorService)
        doctor.is_verified_download_supported.return_value = False

        view = DependencyDoctorView(doctor)
        try:
            view.on_check_completed(
                {
                    DEP_KEY_FFMPEG: DependencyStatus(
                        name=DEP_KEY_FFMPEG, state=DependencyState.MISSING
                    ),
                    "ffprobe": DependencyStatus(
                        name="ffprobe", state=DependencyState.MISSING
                    ),
                    DEP_KEY_FPCALC: DependencyStatus(
                        name=DEP_KEY_FPCALC, state=DependencyState.MISSING
                    ),
                }
            )

            assert view._download_missing_btn.isEnabled() is False
            assert view._native_cmd_bar.isHidden() is False
            cmd_text = view._native_cmd_edit.text()
            assert any(pm in cmd_text for pm in ("apt", "dnf", "pacman"))
        finally:
            view.close()

    def test_unsupported_macos_disables_download_with_tooltip_and_shows_brew_command(
        self, qapp, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from src.ui.views.dependency_doctor_view import DependencyDoctorView

        monkeypatch.setattr(sys, "platform", "darwin")
        doctor = MagicMock(spec=DependencyDoctorService)
        doctor.is_verified_download_supported.return_value = False

        view = DependencyDoctorView(doctor)
        try:
            view.on_check_completed(
                {
                    DEP_KEY_FFMPEG: DependencyStatus(
                        name=DEP_KEY_FFMPEG, state=DependencyState.MISSING
                    ),
                    "ffprobe": DependencyStatus(
                        name="ffprobe", state=DependencyState.MISSING
                    ),
                    DEP_KEY_FPCALC: DependencyStatus(
                        name=DEP_KEY_FPCALC, state=DependencyState.MISSING
                    ),
                    DEP_KEY_WINGET: DependencyStatus(
                        name=DEP_KEY_WINGET, state=DependencyState.MISSING
                    ),
                }
            )

            assert view._download_missing_btn.isEnabled() is False
            assert "windows" in view._download_missing_btn.toolTip().lower()
            assert view._native_cmd_bar.isHidden() is False
            assert "brew install" in view._native_cmd_edit.text()
        finally:
            view.close()

    def test_doctor_messages_are_selectable_and_card_copy_button_copies_details(
        self, qapp
    ) -> None:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication

        from src.ui.views.dependency_doctor_view import DependencyDoctorView

        doctor = MagicMock(spec=DependencyDoctorService)
        doctor.is_verified_download_supported.return_value = True

        view = DependencyDoctorView(doctor)
        try:
            assert bool(
                view._status_label.textInteractionFlags()
                & Qt.TextInteractionFlag.TextSelectableByMouse
            )
            expected_path = Path("/usr/bin/ffmpeg")
            view.on_check_completed(
                {
                    DEP_KEY_FFMPEG: DependencyStatus(
                        name=DEP_KEY_FFMPEG,
                        state=DependencyState.BROKEN,
                        path=expected_path,
                        version=None,
                        details="Execution returned non-zero code 1: GLIBCXX_3.4.32 not found",
                    ),
                }
            )
            card = view.get_card(DEP_KEY_FFMPEG)
            assert card is not None
            for label in (card._path_label, card._version_label, card._details_label):
                assert bool(
                    label.textInteractionFlags()
                    & Qt.TextInteractionFlag.TextSelectableByMouse
                )

            card._copy_btn.click()
            clipboard = QApplication.clipboard()
            assert clipboard is not None
            copied = clipboard.text()
            assert "BROKEN" in copied
            assert str(expected_path) in copied
            assert "GLIBCXX_3.4.32 not found" in copied
        finally:
            view.close()
