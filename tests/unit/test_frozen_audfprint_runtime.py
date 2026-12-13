"""Unit tests for frozen-safe audfprint runtime resolution, commands, and headless worker."""
from __future__ import annotations

import io
import os
import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src.core.config import AUDFPRINT_WORKER_FLAG
from src.core.fingerprinter.audfprint_runtime import (
    build_audfprint_command,
    ensure_audfprint_importable,
    resolve_audfprint_dir,
    run_audfprint_worker,
)


class _BrokenStream:
    """Stream double whose reconfigure() and flush() raise configured errors."""

    def __init__(self, exc: Exception) -> None:
        self._exc = exc
        self.written: list[str] = []

    def reconfigure(self, **kwargs: object) -> None:
        raise self._exc

    def write(self, data: str) -> int:
        self.written.append(data)
        return len(data)

    def flush(self) -> None:
        raise self._exc


def test_resolve_audfprint_dir_source_vs_frozen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify resolve_audfprint_dir uses repo source dir when unfrozen and _MEIPASS when frozen."""
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    source_dir = resolve_audfprint_dir()
    assert source_dir.is_dir()
    assert (source_dir / "audfprint.py").is_file()

    meipass = tmp_path / "meipass_bundle"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)
    expected_frozen = (meipass / "src" / "core" / "fingerprinter" / "audfprint").resolve()
    assert resolve_audfprint_dir() == expected_frozen


def test_build_audfprint_command_dev_vs_frozen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify dev mode launches audfprint.py (with optional -u) and frozen mode uses worker flag."""
    custom_dir = tmp_path / "af_dir"

    monkeypatch.setattr(sys, "frozen", False, raising=False)
    dev_cmd = build_audfprint_command(["--version"], audfprint_dir=custom_dir)
    assert dev_cmd == [sys.executable, str(custom_dir / "audfprint.py"), "--version"]

    dev_unbuf = build_audfprint_command(
        ["new", "--dbase", "x.pklz"], audfprint_dir=custom_dir, unbuffered=True
    )
    assert dev_unbuf == [
        sys.executable,
        "-u",
        str(custom_dir / "audfprint.py"),
        "new",
        "--dbase",
        "x.pklz",
    ]

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    frozen_cmd = build_audfprint_command(
        ["new", "--dbase", "x.pklz"], audfprint_dir=custom_dir, unbuffered=True
    )
    assert frozen_cmd == [
        sys.executable,
        AUDFPRINT_WORKER_FLAG,
        "new",
        "--dbase",
        "x.pklz",
    ]
    assert "-u" not in frozen_cmd
    assert not any("audfprint.py" in part for part in frozen_cmd)


def test_run_audfprint_worker_version_succeeds(capsys: pytest.CaptureFixture[str]) -> None:
    """Verify run_audfprint_worker executes vendored audfprint --version and returns 0."""
    exit_code = run_audfprint_worker(["--version"])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.out.strip() != ""


@pytest.mark.parametrize(
    ("exit_payload", "expected_code"),
    [
        (0, 0),
        (None, 0),
        (2, 2),
        ("bad invocation", 1),
    ],
)
def test_run_audfprint_worker_handles_system_exit_variants(
    monkeypatch: pytest.MonkeyPatch,
    exit_payload: object,
    expected_code: int,
) -> None:
    """Verify SystemExit codes (0, None, int, str) map cleanly to integer exit codes."""
    fake_mod = types.ModuleType("audfprint")
    fake_mod.main = MagicMock(side_effect=SystemExit(exit_payload))  # type: ignore[attr-defined]
    stderr_buf = io.StringIO()

    monkeypatch.setitem(sys.modules, "audfprint", fake_mod)
    monkeypatch.setattr(sys, "stderr", stderr_buf)

    code = run_audfprint_worker(["--version"])
    assert code == expected_code
    fake_mod.main.assert_called_once_with(["audfprint.py", "--version"])
    if isinstance(exit_payload, str):
        assert exit_payload in stderr_buf.getvalue()


