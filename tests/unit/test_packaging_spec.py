"""Behavioral tests for asterismo.spec datas/binaries collection, Qt6 TOC pruning, and stripping."""
from __future__ import annotations

import ast
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

TocEntry = tuple[str, str, str]


def _validate_toc_entries(entries: Any, label: str) -> list[TocEntry]:
    """Assert every entry satisfies PyInstaller's 3-tuple (dest_name, src_path, typecode) contract."""
    assert isinstance(entries, list), f"Expected list for {label}, got {type(entries).__name__}"
    validated: list[TocEntry] = []
    for entry in entries:
        assert isinstance(entry, tuple) and len(entry) == 3, (
            f"Expected 3-tuple (dest_name, src_path, typecode) in {label}, got {entry!r}"
        )
        dest_name, src_path, typecode = entry
        assert isinstance(dest_name, str) and isinstance(src_path, str) and isinstance(typecode, str), (
            f"Expected (str, str, str) in {label}, got {entry!r}"
        )
        validated.append((dest_name, src_path, typecode))
    return validated


def _execute_spec_with_stubs(
    spec_root: Path,
    *,
    toc_binaries: list[TocEntry] | None = None,
    toc_datas: list[TocEntry] | None = None,
) -> dict[str, Any]:
    """Execute asterismo.spec with stub Analysis/PYZ/EXE/COLLECT globals against spec_root."""
    spec_path = Path("asterismo.spec").resolve()
    source = spec_path.read_text(encoding="utf-8")
    captured: dict[str, Any] = {}

    def _stub_analysis(scripts: list[str], **kwargs: Any) -> SimpleNamespace:
        captured["scripts"] = scripts
        captured["analysis_kwargs"] = kwargs

        initial_binaries: list[TocEntry] = [
            (f"{dest}/{Path(src).name}" if dest else Path(src).name, src, "BINARY")
            for src, dest in kwargs.get("binaries", [])
        ]
        if toc_binaries:
            initial_binaries.extend(_validate_toc_entries(list(toc_binaries), "toc_binaries"))

        initial_datas: list[TocEntry] = [
            (f"{dest}/{Path(src).name}" if dest else Path(src).name, src, "DATA")
            for src, dest in kwargs.get("datas", [])
        ]
        if toc_datas:
            initial_datas.extend(_validate_toc_entries(list(toc_datas), "toc_datas"))

        return SimpleNamespace(
            pure=[],
            zipped_data=[],
            scripts=scripts,
            binaries=initial_binaries,
            zipfiles=[],
            datas=initial_datas,
        )

    def _stub_pyz(*args: Any, **kwargs: Any) -> SimpleNamespace:
        captured["pyz"] = (args, kwargs)
        return SimpleNamespace()

    def _stub_exe(*args: Any, **kwargs: Any) -> SimpleNamespace:
        captured["exe"] = (args, kwargs)
        return SimpleNamespace()

    def _stub_collect(*args: Any, **kwargs: Any) -> SimpleNamespace:
        captured["collect"] = (args, kwargs)
        # COLLECT(exe, a.binaries, a.zipfiles, a.datas, ...)
        captured["collected_binaries"] = _validate_toc_entries(args[1], "COLLECT binaries")
        captured["collected_datas"] = _validate_toc_entries(args[3], "COLLECT datas")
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
    captured["globals"] = exec_globals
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
    for name, content in (
        ("fpcalc.exe", b"MZ"),
        ("deno.exe", b"MZ"),
        ("ffmpeg", b"#!/bin/sh\n"),
        ("deno", b"#!/bin/sh\n"),
    ):
        target = bin_dir / name
        target.write_bytes(content)
        target.chmod(0o755)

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


