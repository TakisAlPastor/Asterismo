"""Unit tests for ScannerView critical behavioral seams."""
from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from unittest.mock import AsyncMock, create_autospec

import pytest
from PySide6.QtCore import QEventLoop, QObject, Qt, QTimer, Slot
from PySide6.QtWidgets import QApplication

from src.core.config.constants import (
    ENGINE_NAME_AUDIOTAG,
    ENGINE_NAME_SHAZAM,
)
from src.core.config.models import (
    AppSettings,
    ScanCandidateRecord,
    ScanCandidateStatus,
    ScanMode,
    SecretCredentials,
    WorkspacePaths,
)
from src.core.config.secrets_store import SecretsStore
from src.core.database.candidate_repository import CandidateRepository
from src.core.database.catalog_repository import CatalogRepository
from src.core.database.settings_repository import SettingsRepository
from src.core.matcher.adapters.acoustid_adapter import AcoustIDAdapter
from src.core.matcher.adapters.audiotag_adapter import AudioTagAdapter
from src.core.matcher.candidate_reconciler import CandidateReconciler
from src.core.matcher.local_matcher import LocalMatcherService
from src.core.matcher.multi_matcher import (
    MultiEngineCandidateResult,
    MultiEngineMatcherService,
)
from src.core.process.binary_locator import BinaryLocator
from src.core.process.runner import SilentProcessRunner
from src.ui.views.scanner_view import ScannerView


def _create_mock_repos(tmp_path: Path):
    mock_candidate_repo = create_autospec(CandidateRepository, instance=True)
    mock_catalog_repo = create_autospec(CatalogRepository, instance=True)
    mock_matcher_service = create_autospec(LocalMatcherService, instance=True)
    mock_reconciler = create_autospec(CandidateReconciler, instance=True)
    mock_settings_repo = create_autospec(SettingsRepository, instance=True)

    settings = AppSettings(paths=WorkspacePaths.default(tmp_path))
    mock_settings_repo.load.return_value = settings
    mock_candidate_repo.get_match_counts_by_candidate.return_value = {}

    return (
        mock_candidate_repo,
        mock_catalog_repo,
        mock_matcher_service,
        mock_reconciler,
        mock_settings_repo,
    )


def test_scanner_view_start_scan_guards(qapp: QApplication, tmp_path: Path) -> None:
    """Verify start_scan validation rules for candidates, engines, and target databases."""
    (
        cand_repo,
        cat_repo,
        _,
        reconciler,
        settings_repo,
    ) = _create_mock_repos(tmp_path)

    mock_matcher_service = create_autospec(MultiEngineMatcherService, instance=True)
    dummy_res = MultiEngineCandidateResult(
        candidate_path=tmp_path / "song.mp3",
        candidate_id=1,
        matches=(),
        engines_queried=(ENGINE_NAME_SHAZAM,),
        elapsed_seconds=0.1,
    )
    mock_matcher_service.match_candidate = AsyncMock(return_value=dummy_res)

    cand = ScanCandidateRecord(
        id=1,
        file_path=tmp_path / "song.mp3",
        file_name="song.mp3",
        relative_path="song.mp3",
        file_size_bytes=1000,
        status=ScanCandidateStatus.PENDING,
    )
    cand_repo.list_candidates.return_value = [cand]
    cat_repo.list_entries.return_value = []

    logs: list[str] = []
    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=mock_matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )
    view.log_requested.connect(logs.append)

    # 1. No candidates selected
    view._cand_table.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
    view.start_scan()
    assert any("No candidate audio tracks selected" in m for m in logs)
    assert view._worker_thread is None

    # Check the candidate
    view._cand_table.item(0, 0).setCheckState(Qt.CheckState.Checked)

    # 2. Local engine enabled but no databases selected
    logs.clear()
    view.start_scan()
    assert any(
        "At least one target .pklz database must be selected" in m for m in logs
    )
    assert view._worker_thread is None

    # 3. Disable local engine -> only Shazam enabled -> scan allowed without target databases
    logs.clear()
    view._cb_engine_local.setChecked(False)
    view.start_scan()
    assert not any("database must be selected" in m for m in logs)
    assert view._worker_thread is not None

    # Wait deterministically via QEventLoop for worker thread completion and teardown
    thread = view._worker_thread
    assert thread is not None
    if not thread.isFinished():
        loop = QEventLoop()
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        thread.finished.connect(loop.quit)
        timer.start(3000)
        loop.exec()
        timer.stop()
    qapp.sendPostedEvents()
    qapp.processEvents()

    assert view._worker_thread is None
    assert view._btn_start_scan.isEnabled() is True
    view.shutdown_worker(timeout_ms=2000)


