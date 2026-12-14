"""Unit tests verifying PyInstaller spec AST invariants and cross-platform datas/binaries collection."""
from __future__ import annotations

import ast
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest


def _parse_spec_tree() -> tuple[Path, ast.Module]:
    """Load and parse asterismo.spec into an AST module."""
    spec_path = Path("asterismo.spec").resolve()
    assert spec_path.is_file(), "asterismo.spec file must exist in project root."
    content = spec_path.read_text(encoding="utf-8")
    tree = ast.parse(content, filename=str(spec_path))
    return spec_path, tree


def _find_calls_by_name(tree: ast.AST, func_name: str) -> list[ast.Call]:
    """Return all AST Call nodes invoking the given bare function name."""
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == func_name
    ]


def _extract_string_list(node: ast.AST) -> list[str]:
    """Extract all string literal elements from an AST List or Tuple node."""
    assert isinstance(node, (ast.List, ast.Tuple)), f"Expected list/tuple AST node, got {type(node).__name__}"
    items: list[str] = []
    for elt in node.elts:
        assert isinstance(elt, ast.Constant) and isinstance(elt.value, str), (
            f"Expected string literal element, got {ast.dump(elt)}"
        )
        items.append(elt.value)
    return items


def _get_keyword_value(call: ast.Call, keyword_name: str) -> ast.AST | None:
    """Return the AST value node for a named keyword argument on a Call node."""
    for kw in call.keywords:
        if kw.arg == keyword_name:
            return kw.value
    return None


def _collect_string_constants(node: ast.AST) -> list[str]:
    """Collect all string literal constants within an AST subtree in source order."""
    return [
        child.value
        for child in ast.walk(node)
        if isinstance(child, ast.Constant) and isinstance(child.value, str)
    ]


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


def test_asterismo_spec_syntax_and_structure() -> None:
    """Verify asterismo.spec parses cleanly and defines valid Analysis/PYZ/EXE/COLLECT targets."""
    _, tree = _parse_spec_tree()

    main_py = Path("src/main.py").resolve()
    assert main_py.is_file(), "src/main.py entry point must exist."

    analysis_calls = _find_calls_by_name(tree, "Analysis")
    assert len(analysis_calls) == 1, "asterismo.spec must define exactly one Analysis() call."
    analysis_call = analysis_calls[0]
    assert len(analysis_call.args) >= 1, "Analysis() must receive entry scripts list."
    scripts_arg = analysis_call.args[0]
    assert isinstance(scripts_arg, ast.List) and len(scripts_arg.elts) == 1
    entry_tokens = _collect_string_constants(scripts_arg.elts[0])
    assert "src" in entry_tokens and "main.py" in entry_tokens, (
        f"Analysis() entry script must resolve to src/main.py, got tokens: {entry_tokens}"
    )

    assert len(_find_calls_by_name(tree, "PYZ")) == 1
    assert len(_find_calls_by_name(tree, "COLLECT")) == 1

    exe_calls = _find_calls_by_name(tree, "EXE")
    assert len(exe_calls) == 1
    exe_call = exe_calls[0]

    console_node = _get_keyword_value(exe_call, "console")
    assert isinstance(console_node, ast.Constant) and console_node.value is False

    name_node = _get_keyword_value(exe_call, "name")
    assert isinstance(name_node, ast.Constant) and name_node.value == "Asterismo"


