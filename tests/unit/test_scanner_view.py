"""Unit tests for ScannerView critical behavioral seams."""
from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from unittest.mock import AsyncMock, create_autospec, patch

from PySide6.QtCore import QItemSelectionModel, QObject, Qt, Slot
from PySide6.QtWidgets import QApplication

from src.core.config.constants import (
    ENGINE_NAME_AUDFPRINT,
    ENGINE_NAME_AUDIOTAG,
    ENGINE_NAME_SHAZAM,
    REPORT_FORMAT_CSV,
)
from src.core.config.models import (
    AppSettings,
    PklzCatalogEntry,
    ScanCandidateRecord,
    ScanCandidateStatus,
    ScanMatchRecord,
    ScanMode,
    ScanPhase,
    ScanProgressUpdate,
    SecretCredentials,
    ThemeMode,
    WorkspacePaths,
)
from src.core.config.secrets_store import SecretsStore
from src.core.database.candidate_repository import CandidateRepository
from src.core.database.catalog_repository import CatalogRepository
from src.core.database.connection import DatabaseManager
from src.core.database.settings_repository import SettingsRepository
from src.core.fingerprinter.builder import FingerprintBuilderService, PklzInspectionStats
from src.core.fingerprinter.catalog_service import CatalogService
from src.core.matcher.adapters.base import RecognitionEngineCancelledError
from src.core.matcher.adapters.acoustid_adapter import AcoustIDAdapter
from src.core.matcher.adapters.audiotag_adapter import AudioTagAdapter
from src.core.matcher.candidate_reconciler import (
    CandidateIngestionResult,
    CandidateReconciler,
    CandidateVerificationResult,
)
from src.core.matcher.local_matcher import LocalMatcherService
from src.core.matcher.multi_matcher import (
    MultiEngineCandidateResult,
    MultiEngineMatcherService,
)
from src.core.process.binary_locator import BinaryLocator
from src.core.process.runner import SilentProcessRunner
from src.ui import strings as ui_strings
from src.ui.views.scanner_view import ScannerView
from tests.helpers.qt_helpers import (
    wait_for_qthread_finished,
    wait_for_thread_completion,
)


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
    try:
        view.log_requested.connect(logs.append)

        # 1. No candidates selected
        view._cand_table.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
        view.start_scan()
        assert any("No candidate audio tracks selected" in m for m in logs)
        assert view._worker_thread is None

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
        thread = view._worker_thread
        assert thread is not None

        wait_for_qthread_finished(thread, timeout_ms=3000)
        qapp.sendPostedEvents()
        qapp.processEvents()

        assert view._worker_thread is None
        assert view._btn_start_scan.isEnabled() is True
    finally:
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
    try:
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
        wait_for_qthread_finished(thread, timeout_ms=3000)
        qapp.sendPostedEvents()
        qapp.processEvents()

        assert view._worker_thread is None
        assert view._btn_start_scan.isEnabled()
        assert any("Speed Drift (+2.0%)" in s for s in observer.labels), (
            f"observed={observer.labels}, logs={logs}"
        )
    finally:
        gate.set()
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
    try:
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
    finally:
        view.shutdown_worker(timeout_ms=2000)


def test_scanner_view_propagates_shared_runner_locator_and_disables_exhausted_adapter(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify ScannerView wires shared runner/locator to adapters & synthesizer and hides exhausted cloud engines."""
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
    try:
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

        mock_audiotag = create_autospec(AudioTagAdapter, instance=True)
        mock_audiotag.engine_name = ENGINE_NAME_AUDIOTAG
        mock_audiotag.is_quota_exhausted = True

        mock_multi = create_autospec(MultiEngineMatcherService, instance=True)
        mock_multi.cloud_adapters = (mock_audiotag,)
        view._multi_matcher = mock_multi
        view.refresh_credential_status()
        assert ENGINE_NAME_AUDIOTAG not in view.get_enabled_engines()
    finally:
        view.shutdown_worker(timeout_ms=2000)

    view_fallback = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=autospec_local,
        reconciler=reconciler,
        settings_repo=settings_repo,
        secrets_store=mock_secrets,
    )
    try:
        active_fb = view_fallback._get_active_matcher_service()
        assert isinstance(active_fb, MultiEngineMatcherService)
        assert isinstance(active_fb.synthesizer.runner, SilentProcessRunner)
        assert isinstance(active_fb.synthesizer.locator, BinaryLocator)
        assert active_fb.synthesizer.runner is not autospec_local.runner
        assert active_fb.synthesizer.locator is not autospec_local.locator
    finally:
        view_fallback.shutdown_worker(timeout_ms=2000)


def test_scanner_view_displays_bare_filename_for_windows_authored_track_on_posix(
    qapp: QApplication, tmp_path: Path
) -> None:
    """ScannerView extracts bare filename from Windows backslash paths when rendering matches."""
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
    try:
        view._cand_table.selectRow(0)
        qapp.processEvents()

        assert view._matches_table.rowCount() == 1
        assert view._matches_table.item(0, 1).text() == "win_track.mp3"
        assert view._matches_table.item(0, 1).toolTip() == r"C:\Users\demo\Music\win_track.mp3"
    finally:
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
        # The startup verification runs on a worker thread; let it finish so its late calls on
        # the mocked reconciler cannot land after the mocks are reset below.
        wait_for_thread_completion(view, ("_cand_thread",), timeout_ms=3000)
        qapp.sendPostedEvents()
        qapp.processEvents()

        assert view._cand_table.rowCount() == 2
        assert view._cand_table.item(0, 6).text() == "3"
        assert view._cand_table.item(1, 6).text() == "0"
        cand_repo.get_matches_for_candidate.assert_not_called()

        cand_repo.get_match_counts_by_candidate.reset_mock()
        view._apply_candidate_filter("alpha")
        assert view._cand_table.rowCount() == 1
        assert view._cand_table.item(0, 6).text() == "3"
        cand_repo.get_matches_for_candidate.assert_not_called()
        cand_repo.get_match_counts_by_candidate.assert_not_called()

        reconciler.ingest_paths.reset_mock()
        reconciler.verify_existing_candidates.reset_mock()
        view._on_candidate_completed(object())
        reconciler.ingest_paths.assert_not_called()
        reconciler.verify_existing_candidates.assert_not_called()
        assert cand_repo.get_match_counts_by_candidate.called
    finally:
        view.shutdown_worker(timeout_ms=2000)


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
        assert view._cand_table.item(0, 2).toolTip() == str(existing.file_path)

        audio_file = tmp_path / "queued_drop.wav"
        audio_file.write_bytes(b"RIFF")
        verify_thread = view._cand_thread
        view.handle_dropped_paths([audio_file])
        verify_gate.set()

        # Wait signal-driven for startup verify completion, then queued ingest completion
        wait_for_qthread_finished(verify_thread, timeout_ms=3000)
        qapp.sendPostedEvents()
        qapp.processEvents()
        wait_for_thread_completion(view, ("_cand_thread",), timeout_ms=3000)
        qapp.sendPostedEvents()
        qapp.processEvents()

        reconciler.ingest_paths.assert_called_once()
        assert audio_file in reconciler.ingest_paths.call_args[0][0]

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

        parent = view._db_tree.topLevelItem(0)
        assert parent is not None
        for idx in range(parent.childCount()):
            child = parent.child(idx)
            if Path(child.data(0, Qt.ItemDataRole.UserRole)) == db1:
                child.setCheckState(0, Qt.CheckState.Unchecked)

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
        with patch(
            "src.ui.views.scanner_view.QFileDialog.getSaveFileName",
            return_value=("", ""),
        ):
            assert view._prompt_and_export_report(REPORT_FORMAT_CSV) is None

        target = tmp_path / "custom.report.v1.csv"
        out = view.export_report(REPORT_FORMAT_CSV, target_path=target)
        assert out == target
        assert target.is_file()

        cand_repo.delete_scanned_candidates.return_value = 2
        view.clear_scanned_candidates()
        cand_repo.delete_scanned_candidates.assert_called_once()
    finally:
        view.shutdown_worker(timeout_ms=2000)


def test_scanner_view_live_progress_strip_lifecycle_and_monotonic_updates(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Active scan shows status strip and slim progress rail, updates monotonically with tooltip, and hides on teardown."""
    cand_repo, cat_repo, _local, reconciler, settings_repo = _create_mock_repos(tmp_path)
    long_name = "extremely_long_lostwave_cassette_rip_1984_side_a_track_07.mp3"
    cand = ScanCandidateRecord(
        id=1,
        file_path=tmp_path / long_name,
        file_name=long_name,
        relative_path=long_name,
        file_size_bytes=2048,
        status=ScanCandidateStatus.PENDING,
    )
    cand_repo.list_candidates.return_value = [cand]
    cat_repo.list_entries.return_value = []

    mock_multi = create_autospec(MultiEngineMatcherService, instance=True)
    mock_multi.aclose = AsyncMock()
    gate = threading.Event()

    async def _step_emitting_match(candidate, options, on_step_progress=None, **kwargs):
        gate.wait(timeout=2.0)
        if on_step_progress is not None:
            on_step_progress(
                ScanProgressUpdate(
                    phase=ScanPhase.EXTRACTING,
                    completed_steps=1,
                    total_steps=4,
                    phase_current=1,
                    phase_total=1,
                    detail_label=long_name,
                    candidate_name=long_name,
                )
            )
            on_step_progress(
                ScanProgressUpdate(
                    phase=ScanPhase.MATCHING_DB,
                    completed_steps=3,
                    total_steps=4,
                    phase_current=2,
                    phase_total=3,
                    detail_label="archive_very_long_collection_name_2026.pklz",
                    candidate_name=long_name,
                )
            )
            on_step_progress(
                ScanProgressUpdate(
                    phase=ScanPhase.MATCHING_DB,
                    completed_steps=4,
                    total_steps=4,
                    phase_current=3,
                    phase_total=3,
                    detail_label="archive_very_long_collection_name_2026.pklz",
                    candidate_name=long_name,
                )
            )
        return MultiEngineCandidateResult(
            candidate_path=candidate.file_path,
            candidate_id=candidate.id,
            matches=(),
            engines_queried=(ENGINE_NAME_SHAZAM,),
            elapsed_seconds=0.05,
        )

    mock_multi.match_candidate = AsyncMock(side_effect=_step_emitting_match)

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=mock_multi,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )
    try:
        # Idle chrome must keep status strip and slim progress rail hidden
        assert view._scan_status_bar.isHidden() is True
        assert view._progress_bar.isHidden() is True

        view._cand_table.item(0, 0).setCheckState(Qt.CheckState.Checked)
        view._cb_engine_local.setChecked(False)
        view._cb_engine_shazam.setChecked(True)

        observed_values: list[int] = []
        observed_metrics: list[str] = []
        observed_tooltips: list[str] = []

        class _StepObserver(QObject):
            def __init__(self, target_view: ScannerView) -> None:
                super().__init__()
                self._target_view = target_view

            @Slot(object)
            def on_step(self, _update: object) -> None:
                observed_values.append(self._target_view._progress_bar.value())
                observed_metrics.append(self._target_view._progress_metric_label.text())
                observed_tooltips.append(self._target_view._status_label.toolTip())

        observer = _StepObserver(view)
        view.start_scan()

        assert view._scan_status_bar.isHidden() is False
        assert view._progress_bar.isHidden() is False
        assert view._worker is not None
        view._worker.step_progress.connect(observer.on_step)

        gate.set()
        thread = view._worker_thread
        assert thread is not None
        wait_for_qthread_finished(thread, timeout_ms=3000)
        qapp.sendPostedEvents()
        qapp.processEvents()

        # Monotonic progress values & formatted metrics + full-text tooltips
        assert observed_values == [25, 75, 100]
        assert any("DB 2/3" in m and "75%" in m for m in observed_metrics)
        assert any(long_name in tip for tip in observed_tooltips)
        assert any(
            "archive_very_long_collection_name_2026.pklz" in tip
            for tip in observed_tooltips
        )

        # Teardown restores uncluttered idle chrome
        assert view._worker_thread is None
        assert view._scan_status_bar.isHidden() is True
        assert view._progress_bar.isHidden() is True
        assert view._btn_start_scan.isEnabled() is True
        assert view._btn_cancel_scan.isEnabled() is False
    finally:
        gate.set()
        view.shutdown_worker(timeout_ms=2000)