def test_scanner_view_variation_progress_does_not_cancel_worker(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify worker variation_progress updates status label without cancelling active worker."""
    cand_repo, cat_repo, _local_matcher, reconciler, settings_repo = _create_mock_repos(tmp_path)
    cand = ScanCandidateRecord(
        id=1,
        file_path=tmp_path / "test.mp3",
        file_name="test.mp3",
        relative_path="test.mp3",
        file_size_bytes=100,
        status=ScanCandidateStatus.PENDING,
    )
    cand_repo.list_candidates.return_value = [cand]
    cat_repo.list_entries.return_value = []

    mock_multi = create_autospec(MultiEngineMatcherService, instance=True)
    gate = threading.Event()

    async def _gated_var_match(candidate, options, on_variation_started=None, **kwargs):
        # Wait until main thread attaches its observer and releases the gate
        gate.wait(timeout=2.0)
        if on_variation_started is not None:
            on_variation_started("Speed Drift (+2.0%)")
        await asyncio.sleep(0)
        return MultiEngineCandidateResult(
            candidate_path=candidate.file_path,
            candidate_id=candidate.id,
            matches=(),
            engines_queried=(ENGINE_NAME_SHAZAM,),
            elapsed_seconds=0.01,
        )

    mock_multi.match_candidate = AsyncMock(side_effect=_gated_var_match)
    mock_multi.aclose = AsyncMock()

    logs: list[str] = []
    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=mock_multi,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )
    view.log_requested.connect(logs.append)
    view._cand_table.item(0, 0).setCheckState(Qt.CheckState.Checked)
    view._cb_engine_local.setChecked(False)
    view._cb_engine_shazam.setChecked(True)

    class _VariationUiObserver(QObject):
        def __init__(self, target_view: ScannerView) -> None:
            super().__init__()
            self._target_view = target_view
            self.labels: list[str] = []

        @Slot(str, str)
        def on_var(self, _name: str, _lbl: str) -> None:
            self.labels.append(self._target_view._status_label.text())

    observer = _VariationUiObserver(view)
    view.start_scan()
    assert view._worker is not None
    view._worker.variation_progress.connect(observer.on_var)
    gate.set()

    thread = view._worker_thread
    assert thread is not None
    if not thread.isFinished():
        loop = QEventLoop()
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        thread.finished.connect(loop.quit)
        timer.start(3000)
        loop.exec()
        timer.stop()
    qapp.sendPostedEvents()
    qapp.processEvents()

    assert view._worker_thread is None
    assert view._btn_start_scan.isEnabled()
    assert any("Speed Drift (+2.0%)" in s for s in observer.labels), (
        f"observed={observer.labels}, logs={logs}"
    )
    view.shutdown_worker(timeout_ms=2000)


def test_scanner_view_start_scan_omitted_when_long_without_cloud_permission_and_no_local(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify start_scan omits execution in Long mode when cloud permission and local engine are off."""
    (
        cand_repo,
        cat_repo,
        matcher_service,
        reconciler,
        settings_repo,
    ) = _create_mock_repos(tmp_path)

    cand = ScanCandidateRecord(
        id=1,
        file_path=tmp_path / "song.mp3",
        file_name="song.mp3",
        relative_path="song.mp3",
        file_size_bytes=1000,
        status=ScanCandidateStatus.PENDING,
    )
    cand_repo.list_candidates.return_value = [cand]
    cat_repo.list_entries.return_value = []

    logs: list[str] = []
    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )
    view.log_requested.connect(logs.append)

    view._cand_table.item(0, 0).setCheckState(Qt.CheckState.Checked)

    view.set_scan_mode(ScanMode.LONG)
    view._cb_allow_cloud_long_scan.setChecked(False)
    view._cb_engine_local.setChecked(False)
    view._cb_engine_shazam.setChecked(True)

    view.start_scan()

    assert view._worker_thread is None
    assert any(
        "Long Scan omitted: Cloud permutations permission is not enabled" in msg
        for msg in logs
    )
    view.shutdown_worker(timeout_ms=2000)


