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

# 1. Collect external binaries filtered by target OS
bin_dir = spec_root / "bin"
binaries = []
if bin_dir.is_dir():
    for bin_file in sorted(bin_dir.iterdir()):
        if not bin_file.is_file():
            continue
        suffix_lower = bin_file.suffix.lower()
        if sys.platform == "win32":
            if suffix_lower in {".exe", ".dll"}:
                binaries.append((str(bin_file), "bin"))
        else:
            if bin_file.name.startswith("."):
                continue
            if suffix_lower in {".exe", ".dll", ".bat", ".cmd"}:
                continue
            suffixes_lower = [s.lower() for s in bin_file.suffixes]
            is_shared_lib = ".so" in suffixes_lower or suffix_lower == ".dylib"
            if is_shared_lib or os.access(bin_file, os.X_OK):
                binaries.append((str(bin_file), "bin"))

# 2. Collect assets and vendored audfprint Python source files (excluding __pycache__)
datas = []
assets_dir = spec_root / "assets"
if assets_dir.is_dir():
    datas.append((str(assets_dir), "assets"))

audfprint_dir = spec_root / "src" / "core" / "fingerprinter" / "audfprint"
if audfprint_dir.is_dir():
    for py_file in sorted(audfprint_dir.glob("*.py")):
        if py_file.is_file() and py_file.parent.name != "__pycache__":
            datas.append((str(py_file), "src/core/fingerprinter/audfprint"))

third_party_licenses = spec_root / "packaging" / "THIRD_PARTY_LICENSES.txt"
if third_party_licenses.is_file():
    datas.append((str(third_party_licenses), "."))

# 3. Explicit hidden imports for dynamic imports and nested adapters
hidden_imports = [
    # Qt / GUI bindings
    "PySide6",
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    # Audio recognition, harvesting & numerical processing
    "shazamio",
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
    "yt_dlp",
    "yt_dlp.networking.impersonate",
    "curl_cffi",
    # Standard library essentials
    "sqlite3",
    "dataclasses",
    "asyncio",
    "csv",
    "json",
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
    "src.core.process.dependency_doctor",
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
    "src.ui.theme",
    "src.ui.components.log_console",
    "src.ui.views.harvester_view",
    "src.ui.views.database_catalog_view",
    "src.ui.views.scanner_view",
    "src.ui.views.settings_view",
    "src.ui.views.dependency_doctor_view",
    "src.ui.workers.harvester_worker",
    "src.ui.workers.catalog_worker",
    "src.ui.workers.matcher_worker",
    "src.ui.workers.doctor_worker",
    "src.ui.workers.lifecycle",
]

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
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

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
    strip=False,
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
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Asterismo",
)
