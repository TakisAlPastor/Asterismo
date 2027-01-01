"""Unit tests for DependencyDoctorService health checks and verified archive extraction."""
from __future__ import annotations

import sys
import warnings
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from src.core.config.constants import (
    AUDFPRINT_INTEGRITY_MARKERS,
    AUDFPRINT_REQUIRED_FILES,
    BIN_NAME_FFMPEG,
    DEP_KEY_AUDFPRINT,
    DEP_KEY_FFMPEG,
    DEP_KEY_JS_RUNTIME,
    DEP_KEY_PYTHON,
    NUMPY_CORE_LEGACY_PREFIX,
    REQUIRED_PYTHON_PACKAGES,
)
from src.core.config.models import DependencyState
from src.core.database.candidate_repository import CandidateRepository
from src.core.database.connection import DatabaseManager
from src.core.fingerprinter.builder import (
    FingerprintBuilderService,
    ensure_audfprint_importable,
)
from src.core.matcher.local_matcher import LocalMatcherService
from src.core.process.binary_locator import BinaryLocator
from src.core.process.dependency_doctor import DependencyDoctorService
from src.core.process.runner import ProcessResult, SilentProcessRunner
from tests.helpers.archive_helpers import create_zip_archive, sha256_bytes


def _populate_valid_audfprint_dir(af_dir: Path) -> None:
    af_dir.mkdir(parents=True, exist_ok=True)
    for req_file in AUDFPRINT_REQUIRED_FILES:
        marker = AUDFPRINT_INTEGRITY_MARKERS.get(req_file)
        (af_dir / req_file).write_text(marker or "# valid", encoding="utf-8")


