# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller specification file for Asterismo Lost Media Suite.

Build standalone Windows x64 distribution:
    pyinstaller asterismo.spec --clean --noconfirm
"""
from __future__ import annotations

import os
from pathlib import Path
import sys

# Resolve project root from PyInstaller's injected SPECPATH or fallback
block_cipher = None
spec_root = Path(globals().get("SPECPATH", Path(__file__).parent if "__file__" in globals() else ".")).resolve()

# 1. Lean release: external OS binaries (ffmpeg, ffprobe, fpcalc, deno) are provisioned on-demand
binaries = []

# 2. Collect assets, vendored audfprint Python source files (excluding __pycache__), yt_dlp_ejs JS assets, and manifest
def _collect_yt_dlp_ejs_datas() -> list[tuple[str, str]]:
    """Collect offline yt_dlp_ejs JavaScript solver assets without bytecode caches."""
    try:
        from PyInstaller.utils.hooks import collect_data_files

        return [
            (src, dest)
            for src, dest in collect_data_files("yt_dlp_ejs")
            if "__pycache__" not in src and not src.endswith(".pyc")
        ]
    except ImportError:
        import importlib.util

        spec = importlib.util.find_spec("yt_dlp_ejs")
        if spec is None or not spec.submodule_search_locations:
            return []
        pkg_root = Path(next(iter(spec.submodule_search_locations))).resolve()
        collected: list[tuple[str, str]] = []
        for js_file in sorted(pkg_root.rglob("*.js")):
            if js_file.is_file() and "__pycache__" not in js_file.parts:
                rel_parent = js_file.parent.relative_to(pkg_root).as_posix()
                dest_dir = f"yt_dlp_ejs/{rel_parent}" if rel_parent != "." else "yt_dlp_ejs"
                collected.append((str(js_file), dest_dir))
        return collected


datas = []
assets_dir = spec_root / "assets"
if assets_dir.is_dir():
    datas.append((str(assets_dir), "assets"))

audfprint_dir = spec_root / "src" / "core" / "fingerprinter" / "audfprint"
if audfprint_dir.is_dir():
    for py_file in sorted(audfprint_dir.glob("*.py")):
        if py_file.is_file() and py_file.parent.name != "__pycache__":
            datas.append((str(py_file), "src/core/fingerprinter/audfprint"))

binaries_manifest = spec_root / "packaging" / "binaries.json"
if binaries_manifest.is_file():
    datas.append((str(binaries_manifest), "packaging"))

datas.extend(_collect_yt_dlp_ejs_datas())

# 3. Explicit hidden imports for dynamic imports and nested adapters
hidden_imports = [
    # Qt / GUI bindings (PySide6-Essentials core modules only)
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    "PySide6.QtSvg",
    "shiboken6",
    # Audio recognition, harvesting & numerical processing
    "shazamio",
    "numpy",
    "numpy._core",
    "numpy._core.multiarray",
    "joblib",
    "docopt",
    "psutil",
    "httpx",
    "yt_dlp",
    "yt_dlp.networking.impersonate",
    "yt_dlp_ejs",
    "yt_dlp_ejs.yt.solver",
    "curl_cffi",
    # Standard library essentials (including modules imported only by vendored audfprint datas)
    "sqlite3",
    "dataclasses",
    "asyncio",
    "csv",
    "json",
    "glob",
    "gzip",
    "heapq",
    "struct",
    "wave",
    # Asterismo internal packages
    "src.core.config.constants",
    "src.core.config.models",
    "src.core.config.secrets_store",
    "src.core.database.connection",
    "src.core.database.migrations",
    "src.core.database.settings_repository",
    "src.core.database.harvest_repository",
    "src.core.database.catalog_repository",
    "src.core.database.candidate_repository",
    "src.core.process.runner",
    "src.core.process.binary_locator",
    "src.core.process.binary_provisioner",
    "src.core.process.dependency_doctor",
    "src.core.process.env_utils",
    "src.core.process.js_runtime",
    "src.core.harvester.audio_splitter",
    "src.core.harvester.service",
    "src.core.harvester.url_utils",
    "src.core.harvester.web_crawler",
    "src.core.harvester.ytdlp_adapter",
    "src.core.fingerprinter.audfprint_runtime",
    "src.core.fingerprinter.builder",
    "src.core.fingerprinter.catalog_service",
    "src.core.matcher.candidate_reconciler",
    "src.core.matcher.local_matcher",
    "src.core.matcher.multi_matcher",
    "src.core.matcher.adapters.base",
    "src.core.matcher.adapters.shazam_adapter",
    "src.core.matcher.adapters.acoustid_adapter",
    "src.core.matcher.adapters.audiotag_adapter",
    "src.core.synthesizer.variation_synthesizer",
    "src.core.notifications.discord_webhook",
    "src.core.notifications.report_exporter",
    "src.ui.main_window",
    "src.ui.strings",
    "src.ui.theme",
    "src.ui.components.collapsible_drawer",
    "src.ui.components.log_console",
    "src.ui.views.harvester_view",
    "src.ui.views.database_catalog_view",
    "src.ui.views.scanner_view",
    "src.ui.views.settings_view",
    "src.ui.views.dependency_doctor_view",
    "src.ui.workers.harvester_worker",
    "src.ui.workers.catalog_worker",
    "src.ui.workers.candidate_worker",
    "src.ui.workers.matcher_worker",
    "src.ui.workers.doctor_worker",
    "src.ui.workers.lifecycle",
]

# 4. Deterministic Qt6 TOC pruning (Windows PySide6/... and POSIX PySide6/Qt/... layouts)
_EXCLUDED_QT_PLUGIN_DIRS = frozenset({
    "sqldrivers",
    "qmltooling",
    "vectorimageformats",
    "generic",
    "egldeviceintegrations",
    "sceneparsers",
    "assetimporters",
    "renderers",
    "geoservices",
    "position",
    "sensors",
    "canbus",
    "multimedia",
    "tls",
    "networkinformation",
    "printsupport",
    "designer",
    "texttospeech",
    "webview",
    "wayland-graphics-integration-server",
})

_EXCLUDED_QT_PLUGINS_BY_DIR: dict[str, tuple[str, ...]] = {
    "platforminputcontexts": ("virtualkeyboard",),
    "imageformats": ("qpdf", "qtiff", "qwebp", "qtga", "qwbmp", "qicns"),
    "platforms": ("qvnc", "qeglfs", "qlinuxfb", "qminimalegl", "qvkkhrdisplay"),
}

# libQt6OpenGL and libQt6DBus are intentionally NOT excluded: Linux Wayland EGL
# and XCB/GTK/portal desktop plugins link them directly.
_EXCLUDED_QT_LIB_PREFIXES = (
    "qt6qml",
    "qt6quick",
    "qt6virtualkeyboard",
    "qt6pdf",
    "qt6network",
    "qt6webengine",
    "qt6sql",
    "qt6multimedia",
    "qt6shadertools",
    "qt6designer",
    "qt6eglfs",
    "qt6lottie",
)

_RETAINED_QT_TRANSLATIONS = frozenset({
    "qtbase_en.qm",
    "qtbase_es.qm",
})


def _should_drop_qt_entry(dest_name: str) -> bool:
    """Return True if a PyInstaller TOC dest_name refers to an unused Qt6 file."""
    norm = dest_name.replace("\\", "/").lower()
    parts = norm.split("/")
    filename = parts[-1]

    if parts[0] == "pyside6" and "plugins" in parts:
        plugin_idx = parts.index("plugins")
        if plugin_idx + 1 < len(parts):
            plugin_dir = parts[plugin_idx + 1]
            if plugin_dir in _EXCLUDED_QT_PLUGIN_DIRS:
                return True
            excluded_tokens = _EXCLUDED_QT_PLUGINS_BY_DIR.get(plugin_dir)
            if excluded_tokens and any(token in filename for token in excluded_tokens):
                return True

    if norm.startswith(("pyside6/qt/translations/", "pyside6/translations/")) and filename.endswith(".qm"):
        return filename not in _RETAINED_QT_TRANSLATIONS

    lib_stem = filename[3:] if filename.startswith("lib") else filename
    if lib_stem.startswith(_EXCLUDED_QT_LIB_PREFIXES):
        return True

    return False


def _filter_qt_toc(entries: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    """Filter unused Qt6 plugins, transitive libraries, and extra locales from a PyInstaller TOC."""
    return [entry for entry in entries if not _should_drop_qt_entry(entry[0])]


# Strip ELF debug symbols on Linux only; keep Windows MSVC and macOS Mach-O binaries unstripped.
strip_binaries = sys.platform.startswith("linux")

a = Analysis(
    [str(spec_root / "src" / "main.py")],
    pathex=[str(spec_root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "matplotlib",
        "pandas",
        "IPython",
        "notebook",
        "pytest",
        "scipy",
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
        "PySide6.Qt3DCore",
        "PySide6.Qt3DRender",
        "PySide6.Qt3DInput",
        "PySide6.Qt3DLogic",
        "PySide6.Qt3DExtras",
        "PySide6.Qt3DAnimation",
        "PySide6.QtCharts",
        "PySide6.QtGraphs",
        "PySide6.QtDataVisualization",
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtWebChannel",
        "PySide6.QtPositioning",
        "PySide6.QtLocation",
        "PySide6.QtBluetooth",
        "PySide6.QtSensors",
        "PySide6.QtSerialPort",
        "PySide6.QtSerialBus",
        "PySide6.QtRemoteObjects",
        "PySide6.QtHelp",
        "PySide6.QtDesigner",
        "PySide6.QtPrintSupport",
        "PySide6.QtTest",
        "PySide6.QtVirtualKeyboard",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

a.binaries = _filter_qt_toc(a.binaries)
a.datas = _filter_qt_toc(a.datas)

pyz = PYZ(
    a.pure,
    a.zipped_data,
    cipher=block_cipher,
)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Asterismo",
    debug=False,
    bootloader_ignore_signals=False,
    strip=strip_binaries,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=strip_binaries,
    upx=False,
    upx_exclude=[],
    name="Asterismo",
)
