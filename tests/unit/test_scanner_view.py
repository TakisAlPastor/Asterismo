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
    view._on_candidate_selected()

    assert view._matches_table.rowCount() == 1
    assert view._matches_table.item(0, 1).text() == "win_track.mp3"
    assert view._matches_table.item(0, 1).toolTip() == r"C:\Users\demo\Music\win_track.mp3"