def test_scanner_view_cancel_updates_status_and_shutdown_hides_progress_strip(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Cancelling updates status promptly and teardown/shutdown cleanly hides active-scan widgets."""
    cand_repo, cat_repo, _local, reconciler, settings_repo = _create_mock_repos(tmp_path)
    cand = ScanCandidateRecord(
        id=1,
        file_path=tmp_path / "cancel_me.mp3",
        file_name="cancel_me.mp3",
        relative_path="cancel_me.mp3",
        file_size_bytes=512,
        status=ScanCandidateStatus.PENDING,
    )
    cand_repo.list_candidates.return_value = [cand]
    cat_repo.list_entries.return_value = []

    mock_multi = create_autospec(MultiEngineMatcherService, instance=True)
    mock_multi.aclose = AsyncMock()
    started_gate = threading.Event()

    async def _cancellable_match(candidate, options, cancel_token=None, **kwargs):
        started_gate.set()
        while cancel_token is not None and not cancel_token.is_set():
            await asyncio.sleep(0.01)
        raise RecognitionEngineCancelledError("Cancelled by user.")

    mock_multi.match_candidate = AsyncMock(side_effect=_cancellable_match)

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=mock_multi,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )
    try:
        view._cand_table.item(0, 0).setCheckState(Qt.CheckState.Checked)
        view._cb_engine_local.setChecked(False)
        view._cb_engine_shazam.setChecked(True)

        view.start_scan()
        assert started_gate.wait(timeout=2.0)
        assert view._scan_status_bar.isHidden() is False
        assert view._progress_bar.isHidden() is False

        view.cancel_scan()
        assert view._status_label.text() == ui_strings.SCANNER_STATUS_CANCELLING
        assert view._status_label.toolTip() == ui_strings.SCANNER_STATUS_CANCELLING

        thread = view._worker_thread
        assert thread is not None
        wait_for_qthread_finished(thread, timeout_ms=3000)
        qapp.sendPostedEvents()
        qapp.processEvents()

        assert view._worker_thread is None
        assert view._scan_status_bar.isHidden() is True
        assert view._progress_bar.isHidden() is True
        assert view._btn_start_scan.isEnabled() is True
        assert view._btn_cancel_scan.isEnabled() is False
    finally:
        view.shutdown_worker(timeout_ms=2000)


def _build_real_catalog_service(
    memory_db: DatabaseManager, tmp_path: Path
) -> tuple[CatalogService, CatalogRepository, SettingsRepository]:
    """Create a real CatalogService backed by memory_db with a fast mocked inspect_pklz."""
    cat_repo = CatalogRepository(memory_db)
    workspace_dir = tmp_path / "workspace"
    settings_repo = SettingsRepository(memory_db, workspace_dir)
    settings = AppSettings(paths=WorkspacePaths.default(workspace_dir))
    settings.paths.ensure_directories()
    settings_repo.save(settings)

    mock_builder = create_autospec(FingerprintBuilderService, instance=True)

    def _fake_inspect(path: Path, compute_sha256: bool = True) -> PklzInspectionStats:
        size = path.stat().st_size if path.is_file() else 64
        return PklzInspectionStats(
            file_path=path,
            track_count=3,
            total_hashes=300,
            stored_hashes=300,
            dropped_hashes=0,
            dropped_percent=0.0,
            sample_rate=11025,
            hashbits=20,
            bucketsize=100,
            maxtime=16384,
            file_size_bytes=size,
            sha256_hash=f"sha-{path.stem}-{size}",
            track_names=(f"{path.stem}_t1", f"{path.stem}_t2", f"{path.stem}_t3"),
        )

    mock_builder.inspect_pklz.side_effect = _fake_inspect
    service = CatalogService(catalog_repo=cat_repo, builder=mock_builder)
    return service, cat_repo, settings_repo


def test_scanner_view_coalesces_live_link_folder_and_auto_checks_new_while_preserving_unchecked(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """LINK_FOLDER streams live .pklz entries via fixed-window coalescing, auto-checks new, keeps existing unchecked, and flushes on completion."""
    cand_repo, _, matcher_service, reconciler, _ = _create_mock_repos(tmp_path)
    cand_repo.list_candidates.return_value = []
    service, cat_repo, settings_repo = _build_real_catalog_service(memory_db, tmp_path)

    existing_file = tmp_path / "existing_db.pklz"
    existing_file.write_bytes(b"EXIST")
    service.add_pklz_files([existing_file])

    folder = tmp_path / "linked_burst"
    folder.mkdir()
    new_files: list[Path] = []
    for idx in range(1, 7):
        p = folder / f"pack_{idx:02d}.pklz"
        p.write_bytes(b"PKLZ" * idx)
        new_files.append(p)

    mid_sync_reached = threading.Event()
    release_rest = threading.Event()
    orig_inspect = service._builder.inspect_pklz.side_effect

    def _gated_inspect(path: Path, compute_sha256: bool = True) -> PklzInspectionStats:
        if path.name == "pack_04.pklz":
            mid_sync_reached.set()
            release_rest.wait(timeout=3.0)
        return orig_inspect(path, compute_sha256=compute_sha256)

    service._builder.inspect_pklz.side_effect = _gated_inspect

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
        catalog_service=service,
    )
    try:
        wait_for_thread_completion(view, ("_catalog_thread",), timeout_ms=3000)
        view._live_refresh_timer.setInterval(40)

        # Uncheck existing_db.pklz before linking new folder
        parent = view._db_tree.topLevelItem(0)
        assert parent is not None
        parent.child(0).setCheckState(0, Qt.CheckState.Unchecked)
        assert existing_file.resolve() not in set(view.get_selected_database_paths())

        emitted_entries: list[PklzCatalogEntry] = []
        view.catalog_entry_indexed.connect(emitted_entries.append)

        list_calls = 0
        orig_list_entries = cat_repo.list_entries

        def _counting_list_entries() -> list[PklzCatalogEntry]:
            nonlocal list_calls
            list_calls += 1
            return orig_list_entries()

        with patch.object(cat_repo, "list_entries", side_effect=_counting_list_entries):
            with patch(
                "src.ui.views.scanner_view.QFileDialog.getExistingDirectory",
                return_value=str(folder),
            ):
                view.on_link_pklz_folder()

            assert mid_sync_reached.wait(timeout=2.0)

            deadline = time.monotonic() + 0.35
            while time.monotonic() < deadline and len(view.get_selected_database_paths()) < 3:
                qapp.sendPostedEvents()
                qapp.processEvents()
                time.sleep(0.01)

            mid_selected = set(view.get_selected_database_paths())
            assert len(mid_selected) >= 3
            assert existing_file.resolve() not in mid_selected
            assert len(emitted_entries) >= 3
            assert list_calls < len(emitted_entries) or list_calls <= 2

            release_rest.set()
            wait_for_thread_completion(view, ("_catalog_thread",), timeout_ms=3000)

            assert not view._live_refresh_timer.isActive()
            final_selected = set(view.get_selected_database_paths())
            assert existing_file.resolve() not in final_selected
            for nf in new_files:
                assert nf.resolve() in final_selected
            assert len(emitted_entries) == 6

            calls_after_completion = list_calls
            end_wait = time.monotonic() + 0.1
            while time.monotonic() < end_wait:
                qapp.processEvents()
                time.sleep(0.01)
            assert list_calls == calls_after_completion
    finally:
        release_rest.set()
        view.shutdown_worker(timeout_ms=2000)


def test_scanner_view_live_add_files_sync_all_scroll_and_external_entry_updates(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """ADD_FILES auto-checks new entries, SYNC_ALL preserves unchecked states and scroll offset, and external entries update cache without re-emitting."""
    cand_repo, _, matcher_service, reconciler, _ = _create_mock_repos(tmp_path)
    cand_repo.list_candidates.return_value = []
    service, cat_repo, settings_repo = _build_real_catalog_service(memory_db, tmp_path)

    initial_files: list[Path] = []
    for idx in range(1, 21):
        p = tmp_path / f"set_{idx:02d}.pklz"
        p.write_bytes(b"INIT")
        initial_files.append(p)
    service.add_pklz_files(initial_files)

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
        catalog_service=service,
    )
    view.resize(900, 360)
    view.show()
    try:
        wait_for_thread_completion(view, ("_catalog_thread",), timeout_ms=3000)
        view._live_refresh_timer.setInterval(30)

        # Uncheck set_01.pklz and mark set_02.pklz offline in cache
        unchecked_path = initial_files[0].resolve()
        offline_path = initial_files[1].resolve()
        view._db_availability_cache[offline_path] = False
        view.reload_databases()

        for i in range(view._db_tree.topLevelItemCount()):
            parent = view._db_tree.topLevelItem(i)
            for j in range(parent.childCount()):
                child = parent.child(j)
                if Path(child.data(0, Qt.ItemDataRole.UserRole)) == unchecked_path:
                    child.setCheckState(0, Qt.CheckState.Unchecked)

        vbar = view._db_tree.verticalScrollBar()
        vbar.setValue(max(1, vbar.maximum() // 2))
        qapp.processEvents()
        saved_scroll = vbar.value()

        # 1. SYNC_ALL re-indexes resized unchecked file -> must stay unchecked & keep scroll
        initial_files[0].write_bytes(b"INIT_RESIZED_FOR_SYNC_ALL")
        view.start_catalog_sync()
        wait_for_thread_completion(view, ("_catalog_thread",), timeout_ms=3000)

        assert unchecked_path not in set(view.get_selected_database_paths())
        if saved_scroll > 0:
            assert vbar.value() == saved_scroll

        # 2. ADD_FILES adds a brand-new .pklz -> auto-checks new file, preserves unchecked & scroll
        added_file = tmp_path / "brand_new.pklz"
        added_file.write_bytes(b"BRANDNEW")
        with patch(
            "src.ui.views.scanner_view.QFileDialog.getOpenFileNames",
            return_value=([str(added_file)], "PKLZ (*.pklz)"),
        ):
            view.on_add_pklz_files()
        wait_for_thread_completion(view, ("_catalog_thread",), timeout_ms=3000)

        selected_after_add = set(view.get_selected_database_paths())
        assert added_file.resolve() in selected_after_add
        assert unchecked_path not in selected_after_add
        if saved_scroll > 0:
            assert vbar.value() == saved_scroll

        # 3. External entry notification marks offline entry online without Path.is_file or re-emit
        offline_entry = next(
            e for e in cat_repo.list_entries() if e.file_path == offline_path
        )
        re_emitted: list[object] = []
        view.catalog_entry_indexed.connect(re_emitted.append)

        with patch.object(
            Path, "is_file", side_effect=AssertionError("is_file called on UI thread")
        ):
            view.on_external_catalog_entry_indexed(offline_entry)
            deadline = time.monotonic() + 0.3
            while time.monotonic() < deadline and view._live_refresh_timer.isActive():
                qapp.processEvents()
                time.sleep(0.01)
            qapp.processEvents()

        assert re_emitted == []
        assert view._db_availability_cache[offline_path] is True
    finally:
        view.close()
        view.shutdown_worker(timeout_ms=2000)


def test_scanner_view_shutdown_stops_coalescing_timer_and_disconnects_catalog_signals(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    """shutdown_worker stops coalescing timers, clears pending auto-checks, and prevents late reloads."""
    cand_repo, cat_repo, matcher_service, reconciler, settings_repo = _create_mock_repos(tmp_path)
    cand_repo.list_candidates.return_value = []
    cat_repo.list_entries.return_value = []

    mock_catalog = create_autospec(CatalogService, instance=True)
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
        wait_for_thread_completion(view, ("_catalog_thread",), timeout_ms=3000)
        view._live_refresh_timer.setInterval(30)
        cat_repo.list_entries.reset_mock()

        view._pending_auto_check_paths.add(tmp_path / "pending.pklz")
        view.schedule_live_refresh()
        assert view._live_refresh_timer.isActive()

        assert view.shutdown_worker(timeout_ms=2000) is True
        assert not view._live_refresh_timer.isActive()
        assert len(view._pending_auto_check_paths) == 0

        end_wait = time.monotonic() + 0.1
        while time.monotonic() < end_wait:
            qapp.processEvents()
            time.sleep(0.01)

        assert cat_repo.list_entries.call_count == 0
    finally:
        view.shutdown_worker(timeout_ms=2000)


def test_scanner_view_catalog_sync_progress_strip_lifecycle_and_silent_probe(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Catalog sync mutations show _scan_status_bar and slim _progress_bar with bare filename/tooltip/metric and hide on teardown; PROBE_AVAILABILITY stays silent."""
    cand_repo, _, matcher_service, reconciler, _ = _create_mock_repos(tmp_path)
    cand_repo.list_candidates.return_value = []
    service, cat_repo, settings_repo = _build_real_catalog_service(memory_db, tmp_path)

    long_name = "extremely_long_italo_disco_1985_vault_archive_volume_09.pklz"
    long_file = tmp_path / long_name
    long_file.write_bytes(b"PKLZLONG")

    started = threading.Event()
    release = threading.Event()
    orig_inspect = service._builder.inspect_pklz.side_effect

    def _gated_inspect(path: Path, compute_sha256: bool = True) -> PklzInspectionStats:
        started.set()
        release.wait(timeout=3.0)
        return orig_inspect(path, compute_sha256=compute_sha256)

    service._builder.inspect_pklz.side_effect = _gated_inspect

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
        catalog_service=service,
    )
    try:
        wait_for_thread_completion(view, ("_catalog_thread",), timeout_ms=3000)

        # Idle state: hidden strip & progress bar
        assert view._scan_status_bar.isHidden() is True
        assert view._progress_bar.isHidden() is True

        # Read-only availability probe keeps strip & progress bar silent/hidden
        view.reload_databases(probe_availability=True)
        assert view._scan_status_bar.isHidden() is True
        assert view._progress_bar.isHidden() is True
        wait_for_thread_completion(view, ("_catalog_thread",), timeout_ms=3000)
        assert view._scan_status_bar.isHidden() is True
        assert view._progress_bar.isHidden() is True

        # Active ADD_FILES mutation shows strip & progress bar with bare filename, tooltip, and tabular counter
        with patch(
            "src.ui.views.scanner_view.QFileDialog.getOpenFileNames",
            return_value=([str(long_file)], "PKLZ (*.pklz)"),
        ):
            view.on_add_pklz_files()

        assert started.wait(timeout=2.0)
        qapp.sendPostedEvents()
        qapp.processEvents()

        assert view._scan_status_bar.isHidden() is False
        assert view._progress_bar.isHidden() is False

        # Drive progress slot with a full path to verify bare filename, full tooltip, and tabular counter
        view._on_catalog_sync_progress(2, 5, str(long_file))
        expected_status = ui_strings.CATALOG_INDEXING_ITEM_FMT.format(filename=long_name)
        expected_metric = ui_strings.CATALOG_PROGRESS_METRIC_FMT.format(
            current=2, total=5, percent=40
        )
        assert view._status_label.text() == expected_status
        assert view._status_label.toolTip() == expected_status
        assert view._progress_metric_label.text() == expected_metric
        assert view._progress_bar.value() == 40

        release.set()
        wait_for_thread_completion(view, ("_catalog_thread",), timeout_ms=3000)

        # Teardown hides strip & progress bar when idle
        assert view._scan_status_bar.isHidden() is True
        assert view._progress_bar.isHidden() is True
        assert view._progress_metric_label.text() == ""
    finally:
        release.set()
        view.shutdown_worker(timeout_ms=2000)


