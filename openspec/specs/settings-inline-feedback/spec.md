# settings-inline-feedback Specification

## Purpose

Defines inline dirty/saved status confirmation, persisted per-credential configuration indicators, and non-blocking Discord webhook verification with secret-safe error reporting in the Settings view.

## Requirements

### Requirement: Settings Dirty State and Inline Save Confirmation
`SettingsView` SHALL track unsaved form edits via a normalized snapshot and render an inline semantic status pill in the Settings topbar next to `Save Settings` for dirty, saved, and save-error states while retaining `QStatusBar` confirmation.

#### Scenario: Initial load starts clean without false dirty indicator
- **GIVEN** a `SettingsView` initialized from persisted `AppSettings` and `SecretCredentials`
- **WHEN** `load_data()` completes populating all Settings inputs
- **THEN** the form SHALL be clean (not dirty) and the topbar status pill SHALL remain hidden.

#### Scenario: Editing any setting shows unsaved indicator and reverting clears it
- **GIVEN** a clean `SettingsView` with persisted settings loaded
- **WHEN** the user modifies any preference, storage path, Long Scan variation, or credential field
- **THEN** the topbar status pill SHALL become visible with `pill-warn` styling and centralized `Unsaved changes` text, and if the user reverts the field back to its saved value, the form SHALL return to clean and hide the topbar status pill.

#### Scenario: Reset to defaults marks dirty only when values differ from saved state
- **GIVEN** a `SettingsView` whose saved settings differ from workspace defaults and whose credential fields contain saved secrets
- **WHEN** the user activates `Reset to Defaults`
- **THEN** non-secret fields SHALL populate with defaults without clearing credential fields and the topbar pill SHALL display `pill-warn` (`Unsaved changes`), whereas triggering `Reset to Defaults` when saved settings already match defaults SHALL leave the form clean with the topbar pill hidden.

#### Scenario: Saving settings displays temporary inline confirmation and retains status bar notice
- **GIVEN** a `SettingsView` inside `MainWindow` with modified settings
- **WHEN** the user clicks `Save Settings` and persistence succeeds
- **THEN** SQLite settings and `.secrets.json` SHALL persist, the form SHALL become clean, the topbar status pill SHALL transition to `pill-ok` (`Settings saved`) and automatically clear after the configured feedback duration (~3.5 seconds), `QStatusBar` SHALL still display save confirmation, and editing any field before the timer expires SHALL immediately cancel auto-clear and switch the topbar pill back to `pill-warn` (`Unsaved changes`).

#### Scenario: Persistence failure surfaces inline error without clearing dirty state
- **GIVEN** a `SettingsView` with unsaved changes and a storage path or secrets file that raises an `OSError` or persistence failure on Windows, Linux, or macOS
- **WHEN** the user clicks `Save Settings`
- **THEN** the topbar status pill SHALL display `pill-error` (`Save failed`), the form SHALL remain dirty, a sanitized error notice without secret values SHALL be emitted to the log, and `settings_saved` SHALL NOT be emitted.

### Requirement: Persisted Per-Credential Configuration Indicators
`SettingsView` SHALL display persisted per-credential status pills (`Configured` / `Not set`) alongside AcoustID API Key, AudioTag API Key, and Discord Webhook URL, updating on load and save without exposing secret values.

#### Scenario: Credential rows reflect persisted configuration state on load
- **GIVEN** `.secrets.json` containing a non-empty AcoustID API key, an empty AudioTag API key, and a whitespace-only Discord Webhook URL
- **WHEN** `SettingsView` loads data
- **THEN** AcoustID SHALL display `Configured` (`pill-ok`), AudioTag and Discord Webhook URL SHALL display `Not set` (`pill-neutral`), and raw secret values SHALL never appear in pill text or tooltips.

#### Scenario: Credential pills update on save and synchronize Scanner view badges
- **GIVEN** `SettingsView` and `ScannerView` hosted in `MainWindow` with AudioTag initially `Not set`
- **WHEN** the user types a new AudioTag API key into `SettingsView` before saving, and then clicks `Save Settings`
- **THEN** before saving, the topbar SHALL show `Unsaved changes` while the AudioTag credential pill remains `Not set`; after saving succeeds, the AudioTag pill SHALL transition to `Configured` (`pill-ok`) and `ScannerView` credential badges SHALL refresh immediately; clearing a saved credential and saving SHALL transition its pill back to `Not set` (`pill-neutral`).

### Requirement: Non-Blocking Discord Webhook Verification with Inline Feedback
`SettingsView` SHALL execute Discord webhook tests asynchronously off the Qt main thread with a disabled loading state, inline semantic result feedback, stale-result clearing on URL edit, and secret-redacted error diagnostics.

#### Scenario: Testing an empty webhook URL displays inline warning without launching a worker
- **GIVEN** a `SettingsView` where the Discord Webhook URL input is empty or whitespace-only
- **WHEN** the user clicks `Test Webhook`
- **THEN** no background worker thread SHALL be spawned, `Test Webhook` SHALL remain enabled, the inline webhook feedback pill SHALL display `pill-warn` with a centralized empty-URL prompt, and a centralized warning SHALL be emitted to the log.

#### Scenario: Testing a non-empty webhook URL runs asynchronously with loading state and success feedback
- **GIVEN** a `SettingsView` with a non-empty Discord Webhook URL (saved or unsaved)
- **WHEN** the user clicks `Test Webhook` and Discord responds with HTTP 2xx
- **THEN** `Test Webhook` SHALL immediately disable with centralized `Testing...` text, any prior webhook result pill SHALL hide, verification SHALL execute off the Qt main thread, and upon completion the inline feedback pill SHALL display `pill-ok` (`Webhook verified`), a sanitized success notice SHALL be logged, and `Test Webhook` SHALL re-enable with its default label.

#### Scenario: Webhook delivery failure displays inline error with secret-redacted diagnostics
- **GIVEN** a `SettingsView` testing a Discord Webhook URL that fails with an HTTP 4xx/5xx response, DNS/TLS/network timeout on Windows, Linux, or macOS, or an unexpected client exception containing the request URL
- **WHEN** the background webhook test completes with failure
- **THEN** the inline webhook feedback pill SHALL display `pill-error` (`Webhook failed`), its tooltip and emitted log entry SHALL contain sanitized failure diagnostics with the raw webhook URL and token replaced by `REDACTED_SECRET_PLACEHOLDER`, and `Test Webhook` SHALL re-enable cleanly.

#### Scenario: Editing the webhook URL clears stale feedback and active tests ignore overlapping clicks
- **GIVEN** a `SettingsView` that has an active webhook test in progress or is showing a completed `Webhook verified` / `Webhook failed` pill
- **WHEN** `test_discord_webhook()` is triggered again while a worker is already running, OR the user edits the Discord Webhook URL input after a test finishes
- **THEN** overlapping invocations SHALL be ignored without spawning a second thread, and editing the URL input SHALL hide the stale feedback pill and clear its tooltip.
