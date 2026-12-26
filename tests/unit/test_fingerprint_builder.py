"""Unit tests for fingerprint builder helpers and FingerprintBuilderService."""
from __future__ import annotations

import gc
import hashlib
import io
import json
import os
import sys
import threading
import time
import weakref
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from src.core.database.catalog_repository import CatalogRepository
from src.core.database.connection import DatabaseManager
from src.core.fingerprinter.audfprint_runtime import ensure_audfprint_importable
from src.core.fingerprinter.builder import (
    FingerprintBatchResult,
    FingerprintBuilderCancelledError,
    FingerprintBuilderError,
    FingerprintBuilderService,
    PklzInspectionStats,
    compute_file_sha256,
    partition_into_batches,
    resolve_unique_pklz_path,
)
from src.core.process.binary_locator import BinaryLocator
from src.core.process.runner import ProcessResult, SilentProcessRunner


# ==============================================================================
# Pure Function Tests
# ==============================================================================


def test_partition_into_batches() -> None:
    files = [Path(f"track_{i}.mp3") for i in range(25)]
    batches = partition_into_batches(files, batch_size=10)

    assert [len(b) for b in batches] == [10, 10, 5]


def test_resolve_unique_pklz_path(tmp_path: Path) -> None:
    path1 = resolve_unique_pklz_path(tmp_path, "@Artist", batch_index=1, overwrite=False)
    assert path1.name == "@Artist-1.pklz"
    path1.write_bytes(b"FAKE_PKLZ")

    path2 = resolve_unique_pklz_path(tmp_path, "@Artist", batch_index=1, overwrite=False)
    assert path2.name == "@Artist-1_2.pklz"

    path_overwrite = resolve_unique_pklz_path(
        tmp_path, "@Artist", batch_index=1, overwrite=True
    )
    assert path_overwrite.name == "@Artist-1.pklz"


def test_builder_compute_file_sha256(tmp_path: Path) -> None:
    payload = b"Asterismo landmark test string"
    test_file = tmp_path / "sample.bin"
    test_file.write_bytes(payload)

    assert compute_file_sha256(test_file) == hashlib.sha256(payload).hexdigest()


# ==============================================================================
# Inspection & Catalog Registration Tests
# ==============================================================================


def test_builder_register_in_catalog(tmp_path: Path) -> None:
    mock_catalog_repo = MagicMock(spec=CatalogRepository)
    service = FingerprintBuilderService(
        runner=MagicMock(spec=SilentProcessRunner),
        locator=MagicMock(spec=BinaryLocator),
        catalog_repo=mock_catalog_repo,
    )

    fake_pklz = tmp_path / "test-1.pklz"
    fake_pklz.write_bytes(b"FAKE_PKLZ_CONTENT_12345")
    expected_size = fake_pklz.stat().st_size

    stats = PklzInspectionStats(
        file_path=fake_pklz,
        track_count=10,
        total_hashes=5000,
        stored_hashes=4950,
        dropped_hashes=50,
        dropped_percent=1.0,
        sample_rate=11025,
        hashbits=20,
        bucketsize=100,
        maxtime=16384,
        file_size_bytes=expected_size,
        sha256_hash="abcdef1234567890",
    )

    service.register_in_catalog(stats, prefix_label="TestPrefix", batch_index=1)
    mock_catalog_repo.upsert_entry.assert_called_once_with(
        file_path=fake_pklz,
        prefix_label="TestPrefix",
        batch_index=1,
        track_count=10,
        total_hashes=5000,
        file_size_bytes=expected_size,
        sha256_hash="abcdef1234567890",
    )


def test_inspect_hashtable_in_memory(tmp_path: Path) -> None:
    service = FingerprintBuilderService(
        runner=MagicMock(spec=SilentProcessRunner),
        locator=MagicMock(spec=BinaryLocator),
    )

    payload = b"DATA"
    fake_file = tmp_path / "mock.pklz"
    fake_file.write_bytes(payload)

    mock_ht = MagicMock()
    mock_ht.names = ["track1.wav", "track2.wav", None]
    mock_ht.counts = [100, 200, 50]
    mock_ht.depth = 100
    mock_ht.params = {"samplerate": 11025}
    mock_ht.hashbits = 20
    mock_ht.maxtimebits = 14

    stats = service.inspect_hashtable(mock_ht, file_path=fake_file, compute_sha256=True)

    assert stats.track_count == 2
    assert stats.total_hashes == 350
    # min(100, 100) + min(100, 200) + min(100, 50) = 250
    assert stats.stored_hashes == 250
    assert stats.dropped_hashes == 100
    assert stats.sample_rate == 11025
    assert stats.hashbits == 20
    assert stats.maxtime == 16384
    assert stats.file_size_bytes == len(payload)
    assert stats.sha256_hash == hashlib.sha256(payload).hexdigest()


def test_pklz_inspection_stats_track_names_default_and_populated(tmp_path: Path) -> None:
    fake_file = tmp_path / "stats.pklz"
    fake_file.write_bytes(b"DATA")

    stats_default = PklzInspectionStats(
        file_path=fake_file,
        track_count=1,
        total_hashes=10,
        stored_hashes=10,
        dropped_hashes=0,
        dropped_percent=0.0,
        sample_rate=11025,
        hashbits=20,
        bucketsize=100,
        maxtime=16384,
        file_size_bytes=4,
        sha256_hash="0" * 64,
    )
    assert stats_default.track_names == ()

    service = FingerprintBuilderService(
        runner=MagicMock(spec=SilentProcessRunner),
        locator=MagicMock(spec=BinaryLocator),
    )
    mock_ht = MagicMock()
    mock_ht.names = ["alpha.wav", None, "beta.mp3"]
    mock_ht.counts = [10, 20]
    mock_ht.depth = 100
    mock_ht.params = {"samplerate": 11025}
    mock_ht.hashbits = 20
    mock_ht.maxtimebits = 14

    inspected = service.inspect_hashtable(mock_ht, file_path=fake_file, compute_sha256=False)
    assert inspected.track_names == ("alpha.wav", "beta.mp3")


def test_builder_inspect_pklz_errors_and_empty_or_cancelled_batches(tmp_path: Path) -> None:
    service = FingerprintBuilderService(
        runner=MagicMock(spec=SilentProcessRunner),
        locator=MagicMock(spec=BinaryLocator),
    )

    assert service.build_batches([], tmp_path, "empty") == []

    with pytest.raises(FingerprintBuilderError, match="Database file not found"):
        service.inspect_pklz(tmp_path / "missing.pklz")

    corrupt_pklz = tmp_path / "corrupt.pklz"
    corrupt_pklz.write_bytes(b"NOT_A_PICKLE")
    with patch("hash_table.HashTable", side_effect=ValueError("bad pickle")):
        with pytest.raises(FingerprintBuilderError, match="Failed loading"):
            service.inspect_pklz(corrupt_pklz)

    audio = tmp_path / "a.wav"
    audio.write_bytes(b"A")
    cancel_ev = threading.Event()
    cancel_ev.set()
    with pytest.raises(FingerprintBuilderCancelledError):
        service.build_batches([audio], tmp_path, "pref", cancel_event=cancel_ev)


# ==============================================================================
# In-Process Build Tests
# ==============================================================================


def test_builder_uses_tempfile_work_dir_and_cleans_up(tmp_path: Path) -> None:
    """Verify build_batches uses managed tempdir (not output_dir/.work) and records catalog stats."""
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(
        runner=MagicMock(spec=SilentProcessRunner), locator=mock_locator
    )

    output_dir = tmp_path / "databases"
    output_dir.mkdir()
    audio = tmp_path / "track.wav"
    audio.write_bytes(b"RIFF")

    mock_ht = MagicMock()
    mock_ht.names = ["track.wav"]
    mock_ht.counts = [42]
    mock_ht.depth = 100
    mock_ht.params = {"samplerate": 11025}
    mock_ht.hashbits = 20
    mock_ht.maxtimebits = 14
    mock_ht.save.side_effect = lambda p: Path(p).write_bytes(b"PKLZ")

    with (
        patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
        patch("hash_table.HashTable", return_value=mock_ht),
    ):
        mock_analyzer = MagicMock()
        mock_analyzer.ingest.return_value = (12.0, 42)
        mock_analyzer_cls.return_value = mock_analyzer

        results = service.build_batches(
            audio_files=[audio],
            output_dir=output_dir,
            archive_prefix="test",
        )

    assert len(results) == 1
    assert results[0].pklz_path.is_file()
    assert results[0].stats.track_count == 1
    assert results[0].stats.total_hashes == 42
    assert not (output_dir / ".work").exists()