def test_scanner_view_active_scan_precedence_over_concurrent_catalog_sync(
    qapp: QApplication,
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """Identification scan retains strip ownership over concurrent catalog sync, and scan teardown restores active catalog sync progress."""
    cand_repo, _, _, reconciler, _ = _create_mock_repos(tmp_path)
    cand = ScanCandidateRecord(
        id=1,
        file_path=tmp_path / "mystery_clip.mp3",
        file_name="mystery_clip.mp3",
        relative_path="mystery_clip.mp3",
        file_size_bytes=1024,
        status=ScanCandidateStatus.PENDING,
    )
    cand_repo.list_candidates.return_value = [cand]

    service, cat_repo, settings_repo = _build_real_catalog_service(memory_db, tmp_path)

    # Mock identification scan that pauses until scan_release is set
    mock_multi = create_autospec(MultiEngineMatcherService, instance=True)
    mock_multi.aclose = AsyncMock()
    scan_started = threading.Event()
    scan_release = threading.Event()

    async def _gated_scan(candidate, options, on_step_progress=None, **kwargs):
        if on_step_progress is not None:
            on_step_progress(
                ScanProgressUpdate(
                    phase=ScanPhase.EXTRACTING,
                    completed_steps=1,
                    total_steps=2,
                    phase_current=1,
                    phase_total=1,
                    detail_label=candidate.file_name,
                    candidate_name=candidate.file_name,
                )
            )
        scan_started.set()
        while not scan_release.is_set():
            await asyncio.sleep(0.01)
        return MultiEngineCandidateResult(
            candidate_path=candidate.file_path,
            candidate_id=candidate.id,
            matches=(),
            engines_queried=(ENGINE_NAME_SHAZAM,),
            elapsed_seconds=0.05,
        )

    mock_multi.match_candidate = AsyncMock(side_effect=_gated_scan)

    # Prepare two catalog sync files: one finishes while scan runs, one stays active past scan teardown
    quick_pklz = tmp_path / "quick_concurrent.pklz"
    quick_pklz.write_bytes(b"QUICK")
    slow_pklz = tmp_path / "slow_after_scan.pklz"
    slow_pklz.write_bytes(b"SLOW")

    slow_started = threading.Event()
    slow_release = threading.Event()
    orig_inspect = service._builder.inspect_pklz.side_effect

    def _gated_inspect(path: Path, compute_sha256: bool = True) -> PklzInspectionStats:
        if path.name == slow_pklz.name:
            slow_started.set()
            slow_release.wait(timeout=3.0)
        return orig_inspect(path, compute_sha256=compute_sha256)

    service._builder.inspect_pklz.side_effect = _gated_inspect

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=mock_multi,
        reconciler=reconciler,
        settings_repo=settings_repo,
        catalog_service=service,
    )
    try:
        wait_for_thread_completion(view, ("_catalog_thread",), timeout_ms=3000)

        view._cand_table.item(0, 0).setCheckState(Qt.CheckState.Checked)
        view._cb_engine_local.setChecked(False)
        view._cb_engine_shazam.setChecked(True)

        # 1. Start identification scan
        view.start_scan()
        assert scan_started.wait(timeout=2.0)
        qapp.sendPostedEvents()
        qapp.processEvents()

        scan_status_before = view._status_label.text()
        scan_metric_before = view._progress_metric_label.text()
        scan_value_before = view._progress_bar.value()
        assert "mystery_clip.mp3" in scan_status_before
        assert view._scan_status_bar.isHidden() is False
        assert view._progress_bar.isHidden() is False

        # 2. Run a quick catalog sync to completion WHILE scan is still running:
        #    must NOT overwrite visible scan status OR hide strip on catalog teardown
        with patch(
            "src.ui.views.scanner_view.QFileDialog.getOpenFileNames",
            return_value=([str(quick_pklz)], "PKLZ (*.pklz)"),
        ):
            view.on_add_pklz_files()
        wait_for_thread_completion(view, ("_catalog_thread",), timeout_ms=3000)

        assert view._scan_status_bar.isHidden() is False
        assert view._progress_bar.isHidden() is False
        assert view._status_label.text() == scan_status_before
        assert view._progress_metric_label.text() == scan_metric_before
        assert view._progress_bar.value() == scan_value_before

        # 3. Start a slow catalog sync while scan is running, emit catalog progress, then finish scan:
        #    scan teardown must keep strip/bar visible and restore the cached catalog sync snapshot
        with patch(
            "src.ui.views.scanner_view.QFileDialog.getOpenFileNames",
            return_value=([str(slow_pklz)], "PKLZ (*.pklz)"),
        ):
            view.on_add_pklz_files()
        assert slow_started.wait(timeout=2.0)
        qapp.sendPostedEvents()
        qapp.processEvents()

        view._on_catalog_sync_progress(1, 2, str(slow_pklz))
        # Scan still owns the strip while running
        assert view._status_label.text() == scan_status_before
        assert view._progress_bar.value() == scan_value_before

        # Now let scan finish while slow catalog sync is still active
        scan_release.set()
        scan_thread = view._worker_thread
        assert scan_thread is not None
        wait_for_qthread_finished(scan_thread, timeout_ms=3000)
        qapp.sendPostedEvents()
        qapp.processEvents()

        expected_cat_status = ui_strings.CATALOG_INDEXING_ITEM_FMT.format(
            filename=slow_pklz.name
        )
        expected_cat_metric = ui_strings.CATALOG_PROGRESS_METRIC_FMT.format(
            current=1, total=2, percent=50
        )
        assert view._worker_thread is None
        assert view._scan_status_bar.isHidden() is False
        assert view._progress_bar.isHidden() is False
        assert view._status_label.text() == expected_cat_status
        assert view._status_label.toolTip() == expected_cat_status
        assert view._progress_metric_label.text() == expected_cat_metric
        assert view._progress_bar.value() == 50

        # Finally release slow catalog sync -> strip & bar hide cleanly when both are idle
        slow_release.set()
        wait_for_thread_completion(view, ("_catalog_thread",), timeout_ms=3000)
        assert view._scan_status_bar.isHidden() is True
        assert view._progress_bar.isHidden() is True
        assert view._progress_metric_label.text() == ""
    finally:
        scan_release.set()
        slow_release.set()
        view.shutdown_worker(timeout_ms=2000)


