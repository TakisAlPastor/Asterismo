"""Integration test for the Harvester UI -> QThread -> disk SQLite -> ffmpeg/audfprint pipeline."""
from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from src.core.config.models import HarvestTaskStatus
from src.main import bootstrap_application
from tests.helpers.audio_helpers import create_synthetic_wav
from tests.helpers.qt_helpers import wait_for_qthread_finished

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def shared_harvester_wavs(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """Module-scoped deterministic synthetic WAV fixtures for harvester workflow tests."""
    audio_dir = tmp_path_factory.mktemp("harvester_wavs")
    return (
        create_synthetic_wav(audio_dir / "synthetic_1.wav", duration_sec=2.0, freq_hz=440.0, seed=10),
        create_synthetic_wav(audio_dir / "synthetic_2.wav", duration_sec=2.0, freq_hz=660.0, seed=20),
    )


class FakeMockYtDlpAdapter:
    """Mock adapter simulating fast local downloads of synthetic audio."""

    def __init__(self, synthetic_audio_files: list[Path]) -> None:
        self.synthetic_audio_files = synthetic_audio_files
        self.download_call_count = 0

    def extract_info(
        self,
        url: str,
        download: bool = False,
        process: bool = True,
        cancel_event=None,
    ) -> dict:
        return {
            "title": "Fake Channel",
            "entries": [
                {
                    "id": f"fake_track_{i:03d}",
                    "title": f"Fake Track {i:03d}",
                    "webpage_url": f"https://www.youtube.com/watch?v=fake_{i:03d}",
                    "duration": 2.0,
                }
                for i in range(len(self.synthetic_audio_files))
            ],
        }

    def download_track(
        self,
        url: str,
        output_dir: Path,
        filename_template: str = "%(title)s.%(ext)s",
        cancel_event=None,
        progress_callback=None,
    ) -> Path:
        idx = self.download_call_count % len(self.synthetic_audio_files)
        self.download_call_count += 1
        src = self.synthetic_audio_files[idx]
        dest = output_dir / f"track_{idx:03d}_{src.name}"
        dest.write_bytes(src.read_bytes())
        return dest


def test_harvester_worker_qthread_end_to_end_pipeline(
    qapp: QApplication,
    tmp_path: Path,
    shared_harvester_wavs: tuple[Path, Path],
    require_ffmpeg_and_ffprobe: None,
) -> None:
    """Verify HarvesterView.start_queue_harvest() runs off-thread end-to-end with retention and cleanup."""
    audio_1, audio_2 = shared_harvester_wavs
    _app, window = bootstrap_application(base_dir=tmp_path)
    hv = window.harvester_view
    assert hv is not None

    try:
        settings = hv._settings_repo.load()
        settings.keep_downloaded_audio = True
        hv._settings_repo.save(settings)

        fake_adapter = FakeMockYtDlpAdapter([audio_1, audio_2])
        hv._service._ytdlp_factory = lambda _c, _r, _l: fake_adapter

        added = hv._service.add_links(["https://www.youtube.com/playlist?list=PL_TEST_123"])
        assert len(added) == 1
        task = added[0]

        errors: list[str] = []
        hv.start_queue_harvest()
        assert hv._worker is not None
        worker_thread = hv._worker_thread
        assert worker_thread is not None
        hv._worker.error_occurred.connect(errors.append)

        wait_for_qthread_finished(worker_thread, timeout_ms=15000)

        qapp.sendPostedEvents()
        qapp.processEvents()
        assert hv._worker_thread is None or worker_thread.isFinished(), "Worker thread timed out"
        assert not errors, f"HarvesterWorker failed with errors: {errors}"

        completed_task = hv._service._harvest_repo.get_task_by_id(task.id)
        assert completed_task is not None
        assert completed_task.status == HarvestTaskStatus.COMPLETED
        assert completed_task.completed_items == 2

        catalog_entries = hv._service._catalog_repo.list_entries()
        assert len(catalog_entries) == 1
        assert catalog_entries[0].file_path.is_file()
        assert catalog_entries[0].track_count == 2

        retained_dir = settings.paths.archive_dir / "Fake_Channel"
        assert retained_dir.is_dir()
        assert len(list(retained_dir.glob("*.wav"))) == 2
        assert not (tmp_path / "input").exists()
        assert not list(settings.paths.archive_dir.glob(".staging_task_*"))
    finally:
        window.close()


def test_harvester_partial_retry_preserves_prior_pklz_database_end_to_end(
    tmp_path: Path,
    shared_harvester_wavs: tuple[Path, Path],
    require_ffmpeg_and_ffprobe: None,
) -> None:
    """Verify PARTIAL harvest compiles succeeded track and Retry Failed writes a second non-overwriting .pklz."""
    from src.core.database.catalog_repository import CatalogRepository
    from src.core.database.connection import DatabaseManager
    from src.core.database.harvest_repository import HarvestRepository
    from src.core.database.migrations import MigrationManager
    from src.core.database.settings_repository import SettingsRepository
    from src.core.fingerprinter.builder import FingerprintBuilderService
    from src.core.harvester.audio_splitter import AudioSplitterService
    from src.core.harvester.service import HarvesterService
    from src.core.harvester.ytdlp_adapter import YtDlpError
    from src.core.process.binary_locator import BinaryLocator
    from src.core.process.runner import SilentProcessRunner
    from src.core.config.models import AppSettings, WorkspacePaths

    audio_1, audio_2 = shared_harvester_wavs
    db = DatabaseManager(tmp_path / "state.db")
    try:
        MigrationManager(db).apply_all()
        harvest_repo = HarvestRepository(db)
        catalog_repo = CatalogRepository(db)
        settings_repo = SettingsRepository(db, base_dir=tmp_path)
        paths = WorkspacePaths.default(tmp_path)
        paths.ensure_directories()
        settings_repo.save(
            AppSettings(
                paths=paths,
                max_concurrent_downloads=1,
                download_request_delay_seconds=0.0,
                split_long_audio=False,
            )
        )

        fail_second = {"flag": True}

        class _PartialFakeAdapter(FakeMockYtDlpAdapter):
            def download_track(self, url, output_dir, **kwargs):
                if "fake_001" in url and fail_second["flag"]:
                    raise YtDlpError("HTTP Error 404: Not Found")
                src = audio_1 if "fake_000" in url else audio_2
                dest = output_dir / src.name
                dest.write_bytes(src.read_bytes())
                return dest

        adapter = _PartialFakeAdapter([audio_1, audio_2])
        runner = SilentProcessRunner()
        locator = BinaryLocator(paths.bin_dir)
        service = HarvesterService(
            harvest_repo=harvest_repo,
            catalog_repo=catalog_repo,
            settings_repo=settings_repo,
            splitter=AudioSplitterService(runner=runner, locator=locator),
            builder=FingerprintBuilderService(
                runner=runner, locator=locator, catalog_repo=catalog_repo
            ),
            ytdlp_factory=lambda _c, _r, _l: adapter,
        )
        task = service.add_links(["https://www.youtube.com/playlist?list=PL_PARTIAL_E2E"])[0]

        summary1 = service.run_queue()
        assert summary1.tasks_partial == 1
        assert len(summary1.pklz_files_created) == 1
        first_pklz = summary1.pklz_files_created[0]
        assert first_pklz.is_file()
        first_bytes = first_pklz.read_bytes()

        # Retry failed: track 2 succeeds and writes a distinct .pklz without clobbering first_pklz
        fail_second["flag"] = False
        summary2 = service.run_queue(retry_failed_only=True)
        assert summary2.tasks_completed == 1
        assert len(summary2.pklz_files_created) == 1
        second_pklz = summary2.pklz_files_created[0]
        assert second_pklz != first_pklz
        assert second_pklz.is_file()
        assert first_pklz.read_bytes() == first_bytes

        final_task = harvest_repo.get_task_by_id(task.id)
        assert final_task is not None
        assert final_task.status == HarvestTaskStatus.COMPLETED
        assert final_task.completed_items == 2
        assert final_task.failed_items == 0
    finally:
        db.close()
