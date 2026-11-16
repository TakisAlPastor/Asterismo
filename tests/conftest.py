"""Pytest fixtures for UI and core integration tests."""
from __future__ import annotations

import os
from typing import Iterator
from PySide6.QtWidgets import QApplication
import pytest

from src.core.config.constants import MEMORY_DB_TARGET
from src.core.database.connection import DatabaseManager
from src.core.database.migrations import ALL_MIGRATIONS, MigrationManager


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
