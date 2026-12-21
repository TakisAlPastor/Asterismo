# Design

## Context

See `proposal.md` for motivation and scope. Current codebase state shaping this design:

- `src/ui/views/settings_view.py` populates all settings and secrets in `load_data()` and persists them in `save_data()`, emitting only `log_requested` and `settings_saved`. It performs no dirty tracking, displays no inline save confirmation or per-credential status badges, does not catch persistence `OSError`s, and still contains hardcoded user-facing labels, tooltips, `"Show"`/`"Hide"`, `"Select Directory"`, and log strings.
- `SettingsView.test_discord_webhook()` invokes `DiscordWebhookService.send_test_notification_sync()` directly on the Qt main thread, which runs `asyncio.run(...)` with up to `DISCORD_MAX_RETRIES = 3` and `DISCORD_DEFAULT_TIMEOUT_SEC = 10.0` (blocking the UI for 10–30+ seconds on network failures or rate limits).
- `src/core/notifications/discord_webhook.py` formats `httpx.RequestError` exceptions directly into `DiscordWebhookError` messages; because `httpx` exception text can embed the request URL (which carries the Discord webhook secret token), surfacing or logging raw error strings risks leaking secrets.
- `src/ui/main_window.py` only iterates `(self._harvester_view, self._catalog_view, self._scanner_view)` inside `closeEvent()`, excluding `self._settings_view`, and `on_settings_saved()` calls `self._scanner_view.reload_databases()` without calling `self._scanner_view.refresh_credential_status()`.
- `src/ui/theme.py` already defines `QLabel[class="pill-ok"]`, `pill-warn`, `pill-error`, `pill-neutral`, and `pill-accent` with full Light and Dark palette parity (`DESIGN.md`), and `src/ui/workers/lifecycle.py` already provides `is_thread_running`, `shutdown_qthread`, and `finalize_finished_qthread`.

## Goals / Non-Goals

**Goals:**
- Provide deterministic, false-positive-free dirty tracking and inline save/error feedback in `SettingsView` while retaining `QStatusBar` confirmation.
- Surface persisted per-credential configuration status (`Configured` / `Not set`) in an aligned Operate-mode layout matching `DESIGN.md`, and synchronize `ScannerView` credential badges immediately on save.
- Execute Discord webhook verification off the Qt main thread with rapid cooperative cancellation, bounded shutdown in `MainWindow.closeEvent()`, and secret-redacted diagnostics.
- Centralize all new and existing hardcoded `SettingsView` copy in `src/ui/strings.py` without introducing new theme tokens or third-party dependencies.

**Non-Goals:**
- Auto-saving on edit, modal save confirmation dialogs, OS keyring migration, or live remote AcoustID/AudioTag API key validation (see `proposal.md`).
- Refactoring `DiscordWebhookService` retry/rate-limit semantics beyond secret URL redaction.

## Decisions

### 1. Normalized Snapshot Dirty Tracking & Auto-Clear Timer
- **Choice**: Define `SETTINGS_SAVED_FEEDBACK_DURATION_MS: int = 3500` in `src/core/config/constants.py`. Maintain a frozen `_SettingsFormSnapshot` dataclass in `SettingsView` capturing normalized values of every editable control (trimmed path strings, combo values, spinbox integers, variation strings, and SHA-256 hex digests of trimmed secret fields so duplicate plaintext secrets are not retained in Python heap).
- Guard `load_data()` and `reset_defaults()` with `_suppress_dirty_tracking: bool` while populating widgets, then either capture `_saved_snapshot` (`load_data()`) or run a single `_update_dirty_state()` comparison (`reset_defaults()`).
- Connect change signals on all editable controls (`textChanged`, `currentTextChanged`, `valueChanged`) to `_on_form_field_changed()`, which compares `self._capture_form_snapshot() != self._saved_snapshot`:
  - Dirty: stop `_saved_feedback_timer`, show `_save_status_pill` as `pill-warn` (`Unsaved changes`).
  - Clean (user reverted edit back to saved value): hide `_save_status_pill`.
