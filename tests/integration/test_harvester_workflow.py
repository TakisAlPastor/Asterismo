"""Integration test for the Harvester UI -> QThread -> disk SQLite -> ffmpeg/audfprint pipeline."""
from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from src.core.config.models import HarvestTaskStatus
from src.main import bootstrap_application
from tests.helpers.audio_helpers import create_synthetic_wav
from tests.helpers.qt_helpers import wait_for_signal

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
        hv._service._ytdlp_factory = lambda c, i: fake_adapter

        added = hv._service.add_links(["https://www.youtube.com/playlist?list=PL_TEST_123"])
        assert len(added) == 1
        task = added[0]

        errors: list[str] = []
        hv.start_queue_harvest()
        assert hv._worker is not None
        worker_thread = hv._worker_thread
        assert worker_thread is not None
        hv._worker.error_occurred.connect(errors.append)

        if hv._worker_thread is not None and not worker_thread.isFinished():
            assert wait_for_signal(worker_thread.finished, timeout_ms=15000) is True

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
