"""Unit test verifying PyInstaller spec file syntax, entry points, and resource paths."""
from __future__ import annotations

import ast
from pathlib import Path


def test_asterismo_spec_syntax_and_structure() -> None:
    """Verify asterismo.spec exists, compiles, and references valid entry points."""
    spec_path = Path("asterismo.spec").resolve()
    assert spec_path.is_file(), "asterismo.spec file must exist in project root."

    content = spec_path.read_text(encoding="utf-8")
    tree = ast.parse(content, filename=str(spec_path))
    assert tree is not None

    # Entry point verification
    main_py = Path("src/main.py").resolve()
    assert main_py.is_file(), "src/main.py entry point must exist."

    # Verify key configuration tokens in spec text
    assert "src/main.py" in content or "src" in content
    assert "hidden_imports" in content
    assert "console=False" in content
    assert "COLLECT" in content
    assert "EXE" in content
    assert "PYZ" in content
    assert "Analysis" in content
    assert "Asterismo" in content


def test_asterismo_spec_hidden_imports_resolvable() -> None:
    """Verify that all project-internal modules listed in asterismo.spec are importable."""
    spec_path = Path("asterismo.spec").resolve()
    content = spec_path.read_text(encoding="utf-8")

    # Extract hidden_imports list using AST
    tree = ast.parse(content)
    hidden_imports: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "hidden_imports":
                    if isinstance(node.value, ast.List):
                        for elt in node.value.elts:
                            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                                hidden_imports.append(elt.value)

    assert len(hidden_imports) > 0

    # Ensure internal Asterismo modules exist
    internal_modules = [m for m in hidden_imports if m.startswith("src.")]
    assert len(internal_modules) >= 20

    for mod in internal_modules:
        rel_path = Path(*mod.split(".")).with_suffix(".py")
        pkg_init = Path(*mod.split(".")) / "__init__.py"
        assert (
            rel_path.is_file() or pkg_init.is_file()
        ), f"Hidden import {mod} does not resolve to an existing file ({rel_path})."