def test_builder_track_name_sanitization_inprocess(tmp_path: Path) -> None:
    """Verify build_batch_inprocess stores clean filenames instead of staging paths."""
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(
        runner=MagicMock(spec=SilentProcessRunner), locator=mock_locator
    )

    staging_dir = tmp_path / "Input" / ".staging_task_9_youtubecom_watch"
    staging_dir.mkdir(parents=True)
    staging_file = staging_dir / "Wonderless.m4a"
    staging_file.write_bytes(b"AUDIO_DATA")
    output_pklz = tmp_path / "db.pklz"

    with (
        patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
        patch("hash_table.HashTable") as mock_ht_cls,
    ):
        mock_analyzer = MagicMock()
        mock_analyzer.ingest.return_value = (180.0, 500)
        mock_analyzer_cls.return_value = mock_analyzer

        mock_ht = MagicMock()
        mock_ht.names = [str(staging_file.resolve())]
        mock_ht.save.side_effect = lambda p: Path(p).write_bytes(b"PKLZ")
        mock_ht_cls.return_value = mock_ht

        service.build_batch_inprocess([staging_file], output_pklz)
        assert mock_ht.names[-1] == "Wonderless.m4a"


def test_builder_inprocess_rejects_zero_hash_batch_without_writing_or_cataloging(
    memory_db: DatabaseManager,
    tmp_path: Path,
) -> None:
    """In-process batch producing 0 hashes raises FingerprintBuilderError without saving or cataloging."""
    ensure_audfprint_importable()
    import audio_read

    catalog_repo = CatalogRepository(memory_db)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(
        runner=MagicMock(spec=SilentProcessRunner),
        locator=mock_locator,
        catalog_repo=catalog_repo,
    )

    bad_audio = tmp_path / "corrupt.mp3"
    bad_audio.write_bytes(b"NOT_AUDIO")
    out_dir = tmp_path / "dbs"

    def _failing_popen(*args: object, **kwargs: object) -> MagicMock:
        proc = MagicMock()
        proc.stdout = io.BytesIO(b"")
        proc.stderr = io.BytesIO(b"Invalid data found when processing input\n")
        proc.stdin = None
        proc.returncode = 1
        return proc

    with patch.object(audio_read.subprocess, "Popen", side_effect=_failing_popen):
        with pytest.raises(FingerprintBuilderError, match="0"):
            service.build_batches([bad_audio], out_dir, "broken")

    assert list(out_dir.glob("*.pklz*")) == []
    assert catalog_repo.list_entries() == []


def test_builder_inprocess_propagates_ffmpeg_bin_and_exact_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In-process builder sets ASTERISMO_FFMPEG_BIN and prepends PATH without substring collision."""
    ensure_audfprint_importable()
    import audfprint_analyze

    mock_locator = MagicMock(spec=BinaryLocator)
    ffmpeg_bin = tmp_path / "bin" / "ffmpeg"
    mock_locator.locate.return_value = ffmpeg_bin
    service = FingerprintBuilderService(
        runner=MagicMock(spec=SilentProcessRunner), locator=mock_locator
    )

    # Substring collision in PATH: bin_extra contains "bin"
    sep = os.pathsep
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin_extra'}{sep}/usr/bin")
    monkeypatch.delenv("ASTERISMO_FFMPEG_BIN", raising=False)

    audio = tmp_path / "track.wav"
    audio.write_bytes(b"RIFF0000WAVE")
    out_pklz = tmp_path / "out" / "batch.pklz"

    def _fake_ingest(self_analyzer, ht, filename: str) -> tuple[float, int]:
        hashes = np.array([[10, 100], [20, 200]], dtype=np.int32)
        ht.store(filename, hashes)
        return 1.0, len(hashes)

    with patch.object(audfprint_analyze.Analyzer, "ingest", _fake_ingest):
        built_path, unreadable, _ = service.build_batch_inprocess(
            [audio], out_pklz, hashbits=8, bucketsize=8, maxtime=1024
        )

    assert built_path == out_pklz
    assert unreadable == []
    assert out_pklz.is_file()
    assert list(out_pklz.parent.glob("*.tmp")) == []
    assert os.environ["ASTERISMO_FFMPEG_BIN"] == str(ffmpeg_bin)
    assert os.environ["PATH"].split(sep)[0] == str(ffmpeg_bin.parent)


def test_builder_inprocess_parallel_preserves_order_and_isolates_unreadable(
    tmp_path: Path,
) -> None:
    """Parallel build_batch_inprocess preserves input order and isolates unreadable files."""
    ensure_audfprint_importable()
    import audfprint_analyze

    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(
        runner=MagicMock(spec=SilentProcessRunner), locator=mock_locator
    )

    files = [
        tmp_path / "01_first.wav",
        tmp_path / "02_bad.wav",
        tmp_path / "03_second.wav",
        tmp_path / "04_third.wav",
    ]
    for f in files:
        f.write_bytes(b"RIFF")

    third_done = threading.Event()
    second_done = threading.Event()

    def _fake_wavfile2hashes(self_analyzer, filename: str) -> np.ndarray:
        name = Path(filename).name
        if name == "02_bad.wav":
            return np.empty((0, 2), dtype=np.int32)
        if name == "04_third.wav":
            third_done.set()
            return np.array([[10, 300], [20, 301]], dtype=np.int32)
        if name == "03_second.wav":
            third_done.wait(timeout=2.0)
            second_done.set()
            return np.array([[10, 200], [20, 201]], dtype=np.int32)
        # 01_first.wav finishes strictly last
        second_done.wait(timeout=2.0)
        return np.array([[10, 100], [20, 101]], dtype=np.int32)

    out_pklz = tmp_path / "parallel_small.pklz"
    with patch.object(audfprint_analyze.Analyzer, "wavfile2hashes", _fake_wavfile2hashes):
        built_path, unreadable, ht = service.build_batch_inprocess(
            files, out_pklz, hashbits=8, bucketsize=8, maxtime=1024, worker_count=3
        )

    assert built_path == out_pklz
    assert built_path.is_file()
    assert unreadable == [files[1]]
    assert ht.names == ["01_first.wav", "03_second.wav", "04_third.wav"]
    assert int(np.sum(ht.counts)) == 6


def test_builder_inprocess_parallel_cancellation_terminates_decoders(
    tmp_path: Path,
) -> None:
    """Cancellation during parallel extraction is non-blocking and terminates active ffmpeg procs."""
    ensure_audfprint_importable()
    import audio_read
    import audfprint_analyze

    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(
        runner=MagicMock(spec=SilentProcessRunner), locator=mock_locator
    )

    files = [tmp_path / "01.wav", tmp_path / "02.wav"]
    for f in files:
        f.write_bytes(b"RIFF")

    cancel_ev = threading.Event()
    started_ev = threading.Event()
    release_ev = threading.Event()

    def _slow_wavfile2hashes(self_analyzer, filename: str) -> np.ndarray:
        started_ev.set()
        release_ev.wait(timeout=5.0)
        return np.array([[10, 100]], dtype=np.int32)

    cancel_out = tmp_path / "cancel_parallel.pklz"
    with (
        patch.object(audfprint_analyze.Analyzer, "wavfile2hashes", _slow_wavfile2hashes),
        patch.object(audio_read, "terminate_active_ffmpeg_processes") as mock_terminate,
    ):
        def _trigger_cancel() -> None:
            started_ev.wait(timeout=2.0)
            cancel_ev.set()

        canceller = threading.Thread(target=_trigger_cancel, daemon=True)
        canceller.start()
        t0 = time.monotonic()
        try:
            with pytest.raises(FingerprintBuilderCancelledError):
                service.build_batch_inprocess(
                    files,
                    cancel_out,
                    hashbits=8,
                    bucketsize=8,
                    maxtime=1024,
                    worker_count=2,
                    cancel_event=cancel_ev,
                )
        finally:
            elapsed = time.monotonic() - t0
            release_ev.set()
            canceller.join(timeout=1.0)

    assert elapsed < 2.0
    mock_terminate.assert_called()
    assert not cancel_out.exists()
    assert list(tmp_path.glob("cancel_parallel*.tmp")) == []


class _WeakRefHashArray(np.ndarray):
    """Weakref-capable int32 ndarray subclass for verifying intermediate hash GC."""

    def __new__(cls, data: object) -> _WeakRefHashArray:
        return np.asarray(data, dtype=np.int32).view(cls)


def test_builder_inprocess_parallel_defers_hashtable_until_extraction_completes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Parallel build_batch_inprocess completes all wavfile2hashes calls before HashTable.__init__."""
    ensure_audfprint_importable()
    import audfprint_analyze
    import hash_table

    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(
        runner=MagicMock(spec=SilentProcessRunner), locator=mock_locator
    )

    files = [tmp_path / f"track_{i}.wav" for i in range(3)]
    for f in files:
        f.write_bytes(b"RIFF")

    events: list[str] = []
    events_lock = threading.Lock()
    real_init = hash_table.HashTable.__init__

    def _fake_wavfile2hashes(self_analyzer, filename: str) -> np.ndarray:
        with events_lock:
            events.append(f"extract:{Path(filename).name}")
        return np.array([[10, 100], [20, 200]], dtype=np.int32)

    def _spy_ht_init(self_ht, *args, **kwargs) -> None:
        with events_lock:
            events.append("ht_init")
        real_init(self_ht, *args, **kwargs)

    monkeypatch.setattr(audfprint_analyze.Analyzer, "wavfile2hashes", _fake_wavfile2hashes)
    monkeypatch.setattr(hash_table.HashTable, "__init__", _spy_ht_init)

    out_pklz = tmp_path / "deferred.pklz"
    built_path, unreadable, ht = service.build_batch_inprocess(
        files, out_pklz, hashbits=8, bucketsize=8, maxtime=1024, worker_count=2
    )

    assert built_path == out_pklz
    assert unreadable == []
    assert ht.names == [f.name for f in files]
    assert events.count("ht_init") == 1
    assert events.index("ht_init") == len(files)
    assert all(ev.startswith("extract:") for ev in events[: len(files)])


