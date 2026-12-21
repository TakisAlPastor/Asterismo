# Tasks

## Chat Session Execution Map

> Reference guide for pacing implementation across chat sessions to maximize relevant context reuse without paying for unnecessary token history:
>
> - **Session 1 (Core, Strings & Worker Backend — Groups 1 & 2):** Execute Groups 1 and 2 in the **same chat session**. Group 2 (`WebhookTestWorker`) directly consumes `redact_webhook_url`, `DiscordWebhookService`, and `src/ui/strings.py` touched in Group 1 across a compact ~4-file footprint.
> - **Session 2 — Start a New Chat (SettingsView UI, MainWindow Lifecycle & Verification — Groups 3, 4 & 5):** Start a **new chat session** for Group 3. `SettingsView` (510+ lines) only depends on the public contracts from Groups 1–2 and does not need their test/debug transcript. Keep Group 4 in the **same session as Group 3** so `settings_view.py` and `test_settings_view.py` stay hot in context without re-reading. Run Group 5 at the end of Session 2 (or open a **lightweight new chat** for Group 5 only if Session 2's context grows heavy).

## 1. Constants, Centralized Strings, and Secret-Safe Webhook Redaction *(Session 1 — Same chat as Group 2)*

- [x] 1.1 Add `SETTINGS_SAVED_FEEDBACK_DURATION_MS = 3500` to `src/core/config/constants.py` and centralize all new and existing hardcoded `SettingsView` labels, tooltips, buttons, feedback pill copy (`Unsaved changes`, `Settings saved`, `Save failed`, `Configured`, `Not set`, `Testing...`, `Webhook verified`, `Webhook failed`, empty-URL warning), and log templates in `src/ui/strings.py`; verify with `pytest tests/unit/test_config_and_secrets.py`.
- [x] 1.2 (TDD) Write failing unit tests in `tests/unit/test_discord_webhook.py` for `redact_webhook_url(...)` and secret-redacted `DiscordWebhookService` error messages (covering raw webhook URLs embedded in `httpx.RequestError`, HTTP 4xx/5xx error responses, and Discord webhook URL regex patterns), then implement `redact_webhook_url` and error sanitization in `src/core/notifications/discord_webhook.py` and verify `pytest tests/unit/test_discord_webhook.py` passes.

## 2. Non-Blocking WebhookTestWorker with Cooperative Cancellation *(Session 1 — Continue in same chat as Group 1)*

- [x] 2.1 (TDD) Write failing unit tests in `tests/unit/test_webhook_worker.py` covering `WebhookTestWorker` success and failure `test_completed(bool, str)` emissions with an injected fake service factory, secret URL redaction in failure details, pre-start and mid-flight cooperative `cancel()` interrupting an active async request/sleep without emitting `test_completed`, and guaranteed `finished` emission; then implement `WebhookTestWorker` in `src/ui/workers/webhook_worker.py`, export it in `src/ui/workers/__init__.py`, and verify `pytest tests/unit/test_webhook_worker.py` passes.

## 3. SettingsView Dirty Tracking, Persisted Credential Pills, and Operate-Mode Layout *(Session 2 — Start a new chat)*

- [ ] 3.1 (TDD / Behavioral) Write failing behavioral Qt tests in `tests/unit/test_settings_view.py` covering snapshot-based dirty tracking (`load_data()` starts clean with topbar pill hidden; editing any setting shows `pill-warn` `Unsaved changes`; reverting to saved values clears dirty state and hides pill; `reset_defaults()` marks dirty only when defaults differ from saved state without clearing secrets; successful `save_data()` transitions to `pill-ok` `Settings saved`, auto-clears after `SETTINGS_SAVED_FEEDBACK_DURATION_MS`, and cancels auto-clear if edited mid-timer; persistence `OSError` shows `pill-error` `Save failed`, preserves dirty state, emits sanitized log, and skips `settings_saved`), then implement `_SettingsFormSnapshot`, `_saved_feedback_timer`, `_set_pill_class`, topbar status pill, save error handling, and centralized strings in `src/ui/views/settings_view.py` and verify `pytest tests/unit/test_settings_view.py` passes.
- [ ] 3.2 (TDD / Behavioral + `/impeccable`) Write failing behavioral Qt tests in `tests/unit/test_settings_view.py` for persisted per-credential status pills (`Configured` [`pill-ok`] / `Not set` [`pill-neutral`] for AcoustID API Key, AudioTag API Key, and Discord Webhook URL; reflect saved `.secrets.json` state on load and save only; never expose raw secret values in pill text or tooltips), then refactor the Cloud Recognition & Notifications section in `src/ui/views/settings_view.py` into the aligned 4-column layout (`Label` | `Status Pill` | `QLineEdit` | `Show/Hide`) with dedicated Row 3 for `Test Webhook` + inline feedback pill and centralized strings per `DESIGN.md`, and verify `pytest tests/unit/test_settings_view.py` passes.

## 4. SettingsView Async Webhook Wiring and MainWindow Lifecycle / Cross-View Sync *(Session 2 — Continue in same chat as Group 3)*

- [ ] 4.1 (TDD / Behavioral) Write failing behavioral Qt tests in `tests/unit/test_settings_view.py` covering non-blocking `test_discord_webhook()` (empty/whitespace URL shows `pill-warn` and logs notice without spawning a thread; non-empty URL disables `Test Webhook` with `Testing...`, hides stale result pill, ignores overlapping clicks, transitions to `pill-ok` `Webhook verified` or `pill-error` `Webhook failed` with redacted tooltip/log, restores button, clears stale result pill on URL edit, supports consecutive runs without deleted-`QThread` errors, and stops timer + cancels/shuts down active worker cleanly via `request_cancel()` / `shutdown_worker()`), then wire `WebhookTestWorker`, `QThread`, `finalize_finished_qthread`, and `shutdown_qthread` in `src/ui/views/settings_view.py` and verify `pytest tests/unit/test_settings_view.py` passes.
- [ ] 4.2 (TDD / Behavioral) Write failing tests in `tests/unit/test_window_lifecycle.py` verifying `MainWindow.closeEvent()` calls `SettingsView.request_cancel()` and bounded `shutdown_worker(remaining_ms)` in deterministic cancel-terminate-wait order (including safe detachment on unresponsive webhook threads without `SIGABRT`), and verifying `MainWindow.on_settings_saved()` refreshes `ScannerView.refresh_credential_status()` while retaining `QStatusBar` confirmation; then update `src/ui/main_window.py` and verify `pytest tests/unit/test_window_lifecycle.py` passes.

## 5. Full Suite Verification and Light/Dark Visual Parity Check *(Session 2 — Same chat as Group 4, or lightweight new chat if context is heavy)*

- [ ] 5.1 Run the full test suite (`pytest`) and verify all unit and integration tests pass with zero regressions.
- [ ] 5.2 Manual visual verification (`/impeccable` Light & Dark parity): launch Asterismo in both Dark and Light themes at minimum window size (`1120x740`), edit/revert/reset/save Settings (confirming topbar `Unsaved changes` -> `Settings saved` auto-clear after ~3.5s, `QStatusBar` confirmation, and immediate `ScannerView` credential badge sync), verify aligned `Configured` / `Not set` pills in Cloud Recognition & Notifications without nested cards or horizontal overflow, and run `Test Webhook` against empty, invalid, and valid URLs confirming non-blocking UI, neutral disabled `Testing...` button state, and secret-free tooltips and logs.

## Workflow follow-up

- Archive the change after implementation and review requirements are satisfied.
- Verify archived specs and `openspec status`.
