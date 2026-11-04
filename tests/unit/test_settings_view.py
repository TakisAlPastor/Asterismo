"""Unit tests for SettingsView configuration and webhook testing."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch
from PySide6.QtWidgets import QApplication

from src.core.config.constants import (
    DEFAULT_LONG_SCAN_SEMITONE_STEPS,
    DEFAULT_LONG_SCAN_SPEED_DRIFT_STEPS,
)
from src.core.config.models import (
    AppSettings,
    ScanMode,
    SecretCredentials,
    ThemeMode,
    WorkspacePaths,
)
from src.core.config.secrets_store import SecretsStore
from src.core.database.settings_repository import SettingsRepository
from src.core.notifications.discord_webhook import DiscordWebhookService
from src.ui.views.settings_view import SettingsView


def test_settings_view_load_and_save(qapp: QApplication, tmp_path: Path) -> None:
    """Verify SettingsView loads and persists long scan presets, scan mode, and credentials."""
    mock_settings_repo = MagicMock(spec=SettingsRepository)
    mock_secrets_store = MagicMock(spec=SecretsStore)

    initial_settings = AppSettings(
        paths=WorkspacePaths.default(tmp_path),
        theme=ThemeMode.DARK,
        scan_mode=ScanMode.LONG,
        long_scan_semitones=(-1.0, 1.0),
        long_scan_speed_drifts=(-2.0, 2.0),
        allow_cloud_long_scan=True,
    )
    initial_secrets = SecretCredentials(
        acoustid_api_key="key-acoustid",
        audiotag_api_key="key-audiotag",
        discord_webhook_url="https://discord.com/api/webhooks/123/abc",
    )

    mock_settings_repo.load.return_value = initial_settings
    mock_secrets_store.load.return_value = initial_secrets

    view = SettingsView(
        settings_repo=mock_settings_repo,
        secrets_store=mock_secrets_store,
        base_dir=tmp_path,
    )

    # 1. Verify fields populated on load
    assert view._theme_combo.currentText() == "dark"
    assert view._scan_combo.currentText() == "long"
    assert view._semitones_edit.text() == "-1.0, 1.0"
    assert view._speed_drifts_edit.text() == "-2.0, 2.0"
    assert view._cb_allow_cloud_long_scan.isChecked() is True
    assert view._discord_edit.text() == "https://discord.com/api/webhooks/123/abc"

    # 2. Modify values in UI
    view._scan_combo.setCurrentText("both")
    view._semitones_edit.setText("-0.5, 0.5, 1.5")
    view._speed_drifts_edit.setText("-3.0, 3.0")
    view._cb_allow_cloud_long_scan.setChecked(False)
    view._discord_edit.setText("https://discord.com/api/webhooks/999/xyz")

    # 3. Save data
    saved_signals: list[AppSettings] = []
    view.settings_saved.connect(saved_signals.append)

    view.save_data()

    assert len(saved_signals) == 1
    saved_settings = saved_signals[0]
    assert saved_settings.scan_mode == ScanMode.BOTH
    assert saved_settings.long_scan_semitones == (-0.5, 0.5, 1.5)
    assert saved_settings.long_scan_speed_drifts == (-3.0, 3.0)
    assert saved_settings.allow_cloud_long_scan is False

    mock_settings_repo.save.assert_called_once_with(saved_settings)
    mock_secrets_store.save.assert_called_once()
    saved_secrets = mock_secrets_store.save.call_args[0][0]
    assert saved_secrets.discord_webhook_url == "https://discord.com/api/webhooks/999/xyz"


def test_settings_view_reset_defaults(qapp: QApplication, tmp_path: Path) -> None:
    """Verify reset_defaults restores default permutation steps and cloud guard."""
    mock_settings_repo = MagicMock(spec=SettingsRepository)
    mock_secrets_store = MagicMock(spec=SecretsStore)

    mock_settings_repo.load.return_value = AppSettings(
        paths=WorkspacePaths.default(tmp_path),
        scan_mode=ScanMode.LONG,
        long_scan_semitones=(-3.0,),
        long_scan_speed_drifts=(5.0,),
        allow_cloud_long_scan=True,
    )
    mock_secrets_store.load.return_value = SecretCredentials()

    view = SettingsView(
        settings_repo=mock_settings_repo,
        secrets_store=mock_secrets_store,
        base_dir=tmp_path,
    )

    view.reset_defaults()

    assert view._scan_combo.currentText() == "quick"
    assert view._cb_allow_cloud_long_scan.isChecked() is False
    assert view._semitones_edit.text() == ", ".join(str(s)
                                                    for s in DEFAULT_LONG_SCAN_SEMITONE_STEPS)
    assert view._speed_drifts_edit.text() == ", ".join(str(d)
                                                       for d in DEFAULT_LONG_SCAN_SPEED_DRIFT_STEPS)


def test_settings_view_test_webhook_button(qapp: QApplication, tmp_path: Path) -> None:
    """Verify test_discord_webhook handles empty URLs and dispatches notifications via DiscordWebhookService."""
    mock_settings_repo = MagicMock(spec=SettingsRepository)
    mock_secrets_store = MagicMock(spec=SecretsStore)

    mock_settings_repo.load.return_value = AppSettings(
        paths=WorkspacePaths.default(tmp_path))
    mock_secrets_store.load.return_value = SecretCredentials()

    view = SettingsView(
        settings_repo=mock_settings_repo,
        secrets_store=mock_secrets_store,
        base_dir=tmp_path,
    )

    # 1. Empty URL
    view._discord_edit.setText("")
    ok, msg = view.test_discord_webhook()
    assert ok is False
    assert "empty" in msg.lower()

    # 2. Configured URL with success
    view._discord_edit.setText("https://discord.com/api/webhooks/123/valid")
    with patch.object(
        DiscordWebhookService,
        "send_test_notification_sync",
        return_value=(True, "Webhook test delivered successfully."),
    ) as mock_send:
        ok, msg = view.test_discord_webhook()
        assert ok is True
        assert "delivered" in msg.lower()
        mock_send.assert_called_once()