def test_scanner_view_advanced_drawer_sync_chevron_and_theme_parity(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Advanced Options uses CollapsibleDrawer with synced button, chevron swaps, and Light/Dark re-tinting."""
    from src.core.config.models import ThemeMode
    from src.ui import icons as ui_icons
    from src.ui.components.collapsible_drawer import CollapsibleDrawer
    from src.ui.theme import (
        DARK_PALETTE,
        DRAWER_CHEVRON_ICON_SIZE,
        LIGHT_PALETTE,
        QWIDGETSIZE_MAX,
    )

    cand_repo, cat_repo, matcher_service, reconciler, settings_repo = _create_mock_repos(
        tmp_path
    )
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
        assert isinstance(view._advanced_drawer, CollapsibleDrawer)
        view._advanced_drawer.animations_enabled = False

        # Initial collapsed state
        assert view._advanced_drawer.is_expanded is False
        assert view._advanced_drawer.isHidden() is True
        assert view._btn_advanced_toggle.isChecked() is False
        assert not view._btn_advanced_toggle.icon().isNull()

        events: list[bool] = []
        view._advanced_drawer.expanded_changed.connect(events.append)

        # User click toggles open -> chevron_up in DARK text_primary
        with patch(
            "src.ui.views.scanner_view.icons.get_icon", wraps=ui_icons.get_icon
        ) as spy_icon:
            view._btn_advanced_toggle.click()
            assert view._btn_advanced_toggle.isChecked() is True
            assert view._advanced_drawer.is_expanded is True
            assert view._advanced_drawer.isHidden() is False
            assert view._advanced_drawer.maximumHeight() == QWIDGETSIZE_MAX
            assert events == [True]
            spy_icon.assert_called_with(
                "chevron_up", DARK_PALETTE.text_primary, DRAWER_CHEVRON_ICON_SIZE
            )

        # Theme switch while expanded -> re-tints chevron_up with LIGHT text_primary
        with patch(
            "src.ui.views.scanner_view.icons.get_icon", wraps=ui_icons.get_icon
        ) as spy_icon:
            view.apply_theme(ThemeMode.LIGHT)
            spy_icon.assert_any_call(
                "chevron_up", LIGHT_PALETTE.text_primary, DRAWER_CHEVRON_ICON_SIZE
            )

        # Programmatic collapse syncs toggle button without duplicate signal loop
        with patch(
            "src.ui.views.scanner_view.icons.get_icon", wraps=ui_icons.get_icon
        ) as spy_icon:
            view._advanced_drawer.set_expanded(False, animate=False)
            assert view._advanced_drawer.is_expanded is False
            assert view._advanced_drawer.isHidden() is True
            assert view._btn_advanced_toggle.isChecked() is False
            assert events == [True, False]
            spy_icon.assert_called_with(
                "chevron_down", LIGHT_PALETTE.text_secondary, DRAWER_CHEVRON_ICON_SIZE
            )

        # Theme switch while collapsed -> re-tints chevron_down with DARK text_secondary
        with patch(
            "src.ui.views.scanner_view.icons.get_icon", wraps=ui_icons.get_icon
        ) as spy_icon:
            view.apply_theme(ThemeMode.DARK)
            spy_icon.assert_any_call(
                "chevron_down", DARK_PALETTE.text_secondary, DRAWER_CHEVRON_ICON_SIZE
            )

        # Programmatic expand syncs toggle button without signal loop
        view._advanced_drawer.set_expanded(True, animate=False)
        assert view._btn_advanced_toggle.isChecked() is True
        assert events == [True, False, True]
    finally:
        view.shutdown_worker(timeout_ms=2000)


def _find_tree_item_by_prefix(tree, prefix: str):
    """Recursively locate the first QTreeWidgetItem whose column 0 text starts with prefix."""
    def _walk(item):
        if item.text(0).startswith(prefix):
            return item
        for idx in range(item.childCount()):
            found = _walk(item.child(idx))
            if found is not None:
                return found
        return None

    for idx in range(tree.topLevelItemCount()):
        found = _walk(tree.topLevelItem(idx))
        if found is not None:
            return found
    return None


def test_scanner_view_hierarchical_tristate_offline_exclusion_and_collapsed_roots(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Scanner DB tree mirrors linked folders, starts collapsed, excludes offline leaves, and propagates tri-state."""
    from src.core.config.models import LibrarySourceRecord, LibrarySourceType

    cand_repo, cat_repo, matcher_service, reconciler, settings_repo = _create_mock_repos(tmp_path)
    cand_repo.list_candidates.return_value = []

    db_root = tmp_path / "DB"
    builtin_root = tmp_path / "builtin"
    p_builtin = builtin_root / "retro.pklz"
    p_on_1 = db_root / "watzatsong" / "pack-1.pklz"
    p_on_2 = db_root / "watzatsong" / "pack-2.pklz"
    p_off = db_root / "watzatsong" / "pack-off.pklz"

    cat_repo.list_sources.return_value = [
        LibrarySourceRecord(source_path=builtin_root, source_type=LibrarySourceType.FOLDER, is_builtin=True),
        LibrarySourceRecord(source_path=db_root, source_type=LibrarySourceType.FOLDER, is_builtin=False),
    ]
    cat_repo.list_entries.return_value = [
        PklzCatalogEntry(file_path=p_builtin, file_name=p_builtin.name, prefix_label="retro", track_count=5),
        PklzCatalogEntry(file_path=p_on_1, file_name=p_on_1.name, prefix_label="wzs", track_count=10),
        PklzCatalogEntry(file_path=p_on_2, file_name=p_on_2.name, prefix_label="wzs", track_count=20),
        PklzCatalogEntry(file_path=p_off, file_name=p_off.name, prefix_label="wzs", track_count=99),
    ]

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
        catalog_service=None,
    )
    try:
        view._db_availability_cache[p_off] = False
        view.reload_databases()

        # Roots start collapsed by default; Built-in first, then DB
        assert view._db_tree.topLevelItemCount() == 2
        builtin_item = view._db_tree.topLevelItem(0)
        db_item = view._db_tree.topLevelItem(1)
        assert builtin_item.text(0).startswith(ui_strings.CATALOG_SOURCE_BUILTIN)
        assert db_item.text(0).startswith("DB")
        assert builtin_item.isExpanded() is False
        assert db_item.isExpanded() is False

        wzs_item = _find_tree_item_by_prefix(view._db_tree, "watzatsong")
        leaf_1 = _find_tree_item_by_prefix(view._db_tree, "pack-1.pklz")
        leaf_2 = _find_tree_item_by_prefix(view._db_tree, "pack-2.pklz")
        leaf_off = _find_tree_item_by_prefix(view._db_tree, f"{ui_strings.SCANNER_DB_OFFLINE_PREFIX} pack-off.pklz")
        assert all(x is not None for x in (wzs_item, leaf_1, leaf_2, leaf_off))

        # Offline leaf is unchecked and non-checkable, excluded from armed selection & track summary
        assert leaf_off.checkState(0) == Qt.CheckState.Unchecked
        assert not (leaf_off.flags() & Qt.ItemFlag.ItemIsUserCheckable)
        assert set(view.get_selected_database_paths()) == {p_builtin, p_on_1, p_on_2}
        assert "3 databases (35 tracks)" in view._selected_dbs_summary_label.text()

        # Uncheck one online leaf -> watzatsong and DB become PartiallyChecked
        leaf_1.setCheckState(0, Qt.CheckState.Unchecked)
        assert wzs_item.checkState(0) == Qt.CheckState.PartiallyChecked
        assert db_item.checkState(0) == Qt.CheckState.PartiallyChecked
        assert set(view.get_selected_database_paths()) == {p_builtin, p_on_2}

        # Uncheck parent DB -> unchecks remaining online leaf, keeps offline unchecked
        db_item.setCheckState(0, Qt.CheckState.Unchecked)
        assert wzs_item.checkState(0) == Qt.CheckState.Unchecked
        assert leaf_2.checkState(0) == Qt.CheckState.Unchecked
        assert leaf_off.checkState(0) == Qt.CheckState.Unchecked
        assert set(view.get_selected_database_paths()) == {p_builtin}

        # Re-check parent DB -> checks both online leaves, offline stays unchecked
        db_item.setCheckState(0, Qt.CheckState.Checked)
        assert leaf_1.checkState(0) == Qt.CheckState.Checked
        assert leaf_2.checkState(0) == Qt.CheckState.Checked
        assert leaf_off.checkState(0) == Qt.CheckState.Unchecked
        assert wzs_item.checkState(0) == Qt.CheckState.Checked
        assert set(view.get_selected_database_paths()) == {p_builtin, p_on_1, p_on_2}
    finally:
        view.shutdown_worker(timeout_ms=2000)