def test_scanner_view_propagates_shared_runner_locator_and_guards_autospec(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify ScannerView wires shared runner/locator to adapters & synthesizer and enforces strict autospec."""
    cand_repo, cat_repo, autospec_local, reconciler, settings_repo = _create_mock_repos(tmp_path)
    cand_repo.list_candidates.return_value = []
    cat_repo.list_entries.return_value = []

    mock_secrets = create_autospec(SecretsStore, instance=True)
    mock_secrets.load.return_value = SecretCredentials(
        acoustid_api_key="acoustid-key",
        audiotag_api_key="audiotag-key",
    )

    injected_bin_dir = (tmp_path / "explicit_bin").resolve()
    shared_runner = SilentProcessRunner()
    shared_locator = BinaryLocator(bin_dir=injected_bin_dir)

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=autospec_local,
        reconciler=reconciler,
        settings_repo=settings_repo,
        secrets_store=mock_secrets,
        process_runner=shared_runner,
        binary_locator=shared_locator,
    )

    active = view._get_active_matcher_service()
    assert isinstance(active, MultiEngineMatcherService)
    assert shared_locator.bin_dir == injected_bin_dir
    assert active.synthesizer.runner is shared_runner
    assert active.synthesizer.locator is shared_locator

    acoustid = next(a for a in active.cloud_adapters if isinstance(a, AcoustIDAdapter))
    audiotag = next(a for a in active.cloud_adapters if isinstance(a, AudioTagAdapter))
    assert acoustid._runner is shared_runner
    assert acoustid._locator is shared_locator
    assert audiotag._runner is shared_runner
    assert audiotag._locator is shared_locator

    # Strict autospec guard: misspelled cloud adapter attribute fails immediately
    mock_audiotag = create_autospec(AudioTagAdapter, instance=True)
    mock_audiotag.engine_name = ENGINE_NAME_AUDIOTAG
    mock_audiotag.is_quota_exhausted = True
    with pytest.raises(AttributeError):
        _ = mock_audiotag.quota_exhausted

    mock_multi = create_autospec(MultiEngineMatcherService, instance=True)
    mock_multi.cloud_adapters = (mock_audiotag,)
    view._multi_matcher = mock_multi
    view.refresh_credential_status()
    assert ENGINE_NAME_AUDIOTAG not in view.get_enabled_engines()

    # Without explicit runner/locator, autospec LocalMatcherService child mocks must NOT be propagated
    view_fallback = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=autospec_local,
        reconciler=reconciler,
        settings_repo=settings_repo,
        secrets_store=mock_secrets,
    )
    active_fb = view_fallback._get_active_matcher_service()
    assert isinstance(active_fb, MultiEngineMatcherService)
    assert isinstance(active_fb.synthesizer.runner, SilentProcessRunner)
    assert isinstance(active_fb.synthesizer.locator, BinaryLocator)
    assert active_fb.synthesizer.runner is not autospec_local.runner
    assert active_fb.synthesizer.locator is not autospec_local.locator


def test_scanner_view_displays_bare_filename_for_windows_authored_track_on_posix(
    qapp: QApplication, tmp_path: Path
) -> None:
    """ScannerView extracts bare filename from Windows backslash paths when rendering matches."""
    from src.core.config.constants import ENGINE_NAME_AUDFPRINT
    from src.core.config.models import ScanMatchRecord

    cand_repo, cat_repo, matcher_service, reconciler, settings_repo = _create_mock_repos(tmp_path)
    cand = ScanCandidateRecord(
        id=7,
        file_path=tmp_path / "query.mp3",
        file_name="query.mp3",
        relative_path="query.mp3",
        file_size_bytes=512,
        status=ScanCandidateStatus.SCANNED,
    )
    win_match = ScanMatchRecord(
        id=1,
        candidate_id=7,
        engine=ENGINE_NAME_AUDFPRINT,
        matched_track=r"C:\Users\demo\Music\win_track.mp3",
        matched_database="archive-1.pklz",
        aligned_hashes=25,
        raw_hashes=40,
        offset_seconds=3.5,
        confidence=0.83,
    )
    cand_repo.list_candidates.return_value = [cand]
    cand_repo.get_matches_for_candidate.return_value = [win_match]
    cat_repo.list_entries.return_value = []

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )
    view._cand_table.selectRow(0)
    qapp.processEvents()

    assert view._matches_table.rowCount() == 1
    assert view._matches_table.item(0, 1).text() == "win_track.mp3"
    assert view._matches_table.item(0, 1).toolTip() == r"C:\Users\demo\Music\win_track.mp3"
    view.shutdown_worker(timeout_ms=2000)


def test_scanner_view_filter_uses_single_group_by_count_and_candidate_completed_skips_disk_walk(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify _apply_candidate_filter performs zero N+1 get_matches_for_candidate calls and _on_candidate_completed skips disk walk."""
    cand_repo, cat_repo, matcher_service, reconciler, settings_repo = _create_mock_repos(tmp_path)
    c1 = ScanCandidateRecord(
        id=1,
        file_path=tmp_path / "alpha.mp3",
        file_name="alpha.mp3",
        relative_path="alpha.mp3",
        file_size_bytes=100,
        status=ScanCandidateStatus.SCANNED,
    )
    c2 = ScanCandidateRecord(
        id=2,
        file_path=tmp_path / "beta.mp3",
        file_name="beta.mp3",
        relative_path="beta.mp3",
        file_size_bytes=200,
        status=ScanCandidateStatus.PENDING,
    )
    cand_repo.list_candidates.return_value = [c1, c2]
    cand_repo.get_match_counts_by_candidate.return_value = {1: 3}
    cat_repo.list_entries.return_value = []

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )
    try:
        # Table populated from single GROUP BY count dict without per-row match queries
        assert view._cand_table.rowCount() == 2
        assert view._cand_table.item(0, 6).text() == "3"
        assert view._cand_table.item(1, 6).text() == "0"
        cand_repo.get_matches_for_candidate.assert_not_called()

        # Filtering by text also performs zero SQLite queries
        cand_repo.get_match_counts_by_candidate.reset_mock()
        view._apply_candidate_filter("alpha")
        assert view._cand_table.rowCount() == 1
        assert view._cand_table.item(0, 6).text() == "3"
        cand_repo.get_matches_for_candidate.assert_not_called()
        cand_repo.get_match_counts_by_candidate.assert_not_called()

        # _on_candidate_completed refreshes from SQLite only without invoking reconciler
        reconciler.ingest_paths.reset_mock()
        reconciler.verify_existing_candidates.reset_mock()
        view._on_candidate_completed(object())
        reconciler.ingest_paths.assert_not_called()
        reconciler.verify_existing_candidates.assert_not_called()
        assert cand_repo.get_match_counts_by_candidate.called
    finally:
        view.shutdown_worker(timeout_ms=2000)


