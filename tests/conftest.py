"""Pytest fixtures for UI and core integration tests."""
from __future__ import annotations

import os
from typing import Iterator
from PySide6.QtWidgets import QApplication
import pytest

from src.core.config.constants import (
    DEP_KEY_FFMPEG,
    DEP_KEY_FFPROBE,
    MEMORY_DB_TARGET,
)
from src.core.database.connection import DatabaseManager
from src.core.database.migrations import ALL_MIGRATIONS, MigrationManager
from src.core.process.binary_locator import BinaryLocator


def skip_if_missing_binaries(
    *binary_keys: str,
    locator: BinaryLocator | None = None,
) -> None:
    """Skip the active test cleanly when any required external binary is unavailable."""
    active_locator = locator or BinaryLocator()
    missing = [key for key in binary_keys if active_locator.locate(key) is None]
    if missing:
        pytest.skip(
            f"Required external binary not available in test environment: {', '.join(missing)}"
        )


@pytest.fixture
def require_ffmpeg() -> None:
    """Skip test if ffmpeg is unavailable in local bin/ or system PATH."""
    skip_if_missing_binaries(DEP_KEY_FFMPEG)


@pytest.fixture
def require_ffmpeg_and_ffprobe() -> None:
    """Skip test if ffmpeg or ffprobe is unavailable in local bin/ or system PATH."""
    skip_if_missing_binaries(DEP_KEY_FFMPEG, DEP_KEY_FFPROBE)


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    """Session-level offscreen QApplication fixture for headless UI testing."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


@pytest.fixture
def memory_db() -> Iterator[DatabaseManager]:
    """Fresh in-memory SQLite database with all schema migrations applied."""
    db = DatabaseManager(MEMORY_DB_TARGET)
    MigrationManager(db, migrations=ALL_MIGRATIONS).apply_all()
    yield db
    db.close()