def test_scanner_view_db_filter_preserves_hidden_checks_scopes_all_none_and_restores_expand_state(
    qapp: QApplication, tmp_path: Path, monkeypatch
) -> None:
    """Filtering retains folder descendants, auto-expands without mutating expand memory, scopes All/None, and avoids disk I/O."""
    from src.core.config.models import LibrarySourceRecord, LibrarySourceType

    cand_repo, cat_repo, matcher_service, reconciler, settings_repo = _create_mock_repos(tmp_path)
    cand_repo.list_candidates.return_value = []

    builtin_root = tmp_path / "builtin"
    db_root = tmp_path / "DB"
    p_retro = builtin_root / "retro.pklz"
    p_wzs = db_root / "watzatsong" / "pack-1.pklz"
    p_misc = db_root / "other" / "misc.pklz"

    cat_repo.list_sources.return_value = [
        LibrarySourceRecord(source_path=builtin_root, source_type=LibrarySourceType.FOLDER, is_builtin=True),
        LibrarySourceRecord(source_path=db_root, source_type=LibrarySourceType.FOLDER, is_builtin=False),
    ]
    cat_repo.list_entries.return_value = [
        PklzCatalogEntry(file_path=p_retro, file_name=p_retro.name, prefix_label="retro", track_count=5),
        PklzCatalogEntry(file_path=p_wzs, file_name=p_wzs.name, prefix_label="wzs", track_count=10),
        PklzCatalogEntry(file_path=p_misc, file_name=p_misc.name, prefix_label="other", track_count=8),
    ]

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
        catalog_service=None,
    )
    try:
        builtin_item = view._db_tree.topLevelItem(0)
        db_item = view._db_tree.topLevelItem(1)
        # User expands Built-in Library only; DB remains collapsed
        builtin_item.setExpanded(True)
        assert builtin_item.isExpanded() is True
        assert db_item.isExpanded() is False

        def _forbid(*_args, **_kwargs):
            raise AssertionError("Disk I/O forbidden during Scanner DB filtering")

        with monkeypatch.context() as mp:
            mp.setattr(Path, "is_file", _forbid)
            mp.setattr(Path, "resolve", _forbid)
            view._db_filter_input.setText("watzatsong")

        # Folder match retains descendant archive, auto-expands matching branch, hides non-matching branches
        assert builtin_item.isHidden() is True
        assert db_item.isHidden() is False
        assert db_item.isExpanded() is True
        wzs_item = _find_tree_item_by_prefix(view._db_tree, "watzatsong")
        pack_item = _find_tree_item_by_prefix(view._db_tree, "pack-1.pklz")
        other_item = _find_tree_item_by_prefix(view._db_tree, "other")
        assert wzs_item.isHidden() is False
        assert wzs_item.isExpanded() is True
        assert pack_item.isHidden() is False
        assert other_item.isHidden() is True

        # Scoped None unchecks only visible matching online DB (pack-1.pklz) and preserves hidden checks
        view._btn_deselect_all_dbs.click()
        assert set(view.get_selected_database_paths()) == {p_retro, p_misc}

        # Clearing filter restores pre-filter expand/collapse state (Built-in expanded, DB collapsed)
        view._db_filter_input.setText("")
        assert builtin_item.isHidden() is False
        assert builtin_item.isExpanded() is True
        assert db_item.isExpanded() is False

        # Live reload preserves expand/collapse state
        view.reload_databases()
        assert view._db_tree.topLevelItem(0).isExpanded() is True
        assert view._db_tree.topLevelItem(1).isExpanded() is False
    finally:
        view.shutdown_worker(timeout_ms=2000)


def test_scanner_view_db_context_menu_check_only_folder_and_reveal_safety(
    qapp: QApplication, tmp_path: Path, monkeypatch
) -> None:
    """Context menu supports Check only this folder, safe Reveal (no mkdir), and disables/omits Reveal for offline/Standalone."""
    from src.core.config.models import LibrarySourceRecord, LibrarySourceType

    cand_repo, cat_repo, matcher_service, reconciler, settings_repo = _create_mock_repos(tmp_path)
    cand_repo.list_candidates.return_value = []

    builtin_root = tmp_path / "builtin"
    db_root = tmp_path / "DB"
    p_retro = builtin_root / "retro.pklz"
    p_wzs_1 = db_root / "watzatsong" / "pack-1.pklz"
    p_wzs_off = db_root / "watzatsong" / "pack-off.pklz"
    p_standalone = tmp_path / "lonely.pklz"

    cat_repo.list_sources.return_value = [
        LibrarySourceRecord(source_path=builtin_root, source_type=LibrarySourceType.FOLDER, is_builtin=True),
        LibrarySourceRecord(source_path=db_root, source_type=LibrarySourceType.FOLDER, is_builtin=False),
    ]
    cat_repo.list_entries.return_value = [
        PklzCatalogEntry(file_path=p_retro, file_name=p_retro.name, prefix_label="retro", track_count=5),
        PklzCatalogEntry(file_path=p_wzs_1, file_name=p_wzs_1.name, prefix_label="wzs", track_count=10),
        PklzCatalogEntry(file_path=p_wzs_off, file_name=p_wzs_off.name, prefix_label="wzs", track_count=12),
        PklzCatalogEntry(file_path=p_standalone, file_name=p_standalone.name, prefix_label="lonely", track_count=3),
    ]

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
        catalog_service=None,
    )
    try:
        view._db_availability_cache[p_wzs_off] = False
        view.reload_databases()

        wzs_item = _find_tree_item_by_prefix(view._db_tree, "watzatsong")
        standalone_item = _find_tree_item_by_prefix(view._db_tree, ui_strings.CATALOG_SOURCE_STANDALONE)
        off_item = _find_tree_item_by_prefix(view._db_tree, f"{ui_strings.SCANNER_DB_OFFLINE_PREFIX} pack-off.pklz")
        assert wzs_item is not None and standalone_item is not None and off_item is not None

        # 1. Folder menu: Check only this folder + Reveal (enabled), no destructive actions
        wzs_menu = view._build_db_context_menu(wzs_item)
        assert wzs_menu is not None
        actions = {act.text(): act for act in wzs_menu.actions()}
        assert set(actions.keys()) == {
            ui_strings.SCANNER_DB_CTX_CHECK_ONLY_FOLDER,
            ui_strings.SCANNER_DB_CTX_REVEAL,
        }
        assert actions[ui_strings.SCANNER_DB_CTX_REVEAL].isEnabled() is True

        # Trigger Check only this folder -> only online archives inside watzatsong stay checked
        actions[ui_strings.SCANNER_DB_CTX_CHECK_ONLY_FOLDER].trigger()
        assert set(view.get_selected_database_paths()) == {p_wzs_1}

        # Trigger Reveal -> calls QDesktopServices.openUrl without Path.mkdir
        opened_urls: list[Path] = []
        with monkeypatch.context() as mp:
            mp.setattr(Path, "mkdir", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("mkdir forbidden")))
            mp.setattr(
                "src.ui.views.scanner_view.QDesktopServices.openUrl",
                lambda url: opened_urls.append(Path(url.toLocalFile())) or True,
            )
            actions[ui_strings.SCANNER_DB_CTX_REVEAL].trigger()
        assert opened_urls == [db_root / "watzatsong"]

        # 2. Standalone Files root: Check only this folder ONLY (no Reveal)
        standalone_menu = view._build_db_context_menu(standalone_item)
        assert standalone_menu is not None
        standalone_actions = [act.text() for act in standalone_menu.actions()]
        assert standalone_actions == [ui_strings.SCANNER_DB_CTX_CHECK_ONLY_FOLDER]

        # 3. Offline archive: Reveal disabled, no Check only this folder
        off_menu = view._build_db_context_menu(off_item)
        assert off_menu is not None
        off_actions = {act.text(): act for act in off_menu.actions()}
        assert list(off_actions.keys()) == [ui_strings.SCANNER_DB_CTX_REVEAL]
        assert off_actions[ui_strings.SCANNER_DB_CTX_REVEAL].isEnabled() is False
    finally:
        view.shutdown_worker(timeout_ms=2000)