- On `save_data()`: wrap `paths.ensure_directories()`, `self._settings_repo.save(settings)`, and `self._secrets_store.save(secrets)` in error handling. On failure (`OSError` or persistence exception), show `_save_status_pill` as `pill-error` (`Save failed`), leave `_saved_snapshot` untouched (preserving dirty state), emit a sanitized log entry without secrets, and skip `settings_saved`. On success, refresh `_saved_snapshot`, refresh credential pills from saved secrets, show `pill-ok` (`Settings saved`), start single-shot `_saved_feedback_timer` (`SETTINGS_SAVED_FEEDBACK_DURATION_MS`), and emit `log_requested` + `settings_saved`.
- **Alternatives considered**: A boolean `_is_dirty` flag was rejected because reverting an edit back to the saved value would leave a stuck `Unsaved changes` badge, and `reset_defaults()` would require fragile manual field-by-field diffs.

### 2. Persisted Credential Status Pills & Cross-View Sync
- **Choice**: Render per-credential pills (`Configured` [`pill-ok`] / `Not set` [`pill-neutral`]) reflecting **persisted** `.secrets.json` presence, refreshed on `load_data()` and successful `save_data()`. Update `MainWindow.on_settings_saved()` to call `self._scanner_view.refresh_credential_status()` when `self._scanner_view is not None`.
- **Alternatives considered**:
  - *Live-typing green `Configured`*: rejected because turning green before saving misleads users into navigating away without clicking `Save Settings`.
  - *Per-row amber `Unsaved` state*: rejected per `DESIGN.md`'s Quarantined Semantics Rule—keeping caution amber focused in the single topbar `Unsaved changes` pill avoids visual noise while keeping Settings pills 1:1 with persisted truth in `ScannerView`.

### 3. Operate-Mode Layout & Visual Parity (`/impeccable` + `DESIGN.md`)
- **Choice**:
  - **Topbar**: `[ Settings ] <stretch> [ _save_status_pill ] [ Reset to Defaults ] [ Save Settings (primary) ]`.
  - **Cloud Recognition & Notifications (`_secrets_grid`)**: 3 aligned columns (`setColumnStretch(2, 1)`) with flush right edges across rows 0–2:
    - Col 0: Field label (`AcoustID API Key`, `AudioTag API Key`, `Discord Webhook URL`)
    - Col 1: Persisted status pill (`Configured` / `Not set`), aligned vertically for rapid scanning
    - Col 2: Password-masked `QLineEdit` with an inline trailing SVG eye/eye-off visibility toggle action (`QLineEdit.ActionPosition.TrailingPosition`, retinted via `SettingsView.apply_theme()`); Row 2 pairs the Discord URL `QLineEdit` horizontally with `[ Test Webhook ]` on the right so all three rows align flush to the right edge.
  - **Inline Webhook Feedback Row (Row 3, Col 2)**: `_webhook_feedback_pill` sits directly below the Discord URL field (collapsed to zero height when hidden), keeping the URL input uncramped at minimum window width (`1120x740`), avoiding nested bordered cards (Flat Separation Rule), and dropping primary accent to neutral disabled styling when `Testing...` is active (Accent Drop Rule).
  - Add `_set_pill_class(label: QLabel, pill_class: str)` calling `unpolish`/`polish` (matching `ScannerView._set_pill_class`) so dynamic class transitions repaint cleanly in both Light and Dark themes.
  - Move all new and existing hardcoded `SettingsView` labels, tooltips, buttons, and log templates to `src/ui/strings.py`.

