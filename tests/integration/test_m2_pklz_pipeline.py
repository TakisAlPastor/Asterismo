"""Integration tests for Milestone 2 audio splitting, .pklz compilation, and catalog registration."""
from __future__ import annotations

import math
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest
import scipy.io.wavfile

from src.core.config.constants import (
    AUDFPRINT_DEFAULT_DENSITY,
    AUDFPRINT_DEFAULT_SAMPLERATE,
    DEP_KEY_FFMPEG,
    DEP_KEY_FFPROBE,
    MEMORY_DB_TARGET,
)
from src.core.database.catalog_repository import CatalogRepository
from src.core.database.connection import DatabaseManager
from src.core.database.migrations import ALL_MIGRATIONS, MigrationManager
from src.core.fingerprinter.builder import (
    FingerprintBuilderService,
    ensure_audfprint_importable,
)
from src.core.harvester.audio_splitter import AudioSplitterService
from src.core.process.binary_locator import BinaryLocator
from src.core.process.runner import SilentProcessRunner


@pytest.fixture
def test_db_manager() -> Iterator[DatabaseManager]:
    """Provide an in-memory SQLite database initialized with all migrations."""
    db = DatabaseManager(MEMORY_DB_TARGET)
    mgr = MigrationManager(db, migrations=ALL_MIGRATIONS)
    mgr.apply_all()
    yield db
    db.close()


def _create_synthetic_wav(path: Path, duration_sec: float, freq_hz: float = 440.0, sr: int = 11025) -> Path:
    """Generate a rich pulsed PCM audio .wav file that produces landmark peaks."""
    total_samples = int(duration_sec * sr)
    t = np.linspace(0, duration_sec, total_samples, endpoint=False)
    # Background noise floor (seeded for deterministic fingerprint peaks)
    rng = np.random.default_rng(42)
    audio = rng.uniform(-0.05, 0.05, total_samples)
    # Frequency pulses spaced across time to trigger audfprint onsets
    pulse_interval = 0.25
    pulse_dur = 0.12
    for p_time in np.arange(0.1, duration_sec - pulse_dur, pulse_interval):
        idx = int(p_time * sr)
        p_len = int(pulse_dur * sr)
        freq = freq_hz + ((idx % 5) * 200.0)
        audio[idx: idx + p_len] += 0.8 * np.sin(2 * np.pi * freq * t[:p_len])

    max_amp = np.max(np.abs(audio)) or 1.0
    audio_int16 = (audio * 32767 / max_amp).astype(np.int16)
    scipy.io.wavfile.write(str(path), sr, audio_int16)
    return path


def test_real_audio_splitter_pipeline(
    tmp_path: Path,
    require_ffmpeg_and_ffprobe: None,
) -> None:
    """Verify real ffprobe and ffmpeg slicing on synthetic audio."""
    locator = BinaryLocator()
    runner = SilentProcessRunner()
    splitter = AudioSplitterService(runner=runner, locator=locator)

    # 6-second audio file
    wav_path = tmp_path / "long_audio.wav"
    _create_synthetic_wav(wav_path, duration_sec=6.0, freq_hz=440.0)

    # Probe duration
    duration = splitter.probe_duration(wav_path)
    assert duration is not None
    assert duration == pytest.approx(6.0, abs=0.2)

    # Split with custom threshold=4s, segment=2s -> segments [0..2, 2..4, 4..6]
    split_result = splitter.split_file_in_place(
        file_path=wav_path,
        threshold_seconds=4,
        segment_seconds=2,
    )

    assert split_result.was_split is True
    assert not wav_path.exists()  # Original deleted on success
    assert len(split_result.piece_paths) == 3

    for piece in split_result.piece_paths:
        assert piece.exists()
        assert piece.stat().st_size > 0
        piece_dur = splitter.probe_duration(piece)
        assert piece_dur is not None
        assert piece_dur == pytest.approx(2.0, abs=0.3)