def test_scanner_view_live_refresh_reuses_items_preserves_expand_and_tristates(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Live refreshes reconcile in place without clear(), preserve mid-indexing expand state, keep unchecked archives unchecked, and update tri-states."""
    from src.core.config.models import LibrarySourceRecord, LibrarySourceType

    cand_repo, cat_repo, matcher_service, reconciler, settings_repo = _create_mock_repos(tmp_path)
    cand_repo.list_candidates.return_value = []

    db_root = tmp_path / "DB"
    p1 = db_root / "watzatsong" / "pack-1.pklz"
    p2 = db_root / "watzatsong" / "pack-2.pklz"
    p3 = db_root / "watzatsong" / "pack-3.pklz"

    e1 = PklzCatalogEntry(file_path=p1, file_name=p1.name, prefix_label="wzs", track_count=10)
    e2 = PklzCatalogEntry(file_path=p2, file_name=p2.name, prefix_label="wzs", track_count=20)
    e2_updated = PklzCatalogEntry(file_path=p2, file_name=p2.name, prefix_label="wzs", track_count=25)
    e3 = PklzCatalogEntry(file_path=p3, file_name=p3.name, prefix_label="wzs", track_count=15)

    cat_repo.list_sources.return_value = [
        LibrarySourceRecord(source_path=db_root, source_type=LibrarySourceType.FOLDER, is_builtin=False),
    ]
    cat_repo.list_entries.return_value = [e1, e2]

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
        catalog_service=None,
    )
    try:
        db_item = _find_tree_item_by_prefix(view._db_tree, "DB")
        wzs_item = _find_tree_item_by_prefix(view._db_tree, "watzatsong")
        leaf_1 = _find_tree_item_by_prefix(view._db_tree, "pack-1.pklz")
        leaf_2 = _find_tree_item_by_prefix(view._db_tree, "pack-2.pklz")
        assert all(x is not None for x in (db_item, wzs_item, leaf_1, leaf_2))

        # User expands branches mid-indexing and unchecks pack-1.pklz
        db_item.setExpanded(True)
        wzs_item.setExpanded(True)
        leaf_1.setCheckState(0, Qt.CheckState.Unchecked)
        assert wzs_item.checkState(0) == Qt.CheckState.PartiallyChecked
        assert db_item.checkState(0) == Qt.CheckState.PartiallyChecked

        # Stream in pack-3.pklz and update pack-2.pklz without calling clear()
        cat_repo.list_entries.return_value = [e1, e2_updated, e3]
        with patch.object(view._db_tree, "clear", wraps=view._db_tree.clear) as spy_clear:
            view.reload_databases(auto_check_paths={p3})
            spy_clear.assert_not_called()

        assert _find_tree_item_by_prefix(view._db_tree, "DB") is db_item
        assert _find_tree_item_by_prefix(view._db_tree, "watzatsong") is wzs_item
        assert _find_tree_item_by_prefix(view._db_tree, "pack-1.pklz") is leaf_1
        assert _find_tree_item_by_prefix(view._db_tree, "pack-2.pklz") is leaf_2
        leaf_3 = _find_tree_item_by_prefix(view._db_tree, "pack-3.pklz")
        assert leaf_3 is not None

        # Expand state, updated counts, unchecked preservation, auto-check, and folder tri-states
        assert db_item.isExpanded() is True
        assert wzs_item.isExpanded() is True
        assert leaf_2.text(1) == "25"
        assert leaf_1.checkState(0) == Qt.CheckState.Unchecked
        assert leaf_2.checkState(0) == Qt.CheckState.Checked
        assert leaf_3.checkState(0) == Qt.CheckState.Checked
        assert wzs_item.checkState(0) == Qt.CheckState.PartiallyChecked
        assert db_item.checkState(0) == Qt.CheckState.PartiallyChecked
        assert set(view.get_selected_database_paths()) == {p2, p3}

        # Pruning unchecked pack-1.pklz updates folder tri-states to Checked in place
        cat_repo.list_entries.return_value = [e2_updated, e3]
        with patch.object(view._db_tree, "clear", wraps=view._db_tree.clear) as spy_clear:
            view.reload_databases()
            spy_clear.assert_not_called()

        assert _find_tree_item_by_prefix(view._db_tree, "pack-1.pklz") is None
        assert _find_tree_item_by_prefix(view._db_tree, "watzatsong") is wzs_item
        assert wzs_item.checkState(0) == Qt.CheckState.Checked
        assert db_item.checkState(0) == Qt.CheckState.Checked
    finally:
        view.shutdown_worker(timeout_ms=2000)


def test_scanner_view_offline_online_transitions_reset_foreground_and_checkability_in_place(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Offline-to-online and online-to-offline transitions reuse items and reset columns 0/1 ForegroundRole and ItemIsUserCheckable on archives and folders."""
    from PySide6.QtGui import QBrush, QColor
    from src.core.config.models import LibrarySourceRecord, LibrarySourceType
    from src.ui.theme import get_palette

    cand_repo, cat_repo, matcher_service, reconciler, settings_repo = _create_mock_repos(tmp_path)
    cand_repo.list_candidates.return_value = []

    db_root = tmp_path / "DB"
    p_only = db_root / "offline_only" / "only.pklz"
    p_online = db_root / "mixed" / "a.pklz"
    p_off = db_root / "mixed" / "b.pklz"

    cat_repo.list_sources.return_value = [
        LibrarySourceRecord(source_path=db_root, source_type=LibrarySourceType.FOLDER, is_builtin=False),
    ]
    cat_repo.list_entries.return_value = [
        PklzCatalogEntry(file_path=p_only, file_name=p_only.name, prefix_label="off", track_count=4),
        PklzCatalogEntry(file_path=p_online, file_name=p_online.name, prefix_label="mix", track_count=8),
        PklzCatalogEntry(file_path=p_off, file_name=p_off.name, prefix_label="mix", track_count=6),
    ]

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
        catalog_service=None,
    )
    try:
        pal = get_palette(view._theme)
        expected_amber = QColor(pal.status_missing_text)

        view._on_catalog_availability_probed({p_only: False, p_online: True, p_off: False})

        folder_only = _find_tree_item_by_prefix(view._db_tree, "offline_only")
        leaf_only = _find_tree_item_by_prefix(
            view._db_tree, f"{ui_strings.SCANNER_DB_OFFLINE_PREFIX} only.pklz"
        )
        folder_mixed = _find_tree_item_by_prefix(view._db_tree, "mixed")
        leaf_off = _find_tree_item_by_prefix(
            view._db_tree, f"{ui_strings.SCANNER_DB_OFFLINE_PREFIX} b.pklz"
        )
        assert all(x is not None for x in (folder_only, leaf_only, folder_mixed, leaf_off))

        # Initially offline archive and all-offline folder have amber foreground on columns 0 & 1 and no checkability
        for item in (folder_only, leaf_only, leaf_off):
            assert not (item.flags() & Qt.ItemFlag.ItemIsUserCheckable)
            assert item.checkState(0) == Qt.CheckState.Unchecked
            for col in (0, 1):
                fg = item.data(col, Qt.ItemDataRole.ForegroundRole)
                assert fg is not None
                color = fg.color() if isinstance(fg, QBrush) else fg
                assert color == expected_amber

        # Transition both offline archives back online in place
        with patch.object(view._db_tree, "clear", wraps=view._db_tree.clear) as spy_clear:
            view._on_catalog_availability_probed({p_only: True, p_off: True})
            spy_clear.assert_not_called()

        assert _find_tree_item_by_prefix(view._db_tree, "offline_only") is folder_only
        assert _find_tree_item_by_prefix(view._db_tree, "only.pklz") is leaf_only
        assert _find_tree_item_by_prefix(view._db_tree, "mixed") is folder_mixed
        assert _find_tree_item_by_prefix(view._db_tree, "b.pklz") is leaf_off

        for item in (folder_only, leaf_only, leaf_off):
            assert bool(item.flags() & Qt.ItemFlag.ItemIsUserCheckable) is True
            assert item.checkState(0) == Qt.CheckState.Checked
            assert item.data(0, Qt.ItemDataRole.ForegroundRole) is None
            assert item.data(1, Qt.ItemDataRole.ForegroundRole) is None

        # Transition only.pklz back offline in place -> folder_only and leaf_only regain amber on cols 0 & 1 and lose checkability
        view._on_catalog_availability_probed({p_only: False})
        assert _find_tree_item_by_prefix(view._db_tree, "offline_only") is folder_only
        assert _find_tree_item_by_prefix(
            view._db_tree, f"{ui_strings.SCANNER_DB_OFFLINE_PREFIX} only.pklz"
        ) is leaf_only
        for item in (folder_only, leaf_only):
            assert not (item.flags() & Qt.ItemFlag.ItemIsUserCheckable)
            assert item.checkState(0) == Qt.CheckState.Unchecked
            for col in (0, 1):
                fg = item.data(col, Qt.ItemDataRole.ForegroundRole)
                assert fg is not None
                color = fg.color() if isinstance(fg, QBrush) else fg
                assert color == expected_amber
    finally:
        view.shutdown_worker(timeout_ms=2000)


