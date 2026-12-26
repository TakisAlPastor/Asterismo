# Tasks

## 1. Centralized Worker Lifecycle Helper & Hardening (TDD)

- [x] 1.1 (Red -> Green) Add unit tests in `tests/unit/test_worker_lifecycle.py` for `attach_worker_lifecycle(thread, worker, *, start_slot, on_teardown)` covering parentless `moveToThread`, atomic pre-mutation validation (raises `ValueError` for parented worker and `AttributeError` when `worker.finished` is absent without moving thread or connecting signals), `Qt.ConnectionType.DirectConnection` to `thread.quit` (fast pre-`exec()` exit), absence of `worker.deleteLater()`, and zero `weakref` leak after main-thread teardown; implement `attach_worker_lifecycle()` in `src/ui/workers/lifecycle.py` and verify with `.venv/bin/pytest tests/unit/test_worker_lifecycle.py`.
- [x] 1.2 (Red -> Green) Add unit tests in `tests/unit/test_worker_lifecycle.py` for: (a) `shutdown_qthread()` recording `was_running`, joining a valid already-stopped `QThread` via `wait()`, detaching and returning `False` immediately without double-blocking when `not was_running` and `wait()` times out, and passing `timeout_ms=0` (returning actual `bool`) in the post-connect race guard; (b) `_cleanup_detached()` catching `(RuntimeError, TypeError)` on `thread.finished.disconnect()`, finalizing via `finalize_finished_qthread()`, and destroying `worker` on the main thread without calling `worker.deleteLater()`; and (c) `finalize_finished_qthread()` calling `thread.setParent(None)` before retaining `(thread, worker)` in `_DETACHED_THREADS` on `wait()` timeout; update `src/ui/workers/lifecycle.py` and verify with `.venv/bin/pytest tests/unit/test_worker_lifecycle.py`.
- [x] 1.3 (Red -> Green) Add a bounded concurrent stress/regression test in `tests/unit/test_worker_lifecycle.py` that repeatedly finishes background `QThread` workers while the main thread constructs `QLineEdit` widgets, sets text, and connects signals, verifying zero deadlock and zero worker `weakref` leaks with `.venv/bin/pytest tests/unit/test_worker_lifecycle.py`.

## 2. Migrate Catalog, Scanner, and Harvester Views

- [x] 2.1 Migrate all 3 worker launch sites (`_start_track_loader`, `_start_sync_worker`, `start_copy_to_builtin`) in `src/ui/views/database_catalog_view.py` to `attach_worker_lifecycle()`, remove `worker.deleteLater()` connections, use `self._*_thread is not None` slot-occupancy guards, add stale-sender guards in `_on_track_load_teardown`/`_on_sync_teardown`/`_on_copy_teardown`, and verify with `.venv/bin/pytest tests/unit/test_database_catalog_view.py`.
- [x] 2.2 Migrate all 4 worker launch sites (`start_candidate_verification`, `_start_candidate_ingest_worker`, `_start_catalog_sync_worker`, `start_scan`) in `src/ui/views/scanner_view.py` to `attach_worker_lifecycle()`, remove `worker.deleteLater()` connections, use `self._*_thread is not None` slot-occupancy guards, add stale-sender guards in `_on_cand_worker_teardown`/`_on_catalog_sync_teardown`/`_on_worker_teardown`, and verify with `.venv/bin/pytest tests/unit/test_scanner_view.py`.
- [x] 2.3 Migrate both worker launch sites (`start_queue_harvest`, `start_disk_build`) in `src/ui/views/harvester_view.py` to `attach_worker_lifecycle()`, remove `worker.deleteLater()` connections, use `self._worker_thread is not None` slot-occupancy guards, add stale-sender guard in `_on_worker_teardown`, and verify with `.venv/bin/pytest tests/unit/test_harvester_view.py tests/unit/test_view_worker_lifecycle.py`.

## 3. Migrate Settings and Dependency Doctor Views

- [x] 3.1 Migrate `test_discord_webhook()` in `src/ui/views/settings_view.py` to `attach_worker_lifecycle()`, remove `worker.deleteLater()`, use `self._webhook_thread is not None` occupancy guard, add stale-sender guard and explicit `del worker` in `_on_webhook_test_teardown`, and verify with `.venv/bin/pytest tests/unit/test_settings_view.py`.
- [x] 3.2 (Red -> Green) Add a regression test in `tests/unit/test_view_worker_lifecycle.py` verifying `DependencyDoctorView.start_verified_download()` -> `on_provision_completed(True, ...)` defers `start_diagnostics()` until `_on_worker_teardown()` clears the slot and does not allow the old thread's `finished` signal to tear down the new diagnostics thread; migrate `start_diagnostics()` and `start_verified_download()` in `src/ui/views/dependency_doctor_view.py` to `attach_worker_lifecycle()`, remove `worker.deleteLater()`, use `self._worker_thread is not None` in `on_provision_completed()` and launch guards, add stale-sender guard in `_on_worker_teardown()`, and verify with `.venv/bin/pytest tests/unit/test_dependency_doctor.py tests/unit/test_doctor_worker.py tests/unit/test_view_worker_lifecycle.py`.

## 4. End-to-End Lifecycle & Full Suite Verification

- [x] 4.1 Confirm zero remaining `finished.connect(...deleteLater)` usages in `src/ui/`, run `test_main_window_close_shuts_down_multi_worker_catalog_and_scanner_views_boundedly` for 50 consecutive iterations under a per-iteration timeout without hanging, and execute the full test suite (`.venv/bin/pytest`) reporting actual results.

## Workflow follow-up

- Archive the change (`openspec archive`) after implementation and full test verification are complete.
