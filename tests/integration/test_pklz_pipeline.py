"""Integration tests for audio splitting, .pklz compilation, and catalog registration."""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

import src.core.fingerprinter.builder as builder_module
from src.core.config.constants import (
    AUDFPRINT_DEFAULT_SAMPLERATE,
    DEP_KEY_FFMPEG,
)
from src.core.database.catalog_repository import CatalogRepository
from src.core.database.connection import DatabaseManager
from src.core.fingerprinter.builder import (
    FingerprintBuilderError,
    FingerprintBuilderService,
    ensure_audfprint_importable,
)
from src.core.fingerprinter.catalog_service import CatalogService
from src.core.harvester.audio_splitter import AudioSplitterService
from src.core.process.binary_locator import BinaryLocator
from src.core.process.runner import SilentProcessRunner
from tests.helpers.audio_helpers import create_synthetic_wav

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def shared_wav_6s(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Module-scoped 6-second deterministic WAV source for splitting tests."""
    wav_dir = tmp_path_factory.mktemp("wav_split")
    return create_synthetic_wav(wav_dir / "long_audio.wav", duration_sec=6.0, freq_hz=440.0)


@pytest.fixture(scope="module")
def shared_wav_tracks(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, ...]:
    """Module-scoped set of 4 distinct deterministic WAV tracks reused across .pklz build tests."""
    audio_dir = tmp_path_factory.mktemp("wav_tracks")
    return tuple(
        create_synthetic_wav(
            audio_dir / f"track_{i}.wav",
            duration_sec=1.5,
            freq_hz=350.0 + i * 120.0,
            seed=42 + i,
        )
        for i in range(4)
    )


@pytest.fixture(scope="module")
def shared_single_pklz(
    tmp_path_factory: pytest.TempPathFactory,
    shared_wav_tracks: tuple[Path, ...],
) -> Path:
    """Compile one real single-track .pklz once per module for catalog integration checks."""
    locator = BinaryLocator()
    if locator.locate(DEP_KEY_FFMPEG) is None:
        pytest.skip("Required external binary not available in test environment: ffmpeg")

    out_dir = tmp_path_factory.mktemp("shared_pklz")
    builder = FingerprintBuilderService(
        runner=SilentProcessRunner(),
        locator=locator,
        catalog_repo=None,
    )
    built = builder.build_batches(
        audio_files=[shared_wav_tracks[0]],
        output_dir=out_dir,
        archive_prefix="ext_radio",
        batch_size=10,
        worker_count=1,
    )
    return built[0].pklz_path


def test_real_audio_splitter_pipeline(
    tmp_path: Path,
    shared_wav_6s: Path,
    require_ffmpeg_and_ffprobe: None,
) -> None:
    """Verify real ffprobe and ffmpeg slicing on synthetic audio."""
    splitter = AudioSplitterService(runner=SilentProcessRunner(), locator=BinaryLocator())

    wav_path = tmp_path / "long_audio.wav"
    shutil.copy2(shared_wav_6s, wav_path)

    duration = splitter.probe_duration(wav_path)
    assert duration is not None
    assert duration == pytest.approx(6.0, abs=0.2)

    split_result = splitter.split_file_in_place(
        file_path=wav_path,
        threshold_seconds=4,
        segment_seconds=2,
    )

    assert split_result.was_split is True
    assert not wav_path.exists()
    assert len(split_result.piece_paths) == 3

    for piece in split_result.piece_paths:
        assert piece.exists()
        assert piece.stat().st_size > 0
        piece_dur = splitter.probe_duration(piece)
        assert piece_dur is not None
        assert piece_dur == pytest.approx(2.0, abs=0.3)


def test_real_fingerprint_builder_inprocess_and_catalog(
    tmp_path: Path,
    memory_db: DatabaseManager,
    shared_wav_tracks: tuple[Path, ...],
    require_ffmpeg: None,
) -> None:
    """Verify in-process .pklz building, landmark extraction, corrupt-file isolation, and SQLite registration."""
    catalog_repo = CatalogRepository(memory_db)
    builder = FingerprintBuilderService(
        runner=SilentProcessRunner(),
        locator=BinaryLocator(),
        catalog_repo=catalog_repo,
    )

    valid_tracks = list(shared_wav_tracks[:3])
    corrupt_track = tmp_path / "track_corrupt.wav"
    corrupt_track.write_bytes(b"NOT_A_VALID_WAV")

    results = builder.build_batches(
        audio_files=[*valid_tracks, corrupt_track],
        output_dir=tmp_path / "pklz_out",
        archive_prefix="@TestArtist",
        batch_size=10,
        worker_count=2,
    )

    assert len(results) == 1
    res = results[0]
    assert res.batch_index == 1
    assert res.pklz_path.exists()
    assert res.pklz_path.suffix == ".pklz"
    assert res.pklz_path.read_bytes()[:2] == b"\x1f\x8b"

    assert res.stats.track_count == 3
    assert res.stats.total_hashes > 0
    assert res.stats.file_size_bytes > 0
    assert len(res.stats.sha256_hash) == 64
    assert res.stats.track_names == tuple(t.name for t in valid_tracks)
    assert res.unreadable_files == (corrupt_track,)

    assert res.catalog_entry is not None
    assert res.catalog_entry.prefix_label == "@TestArtist"
    assert res.catalog_entry.track_count == 3
    assert res.catalog_entry.total_hashes == res.stats.total_hashes

    saved_entry = catalog_repo.get_by_path(res.pklz_path)
    assert saved_entry is not None
    assert saved_entry.sha256_hash == res.stats.sha256_hash


def test_real_audio_read_under_simulated_frozen_linux_sanitizes_ld_library_path(
    tmp_path: Path,
    shared_wav_tracks: tuple[Path, ...],
    monkeypatch: pytest.MonkeyPatch,
    require_ffmpeg: None,
) -> None:
    """Verify real ffmpeg decoding succeeds when frozen Linux LD_LIBRARY_PATH is simulated."""
    ensure_audfprint_importable()
    import audio_read

    audio_dir = tmp_path / ("Audio: Tape 1" if sys.platform.startswith("linux") else "audio_tape")
    audio_dir.mkdir()
    wav_path = audio_dir / "clip.wav"
    shutil.copy2(shared_wav_tracks[0], wav_path)

    ffmpeg_bin = BinaryLocator().locate(DEP_KEY_FFMPEG)
    assert ffmpeg_bin is not None

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("LD_LIBRARY_PATH", str(tmp_path / "fake_meipass_internal"))
    monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    monkeypatch.setenv("ASTERISMO_FFMPEG_BIN", str(ffmpeg_bin))

    captured_envs: list[dict[str, str] | None] = []
    real_popen = audio_read.subprocess.Popen

    def _spy_popen(*args, **kwargs):
        captured_envs.append(kwargs.get("env"))
        return real_popen(*args, **kwargs)

    monkeypatch.setattr(audio_read.subprocess, "Popen", _spy_popen)

    samples, sr = audio_read.audio_read(
        str(wav_path), sr=AUDFPRINT_DEFAULT_SAMPLERATE, channels=1
    )

    assert sr == AUDFPRINT_DEFAULT_SAMPLERATE
    assert len(samples) > 0
    assert len(captured_envs) == 1
    assert captured_envs[0] is not None
    assert "LD_LIBRARY_PATH" not in captured_envs[0]
    assert captured_envs[0].get("PYINSTALLER_RESET_ENVIRONMENT") == "1"


def test_real_multipart_subprocess_build_batches(
    tmp_path: Path,
    memory_db: DatabaseManager,
    shared_wav_tracks: tuple[Path, ...],
    monkeypatch: pytest.MonkeyPatch,
    require_ffmpeg: None,
) -> None:
    """Verify real multi-part subprocess extract + assemble via the public build_batches seam."""
    ensure_audfprint_importable()
    import hash_table

    catalog_repo = CatalogRepository(memory_db)
    builder = FingerprintBuilderService(
        runner=SilentProcessRunner(),
        locator=BinaryLocator(),
        catalog_repo=catalog_repo,
    )

    monkeypatch.setattr(builder_module, "AUDFPRINT_MIN_FILES_FOR_MULTIPART", 4)
    monkeypatch.setattr(builder_module, "AUDFPRINT_MIN_FILES_PER_PART", 2)

    mp_out = tmp_path / "mp_out"
    mp_work = tmp_path / "mp_work"
    mp_results = builder.build_batches(
        audio_files=list(shared_wav_tracks),
        output_dir=mp_out,
        archive_prefix="@MultipartPack",
        work_dir=mp_work,
        batch_size=10,
        worker_count=2,
    )

    assert len(mp_results) == 1
    mp_res = mp_results[0]
    expected_names = tuple(t.name for t in shared_wav_tracks)
    assert mp_res.pklz_path.is_file()
    assert mp_res.pklz_path.read_bytes()[:2] == b"\x1f\x8b"
    assert mp_res.unreadable_files == ()
    assert mp_res.stats.track_count == 4
    assert mp_res.stats.total_hashes > 0
    assert mp_res.stats.track_names == expected_names
    assert all("/" not in name and "\\" not in name for name in mp_res.stats.track_names)

    ht = hash_table.HashTable(str(mp_res.pklz_path))
    assert tuple(ht.names) == expected_names
    assert int(ht.totalhashes()) == mp_res.stats.total_hashes

    assert list(mp_work.glob("*.part*")) == []
    assert list(mp_out.glob("*.part*")) == []
    assert list(mp_out.glob("*.tmp")) == []

    assert mp_res.catalog_entry is not None
    saved_entry = catalog_repo.get_by_path(mp_res.pklz_path)
    assert saved_entry is not None
    assert saved_entry.prefix_label == "@MultipartPack"
    assert saved_entry.track_count == 4
    assert saved_entry.total_hashes == mp_res.stats.total_hashes
    assert saved_entry.sha256_hash == mp_res.stats.sha256_hash


def test_real_multipart_subprocess_all_unreadable_rejects_cleanly(
    tmp_path: Path,
    memory_db: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
    require_ffmpeg: None,
) -> None:
    """Verify an all-unreadable multi-part batch rejects cleanly with zero leftover files or catalog rows."""
    catalog_repo = CatalogRepository(memory_db)
    builder = FingerprintBuilderService(
        runner=SilentProcessRunner(),
        locator=BinaryLocator(),
        catalog_repo=catalog_repo,
    )

    monkeypatch.setattr(builder_module, "AUDFPRINT_MIN_FILES_FOR_MULTIPART", 4)
    monkeypatch.setattr(builder_module, "AUDFPRINT_MIN_FILES_PER_PART", 2)

    corrupt_dir = tmp_path / "corrupt_inputs"
    corrupt_dir.mkdir()
    corrupt_tracks = []
    for idx in range(4):
        bad_wav = corrupt_dir / f"corrupt_{idx}.wav"
        bad_wav.write_bytes(b"NOT_A_VALID_WAV")
        corrupt_tracks.append(bad_wav)

    mp_out = tmp_path / "mp_unreadable_out"
    mp_work = tmp_path / "mp_unreadable_work"

    with pytest.raises(FingerprintBuilderError):
        builder.build_batches(
            audio_files=corrupt_tracks,
            output_dir=mp_out,
            archive_prefix="@AllUnreadablePack",
            work_dir=mp_work,
            batch_size=10,
            worker_count=2,
        )

    assert list(mp_out.rglob("*.pklz")) == [] if mp_out.exists() else True
    assert list(mp_out.rglob("*.part*")) == [] if mp_out.exists() else True
    assert list(mp_out.rglob("*.tmp")) == [] if mp_out.exists() else True
    assert list(mp_work.rglob("*.pklz")) == [] if mp_work.exists() else True
    assert list(mp_work.rglob("*.part*")) == [] if mp_work.exists() else True
    assert list(mp_work.rglob("*.tmp")) == [] if mp_work.exists() else True
    assert catalog_repo.list_entries() == []


def test_real_linked_pklz_library_sync_offline_and_copy_to_builtin(
    tmp_path: Path,
    memory_db: DatabaseManager,
    shared_single_pklz: Path,
) -> None:
    """Verify linked external .pklz folder, offline cache preservation, and atomic copy."""
    catalog_repo = CatalogRepository(memory_db)
    builder = FingerprintBuilderService(
        runner=SilentProcessRunner(),
        locator=BinaryLocator(),
        catalog_repo=None,
    )

    external_dir = tmp_path / "external_pklz"
    external_dir.mkdir()
    ext_pklz = external_dir / shared_single_pklz.name
    shutil.copy2(shared_single_pklz, ext_pklz)

    builtin_dir = tmp_path / "builtin_dbs"
    builtin_dir.mkdir()

    service = CatalogService(catalog_repo=catalog_repo, builder=builder)
    service.ensure_builtin_source(builtin_dir)

    link_res = service.link_folder(external_dir)
    assert link_res.new_or_updated == 1
    assert link_res.availability_map[ext_pklz.resolve()] is True

    copied_entry = service.copy_to_library(ext_pklz, builtin_dir)
    assert copied_entry.file_path.is_file()
    assert copied_entry.file_path.parent.resolve() == builtin_dir.resolve()
    assert ext_pklz.is_file()

    ext_pklz.unlink()
    sync_res = service.sync_all_sources(builtin_dir)
    assert sync_res.offline_entries == 1
    cached = service.get_cached_database_track_names(ext_pklz, allow_offline=True)
    assert cached is not None
    assert len(cached) == 1