### 4. Non-Blocking `WebhookTestWorker` & Qt Threading/Lifecycle Boundaries
- **Choice**: Create `src/ui/workers/webhook_worker.py` defining `WebhookTestWorker(QObject)` (exported in `src/ui/workers/__init__.py`) with signals `test_completed = Signal(bool, str)` and `finished = Signal()`.
- Accept `webhook_url: str` and optional `service_factory: Callable[[str], DiscordWebhookService] | None = None` (defaulting to `DiscordWebhookService`) so unit tests run hermetically without real network I/O.
- Inside `run()` (executing on the dedicated background `QThread`), create a private `asyncio` event loop and run `service.send_test_notification()` as a tracked `asyncio.Task`, storing `(loop, task)` under a `threading.Lock`. `cancel()` sets `self._cancel_event` and calls `loop.call_soon_threadsafe(task.cancel)` under the lock, aborting in-flight `httpx.AsyncClient` I/O and retry sleeps within milliseconds on Windows, Linux, and macOS while letting `finally: await client.aclose()` clean up sockets. When `_cancel_event.is_set()`, suppress `test_completed` and always emit `finished`.
- In `SettingsView`:
  - Empty/whitespace URL short-circuits on the main thread with `pill-warn` + centralized log without spawning a `QThread`.
  - Non-empty URL guards against re-entrancy (`is_thread_running(self._webhook_thread)`) and `_shutting_down`, disables `_test_webhook_btn` with `"Testing..."`, hides any stale `_webhook_feedback_pill`, and launches `QThread` + `WebhookTestWorker`.
  - Connect worker signals exclusively to `@Slot` methods (`_on_webhook_test_completed`, `_on_webhook_test_teardown`, never lambdas) for deterministic disconnection. Normal teardown calls `finalize_finished_qthread(thread, worker=worker)` before clearing references and restoring `_test_webhook_btn`.
  - Editing `_discord_edit` immediately hides `_webhook_feedback_pill` and clears its tooltip so stale verification results never linger next to a modified URL.
  - Implement `request_cancel()` (sets `_shutting_down = True`, stops `_saved_feedback_timer`, calls `worker.cancel()`) and `shutdown_worker(timeout_ms: int = WORKER_SHUTDOWN_TIMEOUT_MS) -> bool` (calls `request_cancel()`, disconnects signals, delegates to `shutdown_qthread(...)`).
  - Add `self._settings_view` to `MainWindow.closeEvent()`'s `views` list so Settings participates in the shared monotonic cancel → terminate → wait budget.

### 5. Secret URL Redaction
- **Choice**: Add `redact_webhook_url(text: str, webhook_url: str = "") -> str` in `src/core/notifications/discord_webhook.py` replacing both the exact `webhook_url` (when non-empty) and any `https?://\S*discord(?:app)?\.com/api/webhooks/\S+` match with `REDACTED_SECRET_PLACEHOLDER`.
- Apply `redact_webhook_url` inside `DiscordWebhookService._post_with_retry()` error construction, inside `WebhookTestWorker` before emitting `test_completed`, and in `SettingsView` before setting `_webhook_feedback_pill` tooltips (with bounded tooltip length) or emitting `log_requested`.
- **Alternatives considered**: Sanitizing only in `SettingsView` was rejected because `DiscordWebhookService.send_match_alert()` also logs `DiscordWebhookError` warnings in `src/core`.

### 6. SQLite Schema Migrations & PyInstaller Packaging
- **SQLite**: No schema changes; the database remains at schema V5 (`library_sources`). No migration or rollback steps are required.
- **PyInstaller**: Pure Python/PySide6 additions using existing bundled packages (`httpx`, `PySide6`, stdlib `asyncio`/`hashlib`/`re`); zero `.spec` changes, hidden imports, or platform-specific binary changes are required across Windows, Linux, or macOS.

## Risks / Trade-offs

- **Secret leakage through `httpx` or proxy error bodies** → Centralize redaction in `redact_webhook_url()` across both `DiscordWebhookService` and `WebhookTestWorker`, and never include raw API keys or webhook URLs in status pills, tooltips, or logs.
- **Stale verification pill after editing the webhook URL** → Clear and hide `_webhook_feedback_pill` on `_discord_edit.textChanged`.
- **False dirty states on initial load, whitespace, or reset** → Suppress dirty evaluation during `load_data()` / `reset_defaults()`, normalize whitespace in `_SettingsFormSnapshot`, and compare against `_saved_snapshot`.
- **Save failure masking unsaved edits** → Catch persistence errors in `save_data()`, render `pill-error` (`Save failed`), retain `_saved_snapshot` so dirty state stays accurate, and skip `settings_saved`.
- **Orphaned `QThread` or late `QTimer` callback on window close** → Stop `_saved_feedback_timer` and cancel `WebhookTestWorker` via `SettingsView.request_cancel()` and `shutdown_worker()` wired into `MainWindow.closeEvent()`, falling back to `shutdown_qthread()` detachment if a socket stalls.