def test_asterismo_spec_hidden_imports_and_excludes() -> None:
    """Verify hidden_imports include all required runtime/internal modules and scipy is not excluded."""
    _, tree = _parse_spec_tree()

    hidden_imports: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "hidden_imports":
                    hidden_imports = _extract_string_list(node.value)

    assert len(hidden_imports) > 0
    assert len(hidden_imports) == len(set(hidden_imports)), (
        "hidden_imports in asterismo.spec must not contain duplicate entries."
    )

    required_third_party = (
        "PySide6",
        "numpy",
        "numpy._core",
        "numpy._core.multiarray",
        "scipy",
        "scipy.signal",
        "scipy.io.wavfile",
        "joblib",
        "docopt",
        "psutil",
        "httpx",
        "shazamio",
        "yt_dlp",
        "yt_dlp.networking.impersonate",
        "curl_cffi",
        "sqlite3",
    )
    for mod in required_third_party:
        assert mod in hidden_imports, f"Required runtime module '{mod}' missing from hidden_imports."

    required_internal = (
        "src.core.fingerprinter.audfprint_runtime",
        "src.core.harvester.url_utils",
        "src.core.harvester.ytdlp_adapter",
        "src.ui.components.log_console",
        "src.ui.workers.lifecycle",
    )
    for mod in required_internal:
        assert mod in hidden_imports, f"Internal module '{mod}' missing from hidden_imports."

    # Ensure all internal Asterismo modules resolve to real files or packages
    internal_modules = [m for m in hidden_imports if m.startswith("src.")]

    for mod in internal_modules:
        rel_path = Path(*mod.split(".")).with_suffix(".py")
        pkg_init = Path(*mod.split(".")) / "__init__.py"
        assert (
            rel_path.is_file() or pkg_init.is_file()
        ), f"Hidden import {mod} does not resolve to an existing file ({rel_path})."

    # Verify excludes list in Analysis()
    analysis_call = _find_calls_by_name(tree, "Analysis")[0]
    excludes_node = _get_keyword_value(analysis_call, "excludes")
    assert excludes_node is not None, "Analysis() must define an excludes list."
    excludes = set(_extract_string_list(excludes_node))

    assert "pytest" in excludes, "Test runner 'pytest' should remain excluded from packaged builds."
    assert "scipy" not in excludes, "'scipy' must NOT be excluded from packaged builds."
    for mod in ("PySide6", "numpy", "scipy", "joblib", "docopt", "psutil", "httpx", "shazamio", "yt_dlp", "curl_cffi", "sqlite3"):
        assert mod not in excludes, f"Core runtime module '{mod}' must not be excluded."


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

    # Windows binaries (mixed case)
    win_fpcalc = bin_dir / "fpcalc.exe"
    win_fpcalc.write_bytes(b"MZ")
    win_fpcalc.chmod(0o755)
    win_dll = bin_dir / "AVCODEC.DLL"
    win_dll.write_bytes(b"MZ")
    win_bat = bin_dir / "helper.BAT"
    win_bat.write_text("@echo off\n", encoding="utf-8")
    win_bat.chmod(0o755)

    # POSIX executable & non-executable & dotfile & shared libraries
    posix_ffmpeg = bin_dir / "ffmpeg"
    posix_ffmpeg.write_text("#!/bin/sh\n", encoding="utf-8")
    posix_ffmpeg.chmod(0o755)

    posix_readme = bin_dir / "README.txt"
    posix_readme.write_text("docs\n", encoding="utf-8")
    posix_readme.chmod(0o644)

    dotfile = bin_dir / ".hidden_exec"
    dotfile.write_text("#!/bin/sh\n", encoding="utf-8")
    dotfile.chmod(0o755)

    versioned_so = bin_dir / "libfoo.so.1.2"
    versioned_so.write_bytes(b"\x7fELF")
    versioned_so.chmod(0o644)

    dylib = bin_dir / "libbar.dylib"
    dylib.write_bytes(b"\xcf\xfa\xed\xfe")
    dylib.chmod(0o644)

    return tmp_path


