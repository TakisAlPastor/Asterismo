# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller specification file for Asterismo Lost Media Suite.

Build standalone Windows x64 distribution:
    pyinstaller asterismo.spec --clean --noconfirm
"""
from __future__ import annotations

import os
from pathlib import Path

# Resolve project root from PyInstaller's injected SPECPATH or fallback
block_cipher = None
spec_root = Path(globals().get("SPECPATH", Path(__file__).parent if "__file__" in globals() else ".")).resolve()

# 1. Collect external binaries (e.g. ffmpeg.exe, fpcalc.exe)
bin_dir = spec_root / "bin"
binaries = []
if bin_dir.is_dir():
    for bin_file in bin_dir.glob("*.exe"):
        binaries.append((str(bin_file), "bin"))

# 2. Collect assets and data resources
datas = []
assets_dir = spec_root / "assets"
if assets_dir.is_dir():
    datas.append((str(assets_dir), "assets"))

# 3. Explicit hidden imports for dynamic imports and nested adapters
hidden_imports = [
    # Qt / GUI bindings
    "PySide6",
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    # Audio recognition & numerical processing
    "shazamio",
    "numpy",
    "httpx",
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
    "src.core.harvester.web_crawler",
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
    "src.ui.views.harvester_view",
    "src.ui.views.database_catalog_view",
    "src.ui.views.scanner_view",
    "src.ui.views.settings_view",
    "src.ui.views.dependency_doctor_view",
    "src.ui.workers.harvester_worker",
    "src.ui.workers.catalog_worker",
    "src.ui.workers.matcher_worker",
    "src.ui.workers.doctor_worker",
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
        "scipy",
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
    upx=True,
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
    upx=True,
    upx_exclude=[],
    name="Asterismo",
)