def test_builder_inprocess_parallel_releases_extracted_hashes_before_save(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Parallel build_batch_inprocess releases each hash array after store and before ht.save()."""
    ensure_audfprint_importable()
    import audfprint_analyze
    import hash_table

    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(
        runner=MagicMock(spec=SilentProcessRunner), locator=mock_locator
    )

    files = [tmp_path / f"track_{i}.wav" for i in range(3)]
    for f in files:
        f.write_bytes(b"RIFF")

    refs_lock = threading.Lock()
    hash_refs: dict[str, weakref.ReferenceType[object]] = {}
    stored_names: list[str] = []
    save_checked = False

    def _fake_wavfile2hashes(self_analyzer, filename: str) -> _WeakRefHashArray:
        name = Path(filename).name
        arr = _WeakRefHashArray([[10, 100], [20, 200]])
        with refs_lock:
            hash_refs[name] = weakref.ref(arr)
        return arr

    real_store = hash_table.HashTable.store
    real_save = hash_table.HashTable.save

    def _spy_store(self_ht, name: str, hashes: object) -> None:
        if stored_names:
            gc.collect()
            prev_name = stored_names[-1]
            assert hash_refs[prev_name]() is None, (
                f"Hash array for {prev_name} was not released immediately after ht.store()"
            )
        real_store(self_ht, name, hashes)
        stored_names.append(name)

    def _spy_save(self_ht, name: str, *args, **kwargs) -> None:
        nonlocal save_checked
        gc.collect()
        assert len(hash_refs) == len(files)
        assert all(ref() is None for ref in hash_refs.values()), (
            "Extracted hash arrays were still alive when ht.save() ran"
        )
        save_checked = True
        real_save(self_ht, name, *args, **kwargs)

    monkeypatch.setattr(audfprint_analyze.Analyzer, "wavfile2hashes", _fake_wavfile2hashes)
    monkeypatch.setattr(hash_table.HashTable, "store", _spy_store)
    monkeypatch.setattr(hash_table.HashTable, "save", _spy_save)

    out_pklz = tmp_path / "released.pklz"
    built_path, unreadable, _ht = service.build_batch_inprocess(
        files, out_pklz, hashbits=8, bucketsize=8, maxtime=1024, worker_count=2
    )

    assert built_path == out_pklz
    assert unreadable == []
    assert save_checked is True


def test_builder_inprocess_parallel_all_unreadable_skips_hashtable_allocation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """All-unreadable parallel batch raises FingerprintBuilderError without instantiating HashTable."""
    ensure_audfprint_importable()
    import audfprint_analyze
    import hash_table

    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(
        runner=MagicMock(spec=SilentProcessRunner), locator=mock_locator
    )

    files = [tmp_path / f"bad_{i}.mp3" for i in range(3)]
    for f in files:
        f.write_bytes(b"NOT_AUDIO")

    def _empty_hashes(self_analyzer, filename: str) -> np.ndarray:
        return np.empty((0, 2), dtype=np.int32)

    def _forbid_ht_init(self_ht, *args, **kwargs) -> None:
        raise AssertionError("HashTable must not be instantiated when all tracks fail")

    monkeypatch.setattr(audfprint_analyze.Analyzer, "wavfile2hashes", _empty_hashes)
    monkeypatch.setattr(hash_table.HashTable, "__init__", _forbid_ht_init)

    out_pklz = tmp_path / "out" / "all_bad.pklz"
    with pytest.raises(FingerprintBuilderError, match="3 unreadable"):
        service.build_batch_inprocess(
            files, out_pklz, hashbits=8, bucketsize=8, maxtime=1024, worker_count=2
        )

    assert not out_pklz.exists()
    assert list(out_pklz.parent.glob("*.pklz*")) == []


def test_build_batches_releases_in_memory_hashtable_before_catalog_and_callback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """build_batches drops its in_memory_ht reference after inspect_hashtable and before catalog/callback."""
    ensure_audfprint_importable()
    import audfprint_analyze
    import hash_table

    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(
        runner=MagicMock(spec=SilentProcessRunner), locator=mock_locator
    )

    files = [tmp_path / "01.wav", tmp_path / "02.wav"]
    for f in files:
        f.write_bytes(b"RIFF")

    ht_refs: list[weakref.ReferenceType[object]] = []

    class _DummyHashTable:
        def __init__(self, **kwargs: object) -> None:
            self.names: list[str] = []
            self.counts = np.zeros(8, dtype=np.int32)
            self.depth = 8
            self.params: dict[str, int] = {}
            self.hashbits = 8
            self.maxtimebits = 10
            ht_refs.append(weakref.ref(self))

        def store(self, name: str, hashes: np.ndarray) -> None:
            self.names.append(name)
            self.counts[0] += len(hashes)

        def save(self, path: str) -> None:
            Path(path).write_bytes(b"PKLZ")

    monkeypatch.setattr(hash_table, "HashTable", _DummyHashTable)
    monkeypatch.setattr(
        audfprint_analyze.Analyzer,
        "wavfile2hashes",
        lambda self_analyzer, filename: np.array([[10, 100]], dtype=np.int32),
    )

    checked_points: list[str] = []

    def _spy_register(stats: PklzInspectionStats, prefix_label: str, batch_index: int = 1):
        gc.collect()
        assert len(ht_refs) == 1
        assert ht_refs[0]() is None, (
            "in_memory_ht was still alive when register_in_catalog() was called"
        )
        checked_points.append("register")
        return None

    def _spy_on_batch_built(batch_result: FingerprintBatchResult) -> None:
        gc.collect()
        assert len(ht_refs) == 1
        assert ht_refs[0]() is None, (
            "in_memory_ht was still alive when on_batch_built() was called"
        )
        checked_points.append("callback")

    monkeypatch.setattr(service, "register_in_catalog", _spy_register)

    results = service.build_batches(
        audio_files=files,
        output_dir=tmp_path / "dbs",
        archive_prefix="pack",
        worker_count=2,
        on_batch_built=_spy_on_batch_built,
    )

    assert len(results) == 1
    assert checked_points == ["register", "callback"]


# ==============================================================================
# Subprocess Build Tests
# ==============================================================================


def test_builder_subprocess_single_part_progress_and_errors(tmp_path: Path) -> None:
    """Verify build_batch_subprocess parses unreadable/ingest stdout and surfaces exit errors."""
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = tmp_path / "bin" / "ffmpeg.exe"
    service = FingerprintBuilderService(runner=mock_runner, locator=mock_locator)

    audio1 = tmp_path / "good.mp3"
    audio2 = tmp_path / "bad.mp3"
    audio1.write_bytes(b"1")
    audio2.write_bytes(b"2")
    work_dir = tmp_path / "work"
    out_pklz = tmp_path / "out" / "single.pklz"

    def _run_streaming_ok(cmd, on_stdout_line=None, **kwargs):
        Path(cmd[cmd.index("--dbase") + 1]).write_bytes(b"TMP_PKLZ")
        if on_stdout_line is not None:
            on_stdout_line(f"ingesting #0: {audio1}")
            on_stdout_line(f"wavfile2peaks: Error reading {audio2} skipping")
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run_streaming.side_effect = _run_streaming_ok
    mock_ht = MagicMock(names=["good.mp3"])
    progress: list[tuple[int, int, str]] = []

    with patch("hash_table.HashTable", return_value=mock_ht):
        built_path, unreadable = service.build_batch_subprocess(
            [audio1, audio2],
            out_pklz,
            work_dir=work_dir,
            parts=1,
            progress_callback=lambda c, t, n: progress.append((c, t, n)),
        )

    assert built_path == out_pklz
    assert out_pklz.is_file()
    assert unreadable == [audio2]
    assert progress == [(1, 2, "good.mp3")]

    mock_runner.run_streaming.side_effect = None
    mock_runner.run_streaming.return_value = ProcessResult(
        returncode=2, stdout="", stderr="oom", command=("python",)
    )
    with pytest.raises(FingerprintBuilderError, match="audfprint failed with code 2"):
        service.build_batch_subprocess([audio1], out_pklz, work_dir=work_dir, parts=1)


def test_builder_subprocess_multipart_merge_and_part_failure(tmp_path: Path) -> None:
    """Verify multi-part subprocess execution runs extract + assemble, cleans temp files, and raises on failure."""
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(runner=mock_runner, locator=mock_locator)

    files = [tmp_path / f"t{i}.wav" for i in range(4)]
    for f in files:
        f.write_bytes(b"RIFF")

    work_dir = tmp_path / "work"
    out_pklz = tmp_path / "merged.pklz"
    captured_cmds: list[list[str]] = []

    def _run_ok(cmd, on_stdout_line=None, **kwargs):
        captured_cmds.append(list(cmd))
        db_path = Path(cmd[cmd.index("--dbase") + 1])
        if "assemble" in cmd:
            db_path.write_bytes(b"ASSEMBLED")
        else:
            assert "extract" in cmd
            assert db_path.suffix == ".afhb"
            db_path.write_bytes(b"AFHB0001")
            if on_stdout_line is not None:
                on_stdout_line(f"ingesting #0: {files[0]}")
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run_streaming.side_effect = _run_ok
    with patch("hash_table.HashTable", return_value=MagicMock(names=["t0.wav"])):
        built, unreadable = service.build_batch_subprocess(
            files, out_pklz, work_dir=work_dir, parts=2
        )

    assert built == out_pklz
    assert out_pklz.is_file()
    assert unreadable == []
    assert mock_runner.run_streaming.call_count == 3
    assert sum(1 for c in captured_cmds if "extract" in c) == 2
    assert sum(1 for c in captured_cmds if "assemble" in c) == 1
    assert not any("newmerge" in c for c in captured_cmds)
    mock_runner.run.assert_not_called()
    assert list(work_dir.glob("*.part*")) == []

    # Part failure raises FingerprintBuilderError and leaves no intermediate files
    fail_out = tmp_path / "failed_merge.pklz"
    mock_runner.run_streaming.side_effect = lambda cmd, **kw: ProcessResult(
        returncode=1, stdout="", stderr="part crashed", command=tuple(cmd)
    )
    with pytest.raises(FingerprintBuilderError, match="part jobs failed"):
        service.build_batch_subprocess(files, fail_out, work_dir=work_dir, parts=2)

    assert not fail_out.exists()
    assert list(work_dir.glob("*.part*")) == []


def test_builder_subprocess_source_env_has_clean_pythonpath(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Source mode sets PYTHONUNBUFFERED=1 with no trailing os.pathsep when PYTHONPATH is empty."""
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(runner=mock_runner, locator=mock_locator)

    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.delenv("PYTHONPATH", raising=False)

    audio = tmp_path / "s0.wav"
    audio.write_bytes(b"RIFF")
    captured_envs: list[dict[str, str]] = []

    def _run_source(cmd, **kwargs):
        captured_envs.append(kwargs["env"])
        Path(cmd[cmd.index("--dbase") + 1]).write_bytes(b"PKLZ")
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run_streaming.side_effect = _run_source
    with patch("hash_table.HashTable", return_value=MagicMock(names=["s0.wav"])):
        service.build_batch_subprocess(
            [audio], tmp_path / "out" / "source.pklz", work_dir=tmp_path / "work", parts=1
        )

    assert captured_envs[0]["PYTHONUNBUFFERED"] == "1"
    assert not captured_envs[0]["PYTHONPATH"].endswith(os.pathsep)


def test_builder_subprocess_frozen_single_part_command_and_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Frozen single-part build uses --audfprint-worker, PYTHONUNBUFFERED=1, and omits PYTHONPATH."""
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(runner=mock_runner, locator=mock_locator)

    meipass = tmp_path / "meipass"
    (meipass / "src" / "core" / "fingerprinter" / "audfprint").mkdir(parents=True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)
    monkeypatch.delenv("PYTHONPATH", raising=False)

    audio = tmp_path / "s0.wav"
    audio.write_bytes(b"RIFF")
    captured_cmds: list[list[str]] = []
    captured_envs: list[dict[str, str]] = []

    def _run_frozen(cmd, **kwargs):
        captured_cmds.append(list(cmd))
        captured_envs.append(kwargs["env"])
        Path(cmd[cmd.index("--dbase") + 1]).write_bytes(b"PKLZ")
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run_streaming.side_effect = _run_frozen
    with patch("hash_table.HashTable", return_value=MagicMock(names=["s0.wav"])):
        service.build_batch_subprocess(
            [audio], tmp_path / "out" / "frozen_single.pklz", work_dir=tmp_path / "work", parts=1
        )

    assert captured_cmds[0][:3] == [sys.executable, "--audfprint-worker", "new"]
    assert "-u" not in captured_cmds[0]
    assert not any("audfprint.py" in part for part in captured_cmds[0])
    assert captured_envs[0]["PYTHONUNBUFFERED"] == "1"
    assert "PYTHONPATH" not in captured_envs[0]


def test_builder_subprocess_frozen_multipart_command_and_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Frozen multi-part build invokes --audfprint-worker for extract and assemble without PYTHONPATH."""
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(runner=mock_runner, locator=mock_locator)

    meipass = tmp_path / "meipass"
    (meipass / "src" / "core" / "fingerprinter" / "audfprint").mkdir(parents=True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)
    monkeypatch.delenv("PYTHONPATH", raising=False)

    tracks = [tmp_path / f"track_{i:02d}.wav" for i in range(16)]
    for t in tracks:
        t.write_bytes(b"RIFF")

    captured_cmds: list[list[str]] = []
    captured_envs: list[dict[str, str]] = []

    def _run_frozen(cmd, **kwargs):
        captured_cmds.append(list(cmd))
        captured_envs.append(kwargs["env"])
        Path(cmd[cmd.index("--dbase") + 1]).write_bytes(
            b"ASSEMBLED" if "assemble" in cmd else b"AFHB0001"
        )
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run_streaming.side_effect = _run_frozen
    with patch("hash_table.HashTable", return_value=MagicMock(names=["track_00.wav"])):
        service.build_batch_subprocess(
            tracks, tmp_path / "out" / "frozen_multi.pklz", work_dir=tmp_path / "work", parts=2
        )

    assert len(captured_cmds) == 3
    for cmd, env in zip(captured_cmds, captured_envs):
        assert cmd[:2] == [sys.executable, "--audfprint-worker"]
        assert "-u" not in cmd
        assert not any("audfprint.py" in part for part in cmd)
        assert env["PYTHONUNBUFFERED"] == "1"
        assert "PYTHONPATH" not in env

    extract_cmds = [c for c in captured_cmds if c[2] == "extract"]
    assemble_cmds = [c for c in captured_cmds if c[2] == "assemble"]
    assert len(extract_cmds) == 2
    assert len(assemble_cmds) == 1
    for ec in extract_cmds:
        assert "--index-offset" in ec
        assert ec[ec.index("--index-stride") + 1] == "2"
        assert "--basename-only" not in ec
        assert ec[ec.index("--dbase") + 1].endswith(".afhb")
    assert assemble_cmds[0][assemble_cmds[0].index("--compress-level") + 1] == "2"
    assert "--basename-only" in assemble_cmds[0]
    assert assemble_cmds[0][assemble_cmds[0].index("--dbase") + 1].endswith(".pklz.tmp")


def test_builder_subprocess_rejects_zero_hash_batch_and_uses_single_tmp_suffix(
    tmp_path: Path,
) -> None:
    """Subprocess batch with 0 hashes unlinks temp archive, uses single .pklz.tmp, and raises."""
    ensure_audfprint_importable()
    import hash_table

    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = tmp_path / "bin" / "ffmpeg"
    service = FingerprintBuilderService(runner=mock_runner, locator=mock_locator)

    bad_audio = tmp_path / "bad.mp3"
    bad_audio.write_bytes(b"BAD")
    out_pklz = tmp_path / "out" / "zero.pklz"
    seen_dbase_args: list[Path] = []

    def _run_zero(cmd, on_stdout_line=None, **kwargs):
        dbase_path = Path(cmd[cmd.index("--dbase") + 1])
        seen_dbase_args.append(dbase_path)
        hash_table.HashTable(hashbits=8, depth=8, maxtime=1024).save(str(dbase_path))
        if on_stdout_line is not None:
            on_stdout_line(f"wavfile2peaks: Error reading {bad_audio} skipping")
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run_streaming.side_effect = _run_zero

    with pytest.raises(FingerprintBuilderError, match="0"):
        service.build_batch_subprocess(
            [bad_audio], out_pklz, work_dir=tmp_path / "work", parts=1
        )

    assert len(seen_dbase_args) == 1
    assert seen_dbase_args[0].name == "zero.pklz.tmp"
    assert not out_pklz.exists()
    assert list(out_pklz.parent.glob("*.tmp")) == []


def test_builder_subprocess_sanitizes_windows_and_posix_track_names_in_pklz(
    tmp_path: Path,
) -> None:
    """Subprocess builder normalizes Windows backslash and POSIX track paths to bare filenames."""
    ensure_audfprint_importable()
    import hash_table

    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(runner=mock_runner, locator=mock_locator)

    audio = tmp_path / "win_song.mp3"
    audio.write_bytes(b"AUDIO")
    out_pklz = tmp_path / "out" / "sanitized.pklz"

    def _run_with_windows_names(cmd, on_stdout_line=None, **kwargs):
        dbase_path = Path(cmd[cmd.index("--dbase") + 1])
        ht = hash_table.HashTable(hashbits=8, depth=8, maxtime=1024)
        hashes = np.array([[10, 12345], [20, 67890]], dtype=np.int32)
        ht.store(r"C:\Users\demo\Music\win_song.mp3", hashes)
        ht.store("/home/user/posix_song.flac", hashes)
        ht.save(str(dbase_path))
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run_streaming.side_effect = _run_with_windows_names

    built_path, unreadable = service.build_batch_subprocess(
        [audio], out_pklz, work_dir=tmp_path / "work", parts=1
    )

    assert built_path == out_pklz
    assert unreadable == []
    assert hash_table.HashTable(str(out_pklz)).names == ["win_song.mp3", "posix_song.flac"]


def test_build_batches_multipart_uses_extract_assemble_and_zero_reloads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Multi-part build_batches runs parallel extract (.afhb) + single assemble with zero .pklz reloads."""
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(runner=mock_runner, locator=mock_locator)

    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.delenv("PYTHONPATH", raising=False)

    tracks = [tmp_path / f"track_{i:02d}.wav" for i in range(16)]
    for t in tracks:
        t.write_bytes(b"RIFF")

    cancel_ev = threading.Event()
    captured_cmds: list[list[str]] = []
    captured_envs: list[dict[str, str]] = []
    captured_cancel_events: list[object] = []

    def _run_streaming(cmd, on_stdout_line=None, cancel_event=None, **kwargs):
        captured_cmds.append(list(cmd))
        captured_envs.append(kwargs["env"])
        captured_cancel_events.append(cancel_event)
        Path(cmd[cmd.index("--dbase") + 1]).write_bytes(
            b"PKLZ_PAYLOAD" if "assemble" in cmd else b"AFHB0001"
        )
        if "assemble" in cmd and on_stdout_line is not None:
            stats_json = json.dumps(
                {
                    "track_count": 16,
                    "total_hashes": 320,
                    "stored_hashes": 320,
                    "sample_rate": 11025,
                    "hashbits": 20,
                    "bucketsize": 100,
                    "maxtime": 16384,
                    "track_names": [t.name for t in tracks],
                }
            )
            on_stdout_line(f"ASTERISMO_PKLZ_STATS {stats_json}")
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run_streaming.side_effect = _run_streaming

    with patch("hash_table.HashTable", side_effect=AssertionError("Unexpected .pklz reload")):
        results = service.build_batches(
            audio_files=tracks,
            output_dir=tmp_path / "dbs",
            archive_prefix="pack",
            worker_count=2,
            cancel_event=cancel_ev,
        )

    assert len(results) == 1
    assert results[0].stats.track_count == 16
    assert results[0].stats.total_hashes == 320
    assert results[0].stats.track_names == tuple(t.name for t in tracks)
    mock_runner.run.assert_not_called()

    # Source mode parity for both extract and assemble
    for cmd, env in zip(captured_cmds, captured_envs):
        assert cmd[:2] == [sys.executable, "-u"]
        assert cmd[2].endswith("audfprint.py")
        assert env["PYTHONUNBUFFERED"] == "1"
        assert "PYTHONPATH" in env and not env["PYTHONPATH"].endswith(os.pathsep)

    extract_cmds = [c for c in captured_cmds if "extract" in c]
    assemble_cmds = [c for c in captured_cmds if "assemble" in c]
    assert len(extract_cmds) == 2
    assert len(assemble_cmds) == 1
    assert not any("new" in c or "newmerge" in c for c in captured_cmds)

    observed_offsets = set()
    bundle_paths: list[str] = []
    for ec in extract_cmds:
        observed_offsets.add(ec[ec.index("--index-offset") + 1])
        assert ec[ec.index("--index-stride") + 1] == "2"
        assert "--list" in ec
        assert "--compress-level" not in ec
        assert "--basename-only" not in ec
        db_arg = ec[ec.index("--dbase") + 1]
        assert db_arg.endswith(".afhb")
        bundle_paths.append(db_arg)
    assert observed_offsets == {"0", "1"}

    asm_cmd = assemble_cmds[0]
    assert asm_cmd[asm_cmd.index("--compress-level") + 1] == "2"
    assert "--basename-only" in asm_cmd
    assert asm_cmd[asm_cmd.index("--dbase") + 1].endswith(".pklz.tmp")
    for bp in bundle_paths:
        assert bp in asm_cmd
    assert all(ce is cancel_ev for ce in captured_cancel_events)


def test_build_batches_multipart_extract_cancellation_skips_assemble_and_cleans_artifacts(
    tmp_path: Path,
) -> None:
    """Cancelling during extract skips assemble and removes all .part*.txt, .part*.afhb, and .tmp files."""
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(runner=mock_runner, locator=mock_locator)

    tracks = [tmp_path / f"track_{i:02d}.wav" for i in range(16)]
    for t in tracks:
        t.write_bytes(b"RIFF")

    out_dir = tmp_path / "dbs"
    work_dir = tmp_path / "cancel_extract_work"
    cancel_ev = threading.Event()
    seen_cmds: list[list[str]] = []

    def _run_cancel_on_extract(cmd, on_stdout_line=None, cancel_event=None, **kwargs):
        seen_cmds.append(list(cmd))
        Path(cmd[cmd.index("--dbase") + 1]).write_bytes(b"AFHB0001")
        if "extract" in cmd and cancel_event is not None:
            cancel_event.set()
            return ProcessResult(returncode=-1, stdout="", stderr="cancelled", command=tuple(cmd))
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run_streaming.side_effect = _run_cancel_on_extract
    with pytest.raises(FingerprintBuilderCancelledError):
        service.build_batches(
            audio_files=tracks,
            output_dir=out_dir,
            archive_prefix="cancel_ext",
            work_dir=work_dir,
            worker_count=2,
            cancel_event=cancel_ev,
        )

    assert not any("assemble" in c for c in seen_cmds)
    assert list(out_dir.glob("*.pklz*")) == []
    assert list(work_dir.glob("*.part*")) == []


def test_build_batches_multipart_merge_cancellation_cleans_artifacts(
    tmp_path: Path,
) -> None:
    """Cancelling during assemble via build_batches raises and removes .tmp and .part* files."""
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(runner=mock_runner, locator=mock_locator)

    tracks = [tmp_path / f"track_{i:02d}.wav" for i in range(16)]
    for t in tracks:
        t.write_bytes(b"RIFF")

    out_dir = tmp_path / "dbs"
    work_dir = tmp_path / "cancel_work"
    cancel_assemble_ev = threading.Event()

    def _run_cancel_on_assemble(cmd, on_stdout_line=None, cancel_event=None, **kwargs):
        Path(cmd[cmd.index("--dbase") + 1]).write_bytes(
            b"TMP" if "assemble" in cmd else b"AFHB0001"
        )
        if "assemble" in cmd and cancel_event is not None:
            cancel_event.set()
            return ProcessResult(returncode=-1, stdout="", stderr="cancelled", command=tuple(cmd))
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run_streaming.side_effect = _run_cancel_on_assemble
    with pytest.raises(FingerprintBuilderCancelledError):
        service.build_batches(
            audio_files=tracks,
            output_dir=out_dir,
            archive_prefix="cancel_pack",
            work_dir=work_dir,
            worker_count=2,
            cancel_event=cancel_assemble_ev,
        )

    assert list(out_dir.glob("*.pklz*")) == []
    assert list(work_dir.glob("*.part*")) == []


def test_build_batches_multipart_zero_hash_fast_path_rejects_without_tmp_pklz(
    tmp_path: Path,
) -> None:
    """Zero-hash assemble stats reject cleanly with FingerprintBuilderError even when tmp_pklz is skipped."""
    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(runner=mock_runner, locator=mock_locator)

    tracks = [tmp_path / f"bad_{i:02d}.mp3" for i in range(16)]
    for t in tracks:
        t.write_bytes(b"NOT_AUDIO")

    out_dir = tmp_path / "dbs"
    work_dir = tmp_path / "zero_work"

    def _run_zero_hash(cmd, on_stdout_line=None, **kwargs):
        if "extract" in cmd:
            Path(cmd[cmd.index("--dbase") + 1]).write_bytes(b"AFHB0001")
            if on_stdout_line is not None:
                on_stdout_line(f"wavfile2peaks: Error reading {tracks[0]} skipping")
        else:
            assert "assemble" in cmd
            # Zero-hash fast path: assemble emits 0-hash stats and does NOT write tmp_pklz
            if on_stdout_line is not None:
                stats_json = json.dumps(
                    {
                        "track_count": 0,
                        "total_hashes": 0,
                        "stored_hashes": 0,
                        "sample_rate": 11025,
                        "hashbits": 20,
                        "bucketsize": 100,
                        "maxtime": 16384,
                        "track_names": [],
                    }
                )
                on_stdout_line(f"ASTERISMO_PKLZ_STATS {stats_json}")
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run_streaming.side_effect = _run_zero_hash
    with patch("hash_table.HashTable", side_effect=AssertionError("Unexpected .pklz load")):
        with pytest.raises(FingerprintBuilderError, match="Compiled 0 acoustic hashes"):
            service.build_batches(
                audio_files=tracks,
                output_dir=out_dir,
                archive_prefix="zero_pack",
                work_dir=work_dir,
                worker_count=2,
            )

    assert list(out_dir.glob("*.pklz*")) == []
    assert list(work_dir.glob("*.part*")) == []


def test_build_batches_multipart_fallback_single_load_when_stats_absent(
    tmp_path: Path,
) -> None:
    """When ASTERISMO_PKLZ_STATS is omitted on assemble, build_batches loads .pklz once and populates stats."""
    ensure_audfprint_importable()
    import hash_table

    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(runner=mock_runner, locator=mock_locator)

    tracks = [tmp_path / f"track_{i:02d}.wav" for i in range(16)]
    for t in tracks:
        t.write_bytes(b"RIFF")

    def _run_without_stats(cmd, on_stdout_line=None, **kwargs):
        db_path = Path(cmd[cmd.index("--dbase") + 1])
        if "extract" in cmd:
            db_path.write_bytes(b"AFHB0001")
        else:
            assert "assemble" in cmd
            ht = hash_table.HashTable(hashbits=8, depth=8, maxtime=1024)
            ht.params["samplerate"] = 11025
            ht.store(r"C:\music\fallback.wav", np.array([[10, 12], [20, 34]], dtype=np.int32))
            ht.save(str(db_path))
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run_streaming.side_effect = _run_without_stats

    load_count = 0
    real_load_pkl = hash_table.HashTable.load_pkl

    def _counting_load_pkl(self_ht, *args, **kwargs):
        nonlocal load_count
        load_count += 1
        return real_load_pkl(self_ht, *args, **kwargs)

    with patch.object(hash_table.HashTable, "load_pkl", _counting_load_pkl):
        results = service.build_batches(
            audio_files=tracks,
            output_dir=tmp_path / "out",
            archive_prefix="fb",
            work_dir=tmp_path / "work",
            worker_count=2,
        )

    assert load_count == 1
    assert len(results) == 1
    assert results[0].stats.track_count == 1
    assert results[0].stats.total_hashes == 2
    assert results[0].stats.track_names == ("fallback.wav",)


def test_build_batch_subprocess_preserves_two_tuple_return(tmp_path: Path) -> None:
    """Public build_batch_subprocess returns a 2-tuple (output_path, unreadable_files)."""
    ensure_audfprint_importable()
    import hash_table

    mock_runner = MagicMock(spec=SilentProcessRunner)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(runner=mock_runner, locator=mock_locator)

    audio = tmp_path / "fallback.wav"
    audio.write_bytes(b"RIFF")
    out_pklz = tmp_path / "out" / "fallback.pklz"

    def _run_ok(cmd, **kwargs):
        db_path = Path(cmd[cmd.index("--dbase") + 1])
        ht = hash_table.HashTable(hashbits=8, depth=8, maxtime=1024)
        ht.store("fallback.wav", np.array([[10, 12]], dtype=np.int32))
        ht.save(str(db_path))
        return ProcessResult(returncode=0, stdout="", stderr="", command=tuple(cmd))

    mock_runner.run_streaming.side_effect = _run_ok
    ret = service.build_batch_subprocess([audio], out_pklz, work_dir=tmp_path / "work", parts=1)

    assert isinstance(ret, tuple) and len(ret) == 2
    assert ret == (out_pklz, [])


def test_build_batches_invokes_on_batch_built_incrementally_after_catalog_registration(
    memory_db: DatabaseManager, tmp_path: Path
) -> None:
    """build_batches invokes on_batch_built right after each batch is cataloged and respects cancellation."""
    catalog_repo = CatalogRepository(memory_db)
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(
        runner=MagicMock(spec=SilentProcessRunner),
        locator=mock_locator,
        catalog_repo=catalog_repo,
    )

    output_dir = tmp_path / "databases"
    output_dir.mkdir()
    a1 = tmp_path / "01_first.wav"
    a2 = tmp_path / "02_second.wav"
    a1.write_bytes(b"RIFF1")
    a2.write_bytes(b"RIFF2")

    def _make_mock_ht() -> MagicMock:
        ht = MagicMock()
        ht.names = ["track.wav"]
        ht.counts = [42]
        ht.depth = 100
        ht.params = {"samplerate": 11025}
        ht.hashbits = 20
        ht.maxtimebits = 14
        ht.save.side_effect = lambda p: Path(p).write_bytes(b"PKLZ")
        return ht

    observed: list[tuple[int, int, Path]] = []

    def _on_batch_built(batch_result: FingerprintBatchResult) -> None:
        assert batch_result.catalog_entry is not None
        assert catalog_repo.get_by_path(batch_result.pklz_path) is not None
        observed.append(
            (batch_result.batch_index, len(catalog_repo.list_entries()), batch_result.pklz_path)
        )

    with (
        patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
        patch("hash_table.HashTable", side_effect=lambda **kw: _make_mock_ht()),
    ):
        mock_analyzer = MagicMock()
        mock_analyzer.ingest.return_value = (12.0, 42)
        mock_analyzer_cls.return_value = mock_analyzer

        results = service.build_batches(
            audio_files=[a1, a2],
            output_dir=output_dir,
            archive_prefix="multi",
            batch_size=1,
            worker_count=1,
            on_batch_built=_on_batch_built,
        )

    assert len(results) == 2
    assert len(observed) == 2
    # Batch 1 callback fired before batch 2 was registered
    assert observed[0][0] == 1
    assert observed[0][1] == 1
    assert observed[1][0] == 2
    assert observed[1][1] == 2

    # Cancellation triggered inside on_batch_built halts subsequent batches while preserving batch 1
    cancel_ev = threading.Event()
    cancelled_batches: list[int] = []

    def _cancel_on_first(batch_result: FingerprintBatchResult) -> None:
        cancelled_batches.append(batch_result.batch_index)
        cancel_ev.set()

    output_dir_cancel = tmp_path / "databases_cancel"
    output_dir_cancel.mkdir()
    with (
        patch("audfprint_analyze.Analyzer") as mock_analyzer_cls,
        patch("hash_table.HashTable", side_effect=lambda **kw: _make_mock_ht()),
    ):
        mock_analyzer = MagicMock()
        mock_analyzer.ingest.return_value = (12.0, 42)
        mock_analyzer_cls.return_value = mock_analyzer

        with pytest.raises(FingerprintBuilderCancelledError):
            service.build_batches(
                audio_files=[a1, a2],
                output_dir=output_dir_cancel,
                archive_prefix="cancel_multi",
                batch_size=1,
                worker_count=1,
                cancel_event=cancel_ev,
                on_batch_built=_cancel_on_first,
            )

    assert cancelled_batches == [1]
    assert catalog_repo.get_by_path(output_dir_cancel / "cancel_multi-1.pklz") is not None
    assert catalog_repo.get_by_path(output_dir_cancel / "cancel_multi-2.pklz") is None


# ==============================================================================
# Lightweight Metadata Inspection & PklzMemoryCoordinator Integration Tests
# ==============================================================================


def _create_real_small_pklz(pklz_path: Path) -> None:
    """Write a small valid .pklz archive using vendored HashTable."""
    ensure_audfprint_importable()
    import hash_table  # type: ignore[import-not-found]

    ht = hash_table.HashTable(hashbits=8, depth=4, maxtime=1024)
    ht.params["samplerate"] = 11025
    ht.params["table"] = "keep_metadata_key"
    ht.store("track_one.mp3", np.array([[10, 1], [20, 2], [30, 3]], dtype=np.int32))
    ht.store("track_two.mp3", np.array([[15, 4], [25, 5]], dtype=np.int32))
    ht.save(str(pklz_path))


def test_inspect_pklz_uses_lightweight_metadata_without_hashtable_or_coordinator(
    tmp_path: Path,
) -> None:
    """inspect_pklz routes through load_pkl_metadata without allocating HashTable or acquiring heavy slot."""
    from src.core.fingerprinter.memory_coordinator import PklzMemoryCoordinator

    pklz_path = tmp_path / "lightweight-1.pklz"
    _create_real_small_pklz(pklz_path)

    coordinator = PklzMemoryCoordinator(poll_interval=0.01)
    service = FingerprintBuilderService(
        runner=MagicMock(spec=SilentProcessRunner),
        locator=MagicMock(spec=BinaryLocator),
        memory_coordinator=coordinator,
    )

    slot_held = threading.Event()
    release_slot = threading.Event()

    def _hold_heavy_slot() -> None:
        with coordinator.acquire_heavy_load(owner="test_blocker"):
            slot_held.set()
            release_slot.wait(timeout=5.0)

    holder = threading.Thread(target=_hold_heavy_slot, daemon=True)
    holder.start()
    assert slot_held.wait(timeout=2.0)

    try:
        with (
            patch(
                "hash_table.HashTable.__init__",
                side_effect=AssertionError("Full HashTable must not be instantiated"),
            ),
            patch(
                "hash_table.HashTable.load_pkl",
                side_effect=AssertionError("Full HashTable.load_pkl must not be called"),
            ),
        ):
            stats = service.inspect_pklz(pklz_path, compute_sha256=True)
    finally:
        release_slot.set()
        holder.join(timeout=2.0)

    assert stats.file_path == pklz_path
    assert stats.track_count == 2
    assert stats.track_names == ("track_one.mp3", "track_two.mp3")
    assert stats.total_hashes == 5
    assert stats.stored_hashes == 5
    assert stats.dropped_hashes == 0
    assert stats.sample_rate == 11025
    assert stats.hashbits == 8
    assert stats.bucketsize == 4
    assert stats.maxtime == 1024
    assert stats.sha256_hash == compute_file_sha256(pklz_path)


def test_inspect_pklz_fallback_uses_coordinator_and_cancels(tmp_path: Path) -> None:
    """inspect_pklz falls back to coordinated HashTable for .mat or _MetadataFallbackRequired."""
    ensure_audfprint_importable()
    import hash_table  # type: ignore[import-not-found]
    from src.core.fingerprinter.memory_coordinator import PklzMemoryCoordinator

    pklz_path = tmp_path / "fallback-1.pklz"
    _create_real_small_pklz(pklz_path)
    mat_path = tmp_path / "legacy-1.mat"
    mat_path.write_bytes(b"MAT_PLACEHOLDER")

    coordinator = PklzMemoryCoordinator(poll_interval=0.01)
    service = FingerprintBuilderService(
        runner=MagicMock(spec=SilentProcessRunner),
        locator=MagicMock(spec=BinaryLocator),
        memory_coordinator=coordinator,
    )

    observed_active_holders: list[int] = []
    real_load_pkl = hash_table.HashTable.load_pkl

    def _tracking_load_pkl(self_ht, path: str, file_object=None):
        observed_active_holders.append(coordinator.active_holders)
        return real_load_pkl(self_ht, path, file_object=file_object)

    def _tracking_load_matlab(self_ht, path: str):
        observed_active_holders.append(coordinator.active_holders)
        self_ht.names = ["mat_track.mp3"]
        self_ht.counts = np.array([3], dtype=np.int32)
        self_ht.depth = 4
        self_ht.hashbits = 8
        self_ht.maxtimebits = 10
        self_ht.params = {"samplerate": 11025}

    with (
        patch(
            "hash_table.load_pkl_metadata",
            side_effect=hash_table._MetadataFallbackRequired("memo reuse"),
        ),
        patch.object(hash_table.HashTable, "load_pkl", _tracking_load_pkl),
    ):
        stats_fb = service.inspect_pklz(pklz_path, compute_sha256=False)

    assert stats_fb.track_names == ("track_one.mp3", "track_two.mp3")
    assert observed_active_holders == [1]
    assert coordinator.active_holders == 0

    with patch.object(hash_table.HashTable, "load_matlab", _tracking_load_matlab):
        stats_mat = service.inspect_pklz(mat_path, compute_sha256=False)

    assert stats_mat.track_names == ("mat_track.mp3",)
    assert observed_active_holders == [1, 1]
    assert coordinator.active_holders == 0

    # Waiting fallback aborts with FingerprintBuilderCancelledError when coordinator is busy
    slot_held = threading.Event()
    release_slot = threading.Event()

    def _hold_heavy_slot() -> None:
        with coordinator.acquire_heavy_load(owner="test_blocker"):
            slot_held.set()
            release_slot.wait(timeout=5.0)

    holder = threading.Thread(target=_hold_heavy_slot, daemon=True)
    holder.start()
    assert slot_held.wait(timeout=2.0)

    cancel_ev = threading.Event()
    timer = threading.Timer(0.05, cancel_ev.set)
    timer.start()
    try:
        with patch(
            "hash_table.load_pkl_metadata",
            side_effect=hash_table._MetadataFallbackRequired("memo reuse"),
        ):
            with pytest.raises(FingerprintBuilderCancelledError):
                service.inspect_pklz(
                    pklz_path, compute_sha256=False, cancel_event=cancel_ev
                )
    finally:
        timer.cancel()
        release_slot.set()
        holder.join(timeout=2.0)


def test_inspect_pklz_propagates_security_rejection_without_fallback(
    tmp_path: Path,
) -> None:
    """pickle.UnpicklingError during metadata inspection never falls back to HashTable."""
    import pickle

    pklz_path = tmp_path / "malicious-1.pklz"
    pklz_path.write_bytes(b"FAKE")

    service = FingerprintBuilderService(
        runner=MagicMock(spec=SilentProcessRunner),
        locator=MagicMock(spec=BinaryLocator),
    )

    with (
        patch(
            "hash_table.load_pkl_metadata",
            side_effect=pickle.UnpicklingError("Forbidden global: os.system"),
        ),
        patch(
            "hash_table.HashTable",
            side_effect=AssertionError("Security rejection must never trigger fallback"),
        ),
    ):
        with pytest.raises(FingerprintBuilderError, match="Forbidden global"):
            service.inspect_pklz(pklz_path, compute_sha256=False)


def test_builder_inprocess_and_multipart_coordination_and_extract_skip(
    tmp_path: Path,
) -> None:
    """In-process build and subprocess assemble acquire coordinator, while multi-part extract skips it."""
    from src.core.fingerprinter.memory_coordinator import PklzMemoryCoordinator

    coordinator = PklzMemoryCoordinator(poll_interval=0.01)
    runner = MagicMock(spec=SilentProcessRunner)
    locator = MagicMock(spec=BinaryLocator)
    locator.locate.return_value = None

    service = FingerprintBuilderService(
        runner=runner,
        locator=locator,
        memory_coordinator=coordinator,
    )

    audio_files = [tmp_path / f"song_{i}.mp3" for i in range(4)]
    for f in audio_files:
        f.write_bytes(b"AUDIO")

    # 1. In-process build cancels cleanly when coordinator slot is held by another thread
    slot_held = threading.Event()
    release_slot = threading.Event()

    def _hold_slot() -> None:
        with coordinator.acquire_heavy_load(owner="scanner_holder"):
            slot_held.set()
            release_slot.wait(timeout=5.0)

    holder = threading.Thread(target=_hold_slot, daemon=True)
    holder.start()
    assert slot_held.wait(timeout=2.0)

    cancel_ev = threading.Event()
    timer = threading.Timer(0.05, cancel_ev.set)
    timer.start()
    try:
        with pytest.raises(FingerprintBuilderCancelledError):
            service.build_batch_inprocess(
                audio_files=[audio_files[0]],
                output_pklz=tmp_path / "out_inproc.pklz",
                worker_count=1,
                cancel_event=cancel_ev,
            )
    finally:
        timer.cancel()
        release_slot.set()
        holder.join(timeout=2.0)

    # 2. Multi-part subprocess: extract runs without heavy slot; assemble acquires heavy slot
    extract_active_counts: list[int] = []
    assemble_active_counts: list[int] = []
    out_pklz = tmp_path / "out_multi.pklz"
    work_dir = tmp_path / "work_multi"

    def _fake_run_streaming(cmd, **kwargs):
        if "extract" in cmd:
            extract_active_counts.append(coordinator.active_holders)
            bundle_path = Path(cmd[cmd.index("--dbase") + 1])
            bundle_path.write_bytes(b"BUNDLE")
            return ProcessResult(command=cmd, returncode=0, stdout="", stderr="")
        if "assemble" in cmd:
            assemble_active_counts.append(coordinator.active_holders)
            tmp_path_arg = Path(cmd[cmd.index("--dbase") + 1])
            tmp_path_arg.write_bytes(b"PKLZ")
            on_line = kwargs.get("on_stdout_line")
            if on_line is not None:
                payload = {
                    "track_count": 4,
                    "total_hashes": 100,
                    "stored_hashes": 100,
                    "track_names": [f.name for f in audio_files],
                }
                on_line(f"ASTERISMO_PKLZ_STATS {json.dumps(payload)}")
            return ProcessResult(command=cmd, returncode=0, stdout="", stderr="")
        raise AssertionError(f"Unexpected command: {cmd}")

    runner.run_streaming.side_effect = _fake_run_streaming

    final_path, unreadable, stats = service._build_batch_subprocess_with_stats(
        audio_files=audio_files,
        output_pklz=out_pklz,
        work_dir=work_dir,
        parts=2,
        compute_sha256=False,
    )
    assert final_path == out_pklz
    assert unreadable == []
    assert stats.track_count == 4
    assert extract_active_counts == [0, 0]
    assert assemble_active_counts == [1]
    assert coordinator.active_holders == 0


def test_build_batches_overwrite_false_preserves_existing_pklz_and_populates_compiled_files(
    tmp_path: Path,
) -> None:
    """Verify build_batches(overwrite=False) avoids clobbering existing .pklz and excludes unreadable files from compiled_files."""
    mock_locator = MagicMock(spec=BinaryLocator)
    mock_locator.locate.return_value = None
    service = FingerprintBuilderService(
        runner=MagicMock(spec=SilentProcessRunner), locator=mock_locator
    )

    output_dir = tmp_path / "databases"
    output_dir.mkdir()
    existing_pklz = output_dir / "pack-1.pklz"
    existing_pklz.write_bytes(b"PRIOR_PKLZ_DATA")

    good_track = tmp_path / "a_good.wav"
    bad_track = tmp_path / "b_corrupt.wav"
    good_track.write_bytes(b"RIFF")
    bad_track.write_bytes(b"CORRUPT")

    mock_ht = MagicMock()
    mock_ht.names = ["a_good.wav"]
    mock_ht.counts = [42]
    mock_ht.depth = 100
    mock_ht.params = {"samplerate": 11025}
    mock_ht.hashbits = 20
    mock_ht.maxtimebits = 14
    mock_ht.save.side_effect = lambda p: Path(p).write_bytes(b"NEW_PKLZ_DATA")

    def _fake_inprocess(
        audio_files,
        output_pklz,
        **_kwargs,
    ):
        output_pklz.write_bytes(b"NEW_PKLZ_DATA")
        return output_pklz, [bad_track], mock_ht

    with patch.object(
        service, "build_batch_inprocess", side_effect=_fake_inprocess
    ):
        results = service.build_batches(
            audio_files=[good_track, bad_track],
            output_dir=output_dir,
            archive_prefix="pack",
            overwrite=False,
        )

    assert len(results) == 1
    assert existing_pklz.read_bytes() == b"PRIOR_PKLZ_DATA"
    assert results[0].pklz_path == output_dir / "pack-1_2.pklz"
    assert results[0].pklz_path.read_bytes() == b"NEW_PKLZ_DATA"
    assert results[0].unreadable_files == (bad_track,)
    assert results[0].compiled_files == (good_track,)
