"""Unit tests for SettingsRepository."""
from __future__ import annotations

import json
from pathlib import Path

from src.core.config.constants import APP_SETTINGS_ROW_KEY
from src.core.config.models import (
    AppSettings,
    ScanMode,
    ThemeMode,
    WorkspacePaths,
)
from src.core.database.connection import DatabaseManager
from src.core.database.settings_repository import SettingsRepository


def test_settings_repository_returns_defaults_when_empty(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify load() returns AppSettings.default when table is empty."""
    repo = SettingsRepository(memory_db, base_dir=tmp_path)

    settings = repo.load()

    expected = AppSettings.default(tmp_path)
    assert settings.theme == expected.theme
    assert settings.scan_mode == expected.scan_mode
    assert settings.paths == expected.paths


def test_settings_repository_save_and_load_roundtrip(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify save() upserts AppSettings and load() faithfully restores them."""
    repo = SettingsRepository(memory_db, base_dir=tmp_path)

    custom_paths = WorkspacePaths(
        db_dir=tmp_path / "custom_db",
        output_dir=tmp_path / "custom_out",
        logs_dir=tmp_path / "custom_logs",
        bin_dir=tmp_path / "custom_bin",
        archive_dir=tmp_path / "custom_archive",
    )
    custom_settings = AppSettings(
        paths=custom_paths,
        theme=ThemeMode.LIGHT,
        scan_mode=ScanMode.LONG,
        split_long_audio=False,
        split_threshold_seconds=900,
        split_segment_seconds=450,
        max_concurrent_downloads=8,
        fp_worker_count=6,
        keep_downloaded_audio=True,
    )

    repo.save(custom_settings)
    loaded = repo.load()

    assert loaded.theme == ThemeMode.LIGHT
    assert loaded.scan_mode == ScanMode.LONG
    assert loaded.split_long_audio is False
    assert loaded.split_threshold_seconds == 900
    assert loaded.split_segment_seconds == 450
    assert loaded.max_concurrent_downloads == 8
    assert loaded.fp_worker_count == 6
    assert loaded.keep_downloaded_audio is True
    assert loaded.paths.db_dir == tmp_path / "custom_db"
    assert "input_dir" not in loaded.paths.to_dict()

    custom_settings.theme = ThemeMode.SYSTEM
    repo.save(custom_settings)
    updated = repo.load()
    assert updated.theme == ThemeMode.SYSTEM


def test_settings_repository_loads_legacy_input_dir_and_omits_on_save(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify legacy app_settings JSON with input_dir loads cleanly and drops it on save."""
    repo = SettingsRepository(memory_db, base_dir=tmp_path)

    legacy_payload = {
        "paths": {
            "input_dir": str(tmp_path / "legacy_input"),
            "db_dir": str(tmp_path / "db"),
            "archive_dir": str(tmp_path / "archive"),
            "output_dir": str(tmp_path / "output"),
            "logs_dir": str(tmp_path / "logs"),
        },
        "theme": "dark",
    }
    repo.set_value(APP_SETTINGS_ROW_KEY, json.dumps(legacy_payload))

    loaded = repo.load()
    assert loaded.paths.db_dir == tmp_path / "db"
    assert loaded.paths.archive_dir == tmp_path / "archive"
    assert loaded.paths.output_dir == tmp_path / "output"
    assert loaded.paths.logs_dir == tmp_path / "logs"

    loaded.paths.ensure_directories()
    assert not (tmp_path / "legacy_input").exists()
    assert not (tmp_path / "input").exists()

    repo.save(loaded)
    persisted_raw = repo.get_value(APP_SETTINGS_ROW_KEY)
    assert persisted_raw is not None
    persisted = json.loads(persisted_raw)
    assert "input_dir" not in persisted["paths"]


def test_settings_repository_sql_injection_prevented(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """Verify that SQL injection payloads are safely stored as literal values."""
    repo = SettingsRepository(memory_db, base_dir=tmp_path)

    malicious_key = "test_key'; DROP TABLE app_settings; --"
    malicious_payload = json.dumps({"value": "admin' OR '1'='1"})

    repo.set_value(malicious_key, malicious_payload)
    read_back = repo.get_value(malicious_key)

    assert read_back == malicious_payload
    row = memory_db.query_one(
        "SELECT count(*) as cnt FROM sqlite_master WHERE type='table' AND name='app_settings'"
    )
    assert row is not None and row["cnt"] == 1