class TestDependencyDoctorService:
    """Test suite for DependencyDoctorService health checks and provisioning."""

    def test_check_python_packages_returns_ok_in_active_env(self) -> None:
        doctor = DependencyDoctorService(
            binary_locator=BinaryLocator(),
            process_runner=SilentProcessRunner(),
        )

        status = doctor.check_python_packages()

        assert status.name == DEP_KEY_PYTHON
        assert status.state == DependencyState.OK
        assert status.is_ok is True

    def test_check_python_packages_reports_missing_package(self) -> None:
        doctor = DependencyDoctorService(
            binary_locator=BinaryLocator(),
            process_runner=SilentProcessRunner(),
        )

        with patch("importlib.util.find_spec", return_value=None):
            status = doctor.check_python_packages()

        assert status.state == DependencyState.MISSING
        assert "Missing required python packages" in status.details

    def test_check_python_packages_excludes_scipy_and_passes_without_scipy(self) -> None:
        import importlib.util

        assert "scipy" not in REQUIRED_PYTHON_PACKAGES

        doctor = DependencyDoctorService(
            binary_locator=BinaryLocator(),
            process_runner=SilentProcessRunner(),
        )
        real_find_spec = importlib.util.find_spec

        def _find_spec_without_scipy(name: str, package: str | None = None):
            if name == "scipy" or name.startswith("scipy."):
                return None
            return real_find_spec(name, package)

        with patch("importlib.util.find_spec", side_effect=_find_spec_without_scipy):
            status = doctor.check_python_packages()

        assert status.name == DEP_KEY_PYTHON
        assert status.state == DependencyState.OK
        assert status.is_ok is True

    def test_check_audfprint_real_environment(self) -> None:
        doctor = DependencyDoctorService(
            binary_locator=BinaryLocator(),
            process_runner=SilentProcessRunner(),
        )

        status = doctor.check_audfprint()

        assert status.name == DEP_KEY_AUDFPRINT
        assert status.state == DependencyState.OK
        assert status.is_ok is True

    def test_check_binary_reports_missing_when_not_found(self) -> None:
        locator = BinaryLocator()
        doctor = DependencyDoctorService(
            binary_locator=locator,
            process_runner=SilentProcessRunner(),
        )

        with patch.object(locator, "locate", return_value=None):
            status = doctor.check_binary("custom_bin", "custom_bin.exe")

        assert status.state == DependencyState.MISSING

    def test_check_binary_reports_broken_when_runner_errors(self, tmp_path: Path) -> None:
        runner = SilentProcessRunner()
        locator = BinaryLocator()
        doctor = DependencyDoctorService(binary_locator=locator, process_runner=runner)
        dummy_exe = tmp_path / "dummy.exe"
        dummy_exe.write_text("executable", encoding="utf-8")

        with patch.object(locator, "locate", return_value=dummy_exe):
            with patch.object(
                runner,
                "run",
                return_value=ProcessResult(
                    returncode=1, stdout="", stderr="Crash", command=("cmd",)
                ),
            ):
                status = doctor.check_binary("custom_bin", "custom_bin.exe")

        assert status.state == DependencyState.BROKEN
        assert "Crash" in status.details

    def test_check_binary_ok_and_exception_paths(self, tmp_path: Path) -> None:
        runner = SilentProcessRunner()
        locator = BinaryLocator()
        doctor = DependencyDoctorService(binary_locator=locator, process_runner=runner)
        dummy_exe = tmp_path / "tool.exe"
        dummy_exe.write_text("exe", encoding="utf-8")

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

        with patch.object(locator, "locate", return_value=dummy_exe):
            with patch.object(runner, "run", side_effect=OSError("launch failed")):
                broken_status = doctor.check_binary("tool", "tool.exe")

        assert broken_status.state == DependencyState.BROKEN
        assert "launch failed" in broken_status.details

    def test_extract_verified_zip_succeeds_with_matching_sha256(self, tmp_path: Path) -> None:
        doctor = DependencyDoctorService(
            binary_locator=BinaryLocator(),
            process_runner=SilentProcessRunner(),
        )
        zip_bytes = create_zip_archive({"test_file.txt": b"Asterismo Payload"})
        zip_path = tmp_path / "test.zip"
        zip_path.write_bytes(zip_bytes)
        dest_dir = tmp_path / "extracted"

        extracted = doctor.extract_verified_zip(zip_path, sha256_bytes(zip_bytes), dest_dir)

        assert extracted is True
        assert (dest_dir / "test_file.txt").read_bytes() == b"Asterismo Payload"

    def test_extract_verified_zip_rejects_checksum_mismatch(self, tmp_path: Path) -> None:
        doctor = DependencyDoctorService(
            binary_locator=BinaryLocator(),
            process_runner=SilentProcessRunner(),
        )
        zip_path = tmp_path / "corrupted.zip"
        zip_path.write_bytes(create_zip_archive({"payload.bin": b"data"}))

        with pytest.raises(ValueError, match="SHA-256 checksum mismatch"):
            doctor.extract_verified_zip(zip_path, "bad_sha256_hash", tmp_path / "dest")

    def test_extract_verified_zip_rejects_zip_slip_traversal(self, tmp_path: Path) -> None:
        doctor = DependencyDoctorService(
            binary_locator=BinaryLocator(),
            process_runner=SilentProcessRunner(),
        )
        zip_bytes = create_zip_archive({"../../escape.txt": b"malicious payload"})
        zip_path = tmp_path / "malicious.zip"
        zip_path.write_bytes(zip_bytes)

        with pytest.raises(RuntimeError, match="Zip slip security violation"):
            doctor.extract_verified_zip(zip_path, sha256_bytes(zip_bytes), tmp_path / "dest")

    def test_provision_via_winget_raises_if_winget_missing(self) -> None:
        locator = BinaryLocator()
        doctor = DependencyDoctorService(
            binary_locator=locator,
            process_runner=SilentProcessRunner(),
        )

        with patch.object(locator, "locate", return_value=None):
            with pytest.raises(FileNotFoundError, match="Microsoft winget CLI is not available"):
                doctor.provision_via_winget("Dummy.Package")

    def test_provision_via_winget_invokes_silent_runner_with_proper_flags(self) -> None:
        runner = SilentProcessRunner()
        locator = BinaryLocator()
        doctor = DependencyDoctorService(binary_locator=locator, process_runner=runner)
        mock_winget = Path(r"C:\Users\User\AppData\Local\Microsoft\WindowsApps\winget.exe")

        with patch.object(locator, "locate", return_value=mock_winget):
            with patch.object(
                runner,
                "run",
                return_value=ProcessResult(
                    returncode=0, stdout="Success", stderr="", command=("winget",)
                ),
            ) as mock_run:
                result = doctor.provision_via_winget("Gyan.FFmpeg")

        assert result.is_success is True
        mock_run.assert_called_once()
        cmd = mock_run.call_args.args[0]
        assert cmd[0] == str(mock_winget)
        assert "Gyan.FFmpeg" in cmd
        assert "--silent" in cmd
        assert "--accept-source-agreements" in cmd

    @pytest.mark.parametrize(
        ("setup_mode", "expected_state"),
        [
            ("missing_dir", DependencyState.MISSING),
            ("empty_dir", DependencyState.MISSING),
            ("missing_markers", DependencyState.BROKEN),
        ],
    )
    def test_check_audfprint_detects_missing_or_corrupt_files(
        self, tmp_path: Path, setup_mode: str, expected_state: DependencyState
    ) -> None:
        af_dir = tmp_path / "audfprint"
        if setup_mode == "empty_dir":
            af_dir.mkdir()
        elif setup_mode == "missing_markers":
            af_dir.mkdir()
            for req_file in AUDFPRINT_REQUIRED_FILES:
                (af_dir / req_file).write_text("# empty stub", encoding="utf-8")

        doctor = DependencyDoctorService(
            binary_locator=BinaryLocator(),
            process_runner=SilentProcessRunner(),
            audfprint_dir=af_dir,
        )
        assert doctor.check_audfprint().state == expected_state

    @pytest.mark.parametrize(
        ("probe_effect", "expected_state", "expected_version", "expected_detail_tokens"),
        [
            (
                ProcessResult(returncode=0, stdout="20150406\n", stderr="", command=("python",)),
                DependencyState.OK,
                "20150406",
                (),
            ),
            (
                ProcessResult(
                    returncode=1, stdout="", stderr="ImportError: broken", command=("python",)
                ),
                DependencyState.BROKEN,
                None,
                ("1", "ImportError: broken"),
            ),
            (
                ProcessResult(returncode=2, stdout="usage error", stderr="", command=("python",)),
                DependencyState.BROKEN,
                None,
                ("2", "usage error"),
            ),
            (
                ProcessResult(returncode=3, stdout="", stderr="", command=("python",)),
                DependencyState.BROKEN,
                None,
                ("3",),
            ),
            (
                RuntimeError("probe crashed"),
                DependencyState.BROKEN,
                None,
                ("probe crashed",),
            ),
        ],
        ids=["ok", "stderr_error", "stdout_fallback", "empty_error", "exception"],
    )
    def test_check_audfprint_probe_outcomes(
        self,
        tmp_path: Path,
        probe_effect: ProcessResult | Exception,
        expected_state: DependencyState,
        expected_version: str | None,
        expected_detail_tokens: tuple[str, ...],
    ) -> None:
        af_dir = tmp_path / "audfprint"
        _populate_valid_audfprint_dir(af_dir)
        runner = SilentProcessRunner()
        doctor = DependencyDoctorService(
            binary_locator=BinaryLocator(),
            process_runner=runner,
            audfprint_dir=af_dir,
        )

        patch_kwargs = (
            {"side_effect": probe_effect}
            if isinstance(probe_effect, Exception)
            else {"return_value": probe_effect}
        )
        with patch.object(runner, "run", **patch_kwargs) as mock_run:
            status = doctor.check_audfprint()

        mock_run.assert_called_once()
        assert status.state == expected_state
        if expected_version is not None:
            assert status.version == expected_version
        assert status.details.strip() != ""
        for token in expected_detail_tokens:
            assert token in status.details

    def test_check_audfprint_frozen_meipass_resolution_and_probe_dispatch(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Verify frozen DependencyDoctorService resolves _MEIPASS audfprint dir and uses worker flag."""
        runner = SilentProcessRunner()
        locator = BinaryLocator()

        meipass = tmp_path / "meipass"
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)

        missing_doctor = DependencyDoctorService(binary_locator=locator, process_runner=runner)
        expected_af_dir = (meipass / "src" / "core" / "fingerprinter" / "audfprint").resolve()
        assert missing_doctor.audfprint_dir == expected_af_dir
        assert missing_doctor.check_audfprint().state == DependencyState.MISSING

        _populate_valid_audfprint_dir(expected_af_dir)
        with patch.object(
            runner,
            "run",
            return_value=ProcessResult(
                returncode=0, stdout="20150406\n", stderr="", command=("exe",)
            ),
        ) as mock_run:
            status = missing_doctor.check_audfprint()

        assert status.state == DependencyState.OK
        assert mock_run.call_args.args[0] == [sys.executable, "--audfprint-worker", "--version"]

    @pytest.mark.parametrize(
        ("filters_stdout", "ffmpeg_version", "expected_detail_token"),
        [
            (" ... rubberband        A->A      Apply time-stretching\n", "ffmpeg version 9.1", "rubberband supported"),
            (" ... atempo            A->A      Adjust audio tempo\n", "ffmpeg version 7.1", "fallback"),
        ],
        ids=["with_rubberband", "without_rubberband"],
    )
    def test_check_binary_ffmpeg_reports_rubberband_or_fallback_as_ok(
        self,
        tmp_path: Path,
        filters_stdout: str,
        ffmpeg_version: str,
        expected_detail_token: str,
    ) -> None:
        runner = SilentProcessRunner()
        locator = BinaryLocator()
        doctor = DependencyDoctorService(binary_locator=locator, process_runner=runner)
        dummy_ffmpeg = tmp_path / "ffmpeg"
        dummy_ffmpeg.write_text("#!/bin/sh\n", encoding="utf-8")

        def _fake_run(cmd: list[str], timeout: float | None = None) -> ProcessResult:
            stdout = filters_stdout if "-filters" in cmd else f"{ffmpeg_version}\n"
            return ProcessResult(returncode=0, stdout=stdout, stderr="", command=tuple(cmd))

        with patch.object(locator, "locate", return_value=dummy_ffmpeg):
            with patch.object(runner, "run", side_effect=_fake_run):
                status = doctor.check_binary(DEP_KEY_FFMPEG, BIN_NAME_FFMPEG, "-version")

        assert status.state == DependencyState.OK
        assert status.version == ffmpeg_version
        assert expected_detail_token in status.details.lower()

    def test_pklz_load_paths_emit_zero_numpy_core_deprecation_warnings(
        self, memory_db: DatabaseManager, tmp_path: Path
    ) -> None:
        """Verify inspect_pklz and match_hashes_against_database load .pklz without numpy.core warnings."""
        ensure_audfprint_importable()
        import hash_table  # type: ignore[import-not-found]

        pklz_path = tmp_path / "compat_test.pklz"
        ht = hash_table.HashTable(hashbits=8, depth=8)
        sample_pairs = [(10 + i * 3, 20 + i * 7) for i in range(6)]
        ht.store("Compat Track", sample_pairs)
        ht.save(str(pklz_path))

        builder = FingerprintBuilderService(runner=SilentProcessRunner(), locator=BinaryLocator())
        local_matcher = LocalMatcherService(candidate_repo=CandidateRepository(memory_db))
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
            w
            for w in recorded
            if issubclass(w.category, DeprecationWarning)
            and NUMPY_CORE_LEGACY_PREFIX in str(w.message)
        ]
        assert numpy_core_warnings == []
        assert stats.track_count == 1
        assert stats.total_hashes == 6
        assert len(matches) == 1
        assert matches[0].matched_track == "Compat Track"

    def test_check_js_runtime_returns_ok_for_compatible_path_fallback_past_broken_local_deno(
        self, tmp_path: Path
    ) -> None:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        local_deno = bin_dir / "deno"
        local_deno.write_text("broken", encoding="utf-8")
        path_node = tmp_path / "usr_bin" / "node"
        path_node.parent.mkdir()
        path_node.write_text("node", encoding="utf-8")

        locator = BinaryLocator(bin_dir=bin_dir)
        runner = SilentProcessRunner()
        doctor = DependencyDoctorService(binary_locator=locator, process_runner=runner)

        def fake_locate_all(name: str) -> list[Path]:
            if name == "deno":
                return [local_deno]
            if name == "node":
                return [path_node]
            return []

        def fake_run(cmd: list[str], timeout: float | None = None) -> ProcessResult:
            if cmd[0] == str(local_deno):
                return ProcessResult(returncode=1, stdout="", stderr="segfault", command=tuple(cmd))
            return ProcessResult(returncode=0, stdout="v22.14.0\n", stderr="", command=tuple(cmd))

        with patch.object(locator, "locate_all", side_effect=fake_locate_all):
            with patch.object(runner, "run", side_effect=fake_run):
                status = doctor.check_js_runtime()

        assert status.name == DEP_KEY_JS_RUNTIME
        assert status.state == DependencyState.OK
        assert status.path == path_node
        assert "Node.js" in status.version
        assert "22.14.0" in status.version

    def test_check_js_runtime_returns_missing_with_outdated_details(
        self, tmp_path: Path
    ) -> None:
        old_node = tmp_path / "node"
        old_node.write_text("node", encoding="utf-8")
        locator = BinaryLocator(bin_dir=tmp_path / "bin")
        runner = SilentProcessRunner()
        doctor = DependencyDoctorService(binary_locator=locator, process_runner=runner)

        def fake_locate_all(name: str) -> list[Path]:
            return [old_node] if name == "node" else []

        def fake_run(cmd: list[str], timeout: float | None = None) -> ProcessResult:
            return ProcessResult(returncode=0, stdout="v20.11.0\n", stderr="", command=tuple(cmd))

        with patch.object(locator, "locate_all", side_effect=fake_locate_all):
            with patch.object(runner, "run", side_effect=fake_run):
                status = doctor.check_js_runtime()

        assert status.name == DEP_KEY_JS_RUNTIME
        assert status.state == DependencyState.MISSING
        assert status.path is None
        assert "20.11.0" in status.details

    def test_check_js_runtime_returns_missing_when_no_runtime_found(
        self, tmp_path: Path
    ) -> None:
        locator = BinaryLocator(bin_dir=tmp_path / "bin")
        runner = SilentProcessRunner()
        doctor = DependencyDoctorService(binary_locator=locator, process_runner=runner)

        with patch.object(locator, "locate_all", return_value=[]):
            status = doctor.check_js_runtime()

        assert status.name == DEP_KEY_JS_RUNTIME
        assert status.state == DependencyState.MISSING
        assert status.path is None

    def test_check_js_runtime_returns_broken_when_local_deno_fails_without_fallback(
        self, tmp_path: Path
    ) -> None:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        local_deno = bin_dir / "deno"
        local_deno.write_text("broken", encoding="utf-8")

        locator = BinaryLocator(bin_dir=bin_dir)
        runner = SilentProcessRunner()
        doctor = DependencyDoctorService(binary_locator=locator, process_runner=runner)

        def fake_locate_all(name: str) -> list[Path]:
            return [local_deno] if name == "deno" else []

        def fake_run(cmd: list[str], timeout: float | None = None) -> ProcessResult:
            return ProcessResult(returncode=127, stdout="", stderr="GLIBC_2.39 not found", command=tuple(cmd))

        with patch.object(locator, "locate_all", side_effect=fake_locate_all):
            with patch.object(runner, "run", side_effect=fake_run):
                status = doctor.check_js_runtime()

        assert status.name == DEP_KEY_JS_RUNTIME
        assert status.state == DependencyState.BROKEN
        assert "127" in status.details

    def test_check_all_includes_js_runtime(self, tmp_path: Path) -> None:
        locator = BinaryLocator(bin_dir=tmp_path / "bin")
        runner = SilentProcessRunner()
        doctor = DependencyDoctorService(
            binary_locator=locator,
            process_runner=runner,
            audfprint_dir=tmp_path / "missing_af",
        )

        with patch.object(locator, "locate", return_value=None):
            with patch.object(locator, "locate_all", return_value=[]):
                results = doctor.check_all()

        assert DEP_KEY_JS_RUNTIME in results
        assert results[DEP_KEY_JS_RUNTIME].name == DEP_KEY_JS_RUNTIME
        assert results[DEP_KEY_JS_RUNTIME].state == DependencyState.MISSING