@pytest.mark.parametrize(
    ("target_platform", "expected_strip"),
    [
        ("win32", False),
        ("linux", True),
        ("darwin", False),
    ],
)
def test_spec_excludes_scipy_and_unused_pyside6_sets_platform_strip_and_bundles_assets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    target_platform: str,
    expected_strip: bool,
) -> None:
    """Lean spec excludes scipy/unused Qt6, uses explicit imports, bundles assets, and strips Linux only."""
    spec_root = _populate_spec_fixture(tmp_path)
    monkeypatch.setattr(sys, "platform", target_platform)

    captured = _execute_spec_with_stubs(spec_root)
    scripts: list[str] = captured["scripts"]
    datas: list[tuple[str, str]] = captured["analysis_kwargs"]["datas"]
    binaries: list[tuple[str, str]] = captured["analysis_kwargs"]["binaries"]
    hidden_imports: list[str] = captured["analysis_kwargs"]["hiddenimports"]
    excludes: list[str] = captured["analysis_kwargs"]["excludes"]

    assert scripts == [str(spec_root / "src" / "main.py")]

    # Vendored audfprint .py files and manifest bundled; __pycache__, bin/, and licenses omitted
    af_datas = [
        (Path(src).name, dest)
        for src, dest in datas
        if dest == "src/core/fingerprinter/audfprint"
    ]
    assert ("audfprint.py", "src/core/fingerprinter/audfprint") in af_datas
    assert ("hash_table.py", "src/core/fingerprinter/audfprint") in af_datas
    assert not any("__pycache__" in src or src.endswith(".pyc") for src, _ in datas)
    assert binaries == []
    assert (str(spec_root / "packaging" / "binaries.json"), "packaging") in datas
    assert not any("THIRD_PARTY_LICENSES.txt" in src for src, _ in datas)
    assert not any("THIRD_PARTY_LICENSES.txt" in src for src, _ in binaries)

    ejs_datas = [
        (Path(src).name, dest)
        for src, dest in datas
        if src.endswith(".js") and dest.startswith("yt_dlp_ejs")
    ]
    assert ejs_datas, "Expected yt_dlp_ejs solver .js assets to be collected into datas"

    # Deduplicated explicit hidden imports without scipy or bare PySide6
    assert len(hidden_imports) == len(set(hidden_imports))
    required_hidden = {
        "PySide6.QtCore",
        "PySide6.QtGui",
        "PySide6.QtWidgets",
        "PySide6.QtSvg",
        "shiboken6",
        "joblib",
        "docopt",
        "psutil",
        "yt_dlp",
        "yt_dlp.networking.impersonate",
        "yt_dlp_ejs",
        "yt_dlp_ejs.yt.solver",
        "curl_cffi",
        "numpy",
        "numpy._core",
        "numpy._core.multiarray",
        "httpx",
        "shazamio",
        "sqlite3",
        "wave",
        "src.core.process.js_runtime",
        "src.core.process.binary_provisioner",
        "src.core.process.env_utils",
        "src.ui.strings",
        "src.core.fingerprinter.audfprint_runtime",
        "src.core.harvester.url_utils",
        "src.core.harvester.ytdlp_adapter",
        "src.ui.components.log_console",
        "src.ui.workers.lifecycle",
    }
    assert required_hidden.issubset(set(hidden_imports))
    forbidden_hidden = {"PySide6", "scipy", "scipy.fft", "scipy.signal", "scipy.io.wavfile"}
    assert forbidden_hidden.isdisjoint(set(hidden_imports))

    repo_root = Path("asterismo.spec").resolve().parent
    for mod_name in hidden_imports:
        if mod_name.startswith("src."):
            rel_path = repo_root.joinpath(*mod_name.split("."))
            assert rel_path.with_suffix(".py").is_file() or (rel_path / "__init__.py").is_file(), (
                f"Hidden import {mod_name!r} does not resolve to an existing module or package"
            )

    # Excludes cover scipy, pytest, and unused PySide6 modules
    required_excludes = {
        "scipy",
        "pytest",
        "PySide6.QtQml",
        "PySide6.QtQuick",
        "PySide6.QtQuickWidgets",
        "PySide6.QtQuickControls2",
        "PySide6.QtNetwork",
        "PySide6.QtSql",
        "PySide6.QtOpenGL",
        "PySide6.QtOpenGLWidgets",
        "PySide6.QtMultimedia",
        "PySide6.QtMultimediaWidgets",
        "PySide6.QtPdf",
        "PySide6.QtPdfWidgets",
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtVirtualKeyboard",
    }
    assert required_excludes.issubset(set(excludes))

    # EXE and COLLECT invariants
    exe_kwargs = captured["exe"][1]
    collect_kwargs = captured["collect"][1]
    assert exe_kwargs["name"] == "Asterismo"
    assert exe_kwargs["console"] is False
    assert collect_kwargs["name"] == "Asterismo"
    assert exe_kwargs["upx"] is False
    assert collect_kwargs["upx"] is False
    assert exe_kwargs["strip"] is expected_strip
    assert collect_kwargs["strip"] is expected_strip