def test_scanner_view_active_filter_preserves_user_collapsed_folders_on_live_refresh(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Steady-state live refreshes under an active DB filter keep user-collapsed folders collapsed while auto-expanding newly created matching folders."""
    from src.core.config.models import LibrarySourceRecord, LibrarySourceType

    cand_repo, cat_repo, matcher_service, reconciler, settings_repo = _create_mock_repos(tmp_path)
    cand_repo.list_candidates.return_value = []

    db_root = tmp_path / "DB"
    p_wzs_1 = db_root / "watzatsong" / "pack-1.pklz"
    p_wzs_2 = db_root / "watzatsong" / "pack-2.pklz"
    p_extra = db_root / "watzatsong_extra" / "pack-3.pklz"
    p_other = db_root / "other" / "misc.pklz"

    e_wzs_1 = PklzCatalogEntry(file_path=p_wzs_1, file_name=p_wzs_1.name, prefix_label="wzs", track_count=10)
    e_wzs_2 = PklzCatalogEntry(file_path=p_wzs_2, file_name=p_wzs_2.name, prefix_label="wzs", track_count=12)
    e_extra = PklzCatalogEntry(file_path=p_extra, file_name=p_extra.name, prefix_label="extra", track_count=7)
    e_other = PklzCatalogEntry(file_path=p_other, file_name=p_other.name, prefix_label="other", track_count=5)

    cat_repo.list_sources.return_value = [
        LibrarySourceRecord(source_path=db_root, source_type=LibrarySourceType.FOLDER, is_builtin=False),
    ]
    cat_repo.list_entries.return_value = [e_wzs_1, e_other]

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
        catalog_service=None,
    )
    try:
        view._db_filter_input.setText("watzatsong")

        db_item = _find_tree_item_by_prefix(view._db_tree, "DB")
        wzs_item = _find_tree_item_by_prefix(view._db_tree, "watzatsong")
        other_item = _find_tree_item_by_prefix(view._db_tree, "other")
        assert db_item is not None and wzs_item is not None and other_item is not None
        assert db_item.isExpanded() is True
        assert wzs_item.isExpanded() is True
        assert other_item.isHidden() is True

        # User manually collapses watzatsong while filter remains active
        wzs_item.setExpanded(False)
        assert wzs_item.isExpanded() is False

        # Steady-state live refresh adds pack-2 into watzatsong and a new matching folder watzatsong_extra
        cat_repo.list_entries.return_value = [e_wzs_1, e_wzs_2, e_extra, e_other]
        view.reload_databases(auto_check_paths={p_wzs_2, p_extra})

        assert _find_tree_item_by_prefix(view._db_tree, "DB") is db_item
        assert _find_tree_item_by_prefix(view._db_tree, "watzatsong") is wzs_item
        extra_item = _find_tree_item_by_prefix(view._db_tree, "watzatsong_extra")
        assert extra_item is not None

        # User-collapsed folder stays collapsed; newly created matching folder auto-expands
        assert wzs_item.isHidden() is False
        assert wzs_item.isExpanded() is False
        assert extra_item.isHidden() is False
        assert extra_item.isExpanded() is True
        assert other_item.isHidden() is True

        # Clearing filter restores pre-filter collapsed state
        view._db_filter_input.setText("")
        assert db_item.isExpanded() is False
        assert other_item.isHidden() is False
    finally:
        view.shutdown_worker(timeout_ms=2000)


def test_scanner_view_preserves_selection_and_matches_across_startup_verification_and_live_refresh(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Selected candidate row and Match Evidence Inspector survive startup verification and live refreshes."""
    cand_repo, cat_repo, matcher_service, reconciler, settings_repo = _create_mock_repos(tmp_path)
    c1 = ScanCandidateRecord(
        id=10,
        file_path=tmp_path / "alpha.mp3",
        file_name="alpha.mp3",
        relative_path="alpha.mp3",
        file_size_bytes=512,
        status=ScanCandidateStatus.SCANNED,
    )
    c2 = ScanCandidateRecord(
        id=20,
        file_path=tmp_path / "beta.mp3",
        file_name="beta.mp3",
        relative_path="beta.mp3",
        file_size_bytes=512,
        status=ScanCandidateStatus.PENDING,
    )
    match_initial = ScanMatchRecord(
        id=1,
        candidate_id=10,
        engine=ENGINE_NAME_AUDFPRINT,
        matched_track=r"C:\Users\demo\Music\win_track.mp3",
        matched_database="archive-1.pklz",
        aligned_hashes=25,
        raw_hashes=40,
        offset_seconds=3.5,
        confidence=0.83,
    )
    match_updated = ScanMatchRecord(
        id=2,
        candidate_id=10,
        engine=ENGINE_NAME_SHAZAM,
        matched_track="/music/shazam_hit.mp3",
        matched_database="shazam",
        aligned_hashes=0,
        raw_hashes=0,
        offset_seconds=0.0,
        confidence=0.95,
    )
    cand_repo.list_candidates.return_value = [c1, c2]
    cand_repo.get_matches_for_candidate.return_value = [match_initial]
    cat_repo.list_entries.return_value = []

    verify_gate = threading.Event()

    def _gated_verify(cancel_event=None):
        verify_gate.wait(timeout=2.0)
        return CandidateVerificationResult(
            checked_candidates=2,
            missing_candidates=0,
            restored_candidates=0,
            total_candidates=2,
        )

    reconciler.verify_existing_candidates.side_effect = _gated_verify

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )
    try:
        verify_thread = view._cand_thread
        assert verify_thread is not None

        # User selects row 0 before background startup verification completes
        view._cand_table.selectRow(0)
        qapp.processEvents()
        assert view._matches_table.rowCount() == 1
        assert view._matches_table.item(0, 1).text() == "win_track.mp3"
        assert view._matches_table.item(0, 1).toolTip() == r"C:\Users\demo\Music\win_track.mp3"

        cand_repo.get_matches_for_candidate.reset_mock()
        verify_gate.set()
        wait_for_qthread_finished(verify_thread, timeout_ms=3000)
        qapp.sendPostedEvents()
        qapp.processEvents()

        sel_model = view._cand_table.selectionModel()
        assert sel_model is not None
        selected_ids = [
            view._cand_table.item(idx.row(), 0).data(Qt.ItemDataRole.UserRole)
            for idx in sel_model.selectedRows()
        ]
        assert selected_ids == [10]
        assert view._matches_table.rowCount() == 1
        assert view._matches_table.item(0, 1).text() == "win_track.mp3"
        assert view._matches_table.item(0, 1).toolTip() == r"C:\Users\demo\Music\win_track.mp3"
        cand_repo.get_matches_for_candidate.assert_called_once_with(10)

        # Live per-candidate completion refreshes the selected candidate's matches once
        cand_repo.get_matches_for_candidate.reset_mock()
        cand_repo.get_matches_for_candidate.return_value = [match_initial, match_updated]
        view._on_candidate_completed(object())
        qapp.processEvents()

        selected_ids_after = [
            view._cand_table.item(idx.row(), 0).data(Qt.ItemDataRole.UserRole)
            for idx in sel_model.selectedRows()
        ]
        assert selected_ids_after == [10]
        assert view._matches_table.rowCount() == 2
        cand_repo.get_matches_for_candidate.assert_called_once_with(10)
    finally:
        verify_gate.set()
        view.shutdown_worker(timeout_ms=2000)


def test_scanner_view_preserves_multi_row_selection_scroll_and_theme_switch_and_clamps_scroll(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Multi-row selection, vertical scroll offset, and Match Inspector survive refreshes and theme switches."""
    cand_repo, cat_repo, matcher_service, reconciler, settings_repo = _create_mock_repos(tmp_path)
    candidates = [
        ScanCandidateRecord(
            id=i + 1,
            file_path=tmp_path / f"track_{i:02d}.mp3",
            file_name=f"track_{i:02d}.mp3",
            relative_path=f"track_{i:02d}.mp3",
            file_size_bytes=512,
            status=ScanCandidateStatus.SCANNED,
        )
        for i in range(25)
    ]
    matches_by_id = {
        6: [
            ScanMatchRecord(
                id=106,
                candidate_id=6,
                engine=ENGINE_NAME_AUDFPRINT,
                matched_track="/lib/hit_6.mp3",
                matched_database="db.pklz",
                aligned_hashes=20,
                raw_hashes=30,
                offset_seconds=1.0,
                confidence=0.9,
            )
        ],
        9: [
            ScanMatchRecord(
                id=109,
                candidate_id=9,
                engine=ENGINE_NAME_SHAZAM,
                matched_track="/lib/hit_9.mp3",
                matched_database="shazam",
                aligned_hashes=0,
                raw_hashes=0,
                offset_seconds=0.0,
                confidence=0.92,
            )
        ],
    }
    cand_repo.list_candidates.return_value = list(candidates)
    cand_repo.get_matches_for_candidate.side_effect = lambda cid: matches_by_id.get(cid, [])
    cat_repo.list_entries.return_value = []

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )
    try:
        wait_for_thread_completion(view, ("_cand_thread",), timeout_ms=3000)
        qapp.sendPostedEvents()
        qapp.processEvents()

        view.resize(900, 320)
        view.show()
        qapp.processEvents()

        sel_model = view._cand_table.selectionModel()
        assert sel_model is not None
        flags = (
            QItemSelectionModel.SelectionFlag.Select
            | QItemSelectionModel.SelectionFlag.Rows
        )
        sel_model.select(view._cand_table.model().index(5, 0), flags)
        sel_model.select(view._cand_table.model().index(8, 0), flags)
        qapp.processEvents()

        vbar = view._cand_table.verticalScrollBar()
        assert vbar is not None
        assert vbar.maximum() > 0
        target_scroll = min(5, vbar.maximum())
        assert target_scroll > 0
        vbar.setValue(target_scroll)
        assert vbar.value() == target_scroll
        assert view._matches_table.rowCount() == 1
        assert view._matches_table.item(0, 1).text() == "hit_6.mp3"

        # 1. Database refresh preserves multi-row selection, scroll offset, and inspector
        cand_repo.get_matches_for_candidate.reset_mock()
        view.refresh_candidates_from_db()
        selected_ids = [
            view._cand_table.item(idx.row(), 0).data(Qt.ItemDataRole.UserRole)
            for idx in sel_model.selectedRows()
        ]
        assert selected_ids == [6, 9]
        assert vbar.value() == target_scroll
        assert view._matches_table.rowCount() == 1
        assert view._matches_table.item(0, 1).text() == "hit_6.mp3"
        cand_repo.get_matches_for_candidate.assert_called_once_with(6)

        # 2. Theme switch preserves multi-row selection, scroll offset, and re-tints inspector once
        cand_repo.get_matches_for_candidate.reset_mock()
        view.apply_theme(ThemeMode.LIGHT)
        selected_ids_themed = [
            view._cand_table.item(idx.row(), 0).data(Qt.ItemDataRole.UserRole)
            for idx in sel_model.selectedRows()
        ]
        assert selected_ids_themed == [6, 9]
        assert vbar.value() == target_scroll
        assert view._matches_table.rowCount() == 1
        assert view._matches_table.item(0, 1).text() == "hit_6.mp3"
        cand_repo.get_matches_for_candidate.assert_called_once_with(6)

        # 3. Shrinking list removes primary row (id=6), keeps id=9, clamps scroll, updates inspector to id=9
        cand_repo.list_candidates.return_value = [candidates[0], candidates[8]]
        view.refresh_candidates_from_db()
        selected_ids_shrunk = [
            view._cand_table.item(idx.row(), 0).data(Qt.ItemDataRole.UserRole)
            for idx in sel_model.selectedRows()
        ]
        assert selected_ids_shrunk == [9]
        assert 0 <= vbar.value() <= vbar.maximum()
        assert view._matches_table.rowCount() == 1
        assert view._matches_table.item(0, 1).text() == "hit_9.mp3"

        # 4. Emptying queue switches to dropzone and clears Match Evidence Inspector
        cand_repo.list_candidates.return_value = []
        view.refresh_candidates_from_db()
        assert view._cand_stack.currentIndex() == 0
        assert view._matches_table.rowCount() == 0
        assert view._matches_title.text() == ui_strings.SCANNER_SECTION_MATCHES
    finally:
        view.close()
        view.shutdown_worker(timeout_ms=2000)


def test_scanner_view_text_filter_preserves_selection_without_queries_and_clears_when_hidden_or_deleted(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Text filtering performs zero extra match queries and clears inspector when selection is hidden or deleted."""
    cand_repo, cat_repo, matcher_service, reconciler, settings_repo = _create_mock_repos(tmp_path)
    c1 = ScanCandidateRecord(
        id=1,
        file_path=tmp_path / "alpha.mp3",
        file_name="alpha.mp3",
        relative_path="alpha.mp3",
        file_size_bytes=512,
        status=ScanCandidateStatus.SCANNED,
    )
    c2 = ScanCandidateRecord(
        id=2,
        file_path=tmp_path / "beta.mp3",
        file_name="beta.mp3",
        relative_path="beta.mp3",
        file_size_bytes=512,
        status=ScanCandidateStatus.SCANNED,
    )
    m1 = ScanMatchRecord(
        id=11,
        candidate_id=1,
        engine=ENGINE_NAME_AUDFPRINT,
        matched_track="/lib/alpha_hit.mp3",
        matched_database="db.pklz",
        aligned_hashes=18,
        raw_hashes=22,
        offset_seconds=2.0,
        confidence=0.88,
    )
    cand_repo.list_candidates.return_value = [c1, c2]
    cand_repo.get_matches_for_candidate.return_value = [m1]
    cat_repo.list_entries.return_value = []

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )
    try:
        wait_for_thread_completion(view, ("_cand_thread",), timeout_ms=3000)
        qapp.sendPostedEvents()
        qapp.processEvents()

        # Filtering when nothing is selected performs zero match queries
        cand_repo.get_matches_for_candidate.reset_mock()
        view._cand_filter_combo.setText("alpha")
        view._cand_filter_combo.setText("")
        cand_repo.get_matches_for_candidate.assert_not_called()

        # Select alpha.mp3 -> Match Evidence Inspector populates
        view._cand_table.selectRow(0)
        qapp.processEvents()
        assert view._matches_table.rowCount() == 1
        assert view._matches_table.item(0, 1).text() == "alpha_hit.mp3"

        # Filter keeping alpha.mp3 visible -> selection & inspector preserved, ZERO extra match queries
        cand_repo.get_matches_for_candidate.reset_mock()
        view._cand_filter_combo.setText("alp")
        qapp.processEvents()
        sel_model = view._cand_table.selectionModel()
        assert sel_model is not None
        assert [
            view._cand_table.item(idx.row(), 0).data(Qt.ItemDataRole.UserRole)
            for idx in sel_model.selectedRows()
        ] == [1]
        assert view._matches_table.rowCount() == 1
        assert view._matches_table.item(0, 1).text() == "alpha_hit.mp3"
        cand_repo.get_matches_for_candidate.assert_not_called()

        # Filter hiding alpha.mp3 -> clears Match Evidence Inspector and resets title, ZERO match queries
        view._cand_filter_combo.setText("beta")
        qapp.processEvents()
        assert sel_model.selectedRows() == []
        assert view._matches_table.rowCount() == 0
        assert view._matches_title.text() == ui_strings.SCANNER_SECTION_MATCHES
        cand_repo.get_matches_for_candidate.assert_not_called()

        # Clear filter, re-select alpha.mp3, then delete it from DB -> clears Match Evidence Inspector
        view._cand_filter_combo.setText("")
        view._cand_table.selectRow(0)
        qapp.processEvents()
        assert view._matches_table.rowCount() == 1

        cand_repo.list_candidates.return_value = [c2]
        view.refresh_candidates_from_db()
        assert view._matches_table.rowCount() == 0
        assert view._matches_title.text() == ui_strings.SCANNER_SECTION_MATCHES
    finally:
        view.shutdown_worker(timeout_ms=2000)