def test_real_fingerprint_builder_inprocess_and_catalog(
    tmp_path: Path,
    test_db_manager: DatabaseManager,
    require_ffmpeg: None,
) -> None:
    """Verify in-process .pklz building, landmark extraction, and SQLite registration."""
    locator = BinaryLocator()
    runner = SilentProcessRunner()
    catalog_repo = CatalogRepository(test_db_manager)

    builder = FingerprintBuilderService(
        runner=runner,
        locator=locator,
        catalog_repo=catalog_repo,
    )

    # Generate 3 distinct synthetic audio tracks
    audio_dir = tmp_path / "audio"
    audio_dir.mkdir()
    track1 = _create_synthetic_wav(
        audio_dir / "track1.wav", duration_sec=3.0, freq_hz=440.0)
    track2 = _create_synthetic_wav(
        audio_dir / "track2.wav", duration_sec=4.0, freq_hz=660.0)
    track3 = _create_synthetic_wav(
        audio_dir / "track3.wav", duration_sec=3.5, freq_hz=880.0)

    output_dir = tmp_path / "pklz_out"
    results = builder.build_batches(
        audio_files=[track1, track2, track3],
        output_dir=output_dir,
        archive_prefix="@TestArtist",
        batch_size=10,
        worker_count=1,
    )

    assert len(results) == 1
    res = results[0]

    assert res.batch_index == 1
    assert res.pklz_path.exists()
    assert res.pklz_path.suffix == ".pklz"

    # Verify extracted landmark statistics
    assert res.stats.track_count == 3
    assert res.stats.total_hashes > 0
    assert res.stats.file_size_bytes > 0
    assert len(res.stats.sha256_hash) == 64

    # Verify registration in SQLite catalog
    assert res.catalog_entry is not None
    assert res.catalog_entry.prefix_label == "@TestArtist"
    assert res.catalog_entry.track_count == 3
    assert res.catalog_entry.total_hashes == res.stats.total_hashes

    # Fetch from repository directly
    saved_entry = catalog_repo.get_by_path(res.pklz_path)
    assert saved_entry is not None
    assert saved_entry.sha256_hash == res.stats.sha256_hash


def test_real_fingerprint_builder_multipart_subprocess(
    tmp_path: Path,
    test_db_manager: DatabaseManager,
    require_ffmpeg: None,
) -> None:
    """Verify multi-part subprocess audfprint execution and newmerge combining."""
    locator = BinaryLocator()
    runner = SilentProcessRunner()
    catalog_repo = CatalogRepository(test_db_manager)

    builder = FingerprintBuilderService(
        runner=runner,
        locator=locator,
        catalog_repo=catalog_repo,
    )

    # Generate 4 small tracks
    audio_dir = tmp_path / "multi_audio"
    audio_dir.mkdir()
    tracks = [
        _create_synthetic_wav(
            audio_dir / f"song_{i}.wav", duration_sec=2.5, freq_hz=300.0 + i * 150.0)
        for i in range(4)
    ]

    target_pklz = tmp_path / "multipart.pklz"
    work_dir = tmp_path / "work"

    output_path, unreadable = builder.build_batch_subprocess(
        audio_files=tracks,
        output_pklz=target_pklz,
        work_dir=work_dir,
        parts=2,
    )

    assert output_path.exists()
    assert len(unreadable) == 0

    stats = builder.inspect_pklz(output_path)
    assert stats.track_count == 4
    assert stats.total_hashes > 0

    # Ensure intermediate parts were cleanly deleted
    assert not (work_dir / "multipart.part1.pklz").exists()
    assert not (work_dir / "multipart.part2.pklz").exists()


def test_real_audio_read_under_simulated_frozen_linux_sanitizes_ld_library_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    require_ffmpeg: None,
) -> None:
    """Verify real ffmpeg decoding succeeds when frozen Linux LD_LIBRARY_PATH is simulated."""
    import sys

    ensure_audfprint_importable()
    import audio_read

    # Put the audio file inside a directory containing "audio:" on POSIX to test both fixes
    if sys.platform.startswith("linux"):
        audio_dir = tmp_path / "Audio: Tape 1"
    else:
        audio_dir = tmp_path / "audio_tape"
    audio_dir.mkdir()
    wav_path = _create_synthetic_wav(audio_dir / "clip.wav", duration_sec=2.0, freq_hz=440.0)

    locator = BinaryLocator()
    ffmpeg_bin = locator.locate(DEP_KEY_FFMPEG)
    assert ffmpeg_bin is not None

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("LD_LIBRARY_PATH", str(tmp_path / "fake_meipass_internal"))
    monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    monkeypatch.setenv("ASTERISMO_FFMPEG_BIN", str(ffmpeg_bin))

    # Spy on Popen to confirm sanitized env is passed to real ffmpeg
    captured_envs: list[dict[str, str] | None] = []
    real_popen = audio_read.subprocess.Popen

    def _spy_popen(*args, **kwargs):
        captured_envs.append(kwargs.get("env"))
        return real_popen(*args, **kwargs)

    monkeypatch.setattr(audio_read.subprocess, "Popen", _spy_popen)

    samples, sr = audio_read.audio_read(str(wav_path), sr=AUDFPRINT_DEFAULT_SAMPLERATE, channels=1)

    assert sr == AUDFPRINT_DEFAULT_SAMPLERATE
    assert len(samples) > 0
    assert len(captured_envs) == 1
    assert captured_envs[0] is not None
    assert "LD_LIBRARY_PATH" not in captured_envs[0]
    assert captured_envs[0].get("PYINSTALLER_RESET_ENVIRONMENT") == "1"