def test_run_audfprint_worker_handles_unhandled_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify unexpected exceptions write diagnostics to stderr and return 1."""
    fake_mod = types.ModuleType("audfprint")
    fake_mod.main = MagicMock(side_effect=RuntimeError("boom in worker"))  # type: ignore[attr-defined]
    stderr_buf = io.StringIO()

    monkeypatch.setitem(sys.modules, "audfprint", fake_mod)
    monkeypatch.setattr(sys, "stderr", stderr_buf)

    code = run_audfprint_worker(["new"])
    assert code == 1
    assert "boom in worker" in stderr_buf.getvalue()


@pytest.mark.parametrize(
    "stream_exc",
    [OSError("broken pipe"), ValueError("closed"), AttributeError("no reconfigure")],
)
def test_run_audfprint_worker_guards_reconfigure_and_flush_errors(
    monkeypatch: pytest.MonkeyPatch,
    stream_exc: Exception,
) -> None:
    """Verify reconfigure() and flush() failures or None streams never crash the worker."""
    fake_mod = types.ModuleType("audfprint")
    fake_mod.main = MagicMock(return_value=None)  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "audfprint", fake_mod)
    monkeypatch.setattr(sys, "stdout", _BrokenStream(stream_exc))
    monkeypatch.setattr(sys, "stderr", _BrokenStream(stream_exc))

    assert run_audfprint_worker(["--version"]) == 0

    # Also test sys.stdout is None and sys.stderr is None
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    assert run_audfprint_worker(["--version"]) == 0


def test_run_audfprint_worker_imports_audfprint_before_reconfigure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify audfprint is imported before reconfigure(line_buffering=True) is applied."""
    events: list[str] = []

    class _RecordingStream(io.StringIO):
        def reconfigure(self, **kwargs: object) -> None:
            events.append(f"reconfigure:{kwargs.get('line_buffering')}")

    fake_mod = types.ModuleType("audfprint")
    fake_mod.main = MagicMock(side_effect=lambda argv: events.append("main"))  # type: ignore[attr-defined]

    monkeypatch.delitem(sys.modules, "audfprint", raising=False)
    monkeypatch.setattr(sys, "stdout", _RecordingStream())
    monkeypatch.setattr(sys, "stderr", _RecordingStream())

    real_import = __import__

    def _tracking_import(name: str, *args: object, **kwargs: object):
        if name == "audfprint":
            events.append("import_audfprint")
            sys.modules["audfprint"] = fake_mod
            return fake_mod
        return real_import(name, *args, **kwargs)

    with patch("builtins.__import__", side_effect=_tracking_import):
        code = run_audfprint_worker(["--version"])

    assert code == 0
    assert events.index("import_audfprint") < events.index("reconfigure:True")
    assert events.index("reconfigure:True") < events.index("main")


def test_main_subprocess_early_worker_gate_skips_pyside6(tmp_path: Path) -> None:
    """Verify executing src/main.py with --audfprint-worker exits 0 without importing PySide6."""
    repo_root = Path(__file__).resolve().parent.parent.parent
    poison_dir = tmp_path / "poison_qt"
    poison_dir.mkdir()
    (poison_dir / "PySide6.py").write_text(
        'raise RuntimeError("PySide6 MUST NOT be imported in --audfprint-worker mode")\n',
        encoding="utf-8",
    )

    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    parts = [str(poison_dir), str(repo_root)]
    if existing_pp:
        parts.append(existing_pp)
    env["PYTHONPATH"] = os.pathsep.join(parts)

    completed = subprocess.run(
        [sys.executable, str(repo_root / "src" / "main.py"), AUDFPRINT_WORKER_FLAG, "--version"],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert completed.returncode == 0, f"stderr={completed.stderr!r}, stdout={completed.stdout!r}"
    assert completed.stdout.strip() != ""
    assert "PySide6 MUST NOT be imported" not in completed.stderr
