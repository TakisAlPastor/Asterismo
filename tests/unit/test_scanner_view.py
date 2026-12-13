"""Unit tests for ScannerView and LocalMatcherWorker."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from unittest.mock import create_autospec, patch
from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from src.core.config.constants import (
    ENGINE_NAME_ACOUSTID,
    ENGINE_NAME_AUDIOTAG,
    ENGINE_NAME_AUDFPRINT,
    ENGINE_NAME_SHAZAM,
)
from src.core.config.models import (
    AppSettings,
    LocalMatchResult,
    MatchOptions,
    PklzCatalogEntry,
    ScanCandidateRecord,
    ScanCandidateStatus,
    ScanMatchRecord,
    ScanMode,
    SecretCredentials,
    WorkspacePaths,
)
from src.core.config.secrets_store import SecretsStore
from src.core.matcher.adapters.audiotag_adapter import AudioTagAdapter
from src.core.matcher.adapters.base import RecognitionQuotaExhaustedError
from src.core.matcher.adapters.shazam_adapter import ShazamAdapter
from src.core.matcher.multi_matcher import MultiEngineMatcherService
from src.core.database.candidate_repository import CandidateRepository
from src.core.database.catalog_repository import CatalogRepository
from src.core.database.settings_repository import SettingsRepository
from src.core.matcher.candidate_reconciler import CandidateReconciler
from src.core.matcher.local_matcher import LocalMatcherService
from src.core.process.dependency_doctor import DependencyDoctorService
from src.core.process.runner import SilentProcessRunner
from src.ui.views.scanner_view import ScannerView
from src.ui.workers.matcher_worker import LocalMatcherWorker


def _create_mock_repos(tmp_path: Path):
    mock_candidate_repo = create_autospec(CandidateRepository, instance=True)
    mock_catalog_repo = create_autospec(CatalogRepository, instance=True)
    mock_matcher_service = create_autospec(LocalMatcherService, instance=True)
    mock_reconciler = create_autospec(CandidateReconciler, instance=True)
    mock_settings_repo = create_autospec(SettingsRepository, instance=True)

    settings = AppSettings(paths=WorkspacePaths.default(tmp_path))
    mock_settings_repo.load.return_value = settings

    return (
        mock_candidate_repo,
        mock_catalog_repo,
        mock_matcher_service,
        mock_reconciler,
        mock_settings_repo,
    )


def test_scanner_view_init_and_population(qapp: QApplication, tmp_path: Path) -> None:
    """Verify ScannerView initialization, candidate table rendering, and database tree population."""
    (
        cand_repo,
        cat_repo,
        matcher_service,
        reconciler,
        settings_repo,
    ) = _create_mock_repos(tmp_path)

    (tmp_path / "eurobeat.pklz").write_bytes(b"DATA")
    cat_repo.list_entries.return_value = [
        PklzCatalogEntry(
            file_path=tmp_path / "eurobeat.pklz",
            file_name="eurobeat.pklz",
            prefix_label="Eurobeat",
            track_count=150,
        )
    ]

    cand_repo.list_candidates.return_value = [
        ScanCandidateRecord(
            id=1,
            file_path=tmp_path / "song1.mp3",
            file_name="song1.mp3",
            relative_path="song1.mp3",
            file_size_bytes=4096,
            duration_seconds=125.5,
            status=ScanCandidateStatus.PENDING,
        ),
        ScanCandidateRecord(
            id=2,
            file_path=tmp_path / "song2.wav",
            file_name="song2.wav",
            relative_path="sub/song2.wav",
            file_size_bytes=8192,
            duration_seconds=60.0,
            status=ScanCandidateStatus.SCANNED,
            quick_scanned_at="2026-10-29T12:00:00",
        ),
    ]

    cand_repo.get_matches_for_candidate.side_effect = lambda cid: (
        [
            ScanMatchRecord(
                id=10,
                candidate_id=2,
                engine="audfprint",
                matched_track="Running in the 90s",
                matched_database="eurobeat.pklz",
                aligned_hashes=25,
                confidence=0.88,
            )
        ]
        if cid == 2
        else []
    )

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )

    # Candidate table checks
    assert view._cand_table.rowCount() == 2
    assert view._cand_table.columnCount() == 7
    assert view._cand_table.item(0, 2).text() == "song1.mp3"
    assert view._cand_table.item(0, 1).text() == "PENDING"
    assert view._cand_table.item(0, 3).text() == "02:06"
    assert view._cand_table.item(0, 4).text() == "-"
    assert view._cand_table.item(0, 5).text() == "-"
    assert view._cand_table.item(0, 6).text() == "0"

    assert view._cand_table.item(1, 2).text() == "song2.wav"
    assert view._cand_table.item(1, 1).text() == "SCANNED"
    assert view._cand_table.item(1, 4).text() == "2026-10-29T12:00:00"
    assert view._cand_table.item(1, 5).text() == "-"
    assert view._cand_table.item(1, 6).text() == "1"

    # Database tree checks
    assert view._db_tree.topLevelItemCount() == 1
    parent_item = view._db_tree.topLevelItem(0)
    assert parent_item.text(0) == "Eurobeat"
    assert parent_item.childCount() == 1
    assert parent_item.child(0).text(0) == "eurobeat.pklz"

    # Check selected paths
    paths = view.get_selected_database_paths()
    assert len(paths) == 1
    assert paths[0] == tmp_path / "eurobeat.pklz"


def test_scanner_view_candidate_and_db_selection(qapp: QApplication, tmp_path: Path) -> None:
    """Verify select/deselect all buttons and candidate filtering."""
    (
        cand_repo,
        cat_repo,
        matcher_service,
        reconciler,
        settings_repo,
    ) = _create_mock_repos(tmp_path)

    (tmp_path / "db1.pklz").write_bytes(b"DATA1")
    (tmp_path / "db2.pklz").write_bytes(b"DATA2")
    cat_repo.list_entries.return_value = [
        PklzCatalogEntry(
            file_path=tmp_path / "db1.pklz",
            file_name="db1.pklz",
            prefix_label="Rock",
            track_count=10,
        ),
        PklzCatalogEntry(
            file_path=tmp_path / "db2.pklz",
            file_name="db2.pklz",
            prefix_label="Jazz",
            track_count=20,
        ),
    ]

    cand_repo.list_candidates.return_value = [
        ScanCandidateRecord(
            id=1,
            file_path=tmp_path / "alpha.mp3",
            file_name="alpha.mp3",
            relative_path="alpha.mp3",
            file_size_bytes=1000,
            status=ScanCandidateStatus.PENDING,
        ),
        ScanCandidateRecord(
            id=2,
            file_path=tmp_path / "beta.wav",
            file_name="beta.wav",
            relative_path="beta.wav",
            file_size_bytes=2000,
            status=ScanCandidateStatus.SCANNED,
        ),
    ]
    cand_repo.get_matches_for_candidate.return_value = []

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )

    # Test Database deselect / select
    assert len(view.get_selected_database_paths()) == 2
    view._deselect_all_databases()
    assert len(view.get_selected_database_paths()) == 0
    view._select_all_databases()
    assert len(view.get_selected_database_paths()) == 2

    # Test candidate select unscanned
    view._select_unscanned_candidates()
    selected = view.get_selected_candidates()
    assert len(selected) == 1
    assert selected[0].id == 1

    # Test candidate select all
    view._select_all_candidates()
    selected_all = view.get_selected_candidates()
    assert len(selected_all) == 2

    # Test candidate filter
    view._cand_filter_combo.setText("beta")
    assert view._cand_table.rowCount() == 1
    assert view._cand_table.item(0, 2).text() == "beta.wav"


def test_scanner_view_match_inspector(qapp: QApplication, tmp_path: Path) -> None:
    """Verify match hits table updates when candidate row is clicked."""
    (
        cand_repo,
        cat_repo,
        matcher_service,
        reconciler,
        settings_repo,
    ) = _create_mock_repos(tmp_path)

    cat_repo.list_entries.return_value = []
    cand = ScanCandidateRecord(
        id=42,
        file_path=tmp_path / "lost_tape.mp3",
        file_name="lost_tape.mp3",
        relative_path="lost_tape.mp3",
        file_size_bytes=5000,
        status=ScanCandidateStatus.SCANNED,
    )
    cand_repo.list_candidates.return_value = [cand]
    cand_repo.get_matches_for_candidate.return_value = [
        ScanMatchRecord(
            id=1,
            candidate_id=42,
            engine="audfprint",
            matched_track="Mysterious Song",
            matched_database="synthwave.pklz",
            aligned_hashes=45,
            offset_seconds=12.34,
            confidence=0.95,
        )
    ]

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )

    # Select row 0
    view._cand_table.selectRow(0)
    assert view._matches_table.rowCount() == 1
    assert view._matches_table.item(0, 0).text() == "AUDFPRINT"
    assert view._matches_table.item(0, 1).text() == "Mysterious Song"
    assert view._matches_table.item(0, 2).text() == "synthwave.pklz"
    assert view._matches_table.item(0, 3).text() == "45 hashes"
    assert view._matches_table.item(0, 4).text() == "12.34"
    assert "95.0%" in view._matches_table.item(0, 5).text()


def test_matcher_worker_lifecycle(tmp_path: Path) -> None:
    """Verify LocalMatcherWorker signals and execution."""
    mock_service = create_autospec(LocalMatcherService, instance=True)
    cand = ScanCandidateRecord(
        id=1,
        file_path=tmp_path / "clip.mp3",
        file_name="clip.mp3",
        relative_path="clip.mp3",
        file_size_bytes=1000,
    )
    match_rec = ScanMatchRecord(
        id=1,
        candidate_id=1,
        engine="audfprint",
        matched_track="Song 1",
        matched_database="db.pklz",
        aligned_hashes=20,
    )
    expected_result = LocalMatchResult(
        candidate_path=cand.file_path,
        candidate_id=cand.id,
        matches=(match_rec,),
        databases_searched=1,
        elapsed_seconds=0.1,
    )
    mock_service.match_single_candidate.return_value = expected_result

    worker = LocalMatcherWorker(
        matcher_service=mock_service,
        candidates=[cand],
        target_databases=[tmp_path / "db.pklz"],
        options=MatchOptions(),
    )

    candidates_done = []
    matches_emitted = []
    scan_done = []

    worker.candidate_completed.connect(candidates_done.append)
    worker.match_detected.connect(matches_emitted.append)
    worker.scan_completed.connect(scan_done.append)

    worker.run()

    assert len(candidates_done) == 1
    assert candidates_done[0] == expected_result
    assert len(matches_emitted) == 1
    assert matches_emitted[0] == match_rec
    assert len(scan_done) == 1


def test_matcher_worker_cancellation(tmp_path: Path) -> None:
    """Verify LocalMatcherWorker gracefully handles cancellation."""
    mock_service = create_autospec(LocalMatcherService, instance=True)
    cand = ScanCandidateRecord(
        id=1,
        file_path=tmp_path / "clip.mp3",
        file_name="clip.mp3",
        relative_path="clip.mp3",
        file_size_bytes=1000,
    )

    worker = LocalMatcherWorker(
        matcher_service=mock_service,
        candidates=[cand],
        target_databases=[tmp_path / "db.pklz"],
    )

    status_emitted = []
    worker.status_changed.connect(status_emitted.append)

    worker.cancel()
    worker.run()

    assert any("cancelled" in s.lower() for s in status_emitted)
    mock_service.match_single_candidate.assert_not_called()


def test_main_window_wires_scanner_view(qapp: QApplication, tmp_path: Path) -> None:
    """Verify MainWindow integrates ScannerView into stack index 2."""
    from src.ui.main_window import MainWindow

    (
        cand_repo,
        cat_repo,
        matcher_service,
        reconciler,
        settings_repo,
    ) = _create_mock_repos(tmp_path)

    cand_repo.list_candidates.return_value = []
    cat_repo.list_entries.return_value = []

    mock_scanner_view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )

    mock_secrets_store = create_autospec(SecretsStore, instance=True)
    mock_secrets_store.load.return_value = SecretCredentials()
    mock_doctor_service = create_autospec(DependencyDoctorService, instance=True)
    mock_runner = create_autospec(SilentProcessRunner, instance=True)

    window = MainWindow(
        base_dir=tmp_path,
        settings_repo=settings_repo,
        secrets_store=mock_secrets_store,
        doctor_service=mock_doctor_service,
        process_runner=mock_runner,
        scanner_view=mock_scanner_view,
    )

    assert window.scanner_view is not None
    assert isinstance(window.scanner_view, ScannerView)

    # Switch to Scanner (row index 2)
    window._sidebar.setCurrentRow(2)
    assert window.view_stack.currentIndex() == 2


def test_scanner_view_missing_databases_and_refresh_button(qapp: QApplication, tmp_path: Path) -> None:
    """Verify missing databases are badged and unchecked, and Refresh button reloads."""
    (
        cand_repo,
        cat_repo,
        matcher_service,
        reconciler,
        settings_repo,
    ) = _create_mock_repos(tmp_path)

    existing_db = tmp_path / "valid.pklz"
    existing_db.write_bytes(b"DATA")
    missing_db = tmp_path / "ghost.pklz"

    cat_repo.list_entries.return_value = [
        PklzCatalogEntry(file_path=existing_db, file_name="valid.pklz",
                         prefix_label="Lib", track_count=10),
        PklzCatalogEntry(file_path=missing_db, file_name="ghost.pklz",
                         prefix_label="Lib", track_count=5),
    ]
    cand_repo.list_candidates.return_value = []

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )

    # Check button exists
    assert hasattr(view, "_btn_refresh_dbs")

    # Tree should have 1 group with 2 children
    assert view._db_tree.topLevelItemCount() == 1
    group_item = view._db_tree.topLevelItem(0)
    assert group_item.childCount() == 2

    valid_child = group_item.child(0)
    missing_child = group_item.child(1)

    assert valid_child.text(0) == "valid.pklz"
    assert valid_child.checkState(0) == Qt.CheckState.Checked

    assert missing_child.text(0) == "[Missing] ghost.pklz"
    assert missing_child.checkState(0) == Qt.CheckState.Unchecked

    # Only existing_db should be in selected paths
    assert view.get_selected_database_paths() == [existing_db.resolve()]

    # Click Refresh button -> should re-query list_entries
    cat_repo.list_entries.reset_mock()
    view._btn_refresh_dbs.click()
    cat_repo.list_entries.assert_called_once()


def test_scanner_view_purge_missing_and_delete_selected(qapp: QApplication, tmp_path: Path) -> None:
    """Verify purge_missing_candidates and _delete_selected_candidates call repo and reload table."""
    cand_repo = create_autospec(CandidateRepository, instance=True)
    cat_repo = create_autospec(CatalogRepository, instance=True)
    matcher_service = create_autospec(LocalMatcherService, instance=True)
    reconciler = create_autospec(CandidateReconciler, instance=True)
    settings_repo = create_autospec(SettingsRepository, instance=True)

    settings = AppSettings(
        paths=replace(WorkspacePaths.default(tmp_path), input_dir=tmp_path)
    )
    settings_repo.load.return_value = settings

    cand1 = ScanCandidateRecord(
        id=10,
        file_path=tmp_path / "song1.mp3",
        file_name="song1.mp3",
        relative_path="song1.mp3",
        file_size_bytes=1000,
        status=ScanCandidateStatus.MISSING,
    )
    cand2 = ScanCandidateRecord(
        id=20,
        file_path=tmp_path / "song2.mp3",
        file_name="song2.mp3",
        relative_path="song2.mp3",
        file_size_bytes=2000,
        status=ScanCandidateStatus.PENDING,
    )
    cand_repo.list_candidates.return_value = [cand1, cand2]
    cat_repo.list_entries.return_value = []
    cand_repo.delete_missing_candidates.return_value = 1
    cand_repo.delete_candidates.return_value = 1

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )

    # Purge missing
    view.purge_missing_candidates()
    cand_repo.delete_missing_candidates.assert_called_once()

    # Select row 1 (song2.mp3 with id 20)
    view._cand_table.selectRow(1)
    view._delete_selected_candidates()
    cand_repo.delete_candidates.assert_called_with([20])


def test_scanner_view_engine_checkboxes_and_credential_badges(qapp: QApplication, tmp_path: Path) -> None:
    """Verify engine checkboxes and live badges reflect configured/missing credentials."""
    (
        cand_repo,
        cat_repo,
        matcher_service,
        reconciler,
        settings_repo,
    ) = _create_mock_repos(tmp_path)
    cand_repo.list_candidates.return_value = []
    cat_repo.list_entries.return_value = []

    mock_secrets_store = create_autospec(SecretsStore, instance=True)

    # 1. Missing credentials: both AcoustID and AudioTag disabled with Key Missing badge
    mock_secrets_store.load.return_value = SecretCredentials()
    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
        secrets_store=mock_secrets_store,
    )

    assert view._cb_engine_local.isChecked() is True
    assert view._cb_engine_shazam.isChecked() is True

    assert view._cb_engine_acoustid.isEnabled() is False
    assert view._cb_engine_acoustid.isChecked() is False
    assert view._badge_acoustid.text() == "Key Missing"

    assert view._cb_engine_audiotag.isEnabled() is False
    assert view._cb_engine_audiotag.isChecked() is False
    assert view._badge_audiotag.text() == "Key Missing"

    assert view.get_enabled_engines() == (ENGINE_NAME_AUDFPRINT, ENGINE_NAME_SHAZAM)

    # 2. Configured credentials: both enabled and checked
    mock_secrets_store.load.return_value = SecretCredentials(
        acoustid_api_key="acoustid-123",
        audiotag_api_key="audiotag-456",
    )
    view.refresh_credential_status()

    assert view._cb_engine_acoustid.isEnabled() is True
    assert view._cb_engine_acoustid.isChecked() is True
    assert view._badge_acoustid.text() == "Configured"

    assert view._cb_engine_audiotag.isEnabled() is True
    assert view._cb_engine_audiotag.isChecked() is True
    assert view._badge_audiotag.text() == "Configured"

    assert view.get_enabled_engines() == (
        ENGINE_NAME_AUDFPRINT,
        ENGINE_NAME_SHAZAM,
        ENGINE_NAME_ACOUSTID,
        ENGINE_NAME_AUDIOTAG,
    )

    # 3. Other cloud adapters without AudioTag exhaustion leave AudioTag enabled
    mock_multi = create_autospec(MultiEngineMatcherService, instance=True)
    mock_shazam = create_autospec(ShazamAdapter, instance=True)
    mock_shazam.engine_name = ENGINE_NAME_SHAZAM
    mock_multi.cloud_adapters = (mock_shazam,)
    view._multi_matcher = mock_multi
    view.refresh_credential_status()
    assert view._cb_engine_audiotag.isEnabled() is True
    assert view._badge_audiotag.text() == "Configured"

    # 4. AudioTag quota exhausted via strict autospec (ensuring typo attribute raises AttributeError)
    mock_adapter = create_autospec(AudioTagAdapter, instance=True)
    mock_adapter.engine_name = ENGINE_NAME_AUDIOTAG
    mock_adapter.is_quota_exhausted = True
    try:
        _ = mock_adapter.quota_exhausted
    except AttributeError:
        pass
    else:
        raise AssertionError("Expected create_autospec(AudioTagAdapter) to reject typo attribute 'quota_exhausted'")

    mock_multi.cloud_adapters = (mock_adapter,)
    view.refresh_credential_status()

    assert view._cb_engine_audiotag.isEnabled() is False
    assert view._cb_engine_audiotag.isChecked() is False
    assert view._badge_audiotag.text() == "Quota Exhausted"
    assert ENGINE_NAME_AUDIOTAG not in view.get_enabled_engines()

    # 5. Concrete AudioTagAdapter whose circuit breaker is tripped
    real_adapter = AudioTagAdapter(api_key="audiotag-456")
    assert real_adapter.is_quota_exhausted is False
    mock_multi.cloud_adapters = (real_adapter,)
    view.refresh_credential_status()
    assert view._cb_engine_audiotag.isEnabled() is True
    assert view._badge_audiotag.text() == "Configured"

    try:
        real_adapter._classify_error_and_raise("Insufficient credit balance")
    except RecognitionQuotaExhaustedError:
        pass
    assert real_adapter.is_quota_exhausted is True

    view.refresh_credential_status()
    assert view._cb_engine_audiotag.isEnabled() is False
    assert view._cb_engine_audiotag.isChecked() is False
    assert view._badge_audiotag.text() == "Quota Exhausted"
    assert "exhausted" in view._cb_engine_audiotag.toolTip().lower()
    assert ENGINE_NAME_AUDIOTAG not in view.get_enabled_engines()


def test_scanner_view_start_scan_guards(qapp: QApplication, tmp_path: Path) -> None:
    """Verify start_scan validation rules for candidates, engines, and target databases."""
    from unittest.mock import AsyncMock
    from src.core.matcher.multi_matcher import MultiEngineCandidateResult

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

    logs = []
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
        "At least one target .pklz database must be selected" in m for m in logs)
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


def test_scanner_view_multi_engine_matches_inspector(qapp: QApplication, tmp_path: Path) -> None:
    """Verify matches table properly displays hits from different engines."""
    (
        cand_repo,
        cat_repo,
        matcher_service,
        reconciler,
        settings_repo,
    ) = _create_mock_repos(tmp_path)

    cand = ScanCandidateRecord(
        id=77,
        file_path=tmp_path / "hit_song.mp3",
        file_name="hit_song.mp3",
        relative_path="hit_song.mp3",
        file_size_bytes=2000,
        status=ScanCandidateStatus.SCANNED,
    )
    cand_repo.list_candidates.return_value = [cand]
    cat_repo.list_entries.return_value = []

    cand_repo.get_matches_for_candidate.return_value = [
        ScanMatchRecord(
            id=1,
            candidate_id=77,
            engine=ENGINE_NAME_SHAZAM,
            matched_track="Darude - Sandstorm",
            matched_database="Shazam Catalog",
            confidence=0.99,
            offset_seconds=2.5,
            details_json='{"isrc": "FI123456"}',
        ),
        ScanMatchRecord(
            id=2,
            candidate_id=77,
            engine=ENGINE_NAME_ACOUSTID,
            matched_track="Sandstorm (Radio Edit)",
            matched_database="MusicBrainz",
            confidence=0.88,
            offset_seconds=0.0,
            details_json='{"score": 0.88}',
        ),
    ]

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )

    view._cand_table.selectRow(0)
    assert view._matches_table.rowCount() == 2

    # Row 0: Shazam
    assert view._matches_table.item(0, 0).text() == "SHAZAM"
    assert view._matches_table.item(0, 1).text() == "Darude - Sandstorm"
    assert view._matches_table.item(0, 2).text() == "Shazam Catalog"
    assert view._matches_table.item(0, 3).text() == '{"isrc": "FI123456"}'
    assert view._matches_table.item(0, 4).text() == "2.50"
    assert "99.0%" in view._matches_table.item(0, 5).text()

    # Row 1: AcoustID
    assert view._matches_table.item(1, 0).text() == "ACOUSTID"
    assert view._matches_table.item(1, 1).text() == "Sandstorm (Radio Edit)"
    assert view._matches_table.item(1, 2).text() == "MusicBrainz"
    assert view._matches_table.item(1, 3).text() == '{"score": 0.88}'
    assert view._matches_table.item(1, 4).text() == "0.00"
    assert "88.0%" in view._matches_table.item(1, 5).text()


def test_scanner_view_scan_mode_selection(qapp: QApplication, tmp_path: Path) -> None:
    """Verify scan mode radio group toggles and get_scan_mode / set_scan_mode."""
    (
        cand_repo,
        cat_repo,
        matcher_service,
        reconciler,
        settings_repo,
    ) = _create_mock_repos(tmp_path)
    cand_repo.list_candidates.return_value = []
    cat_repo.list_entries.return_value = []

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )

    assert view.get_scan_mode() == ScanMode.QUICK

    view.set_scan_mode(ScanMode.LONG)
    assert view.get_scan_mode() == ScanMode.LONG
    assert view._radio_long_scan.isChecked()

    view.set_scan_mode(ScanMode.BOTH)
    assert view.get_scan_mode() == ScanMode.BOTH
    assert view._radio_both_scan.isChecked()

    view._radio_quick_scan.click()
    assert view.get_scan_mode() == ScanMode.QUICK


def test_scanner_view_cloud_long_scan_confirmation_dialog(qapp: QApplication, tmp_path: Path) -> None:
    """Verify confirmation warning dialog behavior when toggling cloud long scan."""
    (
        cand_repo,
        cat_repo,
        matcher_service,
        reconciler,
        settings_repo,
    ) = _create_mock_repos(tmp_path)
    cand_repo.list_candidates.return_value = []
    cat_repo.list_entries.return_value = []

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )

    assert view._cb_allow_cloud_long_scan.isChecked() is False

    # 1. User clicks checkbox and rejects warning
    with patch.object(QMessageBox, "warning", return_value=QMessageBox.StandardButton.No):
        view._cb_allow_cloud_long_scan.click()
        assert view._cb_allow_cloud_long_scan.isChecked() is False

    # 2. User clicks checkbox and confirms warning
    with patch.object(QMessageBox, "warning", return_value=QMessageBox.StandardButton.Yes):
        view._cb_allow_cloud_long_scan.click()
        assert view._cb_allow_cloud_long_scan.isChecked() is True


def test_scanner_view_report_export_actions(qapp: QApplication, tmp_path: Path) -> None:
    """Verify export_report generates CSV, JSON, and Markdown files under configured output dir."""
    (
        cand_repo,
        cat_repo,
        matcher_service,
        reconciler,
        settings_repo,
    ) = _create_mock_repos(tmp_path)

    out_dir = tmp_path / "custom_output"
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = replace(WorkspacePaths.default(tmp_path), output_dir=out_dir)
    settings = AppSettings(paths=paths)
    settings_repo.load.return_value = settings

    cand = ScanCandidateRecord(
        id=5,
        file_path=tmp_path / "track.mp3",
        file_name="track.mp3",
        relative_path="track.mp3",
        file_size_bytes=1000,
        status=ScanCandidateStatus.SCANNED,
        quick_scanned_at="2026-11-03T18:00:00",
    )
    match_rec = ScanMatchRecord(
        id=99,
        candidate_id=5,
        engine="audfprint",
        matched_track="Lost Track",
        matched_database="db.pklz",
        aligned_hashes=12,
        confidence=0.92,
    )
    cand_repo.list_candidates.return_value = [cand]
    cand_repo.get_matches_for_candidate.return_value = [match_rec]
    cat_repo.list_entries.return_value = []

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )

    # Export CSV
    csv_file = view.export_report("csv")
    assert csv_file is not None
    assert csv_file.is_file()
    assert "Lost Track" in csv_file.read_text(encoding="utf-8")

    # Export JSON
    json_file = view.export_report("json")
    assert json_file is not None
    assert json_file.is_file()
    assert "Lost Track" in json_file.read_text(encoding="utf-8")

    # Export Markdown
    md_file = view.export_report("md")
    assert md_file is not None
    assert md_file.is_file()
    assert "Lost Track" in md_file.read_text(encoding="utf-8")


def test_scanner_view_variation_progress_does_not_cancel_worker(qapp: QApplication, tmp_path: Path) -> None:
    """Verify worker variation_progress updates status label without cancelling active worker."""
    import asyncio
    import threading
    from unittest.mock import AsyncMock
    from src.core.matcher.multi_matcher import MultiEngineCandidateResult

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

    from PySide6.QtCore import QObject, Slot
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


def test_scanner_view_cancel_scan_and_delete_shortcut(qapp: QApplication, tmp_path: Path) -> None:
    """Verify cancel_scan disables cancel action cleanly and Delete key removes selected candidates."""
    cand_repo, cat_repo, matcher_service, reconciler, settings_repo = _create_mock_repos(tmp_path)
    cand = ScanCandidateRecord(
        id=9,
        file_path=tmp_path / "remove_me.mp3",
        file_name="remove_me.mp3",
        relative_path="remove_me.mp3",
        file_size_bytes=512,
        status=ScanCandidateStatus.PENDING,
    )
    cand_repo.list_candidates.return_value = [cand]
    cat_repo.list_entries.return_value = []
    cand_repo.delete_candidates.return_value = 1

    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )

    # Trigger Delete keypress via QKeyEvent on candidate table
    from PySide6.QtGui import QKeyEvent
    view._cand_table.selectRow(0)
    key_ev = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier)
    handled = view.eventFilter(view._cand_table, key_ev)
    assert handled is True
    cand_repo.delete_candidates.assert_called_once_with([9])

    # Calling cancel_scan while idle is safe (no crash)
    view.cancel_scan()


def test_scanner_view_start_scan_omitted_when_long_without_cloud_permission_and_no_local(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify that start_scan directly displays omission message when in Long mode with no permitted engines."""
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

    logs = []
    view = ScannerView(
        candidate_repo=cand_repo,
        catalog_repo=cat_repo,
        matcher_service=matcher_service,
        reconciler=reconciler,
        settings_repo=settings_repo,
    )
    view.log_requested.connect(logs.append)

    # Candidate checked
    view._cand_table.item(0, 0).setCheckState(Qt.CheckState.Checked)

    # Mode: Long Scan, Cloud Permission: False, Local engine: False, Shazam: True
    view.set_scan_mode(ScanMode.LONG)
    view._cb_allow_cloud_long_scan.setChecked(False)
    view._cb_engine_local.setChecked(False)
    view._cb_engine_shazam.setChecked(True)

    view.start_scan()

    assert view._worker_thread is None
    assert "Cloud permutations permission is not enabled" in view._status_label.text()
    assert any("Long Scan omitted: Cloud permutations permission is not enabled" in msg for msg in logs)


def test_scanner_view_propagates_shared_runner_locator_and_guards_autospec(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify ScannerView wires shared runner/locator to adapters & synthesizer without mutating injected bin_dir."""
    from src.core.matcher.adapters.acoustid_adapter import AcoustIDAdapter
    from src.core.process.binary_locator import BinaryLocator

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


