"""Behavioral tests for asterismo.spec datas/binaries collection across platforms."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest


def _execute_spec_with_stubs(spec_root: Path) -> dict[str, Any]:
    """Execute asterismo.spec with stub Analysis/PYZ/EXE/COLLECT globals against spec_root."""
    spec_path = Path("asterismo.spec").resolve()
    source = spec_path.read_text(encoding="utf-8")
    captured: dict[str, Any] = {}

    def _stub_analysis(scripts: list[str], **kwargs: Any) -> SimpleNamespace:
        captured["scripts"] = scripts
        captured["analysis_kwargs"] = kwargs
        return SimpleNamespace(
            pure=[],
            zipped_data=[],
            scripts=scripts,
            binaries=kwargs.get("binaries", []),
            zipfiles=[],
            datas=kwargs.get("datas", []),
        )

    def _stub_pyz(*args: Any, **kwargs: Any) -> SimpleNamespace:
        captured["pyz"] = (args, kwargs)
        return SimpleNamespace()

    def _stub_exe(*args: Any, **kwargs: Any) -> SimpleNamespace:
        captured["exe"] = (args, kwargs)
        return SimpleNamespace()

    def _stub_collect(*args: Any, **kwargs: Any) -> SimpleNamespace:
        captured["collect"] = (args, kwargs)
        return SimpleNamespace()

    exec_globals: dict[str, Any] = {
        "__name__": "__spec_test__",
        "SPECPATH": str(spec_root),
        "Analysis": _stub_analysis,
        "PYZ": _stub_pyz,
        "EXE": _stub_exe,
        "COLLECT": _stub_collect,
    }
    exec(compile(source, str(spec_path), "exec"), exec_globals)
    return captured


def _populate_spec_fixture(tmp_path: Path) -> Path:
    """Create a synthetic project layout with audfprint/*.py, __pycache__, and mixed bin/ files."""
    af_dir = tmp_path / "src" / "core" / "fingerprinter" / "audfprint"
    af_dir.mkdir(parents=True)
    (af_dir / "audfprint.py").write_text("# audfprint\n", encoding="utf-8")
    (af_dir / "hash_table.py").write_text("# hash_table\n", encoding="utf-8")
    pycache = af_dir / "__pycache__"
    pycache.mkdir()
    (pycache / "audfprint.cpython-312.pyc").write_bytes(b"PYC")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    win_fpcalc = bin_dir / "fpcalc.exe"
    win_fpcalc.write_bytes(b"MZ")
    win_fpcalc.chmod(0o755)
    win_deno = bin_dir / "deno.exe"
    win_deno.write_bytes(b"MZ")
    win_deno.chmod(0o755)
    posix_ffmpeg = bin_dir / "ffmpeg"
    posix_ffmpeg.write_text("#!/bin/sh\n", encoding="utf-8")
    posix_ffmpeg.chmod(0o755)
    posix_deno = bin_dir / "deno"
    posix_deno.write_text("#!/bin/sh\n", encoding="utf-8")
    posix_deno.chmod(0o755)

    packaging_dir = tmp_path / "packaging"
    packaging_dir.mkdir(parents=True, exist_ok=True)
    (packaging_dir / "binaries.json").write_text(
        '{"schema_version": 1, "platforms": {}}\n',
        encoding="utf-8",
    )
    (packaging_dir / "THIRD_PARTY_LICENSES.txt").write_text(
        "Third-party notices\n",
        encoding="utf-8",
    )
    return tmp_path


@pytest.mark.parametrize("target_platform", ["win32", "linux", "darwin"])
def test_spec_excludes_binaries_and_licenses_while_bundling_audfprint_and_manifest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    target_platform: str,
) -> None:
    """Lean releases omit local binaries, .pyc files, and licenses while bundling audfprint and manifest."""
    spec_root = _populate_spec_fixture(tmp_path)
    monkeypatch.setattr(sys, "platform", target_platform)

    captured = _execute_spec_with_stubs(spec_root)
    datas: list[tuple[str, str]] = captured["analysis_kwargs"]["datas"]
    binaries: list[tuple[str, str]] = captured["analysis_kwargs"]["binaries"]
    hidden_imports: list[str] = captured["analysis_kwargs"]["hiddenimports"]

    af_datas = [
        (Path(src).name, dest)
        for src, dest in datas
        if dest == "src/core/fingerprinter/audfprint"
    ]
    assert ("audfprint.py", "src/core/fingerprinter/audfprint") in af_datas
    assert ("hash_table.py", "src/core/fingerprinter/audfprint") in af_datas
    assert not any("__pycache__" in src or src.endswith(".pyc") for src, _ in datas)
    assert binaries == []
    assert len(hidden_imports) == len(set(hidden_imports))
    assert "scipy.fft" in hidden_imports
    assert "yt_dlp_ejs" in hidden_imports
    assert "yt_dlp_ejs.yt.solver" in hidden_imports
    assert "src.core.process.js_runtime" in hidden_imports
    ejs_datas = [
        (Path(src).name, dest)
        for src, dest in datas
        if src.endswith(".js") and dest.startswith("yt_dlp_ejs")
    ]
    assert ejs_datas, "Expected yt_dlp_ejs solver .js assets to be collected into datas"
    assert (str(spec_root / "packaging" / "binaries.json"), "packaging") in datas
    assert not any("THIRD_PARTY_LICENSES.txt" in src for src, _ in datas)
    assert not any("THIRD_PARTY_LICENSES.txt" in src for src, _ in binaries)
    assert captured["exe"][1]["upx"] is False
    assert captured["collect"][1]["upx"] is False