def test_real_parallel_inprocess_and_zero_reload_multipart_stats(
    tmp_path: Path,
    test_db_manager: DatabaseManager,
    require_ffmpeg: None,
) -> None:
    """Verify real parallel in-process small-batch build and single-write multipart stats."""
    locator = BinaryLocator()
    runner = SilentProcessRunner()
    catalog_repo = CatalogRepository(test_db_manager)
    builder = FingerprintBuilderService(
        runner=runner,
        locator=locator,
        catalog_repo=catalog_repo,
    )

    audio_dir = tmp_path / "parallel_audio"
    audio_dir.mkdir()
    valid_tracks = [
        _create_synthetic_wav(
            audio_dir / f"track_{i}.wav", duration_sec=2.5, freq_hz=350.0 + i * 120.0
        )
        for i in range(4)
    ]
    corrupt_track = audio_dir / "track_9_corrupt.wav"
    corrupt_track.write_bytes(b"NOT_A_VALID_WAV")

    # 1. Parallel small-batch in-process (5 files < 16 with worker_count=2)
    out_dir = tmp_path / "inproc_out"
    results = builder.build_batches(
        audio_files=[*valid_tracks, corrupt_track],
        output_dir=out_dir,
        archive_prefix="@ParallelPack",
        batch_size=10,
        worker_count=2,
    )
    assert len(results) == 1
    res = results[0]
    assert res.pklz_path.read_bytes()[:2] == b"\x1f\x8b"
    assert res.stats.track_count == 4
    assert res.stats.total_hashes > 0
    assert res.stats.track_names == tuple(t.name for t in valid_tracks)
    assert res.unreadable_files == (corrupt_track,)

    # 2. Real multi-part subprocess with uncompressed intermediates & ASTERISMO_PKLZ_STATS
    mp_pklz = tmp_path / "mp_out" / "real_multipart.pklz"
    mp_work = tmp_path / "mp_work"
    built_path, unreadable, mp_stats = builder._build_batch_subprocess_with_stats(
        audio_files=valid_tracks,
        output_pklz=mp_pklz,
        work_dir=mp_work,
        parts=2,
    )
    assert built_path == mp_pklz
    assert built_path.read_bytes()[:2] == b"\x1f\x8b"
    assert unreadable == []
    assert mp_stats.track_count == 4
    assert mp_stats.total_hashes > 0
    assert sorted(mp_stats.track_names) == sorted(t.name for t in valid_tracks)
    assert all("/" not in name and "\\" not in name for name in mp_stats.track_names)
    assert list(mp_work.glob("*.part*")) == []


def test_real_linked_pklz_library_sync_offline_and_copy_to_builtin(
    tmp_path: Path,
    test_db_manager: DatabaseManager,
    require_ffmpeg: None,
) -> None:
    """Verify end-to-end linked external .pklz folder, offline cache preservation, and atomic copy."""
    from src.core.fingerprinter.catalog_service import CatalogService

    locator = BinaryLocator()
    runner = SilentProcessRunner()
    catalog_repo = CatalogRepository(test_db_manager)
    builder = FingerprintBuilderService(
        runner=runner,
        locator=locator,
        catalog_repo=None,
    )

    audio_dir = tmp_path / "audio_src"
    audio_dir.mkdir()
    track = _create_synthetic_wav(audio_dir / "lost_clip.wav", duration_sec=2.5)

    external_dir = tmp_path / "external_pklz"
    builtin_dir = tmp_path / "builtin_dbs"
    builtin_dir.mkdir()

    built = builder.build_batches(
        audio_files=[track],
        output_dir=external_dir,
        archive_prefix="ext_radio",
        batch_size=10,
        worker_count=1,
    )
    ext_pklz = built[0].pklz_path

    service = CatalogService(catalog_repo=catalog_repo, builder=builder)
    service.ensure_builtin_source(builtin_dir)

    link_res = service.link_folder(external_dir)
    assert link_res.new_or_updated == 1
    assert link_res.availability_map[ext_pklz.resolve()] is True

    # Copy external .pklz atomically into built-in library
    copied_entry = service.copy_to_library(ext_pklz, builtin_dir)
    assert copied_entry.file_path.is_file()
    assert copied_entry.file_path.parent.resolve() == builtin_dir.resolve()
    assert ext_pklz.is_file()

    # Simulate external file going offline -> sync_all_sources preserves entry & cached tracks
    ext_pklz.unlink()
    sync_res = service.sync_all_sources(builtin_dir)
    assert sync_res.offline_entries == 1
    cached = service.get_cached_database_track_names(ext_pklz, allow_offline=True)
    assert cached is not None
    assert len(cached) == 1

