"""Unit tests verifying PyInstaller spec file AST structure, entry points, and baseline invariants."""
from __future__ import annotations

import ast
from pathlib import Path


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


def test_asterismo_spec_syntax_and_structure() -> None:
    """Verify asterismo.spec parses cleanly and defines valid Analysis/PYZ/EXE/COLLECT targets."""
    _, tree = _parse_spec_tree()

    # Entry point verification via Analysis(...) AST node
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

    # Verify PYZ, EXE, and COLLECT targets exist as AST calls
    assert len(_find_calls_by_name(tree, "PYZ")) == 1
    assert len(_find_calls_by_name(tree, "COLLECT")) == 1

    exe_calls = _find_calls_by_name(tree, "EXE")
    assert len(exe_calls) == 1
    exe_call = exe_calls[0]

    console_node = _get_keyword_value(exe_call, "console")
    assert isinstance(console_node, ast.Constant) and console_node.value is False

    name_node = _get_keyword_value(exe_call, "name")
    assert isinstance(name_node, ast.Constant) and name_node.value == "Asterismo"


def test_asterismo_spec_hidden_imports_and_baseline_excludes() -> None:
    """Verify hidden_imports are deduplicated/resolvable and baseline runtime packages are not excluded.

    Note: Assertions for `scipy` inclusion and vendored `audfprint` data bundling
    are intentionally deferred to `fix-crossplatform-packaging-and-lifecycle`.
    """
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

    baseline_runtime_modules = ("PySide6", "numpy", "httpx", "shazamio", "sqlite3")
    for mod in baseline_runtime_modules:
        assert mod in hidden_imports, f"Baseline runtime module '{mod}' missing from hidden_imports."

    # Ensure all internal Asterismo modules resolve to real files or packages
    internal_modules = [m for m in hidden_imports if m.startswith("src.")]
    assert len(internal_modules) >= 20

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
    for mod in baseline_runtime_modules:
        assert mod not in excludes, f"Core baseline runtime module '{mod}' must not be excluded."