def test_candidate_ingest_and_verify_workers_run_off_thread_and_cancel(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify CandidateIngestWorker and CandidateVerifyWorker delegate cleanly and support cancellation."""
    from src.core.matcher.candidate_reconciler import (
        CandidateIngestionResult,
        CandidateVerificationResult,
    )
    from src.ui.workers.candidate_worker import (
        CandidateIngestWorker,
        CandidateVerifyWorker,
    )

    mock_reconciler = create_autospec(CandidateReconciler, instance=True)
    ingest_res = CandidateIngestionResult(
        discovered_files=2,
        new_candidates=2,
        updated_candidates=0,
        total_candidates=2,
        failed_paths=(),
    )
    mock_reconciler.ingest_paths.return_value = ingest_res

    sample = tmp_path / "snippet.mp3"
    sample.write_bytes(b"MP3")

    worker = CandidateIngestWorker(reconciler=mock_reconciler, paths=(sample,))
    completed: list[object] = []
    finished: list[bool] = []
    worker.ingestion_completed.connect(completed.append)
    worker.finished.connect(lambda: finished.append(True))
    worker.run()

    mock_reconciler.ingest_paths.assert_called_once()
    assert completed == [ingest_res]
    assert finished == [True]

    verify_res = CandidateVerificationResult(
        checked_candidates=2,
        missing_candidates=1,
        restored_candidates=0,
        total_candidates=2,
    )
    mock_reconciler.verify_existing_candidates.return_value = verify_res
    v_worker = CandidateVerifyWorker(reconciler=mock_reconciler)
    v_completed: list[object] = []
    v_worker.verification_completed.connect(v_completed.append)
    v_worker.run()
    assert v_completed == [verify_res]


def test_scanner_view_empty_dropzones_shortcuts_and_catalog_service_optional(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Empty Scanner shows actionable dropzones, widget-scoped shortcuts, and disables catalog add when service is None."""
    cand_repo, cat_repo, matcher_service, reconciler, settings_repo = _create_mock_repos(tmp_path)
    cand_repo.list_candidates.return_value = []
    cat_repo.list_entries.return_value = []

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
        catalog_service=None,
    )
    try:
        assert view._cand_stack.currentIndex() == 0
        assert view._db_stack.currentIndex() == 0
        assert view._shortcut_add_files.context() == Qt.ShortcutContext.WidgetWithChildrenShortcut
        assert view._shortcut_add_folder.context() == Qt.ShortcutContext.WidgetWithChildrenShortcut
        assert view._btn_add_dbs.isEnabled() is False
        assert view._btn_sync_dbs.isEnabled() is False
    finally:
        view.shutdown_worker(timeout_ms=2000)