def test_asterismo_spec_execution_win32_bundles_audfprint_and_windows_binaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify stub-executed asterismo.spec on win32 bundles audfprint *.py without __pycache__ and .exe/.dll."""
    spec_root = _populate_spec_fixture(tmp_path)
    monkeypatch.setattr(sys, "platform", "win32")

    captured = _execute_spec_with_stubs(spec_root)
    datas: list[tuple[str, str]] = captured["analysis_kwargs"]["datas"]
    binaries: list[tuple[str, str]] = captured["analysis_kwargs"]["binaries"]

    # Vendored audfprint *.py files bundled without __pycache__ / .pyc
    af_datas = [(Path(src).name, dest) for src, dest in datas if dest == "src/core/fingerprinter/audfprint"]
    assert ("audfprint.py", "src/core/fingerprinter/audfprint") in af_datas
    assert ("hash_table.py", "src/core/fingerprinter/audfprint") in af_datas
    assert not any("__pycache__" in src or src.endswith(".pyc") for src, _ in datas)

    # Windows binaries: case-insensitive .exe and .dll only
    bin_names = {Path(src).name for src, dest in binaries if dest == "bin"}
    assert bin_names == {"fpcalc.exe", "AVCODEC.DLL"}


_POSIX_FIXTURE_EXECUTABLES: frozenset[str] = frozenset({
    "ffmpeg",
    "fpcalc.exe",
    "helper.BAT",
    ".hidden_exec",
})


def test_asterismo_spec_execution_posix_bundles_audfprint_and_posix_binaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify stub-executed asterismo.spec on POSIX excludes Windows files/dotfiles and collects executables + .so*/.dylib."""
    is_windows_host = sys.platform == "win32"
    spec_root = _populate_spec_fixture(tmp_path)
    monkeypatch.setattr(sys, "platform", "linux")

    if is_windows_host:
        real_access = os.access

        def _fake_access(path: str | bytes | os.PathLike[str], mode: int) -> bool:
            if mode == os.X_OK:
                return Path(os.fsdecode(path)).name in _POSIX_FIXTURE_EXECUTABLES
            return real_access(path, mode)

        monkeypatch.setattr(os, "access", _fake_access)

    captured = _execute_spec_with_stubs(spec_root)
    datas: list[tuple[str, str]] = captured["analysis_kwargs"]["datas"]
    binaries: list[tuple[str, str]] = captured["analysis_kwargs"]["binaries"]

    # Vendored audfprint *.py files bundled without __pycache__ / .pyc
    af_datas = [(Path(src).name, dest) for src, dest in datas if dest == "src/core/fingerprinter/audfprint"]
    assert ("audfprint.py", "src/core/fingerprinter/audfprint") in af_datas
    assert ("hash_table.py", "src/core/fingerprinter/audfprint") in af_datas
    assert not any("__pycache__" in src or src.endswith(".pyc") for src, _ in datas)

    # POSIX binaries: executable ffmpeg + libfoo.so.1.2 + libbar.dylib; no .exe/.DLL/.BAT/dotfiles/README
    bin_names = {Path(src).name for src, dest in binaries if dest == "bin"}
    assert bin_names == {"ffmpeg", "libfoo.so.1.2", "libbar.dylib"}


def test_asterismo_spec_disables_upx_and_bundles_third_party_licenses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify upx=False on EXE and COLLECT, and THIRD_PARTY_LICENSES.txt enters datas targeting '.'."""
    _, tree = _parse_spec_tree()

    exe_call = _find_calls_by_name(tree, "EXE")[0]
    exe_upx = _get_keyword_value(exe_call, "upx")
    assert isinstance(exe_upx, ast.Constant) and exe_upx.value is False, "EXE must set upx=False"

    collect_call = _find_calls_by_name(tree, "COLLECT")[0]
    collect_upx = _get_keyword_value(collect_call, "upx")
    assert isinstance(collect_upx, ast.Constant) and collect_upx.value is False, (
        "COLLECT must set upx=False"
    )

    spec_root = _populate_spec_fixture(tmp_path)
    licenses_file = spec_root / "packaging" / "THIRD_PARTY_LICENSES.txt"
    licenses_file.parent.mkdir(parents=True, exist_ok=True)
    licenses_file.write_text("Third-party notices\n", encoding="utf-8")
    monkeypatch.setattr(sys, "platform", "linux")

    captured = _execute_spec_with_stubs(spec_root)
    datas: list[tuple[str, str]] = captured["analysis_kwargs"]["datas"]
    binaries: list[tuple[str, str]] = captured["analysis_kwargs"]["binaries"]

    assert (str(licenses_file), ".") in datas
    assert not any("THIRD_PARTY_LICENSES.txt" in src for src, _ in binaries)