def test_spec_filters_posix_qt6_toc_preserving_desktop_ci_ime_svg_and_linkage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POSIX Qt6 TOC pruning drops unused plugins/libs/locales while keeping desktop, CI, IME, SVG, and OpenGL/DBus."""
    spec_root = _populate_spec_fixture(tmp_path)
    monkeypatch.setattr(sys, "platform", "linux")

    keep_binaries: list[TocEntry] = [
        ("PySide6/Qt/plugins/platforms/libqxcb.so", "/venv/libqxcb.so", "BINARY"),
        ("PySide6/Qt/plugins/platforms/libqwayland.so", "/venv/libqwayland.so", "BINARY"),
        ("PySide6/Qt/plugins/platforms/libqoffscreen.so", "/venv/libqoffscreen.so", "BINARY"),
        ("PySide6/Qt/plugins/wayland-shell-integration/libxdg-shell.so", "/venv/libxdg-shell.so", "BINARY"),
        (
            "PySide6/Qt/plugins/wayland-graphics-integration-client/libqt-plugin-wayland-egl.so",
            "/venv/libqt-plugin-wayland-egl.so",
            "BINARY",
        ),
        ("PySide6/Qt/plugins/xcbglintegrations/libqxcb-glx-integration.so", "/venv/libqxcb-glx.so", "BINARY"),
        ("PySide6/Qt/plugins/platformthemes/libqgtk3.so", "/venv/libqgtk3.so", "BINARY"),
        ("PySide6/Qt/plugins/platformthemes/libqxdgdesktopportal.so", "/venv/libqxdgdesktopportal.so", "BINARY"),
        (
            "PySide6/Qt/plugins/platforminputcontexts/libcomposeplatforminputcontextplugin.so",
            "/venv/libcompose.so",
            "BINARY",
        ),
        (
            "PySide6/Qt/plugins/platforminputcontexts/libibusplatforminputcontextplugin.so",
            "/venv/libibus.so",
            "BINARY",
        ),
        ("PySide6/Qt/plugins/imageformats/libqsvg.so", "/venv/libqsvg.so", "BINARY"),
        ("PySide6/Qt/plugins/imageformats/libqico.so", "/venv/libqico.so", "BINARY"),
        ("PySide6/Qt/plugins/imageformats/libqjpeg.so", "/venv/libqjpeg.so", "BINARY"),
        ("PySide6/Qt/plugins/iconengines/libqsvgicon.so", "/venv/libqsvgicon.so", "BINARY"),
        ("PySide6/Qt/lib/libQt6Core.so.6", "/venv/libQt6Core.so.6", "BINARY"),
        ("PySide6/Qt/lib/libQt6Gui.so.6", "/venv/libQt6Gui.so.6", "BINARY"),
        ("PySide6/Qt/lib/libQt6Widgets.so.6", "/venv/libQt6Widgets.so.6", "BINARY"),
        ("PySide6/Qt/lib/libQt6Svg.so.6", "/venv/libQt6Svg.so.6", "BINARY"),
        ("PySide6/Qt/lib/libQt6OpenGL.so.6", "/venv/libQt6OpenGL.so.6", "BINARY"),
        ("PySide6/Qt/lib/libQt6DBus.so.6", "/venv/libQt6DBus.so.6", "BINARY"),
        ("numpy/_core/_multiarray_umath.so", "/venv/_multiarray_umath.so", "BINARY"),
    ]
    drop_binaries: list[TocEntry] = [
        ("PySide6/Qt/plugins/platforminputcontexts/libqtvirtualkeyboardplugin.so", "/venv/vk.so", "BINARY"),
        ("PySide6/Qt/plugins/imageformats/libqpdf.so", "/venv/libqpdf.so", "BINARY"),
        ("PySide6/Qt/plugins/imageformats/libqtiff.so", "/venv/libqtiff.so", "BINARY"),
        ("PySide6/Qt/plugins/imageformats/libqwebp.so", "/venv/libqwebp.so", "BINARY"),
        ("PySide6/Qt/plugins/imageformats/libqtga.so", "/venv/libqtga.so", "BINARY"),
        ("PySide6/Qt/plugins/imageformats/libqwbmp.so", "/venv/libqwbmp.so", "BINARY"),
        ("PySide6/Qt/plugins/imageformats/libqicns.so", "/venv/libqicns.so", "BINARY"),
        ("PySide6/Qt/plugins/platforms/libqvnc.so", "/venv/libqvnc.so", "BINARY"),
        ("PySide6/Qt/plugins/platforms/libqeglfs.so", "/venv/libqeglfs.so", "BINARY"),
        ("PySide6/Qt/plugins/platforms/libqlinuxfb.so", "/venv/libqlinuxfb.so", "BINARY"),
        ("PySide6/Qt/plugins/platforms/libqminimalegl.so", "/venv/libqminimalegl.so", "BINARY"),
        ("PySide6/Qt/plugins/platforms/libqvkkhrdisplay.so", "/venv/libqvkkhrdisplay.so", "BINARY"),
        ("PySide6/Qt/plugins/sqldrivers/libqsqlite.so", "/venv/libqsqlite.so", "BINARY"),
        ("PySide6/Qt/plugins/qmltooling/libqmldbg_server.so", "/venv/libqmldbg.so", "BINARY"),
        ("PySide6/Qt/plugins/vectorimageformats/libqsvgvector.so", "/venv/libqsvgvector.so", "BINARY"),
        ("PySide6/Qt/plugins/generic/libqevdevkeyboardplugin.so", "/venv/libqevdev.so", "BINARY"),
        ("PySide6/Qt/plugins/egldeviceintegrations/libqeglfs-kms-integration.so", "/venv/kms.so", "BINARY"),
        ("PySide6/Qt/plugins/multimedia/libffmpegmediaplugin.so", "/venv/mm.so", "BINARY"),
        ("PySide6/Qt/plugins/designer/libqquickwidget.so", "/venv/designer.so", "BINARY"),
        ("PySide6/Qt/plugins/printsupport/libcupsprintersupport.so", "/venv/cups.so", "BINARY"),
        ("PySide6/Qt/plugins/webview/libqtwebview_webengine.so", "/venv/webview.so", "BINARY"),
        (
            "PySide6/Qt/plugins/wayland-graphics-integration-server/libqt-plugin-wayland-egl-server.so",
            "/venv/wl-server.so",
            "BINARY",
        ),
        ("PySide6/Qt/lib/libQt6Qml.so.6", "/venv/libQt6Qml.so.6", "BINARY"),
        ("PySide6/Qt/lib/libQt6Quick.so.6", "/venv/libQt6Quick.so.6", "BINARY"),
        ("PySide6/Qt/lib/libQt6VirtualKeyboard.so.6", "/venv/libQt6VirtualKeyboard.so.6", "BINARY"),
        ("PySide6/Qt/lib/libQt6Pdf.so.6", "/venv/libQt6Pdf.so.6", "BINARY"),
        ("PySide6/Qt/lib/libQt6Network.so.6", "/venv/libQt6Network.so.6", "BINARY"),
        ("PySide6/Qt/lib/libQt6WebEngineCore.so.6", "/venv/libQt6WebEngineCore.so.6", "BINARY"),
        ("PySide6/Qt/lib/libQt6Sql.so.6", "/venv/libQt6Sql.so.6", "BINARY"),
        ("PySide6/Qt/lib/libQt6Multimedia.so.6", "/venv/libQt6Multimedia.so.6", "BINARY"),
        ("PySide6/Qt/lib/libQt6EglFSDeviceIntegration.so.6", "/venv/libQt6EglFS.so.6", "BINARY"),
        ("PySide6/Qt/lib/libQt6Lottie.so.6", "/venv/libQt6Lottie.so.6", "BINARY"),
    ]
    keep_datas: list[TocEntry] = [
        ("PySide6/Qt/translations/qtbase_en.qm", "/venv/qtbase_en.qm", "DATA"),
        ("PySide6/Qt/translations/qtbase_es.qm", "/venv/qtbase_es.qm", "DATA"),
    ]
    drop_datas: list[TocEntry] = [
        ("PySide6/Qt/translations/qtbase_fr.qm", "/venv/qtbase_fr.qm", "DATA"),
        ("PySide6/Qt/translations/qtbase_de.qm", "/venv/qtbase_de.qm", "DATA"),
        ("PySide6/Qt/translations/qtbase_ja.qm", "/venv/qtbase_ja.qm", "DATA"),
        ("PySide6/Qt/translations/qt_es.qm", "/venv/qt_es.qm", "DATA"),
    ]

    captured = _execute_spec_with_stubs(
        spec_root,
        toc_binaries=keep_binaries + drop_binaries,
        toc_datas=keep_datas + drop_datas,
    )
    collected_bin_dests = {dest for dest, _, _ in captured["collected_binaries"]}
    collected_data_dests = {dest for dest, _, _ in captured["collected_datas"]}

    for dest, _, _ in keep_binaries:
        assert dest in collected_bin_dests, f"Required POSIX binary {dest!r} was pruned"
    for dest, _, _ in drop_binaries:
        assert dest not in collected_bin_dests, f"Unused POSIX binary {dest!r} was not pruned"

    for dest, _, _ in keep_datas:
        assert dest in collected_data_dests, f"Required POSIX translation {dest!r} was pruned"
    for dest, _, _ in drop_datas:
        assert dest not in collected_data_dests, f"Unused POSIX translation {dest!r} was not pruned"


def test_spec_filters_windows_qt6_toc_without_qt_segment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Windows Qt6 TOC layout (PySide6/...) prunes unused DLLs/plugins/locales while keeping core runtime."""
    spec_root = _populate_spec_fixture(tmp_path)
    monkeypatch.setattr(sys, "platform", "win32")

    keep_binaries: list[TocEntry] = [
        (r"PySide6\plugins\platforms\qwindows.dll", r"C:\venv\qwindows.dll", "BINARY"),
        (r"PySide6\plugins\platforms\qoffscreen.dll", r"C:\venv\qoffscreen.dll", "BINARY"),
        (r"PySide6\plugins\imageformats\qsvg.dll", r"C:\venv\qsvg.dll", "BINARY"),
        (r"PySide6\plugins\imageformats\qico.dll", r"C:\venv\qico.dll", "BINARY"),
        (r"PySide6\plugins\imageformats\qjpeg.dll", r"C:\venv\qjpeg.dll", "BINARY"),
        (r"PySide6\plugins\iconengines\qsvgicon.dll", r"C:\venv\qsvgicon.dll", "BINARY"),
        (r"PySide6\Qt6Core.dll", r"C:\venv\Qt6Core.dll", "BINARY"),
        (r"PySide6\Qt6Gui.dll", r"C:\venv\Qt6Gui.dll", "BINARY"),
        (r"PySide6\Qt6Widgets.dll", r"C:\venv\Qt6Widgets.dll", "BINARY"),
        (r"PySide6\Qt6Svg.dll", r"C:\venv\Qt6Svg.dll", "BINARY"),
    ]
    drop_binaries: list[TocEntry] = [
        (r"PySide6\plugins\platforminputcontexts\qtvirtualkeyboardplugin.dll", r"C:\venv\vk.dll", "BINARY"),
        (r"PySide6\plugins\imageformats\qpdf.dll", r"C:\venv\qpdf.dll", "BINARY"),
        (r"PySide6\plugins\imageformats\qtiff.dll", r"C:\venv\qtiff.dll", "BINARY"),
        (r"PySide6\plugins\imageformats\qwebp.dll", r"C:\venv\qwebp.dll", "BINARY"),
        (r"PySide6\plugins\sqldrivers\qsqlite.dll", r"C:\venv\qsqlite.dll", "BINARY"),
        (r"PySide6\plugins\qmltooling\qmldbg_server.dll", r"C:\venv\qmldbg.dll", "BINARY"),
        (r"PySide6\plugins\vectorimageformats\qsvgvector.dll", r"C:\venv\qsvgvector.dll", "BINARY"),
        (r"PySide6\plugins\generic\qtuiotouchplugin.dll", r"C:\venv\tuio.dll", "BINARY"),
        (r"PySide6\Qt6Qml.dll", r"C:\venv\Qt6Qml.dll", "BINARY"),
        (r"PySide6\Qt6Quick.dll", r"C:\venv\Qt6Quick.dll", "BINARY"),
        (r"PySide6\Qt6VirtualKeyboard.dll", r"C:\venv\Qt6VirtualKeyboard.dll", "BINARY"),
        (r"PySide6\Qt6Pdf.dll", r"C:\venv\Qt6Pdf.dll", "BINARY"),
        (r"PySide6\Qt6Network.dll", r"C:\venv\Qt6Network.dll", "BINARY"),
        (r"PySide6\Qt6WebEngineCore.dll", r"C:\venv\Qt6WebEngineCore.dll", "BINARY"),
        (r"PySide6\Qt6Sql.dll", r"C:\venv\Qt6Sql.dll", "BINARY"),
        (r"PySide6\Qt6Multimedia.dll", r"C:\venv\Qt6Multimedia.dll", "BINARY"),
        (r"PySide6\Qt6EglFSDeviceIntegration.dll", r"C:\venv\Qt6EglFS.dll", "BINARY"),
        (r"PySide6\Qt6Lottie.dll", r"C:\venv\Qt6Lottie.dll", "BINARY"),
    ]
    keep_datas: list[TocEntry] = [
        (r"PySide6\translations\qtbase_en.qm", r"C:\venv\qtbase_en.qm", "DATA"),
        (r"PySide6\translations\qtbase_es.qm", r"C:\venv\qtbase_es.qm", "DATA"),
    ]
    drop_datas: list[TocEntry] = [
        (r"PySide6\translations\qtbase_fr.qm", r"C:\venv\qtbase_fr.qm", "DATA"),
        (r"PySide6\translations\qtbase_de.qm", r"C:\venv\qtbase_de.qm", "DATA"),
    ]

    captured = _execute_spec_with_stubs(
        spec_root,
        toc_binaries=keep_binaries + drop_binaries,
        toc_datas=keep_datas + drop_datas,
    )
    collected_bin_dests = {dest for dest, _, _ in captured["collected_binaries"]}
    collected_data_dests = {dest for dest, _, _ in captured["collected_datas"]}

    for dest, _, _ in keep_binaries:
        assert dest in collected_bin_dests, f"Required Windows binary {dest!r} was pruned"
    for dest, _, _ in drop_binaries:
        assert dest not in collected_bin_dests, f"Unused Windows binary {dest!r} was not pruned"

    for dest, _, _ in keep_datas:
        assert dest in collected_data_dests, f"Required Windows translation {dest!r} was pruned"
    for dest, _, _ in drop_datas:
        assert dest not in collected_data_dests, f"Unused Windows translation {dest!r} was not pruned"


