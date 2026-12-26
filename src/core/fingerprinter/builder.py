"""Fingerprint Builder Service compiling audio tracks into audfprint .pklz databases."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, as_completed, wait
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Sequence
import threading

import numpy as np

from src.core.config.constants import (
    AUDFPRINT_BATCH_TIMEOUT_SEC,
    AUDFPRINT_DEFAULT_BUCKETSIZE,
    AUDFPRINT_DEFAULT_DENSITY,
    AUDFPRINT_DEFAULT_FANOUT,
    AUDFPRINT_DEFAULT_FREQ_SD,
    AUDFPRINT_DEFAULT_HASHBITS,
    AUDFPRINT_DEFAULT_MAXTIME,
    AUDFPRINT_DEFAULT_PKS_PER_FRAME,
    AUDFPRINT_DEFAULT_SAMPLERATE,
    AUDFPRINT_DEFAULT_SHIFTS,
    AUDFPRINT_MIN_FILES_FOR_MULTIPART,
    AUDFPRINT_MIN_FILES_PER_PART,
    BIN_NAME_FFMPEG,
    BUFFER_CHUNK_SIZE_BYTES,
    DEFAULT_BATCH_SIZE,
    DEFAULT_FP_WORKER_COUNT,
    DEP_KEY_PYTHON,
    ENV_ASTERISMO_FFMPEG_BIN,
    PKLZ_DEFAULT_COMPRESSLEVEL,
    PKLZ_EXTENSION,
    PKLZ_HASH_BUNDLE_SUFFIX,
    PKLZ_STATS_MARKER_PREFIX,
    PKLZ_TEMP_SUFFIX,
    STREAM_POLL_INTERVAL_SECONDS,
    UTF8_ENCODING,
)
from src.core.config.models import PklzCatalogEntry
from src.core.database.catalog_repository import CatalogRepository
from src.core.fingerprinter.audfprint_runtime import (
    build_audfprint_command,
    ensure_audfprint_importable,
)
from src.core.fingerprinter.memory_coordinator import (
    HeavyLoadCancelledError,
    PklzMemoryCoordinator,
    get_default_pklz_memory_coordinator,
)
from src.core.process.binary_locator import BinaryLocator
from src.core.process.env_utils import extract_crossplatform_filename, prepend_path_dir
from src.core.process.runner import SilentProcessRunner

logger = logging.getLogger(__name__)

_INGESTING_REGEX = re.compile(r"ingesting\s+#(\d+):\s+(.+?)(?:\s+\.\.\.)?$")
_UNREADABLE_MARKER = "wavfile2peaks: Error reading "


class FingerprintBuilderError(Exception):
    """Base exception for fingerprint building failures."""


class FingerprintBuilderCancelledError(FingerprintBuilderError):
    """Raised when fingerprint building is cancelled by user request."""


@dataclass(frozen=True, slots=True)
class PklzInspectionStats:
    """Metadata and integrity stats extracted from a compiled .pklz file."""

    file_path: Path
    track_count: int
    total_hashes: int
    stored_hashes: int
    dropped_hashes: int
    dropped_percent: float
    sample_rate: int
    hashbits: int
    bucketsize: int
    maxtime: int
    file_size_bytes: int
    sha256_hash: str
    track_names: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class FingerprintBatchResult:
    """Result of building a single .pklz batch."""

    batch_index: int
    pklz_path: Path
    stats: PklzInspectionStats
    catalog_entry: PklzCatalogEntry | None
    unreadable_files: tuple[Path, ...]
    elapsed_seconds: float
    compiled_files: tuple[Path, ...] = ()


def partition_into_batches(
    audio_files: Sequence[Path],
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> list[list[Path]]:
    """Partition a list of audio files into deterministically ordered chunks."""
    sorted_files = sorted(audio_files)
    effective_size = max(1, batch_size)
    return [
        list(sorted_files[i: i + effective_size])
        for i in range(0, len(sorted_files), effective_size)
    ]


def compute_file_sha256(file_path: Path) -> str:
    """Compute SHA-256 checksum of a file on disk."""
    hasher = hashlib.sha256()
    with open(file_path, "rb") as f:
        while chunk := f.read(BUFFER_CHUNK_SIZE_BYTES):
            hasher.update(chunk)
    return hasher.hexdigest()


def resolve_unique_pklz_path(
    output_dir: Path,
    prefix_label: str,
    batch_index: int,
    overwrite: bool = False,
) -> Path:
    """Generate a destination .pklz path, avoiding collisions if overwrite=False."""
    output_dir.mkdir(parents=True, exist_ok=True)
    base_name = f"{prefix_label}-{batch_index}{PKLZ_EXTENSION}"
    target = output_dir / base_name

    if overwrite or not target.exists():
        return target

    # Avoid clobbering existing target: append _2, _3, ...
    counter = 2
    while target.exists():
        target = output_dir / \
            f"{prefix_label}-{batch_index}_{counter}{PKLZ_EXTENSION}"
        counter += 1
    return target


def _resolve_temp_pklz_path(output_pklz: Path) -> Path:
    """Compute an atomic temporary build path with a single ``.pklz.tmp`` suffix."""
    if output_pklz.suffix == PKLZ_EXTENSION:
        return output_pklz.with_name(f"{output_pklz.stem}{PKLZ_TEMP_SUFFIX}")
    return output_pklz.with_name(f"{output_pklz.name}.tmp")


class FingerprintBuilderService:
    """Service orchestrating audfprint landmark extraction and .pklz database construction."""

    def __init__(
        self,
        runner: SilentProcessRunner,
        locator: BinaryLocator,
        catalog_repo: CatalogRepository | None = None,
        memory_coordinator: PklzMemoryCoordinator | None = None,
    ) -> None:
        self._runner = runner
        self._locator = locator
        self._catalog_repo = catalog_repo
        self._memory_coordinator = (
            memory_coordinator or get_default_pklz_memory_coordinator()
        )
        ensure_audfprint_importable()

    @property
    def memory_coordinator(self) -> PklzMemoryCoordinator:
        """Shared coordinator serializing heavy full-table .pklz operations."""
        return self._memory_coordinator

    @staticmethod
    def _sanitize_hashtable_names(pklz_path: Path) -> int:
        """Normalize track names in the .pklz HashTable to bare filenames and return total hashes."""
        ensure_audfprint_importable()
        import hash_table  # type: ignore[import-not-found]

        if not pklz_path.is_file():
            return 0
        try:
            ht = hash_table.HashTable(str(pklz_path))
            changed = False
            for i in range(len(ht.names)):
                if ht.names[i] is not None:
                    clean = extract_crossplatform_filename(str(ht.names[i]))
                    if clean != ht.names[i]:
                        ht.names[i] = clean
                        changed = True
            if changed:
                ht.save(str(pklz_path))
            return int(np.sum(ht.counts))
        except Exception as exc:
            logger.warning(
                "Failed sanitizing hashtable track names in %s: %s", pklz_path.name, exc)
            return 0

    def _sanitize_and_inspect_hashtable(
        self,
        pklz_path: Path,
        compute_sha256: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> PklzInspectionStats:
        """Load a .pklz once, sanitize non-bare track names if needed, and return stats."""
        ensure_audfprint_importable()
        import hash_table  # type: ignore[import-not-found]

        if not pklz_path.is_file():
            raise FingerprintBuilderError(f"Database file not found: {pklz_path}")

        try:
            with self._memory_coordinator.acquire_heavy_load(
                cancel_event=cancel_event,
                owner="builder.sanitize_and_inspect",
            ):
                ht = None
                try:
                    try:
                        ht = hash_table.HashTable(str(pklz_path))
                    except Exception as exc:
                        raise FingerprintBuilderError(
                            f"Failed loading {pklz_path.name}: {exc}"
                        ) from exc

                    changed = False
                    for i in range(len(ht.names)):
                        if ht.names[i] is not None:
                            clean = extract_crossplatform_filename(str(ht.names[i]))
                            if clean != ht.names[i]:
                                ht.names[i] = clean
                                changed = True
                    if changed:
                        ht.save(str(pklz_path))

                    return self.inspect_hashtable(
                        ht, file_path=pklz_path, compute_sha256=compute_sha256
                    )
                finally:
                    del ht
        except HeavyLoadCancelledError as exc:
            raise FingerprintBuilderCancelledError(str(exc)) from exc

    @staticmethod
    def _parse_stats_marker_line(line: str) -> dict[str, Any] | None:
        """Parse an ``ASTERISMO_PKLZ_STATS <json>`` line emitted by audfprint.py."""
        if not line.startswith(PKLZ_STATS_MARKER_PREFIX):
            return None
        raw_json = line[len(PKLZ_STATS_MARKER_PREFIX):].strip()
        try:
            parsed = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            logger.warning("Failed parsing structured pklz stats JSON: %s", exc)
            return None
        return parsed if isinstance(parsed, dict) else None

    @staticmethod
    def _build_stats_from_payload(
        payload: dict[str, Any],
        file_path: Path,
        compute_sha256: bool = True,
    ) -> PklzInspectionStats:
        """Construct PklzInspectionStats from structured audfprint stdout metadata."""
        raw_names = payload.get("track_names") or ()
        track_names = tuple(str(n) for n in raw_names if n is not None)
        track_count = int(payload.get("track_count", len(track_names)))
        total_hashes = int(payload.get("total_hashes", 0))
        stored_hashes = int(payload.get("stored_hashes", total_hashes))
        dropped_hashes = max(0, total_hashes - stored_hashes)
        dropped_pct = (
            (100.0 * dropped_hashes / max(1, total_hashes))
            if total_hashes > 0
            else 0.0
        )
        file_size = file_path.stat().st_size if file_path.exists() else 0
        sha256 = (
            compute_file_sha256(file_path)
            if (compute_sha256 and file_path.exists())
            else ""
        )
        return PklzInspectionStats(
            file_path=file_path,
            track_count=track_count,
            total_hashes=total_hashes,
            stored_hashes=stored_hashes,
            dropped_hashes=dropped_hashes,
            dropped_percent=dropped_pct,
            sample_rate=int(payload.get("sample_rate", AUDFPRINT_DEFAULT_SAMPLERATE)),
            hashbits=int(payload.get("hashbits", AUDFPRINT_DEFAULT_HASHBITS)),
            bucketsize=int(payload.get("bucketsize", AUDFPRINT_DEFAULT_BUCKETSIZE)),
            maxtime=int(payload.get("maxtime", AUDFPRINT_DEFAULT_MAXTIME)),
            file_size_bytes=file_size,
            sha256_hash=sha256,
            track_names=track_names,
        )

    def inspect_hashtable(
        self,
        ht: Any,
        file_path: Path,
        compute_sha256: bool = True,
    ) -> PklzInspectionStats:
        """Inspect an in-memory HashTable instance directly without disk re-reading."""
        track_names = tuple(str(n) for n in ht.names if n is not None)
        track_count = len(track_names)
        total_hashes = int(np.sum(ht.counts))
        bucketsize = int(ht.depth)
        if isinstance(ht.counts, (np.ndarray, list, tuple)):
            stored_hashes = int(np.sum(np.minimum(bucketsize, ht.counts)))
        else:
            stored_hashes = total_hashes
        dropped_hashes = max(0, total_hashes - stored_hashes)
        dropped_pct = (100.0 * dropped_hashes /
                       max(1, total_hashes)) if total_hashes > 0 else 0.0

        sample_rate = int(ht.params.get(
            "samplerate", AUDFPRINT_DEFAULT_SAMPLERATE))
        hashbits = int(ht.hashbits)
        maxtime = int(1 << int(ht.maxtimebits))
        file_size = file_path.stat().st_size if file_path.exists() else 0
        sha256 = compute_file_sha256(file_path) if (
            compute_sha256 and file_path.exists()) else ""

        return PklzInspectionStats(
            file_path=file_path,
            track_count=track_count,
            total_hashes=total_hashes,
            stored_hashes=stored_hashes,
            dropped_hashes=dropped_hashes,
            dropped_percent=dropped_pct,
            sample_rate=sample_rate,
            hashbits=hashbits,
            bucketsize=bucketsize,
            maxtime=maxtime,
            file_size_bytes=file_size,
            sha256_hash=sha256,
            track_names=track_names,
        )

    @staticmethod
    def _build_stats_from_metadata(
        meta: Any,
        file_path: Path,
        compute_sha256: bool = True,
    ) -> PklzInspectionStats:
        """Construct PklzInspectionStats from lightweight HashTableMetadata."""
        track_names = tuple(str(n) for n in meta.names if n is not None)
        track_count = len(track_names)
        total_hashes = int(meta.total_hashes)
        stored_hashes = int(meta.stored_hashes)
        dropped_hashes = max(0, int(meta.dropped_hashes))
        dropped_pct = (
            (100.0 * dropped_hashes / max(1, total_hashes))
            if total_hashes > 0
            else 0.0
        )
        sample_rate = int(
            meta.params.get("samplerate", AUDFPRINT_DEFAULT_SAMPLERATE)
        )
        hashbits = int(meta.hashbits)
        bucketsize = int(meta.depth)
        maxtime = int(1 << int(meta.maxtimebits))
        file_size = file_path.stat().st_size if file_path.exists() else 0
        sha256 = (
            compute_file_sha256(file_path)
            if (compute_sha256 and file_path.exists())
            else ""
        )

        return PklzInspectionStats(
            file_path=file_path,
            track_count=track_count,
            total_hashes=total_hashes,
            stored_hashes=stored_hashes,
            dropped_hashes=dropped_hashes,
            dropped_percent=dropped_pct,
            sample_rate=sample_rate,
            hashbits=hashbits,
            bucketsize=bucketsize,
            maxtime=maxtime,
            file_size_bytes=file_size,
            sha256_hash=sha256,
            track_names=track_names,
        )

    def inspect_pklz(
        self,
        pklz_path: Path,
        compute_sha256: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> PklzInspectionStats:
        """Inspect and parse an existing .pklz file from disk into a PklzInspectionStats summary."""
        if cancel_event is not None and cancel_event.is_set():
            raise FingerprintBuilderCancelledError("Inspection cancelled by user.")

        ensure_audfprint_importable()
        import hash_table  # type: ignore[import-not-found]

        if not pklz_path.is_file():
            raise FingerprintBuilderError(
                f"Database file not found: {pklz_path}")

        if pklz_path.suffix.lower() != ".mat":
            try:
                meta = hash_table.load_pkl_metadata(str(pklz_path))
                return self._build_stats_from_metadata(
                    meta, file_path=pklz_path, compute_sha256=compute_sha256
                )
            except hash_table._MetadataFallbackRequired as exc:
                logger.debug(
                    "Falling back to coordinated full load for %s: %s",
                    pklz_path.name,
                    exc,
                )
            except Exception as exc:
                raise FingerprintBuilderError(
                    f"Failed loading {pklz_path.name}: {exc}"
                ) from exc

        try:
            with self._memory_coordinator.acquire_heavy_load(
                cancel_event=cancel_event,
                owner="builder.inspect_pklz_fallback",
            ):
                ht = None
                try:
                    ht = hash_table.HashTable(str(pklz_path))
                    return self.inspect_hashtable(
                        ht, file_path=pklz_path, compute_sha256=compute_sha256
                    )
                except Exception as exc:
                    raise FingerprintBuilderError(
                        f"Failed loading {pklz_path.name}: {exc}"
                    ) from exc
                finally:
                    del ht
        except HeavyLoadCancelledError as exc:
            raise FingerprintBuilderCancelledError(str(exc)) from exc

    def register_in_catalog(
        self,
        stats: PklzInspectionStats,
        prefix_label: str,
        batch_index: int = 1,
    ) -> PklzCatalogEntry | None:
        """Upsert inspected .pklz metadata into SQLite catalog repository if available."""
        if self._catalog_repo is None:
            return None

        entry = self._catalog_repo.upsert_entry(
            file_path=stats.file_path,
            prefix_label=prefix_label,
            batch_index=batch_index,
            track_count=stats.track_count,
            total_hashes=stats.total_hashes,
            file_size_bytes=stats.file_size_bytes,
            sha256_hash=stats.sha256_hash,
        )
        if stats.track_names:
            self._catalog_repo.upsert_track_cache(entry.id, stats.track_names)
        return entry

    def build_batch_inprocess(
        self,
        audio_files: Sequence[Path],
        output_pklz: Path,
        density: float = AUDFPRINT_DEFAULT_DENSITY,
        hashbits: int = AUDFPRINT_DEFAULT_HASHBITS,
        bucketsize: int = AUDFPRINT_DEFAULT_BUCKETSIZE,
        maxtime: int = AUDFPRINT_DEFAULT_MAXTIME,
        sample_rate: int = AUDFPRINT_DEFAULT_SAMPLERATE,
        shifts: int = AUDFPRINT_DEFAULT_SHIFTS,
        worker_count: int = 1,
        cancel_event: threading.Event | None = None,
        progress_callback: Callable[[int, int, str], None] | None = None,
    ) -> tuple[Path, list[Path], Any]:
        """Build a .pklz file using direct in-process audfprint API calls.

        Returns (output_pklz, unreadable_files, hashtable_instance).
        """
        ensure_audfprint_importable()
        import audfprint_analyze  # type: ignore[import-not-found]
        import audio_read  # type: ignore[import-not-found]
        import hash_table  # type: ignore[import-not-found]

        # Ensure ffmpeg directory is prepended to PATH and ASTERISMO_FFMPEG_BIN is set for audio_read
        ffmpeg_path = self._locator.locate(BIN_NAME_FFMPEG)
        if ffmpeg_path:
            os.environ["PATH"] = prepend_path_dir(os.environ, ffmpeg_path.parent)["PATH"]
            os.environ[ENV_ASTERISMO_FFMPEG_BIN] = str(ffmpeg_path)

        unreadable: list[Path] = []
        total_files = len(audio_files)

        output_pklz.parent.mkdir(parents=True, exist_ok=True)
        tmp_pklz = _resolve_temp_pklz_path(output_pklz)
        if tmp_pklz.exists():
            tmp_pklz.unlink(missing_ok=True)

        def _make_analyzer() -> Any:
            local_analyzer = audfprint_analyze.Analyzer(density=density)
            local_analyzer.target_sr = sample_rate
            local_analyzer.shifts = shifts
            local_analyzer.maxpksperframe = AUDFPRINT_DEFAULT_PKS_PER_FRAME
            local_analyzer.maxpairsperpeak = AUDFPRINT_DEFAULT_FANOUT
            local_analyzer.f_sd = AUDFPRINT_DEFAULT_FREQ_SD
            local_analyzer.fail_on_error = False
            return local_analyzer

        try:
            if worker_count > 1 and total_files >= 2:
                max_workers = min(worker_count, total_files)
                extracted: list[np.ndarray | None] = [None] * total_files
                completed_count = 0

                def _extract_hashes(idx: int, file_path: Path) -> tuple[int, Path, np.ndarray | None]:
                    if cancel_event is not None and cancel_event.is_set():
                        raise FingerprintBuilderCancelledError(
                            f"Fingerprinting cancelled at #{idx}")
                    local_analyzer = _make_analyzer()
                    try:
                        hashes = local_analyzer.wavfile2hashes(str(file_path.resolve()))
                    except Exception as exc:
                        logger.warning("Failed ingesting %s: %s", file_path.name, exc)
                        return idx, file_path, None
                    if hashes is None or len(hashes) == 0:
                        return idx, file_path, None
                    return idx, file_path, hashes

                pool = ThreadPoolExecutor(max_workers=max_workers)
                pending: set[Future[tuple[int, Path, np.ndarray | None]]] = {
                    pool.submit(_extract_hashes, idx, file_path)
                    for idx, file_path in enumerate(audio_files)
                }
                cancelled = False
                try:
                    while pending:
                        if cancel_event is not None and cancel_event.is_set():
                            cancelled = True
                            audio_read.terminate_active_ffmpeg_processes()
                            for fut in pending:
                                fut.cancel()
                            pool.shutdown(wait=False, cancel_futures=True)
                            raise FingerprintBuilderCancelledError(
                                "Fingerprinting cancelled during parallel extraction.")

                        done, pending = wait(
                            pending,
                            timeout=STREAM_POLL_INTERVAL_SECONDS,
                            return_when=FIRST_COMPLETED,
                        )
                        for fut in done:
                            idx, file_path, hashes = fut.result()
                            extracted[idx] = hashes
                            completed_count += 1
                            if progress_callback is not None:
                                progress_callback(completed_count, total_files, file_path.name)
                        # Drop completed Future/hash references immediately so extracted[]
                        # is the sole owner of each track's hash array.
                        done = set()
                        fut = None
                        hashes = None
                except FingerprintBuilderCancelledError:
                    if not cancelled:
                        audio_read.terminate_active_ffmpeg_processes()
                        pool.shutdown(wait=False, cancel_futures=True)
                    raise
                except Exception:
                    pool.shutdown(wait=False, cancel_futures=True)
                    raise
                else:
                    pool.shutdown(wait=True)

                if cancel_event is not None and cancel_event.is_set():
                    del extracted
                    raise FingerprintBuilderCancelledError(
                        "Fingerprinting cancelled before storing hashes."
                    )

                has_valid_hashes = any(
                    item is not None and len(item) > 0 for item in extracted
                )
                if not has_valid_hashes:
                    unreadable.extend(audio_files)
                    del extracted
                    raise FingerprintBuilderError(
                        f"Compiled 0 acoustic hashes from {total_files} file(s) "
                        f"({len(unreadable)} unreadable). Check that FFmpeg can decode the input audio."
                    )

                # Allocate HashTable only after parallel extraction finishes with valid hashes
                try:
                    with self._memory_coordinator.acquire_heavy_load(
                        cancel_event=cancel_event,
                        owner="builder.build_batch_inprocess",
                    ):
                        ht = hash_table.HashTable(
                            hashbits=hashbits, depth=bucketsize, maxtime=maxtime
                        )
                        ht.params["samplerate"] = sample_rate

                        for idx, file_path in enumerate(audio_files):
                            if cancel_event is not None and cancel_event.is_set():
                                raise FingerprintBuilderCancelledError(
                                    "Fingerprinting cancelled before storing hashes."
                                )
                            hashes = extracted[idx]
                            extracted[idx] = None
                            if hashes is None or len(hashes) == 0:
                                unreadable.append(file_path)
                            else:
                                ht.store(file_path.name, hashes)
                            del hashes
                        del extracted

                        if cancel_event is not None and cancel_event.is_set():
                            raise FingerprintBuilderCancelledError(
                                "Fingerprinting cancelled before saving.")

                        total_hashes = int(np.sum(ht.counts))
                        if total_hashes <= 0:
                            raise FingerprintBuilderError(
                                f"Compiled 0 acoustic hashes from {total_files} file(s) "
                                f"({len(unreadable)} unreadable). Check that FFmpeg can decode the input audio."
                            )

                        ht.save(str(tmp_pklz))
                        os.replace(tmp_pklz, output_pklz)
                        return output_pklz, unreadable, ht
                except HeavyLoadCancelledError as exc:
                    raise FingerprintBuilderCancelledError(str(exc)) from exc
            else:
                try:
                    with self._memory_coordinator.acquire_heavy_load(
                        cancel_event=cancel_event,
                        owner="builder.build_batch_inprocess",
                    ):
                        ht = hash_table.HashTable(
                            hashbits=hashbits, depth=bucketsize, maxtime=maxtime
                        )
                        ht.params["samplerate"] = sample_rate
                        analyzer = _make_analyzer()
                        for idx, file_path in enumerate(audio_files):
                            if cancel_event is not None and cancel_event.is_set():
                                raise FingerprintBuilderCancelledError(
                                    f"Fingerprinting cancelled at #{idx}")

                            file_str = str(file_path.resolve())
                            if progress_callback is not None:
                                progress_callback(idx + 1, total_files, file_path.name)

                            try:
                                dur, num_hashes = analyzer.ingest(ht, file_str)
                                if dur <= 0.0 or num_hashes == 0:
                                    unreadable.append(file_path)
                                else:
                                    # Ensure track name in hash table is clean canonical filename, not staging directory
                                    if len(ht.names) > 0 and ht.names[-1] is not None:
                                        ht.names[-1] = file_path.name
                            except Exception as exc:
                                logger.warning("Failed ingesting %s: %s",
                                               file_path.name, exc)
                                unreadable.append(file_path)

                        if cancel_event is not None and cancel_event.is_set():
                            raise FingerprintBuilderCancelledError(
                                "Fingerprinting cancelled before saving.")

                        total_hashes = int(np.sum(ht.counts))
                        if total_hashes <= 0:
                            raise FingerprintBuilderError(
                                f"Compiled 0 acoustic hashes from {total_files} file(s) "
                                f"({len(unreadable)} unreadable). Check that FFmpeg can decode the input audio."
                            )

                        ht.save(str(tmp_pklz))
                        os.replace(tmp_pklz, output_pklz)
                        return output_pklz, unreadable, ht
                except HeavyLoadCancelledError as exc:
                    raise FingerprintBuilderCancelledError(str(exc)) from exc

        finally:
            if tmp_pklz.exists():
                tmp_pklz.unlink(missing_ok=True)

    def build_batch_subprocess(
        self,
        audio_files: Sequence[Path],
        output_pklz: Path,
        work_dir: Path,
        parts: int = 1,
        density: float = AUDFPRINT_DEFAULT_DENSITY,
        cancel_event: threading.Event | None = None,
        progress_callback: Callable[[int, int, str], None] | None = None,
    ) -> tuple[Path, list[Path]]:
        """Build a .pklz file executing isolated audfprint CLI subprocess worker(s)."""
        final_path, unreadable, _stats = self._build_batch_subprocess_with_stats(
            audio_files=audio_files,
            output_pklz=output_pklz,
            work_dir=work_dir,
            parts=parts,
            density=density,
            cancel_event=cancel_event,
            progress_callback=progress_callback,
            compute_sha256=False,
        )
        return final_path, unreadable

    def _build_batch_subprocess_with_stats(
        self,
        audio_files: Sequence[Path],
        output_pklz: Path,
        work_dir: Path,
        parts: int = 1,
        density: float = AUDFPRINT_DEFAULT_DENSITY,
        cancel_event: threading.Event | None = None,
        progress_callback: Callable[[int, int, str], None] | None = None,
        compute_sha256: bool = True,
    ) -> tuple[Path, list[Path], PklzInspectionStats]:
        """Build a .pklz file via audfprint subprocess(es) and return inspection stats."""
        audfprint_dir = ensure_audfprint_importable()

        work_dir.mkdir(parents=True, exist_ok=True)
        output_pklz.parent.mkdir(parents=True, exist_ok=True)
        tmp_pklz = _resolve_temp_pklz_path(output_pklz)
        if tmp_pklz.exists():
            tmp_pklz.unlink(missing_ok=True)

        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        if not getattr(sys, "frozen", False):
            existing_pp = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = (
                f"{audfprint_dir}{os.pathsep}{existing_pp}"
                if existing_pp
                else str(audfprint_dir)
            )
        ffmpeg_path = self._locator.locate(BIN_NAME_FFMPEG)
        if ffmpeg_path:
            env = prepend_path_dir(env, ffmpeg_path.parent)
            env[ENV_ASTERISMO_FFMPEG_BIN] = str(ffmpeg_path)

        unreadable: list[Path] = []
        total_files = len(audio_files)

        def _finalize_tmp_pklz(
            parsed_stats: dict[str, Any] | None,
        ) -> tuple[Path, list[Path], PklzInspectionStats]:
            if parsed_stats is not None:
                total_hashes = int(parsed_stats.get("total_hashes", 0))
                if total_hashes <= 0:
                    tmp_pklz.unlink(missing_ok=True)
                    raise FingerprintBuilderError(
                        f"Compiled 0 acoustic hashes from {total_files} file(s) "
                        f"({len(unreadable)} unreadable). Check that FFmpeg can decode the input audio."
                    )
                os.replace(tmp_pklz, output_pklz)
                stats = self._build_stats_from_payload(
                    parsed_stats, file_path=output_pklz, compute_sha256=compute_sha256
                )
                return output_pklz, unreadable, stats

            # Fallback when structured stats marker is absent: single load to sanitize & inspect
            fallback_stats = self._sanitize_and_inspect_hashtable(
                tmp_pklz, compute_sha256=False, cancel_event=cancel_event
            )
            if fallback_stats.total_hashes <= 0:
                tmp_pklz.unlink(missing_ok=True)
                raise FingerprintBuilderError(
                    f"Compiled 0 acoustic hashes from {total_files} file(s) "
                    f"({len(unreadable)} unreadable). Check that FFmpeg can decode the input audio."
                )
            os.replace(tmp_pklz, output_pklz)
            file_size = output_pklz.stat().st_size if output_pklz.exists() else 0
            sha256 = (
                compute_file_sha256(output_pklz)
                if (compute_sha256 and output_pklz.exists())
                else ""
            )
            final_stats = replace(
                fallback_stats,
                file_path=output_pklz,
                file_size_bytes=file_size,
                sha256_hash=sha256,
            )
            return output_pklz, unreadable, final_stats

        if parts <= 1:
            list_file = work_dir / f"{output_pklz.stem}.txt"
            list_file.write_text("\n".join(str(f.resolve())
                                 for f in audio_files), encoding=UTF8_ENCODING)

            cmd = build_audfprint_command(
                [
                    "new",
                    "-C",
                    "--density",
                    str(density),
                    "--ncores",
                    "1",
                    "--compress-level",
                    str(PKLZ_DEFAULT_COMPRESSLEVEL),
                    "--basename-only",
                    "--dbase",
                    str(tmp_pklz),
                    "--list",
                    str(list_file),
                ],
                audfprint_dir=audfprint_dir,
                unbuffered=True,
            )

            captured_stats: list[dict[str, Any]] = []

            def _handle_line(line: str) -> None:
                parsed = self._parse_stats_marker_line(line)
                if parsed is not None:
                    captured_stats.append(parsed)
                    return
                if line.startswith(_UNREADABLE_MARKER):
                    raw_path = line[len(_UNREADABLE_MARKER):].rstrip(" skipping")
                    unreadable.append(Path(raw_path))
                m = _INGESTING_REGEX.search(line)
                if m and progress_callback is not None:
                    done_idx = int(m.group(1)) + 1
                    track_name = Path(m.group(2)).name
                    progress_callback(done_idx, total_files, track_name)

            try:
                try:
                    with self._memory_coordinator.acquire_heavy_load(
                        cancel_event=cancel_event,
                        owner="builder.subprocess_new",
                    ):
                        res = self._runner.run_streaming(
                            cmd,
                            on_stdout_line=_handle_line,
                            cancel_event=cancel_event,
                            timeout=AUDFPRINT_BATCH_TIMEOUT_SEC,
                            env=env,
                            cwd=str(work_dir),
                        )
                        if cancel_event is not None and cancel_event.is_set():
                            raise FingerprintBuilderCancelledError(
                                "Subprocess batch cancelled.")
                        if not res.is_success or not tmp_pklz.is_file():
                            raise FingerprintBuilderError(
                                f"audfprint failed with code {res.returncode}: {res.stderr or res.stdout}"
                            )

                        return _finalize_tmp_pklz(
                            captured_stats[-1] if captured_stats else None
                        )
                except HeavyLoadCancelledError as exc:
                    raise FingerprintBuilderCancelledError(str(exc)) from exc
            finally:
                list_file.unlink(missing_ok=True)
                if tmp_pklz.exists():
                    tmp_pklz.unlink(missing_ok=True)
        else:
            # Multi-part parallel extraction (.afhb bundles) + single-table streaming assemble
            effective_parts = min(parts, len(audio_files))
            part_lists = [
                work_dir / f"{output_pklz.stem}.part{k + 1}.txt" for k in range(effective_parts)]
            part_bundles = [
                work_dir / f"{output_pklz.stem}.part{k + 1}{PKLZ_HASH_BUNDLE_SUFFIX}"
                for k in range(effective_parts)
            ]

            for k, (lst, bundle) in enumerate(zip(part_lists, part_bundles)):
                lst.write_text("\n".join(str(
                    f.resolve()) for f in audio_files[k::effective_parts]), encoding=UTF8_ENCODING)
                bundle.unlink(missing_ok=True)

            lock = threading.Lock()
            completed_tracks = [0]

            def _run_part(part_idx: int) -> bool:
                p_lst = part_lists[part_idx]
                p_bundle = part_bundles[part_idx]
                p_cmd = build_audfprint_command(
                    [
                        "extract",
                        "-C",
                        "--density",
                        str(density),
                        "--ncores",
                        "1",
                        "--index-offset",
                        str(part_idx),
                        "--index-stride",
                        str(effective_parts),
                        "--dbase",
                        str(p_bundle),
                        "--list",
                        str(p_lst),
                    ],
                    audfprint_dir=audfprint_dir,
                    unbuffered=True,
                )

                def _part_line(line: str) -> None:
                    if line.startswith(_UNREADABLE_MARKER):
                        raw_p = line[len(_UNREADABLE_MARKER):].rstrip(" skipping")
                        with lock:
                            unreadable.append(Path(raw_p))
                    m = _INGESTING_REGEX.search(line)
                    if m and progress_callback is not None:
                        with lock:
                            completed_tracks[0] += 1
                            curr = completed_tracks[0]
                        progress_callback(curr, total_files,
                                          Path(m.group(2)).name)

                p_res = self._runner.run_streaming(
                    p_cmd,
                    on_stdout_line=_part_line,
                    cancel_event=cancel_event,
                    timeout=AUDFPRINT_BATCH_TIMEOUT_SEC,
                    env=env,
                    cwd=str(work_dir),
                )
                return p_res.is_success and p_bundle.is_file()

            try:
                with ThreadPoolExecutor(max_workers=effective_parts) as pool:
                    futures = [pool.submit(_run_part, k)
                               for k in range(effective_parts)]
                    for fut in as_completed(futures):
                        if not fut.result():
                            if cancel_event is not None and cancel_event.is_set():
                                raise FingerprintBuilderCancelledError(
                                    "Subprocess part batch cancelled.")
                            raise FingerprintBuilderError(
                                "One or more audfprint part jobs failed.")

                if cancel_event is not None and cancel_event.is_set():
                    raise FingerprintBuilderCancelledError(
                        "Cancelled before assembling parts.")

                # Stream compact hash bundles into a single HashTable via cancellable assemble
                assemble_cmd = build_audfprint_command(
                    [
                        "assemble",
                        "--compress-level",
                        str(PKLZ_DEFAULT_COMPRESSLEVEL),
                        "--basename-only",
                        "--dbase",
                        str(tmp_pklz),
                        *(str(bundle) for bundle in part_bundles),
                    ],
                    audfprint_dir=audfprint_dir,
                    unbuffered=True,
                )
                assemble_stats: list[dict[str, Any]] = []

                def _handle_assemble_line(line: str) -> None:
                    parsed = self._parse_stats_marker_line(line)
                    if parsed is not None:
                        assemble_stats.append(parsed)

                try:
                    with self._memory_coordinator.acquire_heavy_load(
                        cancel_event=cancel_event,
                        owner="builder.subprocess_assemble",
                    ):
                        assemble_res = self._runner.run_streaming(
                            assemble_cmd,
                            on_stdout_line=_handle_assemble_line,
                            cancel_event=cancel_event,
                            timeout=AUDFPRINT_BATCH_TIMEOUT_SEC,
                            env=env,
                            cwd=str(work_dir),
                        )
                        if cancel_event is not None and cancel_event.is_set():
                            raise FingerprintBuilderCancelledError(
                                "Cancelled while assembling parts.")
                        if not assemble_res.is_success:
                            raise FingerprintBuilderError(
                                f"audfprint assemble failed with code {assemble_res.returncode}: {assemble_res.stderr}"
                            )

                        parsed_stats = assemble_stats[-1] if assemble_stats else None
                        if parsed_stats is not None and int(parsed_stats.get("total_hashes", 0)) <= 0:
                            return _finalize_tmp_pklz(parsed_stats)
                        if not tmp_pklz.is_file():
                            raise FingerprintBuilderError(
                                f"audfprint assemble failed to create archive: {assemble_res.stderr}"
                            )

                        return _finalize_tmp_pklz(parsed_stats)
                except HeavyLoadCancelledError as exc:
                    raise FingerprintBuilderCancelledError(str(exc)) from exc
            finally:
                for path in (*part_lists, *part_bundles):
                    path.unlink(missing_ok=True)
                if tmp_pklz.exists():
                    tmp_pklz.unlink(missing_ok=True)

    def build_batches(
        self,
        audio_files: Sequence[Path],
        output_dir: Path,
        archive_prefix: str,
        work_dir: Path | None = None,
        batch_size: int = DEFAULT_BATCH_SIZE,
        worker_count: int = DEFAULT_FP_WORKER_COUNT,
        density: float = AUDFPRINT_DEFAULT_DENSITY,
        cancel_event: threading.Event | None = None,
        progress_callback: Callable[[int, int, str], None] | None = None,
        on_batch_built: Callable[[FingerprintBatchResult], None] | None = None,
        overwrite: bool = True,
    ) -> list[FingerprintBatchResult]:
        """Compile a collection of audio tracks into batched .pklz databases and catalog them."""
        batches = partition_into_batches(audio_files, batch_size=batch_size)
        if not batches:
            return []

        is_managed_temp = work_dir is None
        if work_dir is not None:
            effective_work_dir = work_dir
        else:
            effective_work_dir = (
                Path(tempfile.gettempdir())
                / "asterismo"
                / "work"
                / f"batch_{os.getpid()}_{int(time.monotonic() * 1000)}"
            )
        effective_work_dir.mkdir(parents=True, exist_ok=True)

        results: list[FingerprintBatchResult] = []
        num_batches = len(batches)

        try:
            for batch_idx, batch_tracks in enumerate(batches, start=1):
                if cancel_event is not None and cancel_event.is_set():
                    raise FingerprintBuilderCancelledError(
                        "Batch build process cancelled.")

                target_pklz = resolve_unique_pklz_path(
                    output_dir=output_dir,
                    prefix_label=archive_prefix,
                    batch_index=batch_idx,
                    overwrite=overwrite,
                )

                # Determine intra-batch part parallelism
                parts = 1
                if len(batch_tracks) >= AUDFPRINT_MIN_FILES_FOR_MULTIPART and worker_count > 1:
                    parts = max(1, min(worker_count, len(
                        batch_tracks) // AUDFPRINT_MIN_FILES_PER_PART))

                t0 = time.monotonic()
                in_memory_ht = None
                subprocess_stats: PklzInspectionStats | None = None
                if parts > 1:
                    final_path, unreadable, subprocess_stats = self._build_batch_subprocess_with_stats(
                        audio_files=batch_tracks,
                        output_pklz=target_pklz,
                        work_dir=effective_work_dir,
                        parts=parts,
                        density=density,
                        cancel_event=cancel_event,
                        progress_callback=progress_callback,
                        compute_sha256=True,
                    )
                else:
                    final_path, unreadable, in_memory_ht = self.build_batch_inprocess(
                        audio_files=batch_tracks,
                        output_pklz=target_pklz,
                        density=density,
                        worker_count=worker_count,
                        cancel_event=cancel_event,
                        progress_callback=progress_callback,
                    )
                elapsed = time.monotonic() - t0

                if subprocess_stats is not None:
                    stats = subprocess_stats
                elif in_memory_ht is not None:
                    stats = self.inspect_hashtable(
                        in_memory_ht, final_path, compute_sha256=True)
                    # Release in-memory HashTable before SQLite/UI callbacks run
                    in_memory_ht = None
                else:
                    stats = self.inspect_pklz(
                        final_path, compute_sha256=True, cancel_event=cancel_event
                    )
                catalog_entry = self.register_in_catalog(
                    stats, prefix_label=archive_prefix, batch_index=batch_idx)

                unreadable_set = set(unreadable)
                unreadable_resolved = {p.resolve() for p in unreadable}
                compiled_files = tuple(
                    track
                    for track in batch_tracks
                    if track not in unreadable_set
                    and track.resolve() not in unreadable_resolved
                )
                batch_result = FingerprintBatchResult(
                    batch_index=batch_idx,
                    pklz_path=final_path,
                    stats=stats,
                    catalog_entry=catalog_entry,
                    unreadable_files=tuple(unreadable),
                    elapsed_seconds=elapsed,
                    compiled_files=compiled_files,
                )
                results.append(batch_result)
                if on_batch_built is not None:
                    on_batch_built(batch_result)

            return results
        finally:
            if is_managed_temp and effective_work_dir.exists():
                shutil.rmtree(effective_work_dir, ignore_errors=True)
