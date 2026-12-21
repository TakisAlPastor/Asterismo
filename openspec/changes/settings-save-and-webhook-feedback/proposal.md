# Proposal

## Why

When users update API keys, the Discord webhook URL, or workspace preferences in `SettingsView` and click `Save Settings`, nothing visibly changes inside the Settings screen—confirmation is limited to a 3-second message in the bottom `QStatusBar` and an entry in the collapsed-by-default `LogConsole`. Additionally, `Test Webhook` blocks the Qt main thread synchronously and writes its result only to the hidden log console, leaving users unsure whether credentials were saved or valid.

## What Changes

- Track dirty form state in `SettingsView` via a normalized form snapshot and display an inline semantic status pill in the Settings topbar next to `Save Settings`: `pill-warn` (`Unsaved changes`) when modified, clearing cleanly if reverted to saved values, transitioning to `pill-ok` (`Settings saved`) upon saving and auto-clearing after ~3.5 seconds while retaining `QStatusBar` confirmation, and showing `pill-error` (`Save failed`) without clearing dirty state if persistence fails.
- Add persisted per-credential inline status pills (`Configured` [`pill-ok`] / `Not set` [`pill-neutral`]) in an aligned Cloud Recognition & Notifications layout for AcoustID API Key, AudioTag API Key, and Discord Webhook URL, updating on load/save and refreshing `ScannerView` credential badges on save without displaying or logging secret values.
- Move `Test Webhook` off the Qt main thread onto a lightweight background worker (`WebhookTestWorker`) with cooperative cancellation, disabled loading state (`Testing...`), inline semantic result feedback (`Webhook verified` / `Webhook failed` / empty-URL warning), and URL-redacted error/log diagnostics.
- Centralize all new and existing hardcoded `SettingsView` labels, tooltips, and feedback copy in `src/ui/strings.py`, reusing existing Light and Dark `pill-*` tokens from `src/ui/theme.py` per `DESIGN.md`.

## Capabilities

### New Capabilities
- `settings-inline-feedback`: Dirty/saved topbar status tracking, persisted per-credential configuration pills, and non-blocking inline Discord webhook verification with redacted diagnostics in Settings.

### Modified Capabilities
- `workbench-ingestion-ux`: Extend Settings view UX with inline save confirmation, aligned credential status indicators, and centralized strings across Light and Dark themes.
- `qt-worker-and-process-lifecycle`: Include `SettingsView`'s webhook test `QThread` worker and save-feedback timer in `MainWindow.closeEvent()`'s deterministic bounded shutdown sequence.

## Impact

- Core & Constants: `src/core/config/constants.py` (`SETTINGS_SAVED_FEEDBACK_DURATION_MS`), `src/core/notifications/discord_webhook.py` (webhook URL redaction in error strings).
- UI & Workers: `src/ui/views/settings_view.py`, `src/ui/workers/webhook_worker.py` (exported in `src/ui/workers/__init__.py`), `src/ui/main_window.py` (`closeEvent` shutdown wiring and `ScannerView.refresh_credential_status()` on save), `src/ui/strings.py` (reusing existing `pill-*` tokens in `src/ui/theme.py`).
- Tests: `tests/unit/test_discord_webhook.py`, `tests/unit/test_webhook_worker.py`, `tests/unit/test_settings_view.py`, `tests/unit/test_window_lifecycle.py`.

## Non-Goals

- Auto-saving settings on every keystroke.
- Modal confirmation popups when saving settings.
- Migrating secret storage from `.secrets.json` to OS keyrings.
- Live remote validation of AcoustID or AudioTag API keys against external endpoints.

## Key Risks

- **Accidental secret exposure:** Mitigate by redacting raw webhook URLs from `httpx` errors/logs/tooltips and never placing API keys or webhook URLs in status pills or tooltips.
- **False dirty states:** Mitigate by suppressing dirty tracking during `load_data()` and comparing normalized snapshots so `reset_defaults()` marks dirty only when values differ from saved state.
- **Orphaned webhook thread on window close:** Mitigate by wiring cooperative cancellation and bounded teardown into `MainWindow.closeEvent()`.