def test_scanner_view_preserves_candidate_check_states_across_refresh_filter_theme_missing_and_deletion(
    qapp: QApplication, tmp_path: Path
) -> None:
    """User checkbox states persist across refresh, filter, theme, MISSING round-trips, new ingestion, and deletion pruning."""
    cand_repo, cat_repo, matcher_service, reconciler, settings_repo = _create_mock_repos(tmp_path)
    c1 = ScanCandidateRecord(
        id=1,
        file_path=tmp_path / "alpha.mp3",
        file_name="alpha.mp3",
        relative_path="alpha.mp3",
        file_size_bytes=512,
        status=ScanCandidateStatus.PENDING,
    )
    c2 = ScanCandidateRecord(
        id=2,
        file_path=tmp_path / "beta.mp3",
        file_name="beta.mp3",
        relative_path="beta.mp3",
        file_size_bytes=512,
        status=ScanCandidateStatus.SCANNED,
    )
    c3 = ScanCandidateRecord(
        id=3,
        file_path=tmp_path / "gamma.mp3",
        file_name="gamma.mp3",
        relative_path="gamma.mp3",
        file_size_bytes=512,
        status=ScanCandidateStatus.PENDING,
    )
    cand_repo.list_candidates.return_value = [c1, c2, c3]
    cat_repo.list_entries.return_value = []

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )
    try:
        wait_for_thread_completion(view, ("_cand_thread",), timeout_ms=3000)
        qapp.sendPostedEvents()
        qapp.processEvents()

        # User unchecks alpha.mp3 (id=1)
        view._cand_table.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
        assert [c.id for c in view.get_selected_candidates()] == [2, 3]

        # 1. Database refresh preserves unchecked state
        view.refresh_candidates_from_db()
        assert view._cand_table.item(0, 0).checkState() == Qt.CheckState.Unchecked
        assert [c.id for c in view.get_selected_candidates()] == [2, 3]

        # 2. Text filter round-trip preserves unchecked state
        view._cand_filter_combo.setText("beta")
        assert [c.id for c in view.get_selected_candidates()] == [2]
        view._cand_filter_combo.setText("")
        assert view._cand_table.item(0, 0).checkState() == Qt.CheckState.Unchecked
        assert [c.id for c in view.get_selected_candidates()] == [2, 3]

        # 3. Theme switch preserves unchecked state
        view.apply_theme(ThemeMode.LIGHT)
        assert view._cand_table.item(0, 0).checkState() == Qt.CheckState.Unchecked
        assert [c.id for c in view.get_selected_candidates()] == [2, 3]

        # 4. Temporary MISSING status round-trip: renders Unchecked while MISSING,
        #    restores prior user preference (c1=Unchecked, c2=Checked) when returning
        c1_missing = ScanCandidateRecord(
            id=1,
            file_path=c1.file_path,
            file_name=c1.file_name,
            relative_path=c1.relative_path,
            file_size_bytes=512,
            status=ScanCandidateStatus.MISSING,
        )
        c2_missing = ScanCandidateRecord(
            id=2,
            file_path=c2.file_path,
            file_name=c2.file_name,
            relative_path=c2.relative_path,
            file_size_bytes=512,
            status=ScanCandidateStatus.MISSING,
        )
        cand_repo.list_candidates.return_value = [c1_missing, c2_missing, c3]
        view.refresh_candidates_from_db()
        assert view._cand_table.item(0, 0).checkState() == Qt.CheckState.Unchecked
        assert view._cand_table.item(1, 0).checkState() == Qt.CheckState.Unchecked
        assert [c.id for c in view.get_selected_candidates()] == [3]

        cand_repo.list_candidates.return_value = [c1, c2, c3]
        view.refresh_candidates_from_db()
        assert view._cand_table.item(0, 0).checkState() == Qt.CheckState.Unchecked
        assert view._cand_table.item(1, 0).checkState() == Qt.CheckState.Checked
        assert [c.id for c in view.get_selected_candidates()] == [2, 3]

        # 5. Newly ingested non-MISSING candidate defaults to Checked
        c4 = ScanCandidateRecord(
            id=4,
            file_path=tmp_path / "delta.mp3",
            file_name="delta.mp3",
            relative_path="delta.mp3",
            file_size_bytes=512,
            status=ScanCandidateStatus.PENDING,
        )
        cand_repo.list_candidates.return_value = [c1, c2, c3, c4]
        view.refresh_candidates_from_db()
        assert [c.id for c in view.get_selected_candidates()] == [2, 3, 4]

        # 6. Deleted candidate is pruned from _user_cand_check_states
        cand_repo.list_candidates.return_value = [c1, c2, c4]
        view.refresh_candidates_from_db()
        assert 3 not in view._user_cand_check_states
        assert view._user_cand_check_states == {1: False, 2: True, 4: True}
    finally:
        view.shutdown_worker(timeout_ms=2000)


def test_scanner_view_bulk_select_helpers_preserve_hidden_preferences_and_scope_scan_targets_to_visible(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Bulk select helpers sync visible rows while preserving hidden preferences; get_selected_candidates stays visible-scoped."""
    cand_repo, cat_repo, matcher_service, reconciler, settings_repo = _create_mock_repos(tmp_path)
    c1 = ScanCandidateRecord(
        id=1,
        file_path=tmp_path / "alpha.mp3",
        file_name="alpha.mp3",
        relative_path="alpha.mp3",
        file_size_bytes=512,
        status=ScanCandidateStatus.PENDING,
    )
    c2 = ScanCandidateRecord(
        id=2,
        file_path=tmp_path / "beta.mp3",
        file_name="beta.mp3",
        relative_path="beta.mp3",
        file_size_bytes=512,
        status=ScanCandidateStatus.SCANNED,
    )
    c3 = ScanCandidateRecord(
        id=3,
        file_path=tmp_path / "gamma.mp3",
        file_name="gamma.mp3",
        relative_path="gamma.mp3",
        file_size_bytes=512,
        status=ScanCandidateStatus.PENDING,
    )
    cand_repo.list_candidates.return_value = [c1, c2, c3]
    cat_repo.list_entries.return_value = []

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )
    try:
        wait_for_thread_completion(view, ("_cand_thread",), timeout_ms=3000)
        qapp.sendPostedEvents()
        qapp.processEvents()

        # 1. Scan target collection stays scoped to visible checked rows when filtered
        view._cand_filter_combo.setText("alpha")
        assert [c.id for c in view.get_selected_candidates()] == [1]
        view._cand_filter_combo.setText("")
        assert [c.id for c in view.get_selected_candidates()] == [1, 2, 3]

        # 2. _select_unscanned_candidates() syncs visible rows while preserving hidden preferences
        view._cand_table.item(2, 0).setCheckState(Qt.CheckState.Unchecked)  # gamma.mp3 -> False
        assert [c.id for c in view.get_selected_candidates()] == [1, 2]

        view._cand_filter_combo.setText("beta")
        view._select_unscanned_candidates()
        assert view.get_selected_candidates() == []

        view._cand_filter_combo.setText("")
        assert [c.id for c in view.get_selected_candidates()] == [1]
        assert view._cand_table.item(1, 0).checkState() == Qt.CheckState.Unchecked
        assert view._cand_table.item(2, 0).checkState() == Qt.CheckState.Unchecked

        # 3. _select_all_candidates() syncs visible rows while preserving hidden unchecked preference
        view._cand_filter_combo.setText("beta")
        view._select_all_candidates()
        assert [c.id for c in view.get_selected_candidates()] == [2]

        view._cand_filter_combo.setText("")
        assert [c.id for c in view.get_selected_candidates()] == [1, 2]
        assert view._cand_table.item(2, 0).checkState() == Qt.CheckState.Unchecked
    finally:
        view.shutdown_worker(timeout_ms=2000)