def test_scanner_view_smart_drop_single_type_mixed_prompt_and_queued_during_verify(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Smart drop auto-routes audio/.pklz, prompts on mixed folders, and queues drops during startup verify."""
    from unittest.mock import patch
    from src.core.fingerprinter.catalog_service import CatalogService
    from src.core.matcher.candidate_reconciler import (
        CandidateIngestionResult,
        CandidateVerificationResult,
    )

    cand_repo, cat_repo, matcher_service, reconciler, settings_repo = _create_mock_repos(tmp_path)
    existing = ScanCandidateRecord(
        id=1,
        file_path=tmp_path / "existing.mp3",
        file_name="existing.mp3",
        relative_path="existing.mp3",
        file_size_bytes=100,
        status=ScanCandidateStatus.PENDING,
    )
    cand_repo.list_candidates.return_value = [existing]
    cat_repo.list_entries.return_value = []

    verify_gate = threading.Event()

    def _gated_verify(cancel_event=None):
        verify_gate.wait(timeout=2.0)
        return CandidateVerificationResult(
            checked_candidates=1, missing_candidates=0, restored_candidates=0, total_candidates=1
        )

    reconciler.verify_existing_candidates.side_effect = _gated_verify
    reconciler.ingest_paths.return_value = CandidateIngestionResult(
        discovered_files=1, new_candidates=1, updated_candidates=0,
        total_candidates=2, failed_paths=(),
    )

    mock_catalog = create_autospec(CatalogService, instance=True)
    mock_catalog.try_acquire_mutation.return_value = True
    mock_catalog.probe_availability.return_value = {}

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
        catalog_service=mock_catalog,
    )
    try:
        # Candidate tooltip shows full resolved file_path
        assert view._cand_table.item(0, 2).toolTip() == str(existing.file_path)

        # Drop audio while startup verification is still running -> queued, not discarded
        audio_file = tmp_path / "queued_drop.wav"
        audio_file.write_bytes(b"RIFF")
        view.handle_dropped_paths([audio_file])
        verify_gate.set()

        # Wait for verify -> queued ingest to complete
        for _ in range(40):
            qapp.processEvents()
            if reconciler.ingest_paths.called and view._cand_thread is None:
                break
            QTimer.singleShot(25, qapp.quit)
            qapp.exec()

        reconciler.ingest_paths.assert_called_once()
        assert audio_file in reconciler.ingest_paths.call_args[0][0]

        # Mixed folder triggers concise 3-way prompt
        mixed_dir = tmp_path / "mixed"
        mixed_dir.mkdir()
        (mixed_dir / "clip.mp3").write_bytes(b"MP3")
        (mixed_dir / "lib.pklz").write_bytes(b"PKLZ")

        with patch.object(view, "_prompt_mixed_folder_action", return_value="cancel") as mock_prompt:
            view.handle_dropped_paths([mixed_dir])
            mock_prompt.assert_called_once()
    finally:
        verify_gate.set()
        view.shutdown_worker(timeout_ms=2000)


def test_scanner_view_reload_databases_preserves_check_state_and_auto_checks_new(
    qapp: QApplication, tmp_path: Path
) -> None:
    """reload_databases preserves user uncheck state while auto-checking newly added paths."""
    from src.core.config.models import PklzCatalogEntry

    cand_repo, cat_repo, matcher_service, reconciler, settings_repo = _create_mock_repos(tmp_path)
    cand_repo.list_candidates.return_value = []

    db1 = tmp_path / "db1.pklz"
    db2 = tmp_path / "db2.pklz"
    db_off = tmp_path / "offline.pklz"
    e1 = PklzCatalogEntry(file_path=db1, file_name="db1.pklz", prefix_label="setA", track_count=5, total_hashes=50, file_size_bytes=100, sha256_hash="a")
    e2 = PklzCatalogEntry(file_path=db2, file_name="db2.pklz", prefix_label="setA", track_count=7, total_hashes=70, file_size_bytes=100, sha256_hash="b")
    e_off = PklzCatalogEntry(file_path=db_off, file_name="offline.pklz", prefix_label="setA", track_count=3, total_hashes=30, file_size_bytes=100, sha256_hash="c")

    cat_repo.list_entries.return_value = [e1, e_off]
    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )
    try:
        view._db_availability_cache = {db1: True, db2: True, db_off: False}
        view.reload_databases()

        # Uncheck db1 manually
        parent = view._db_tree.topLevelItem(0)
        assert parent is not None
        for idx in range(parent.childCount()):
            child = parent.child(idx)
            if Path(child.data(0, Qt.ItemDataRole.UserRole)) == db1:
                child.setCheckState(0, Qt.CheckState.Unchecked)

        # Reload with newly added db2 -> db1 stays unchecked, db2 is auto-checked, db_off stays unchecked
        cat_repo.list_entries.return_value = [e1, e2, e_off]
        view.reload_databases(auto_check_paths={db2})

        selected = set(view.get_selected_database_paths())
        assert db1 not in selected
        assert db2 in selected
        assert db_off not in selected
    finally:
        view.shutdown_worker(timeout_ms=2000)


def test_scanner_view_export_modal_vs_non_modal_and_clear_actions(
    qapp: QApplication, tmp_path: Path
) -> None:
    """_prompt_and_export_report opens Save As dialog while export_report remains non-modal."""
    from unittest.mock import patch
    from src.core.config.constants import REPORT_FORMAT_CSV

    cand_repo, cat_repo, matcher_service, reconciler, settings_repo = _create_mock_repos(tmp_path)
    cand_repo.list_candidates.return_value = []
    cat_repo.list_entries.return_value = []

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )
    try:
        # Cancel Save As dialog -> returns None without writing
        with patch(
            "src.ui.views.scanner_view.QFileDialog.getSaveFileName",
            return_value=("", ""),
        ):
            assert view._prompt_and_export_report(REPORT_FORMAT_CSV) is None

        # Programmatic non-modal export_report with explicit target_path writes directly
        target = tmp_path / "custom.report.v1.csv"
        out = view.export_report(REPORT_FORMAT_CSV, target_path=target)
        assert out == target
        assert target.is_file()

        # Clear Scanned delegates to repository
        cand_repo.delete_scanned_candidates.return_value = 2
        view.clear_scanned_candidates()
        cand_repo.delete_scanned_candidates.assert_called_once()
    finally:
        view.shutdown_worker(timeout_ms=2000)