def _collect_unconditional_top_level_imports(py_files: list[Path]) -> set[str]:
    """Return top-level module names imported unconditionally at module scope."""
    modules: set[str] = set()
    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), str(py_file))
        for stmt in tree.body:
            if isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    modules.add(alias.name.split(".")[0])
            elif isinstance(stmt, ast.ImportFrom) and stmt.level == 0 and stmt.module:
                modules.add(stmt.module.split(".")[0])
    return modules


def _collect_all_static_imports(py_files: list[Path]) -> set[str]:
    """Return all top-level module names imported anywhere in the given Python files."""
    modules: set[str] = set()
    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    modules.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                modules.add(node.module.split(".")[0])
    return modules


def test_spec_declares_hidden_imports_for_vendored_audfprint_exclusive_imports(
    tmp_path: Path,
) -> None:
    """Every unconditional vendored audfprint import absent from src/ must be in hidden_imports."""
    repo_root = Path("asterismo.spec").resolve().parent
    audfprint_dir = repo_root / "src" / "core" / "fingerprinter" / "audfprint"
    audfprint_files = sorted(audfprint_dir.glob("*.py"))
    assert audfprint_files, "Expected vendored audfprint .py files in repository"

    vendored_siblings = {p.stem for p in audfprint_files}
    audfprint_imports = _collect_unconditional_top_level_imports(audfprint_files)

    non_audfprint_src_files = [
        p
        for p in (repo_root / "src").rglob("*.py")
        if audfprint_dir not in p.parents
    ]
    src_imports = _collect_all_static_imports(non_audfprint_src_files)

    spec_root = _populate_spec_fixture(tmp_path)
    captured = _execute_spec_with_stubs(spec_root)
    hidden_roots = {
        mod.split(".")[0] for mod in captured["analysis_kwargs"]["hiddenimports"]
    }

    ignored = {"__future__", "src"} | set(sys.builtin_module_names) | vendored_siblings | src_imports
    missing_hidden = sorted(audfprint_imports - ignored - hidden_roots)
    assert not missing_hidden, (
        "Vendored audfprint imports not statically imported by src/ must be declared in "
        f"asterismo.spec hidden_imports (PyInstaller does not scan datas): {missing_hidden}"
    )
