"""Local acoustic landmark identification matcher utilizing in-process audfprint hash tables."""
from __future__ import annotations

import concurrent.futures
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable, Sequence

import numpy as np

from src.core.config.constants import (
    AUDFPRINT_DEFAULT_DENSITY,
    AUDFPRINT_DEFAULT_SAMPLERATE,
    BIN_NAME_FFMPEG,
    DEFAULT_FP_WORKER_COUNT,
    ENV_ASTERISMO_FFMPEG_BIN,
    LOCAL_MATCH_DOMINANCE_RATIO,
    LOCAL_MATCH_EARLY_STOP_THRESHOLD,
    LOCAL_MATCH_MAX_ALIGNMENTS_PER_ID,
    LOCAL_MATCH_MIN_HASH_THRESHOLD,
    STREAM_POLL_INTERVAL_SECONDS,
)
from src.core.config.models import (
    LocalMatchResult,
    MatchOptions,
    ScanCandidateRecord,
    ScanMatchRecord,
)
from src.core.database.candidate_repository import CandidateRepository
from src.core.fingerprinter.builder import ensure_audfprint_importable
from src.core.process.binary_locator import BinaryLocator
from src.core.process.env_utils import prepend_path_dir
from src.core.process.runner import SilentProcessRunner

logger = logging.getLogger(__name__)


class LocalMatcherError(Exception):
    """Base exception for local identification matcher errors."""


class LocalMatcherCancelledError(LocalMatcherError):
    """Raised when identification scan is cancelled by user request."""


@dataclass(frozen=True, slots=True)
class BatchQueryItem:
    """Pre-extracted landmark hashes bound to a candidate group for outer-DB batch matching."""

    item_key: str
    candidate_key: str
    candidate_id: int | None
    query_hashes: np.ndarray


class LocalMatcherService:
    """Orchestrates acoustic landmark extraction, outer-DB .pklz search, and match persistence."""

    def __init__(
        self,
        candidate_repo: CandidateRepository,
        locator: BinaryLocator | None = None,
        runner: SilentProcessRunner | None = None,
    ) -> None:
        self._repo = candidate_repo
        self._locator = locator or BinaryLocator()
        self._runner = runner or SilentProcessRunner()
        self._env_lock = threading.Lock()
        self._ensure_environment()

    @property
    def runner(self) -> SilentProcessRunner:
        """Configured subprocess runner."""
        return self._runner

    @property
    def locator(self) -> BinaryLocator:
        """Configured external binary locator."""
        return self._locator

    def _ensure_environment(self) -> None:
        """Prepend ffmpeg directory to system PATH and set ASTERISMO_FFMPEG_BIN for audio_read."""
        with self._env_lock:
            ensure_audfprint_importable()
            ffmpeg_path = self._locator.locate(BIN_NAME_FFMPEG)
            if ffmpeg_path is not None:
                os.environ["PATH"] = prepend_path_dir(os.environ, ffmpeg_path.parent)["PATH"]
                os.environ[ENV_ASTERISMO_FFMPEG_BIN] = str(ffmpeg_path)

    def _extract_hashes_without_env_check(
        self, audio_path: Path, density: float = AUDFPRINT_DEFAULT_DENSITY
    ) -> np.ndarray:
        """Extract landmark hashes assuming _ensure_environment() was already called on the main thread."""
        import audfprint_analyze  # type: ignore[import-not-found]

        resolved_path = audio_path.resolve()
        if not resolved_path.is_file():
            raise LocalMatcherError(
                f"Candidate audio file not found: {resolved_path}")

        try:
            analyzer = audfprint_analyze.Analyzer(density=density)
            hashes = analyzer.wavfile2hashes(str(resolved_path))
            if len(hashes) == 0:
                return np.empty((0, 2), dtype=np.int32)
            return np.asarray(hashes)
        except Exception as exc:
            raise LocalMatcherError(
                f"Failed extracting landmark hashes from {audio_path.name}: {exc}"
            ) from exc

    def extract_hashes(
        self, audio_path: Path, density: float = AUDFPRINT_DEFAULT_DENSITY
    ) -> np.ndarray:
        """Extract acoustic landmark hashes for a candidate recording."""
        self._ensure_environment()
        return self._extract_hashes_without_env_check(audio_path, density=density)

    def extract_hashes_parallel(
        self,
        audio_paths: Sequence[Path],
        density: float = AUDFPRINT_DEFAULT_DENSITY,
        max_workers: int | None = None,
        cancel_event: threading.Event | None = None,
    ) -> list[np.ndarray]:
        """Extract acoustic landmark hashes for multiple recordings with bounded non-blocking parallelism."""
        if cancel_event is not None and cancel_event.is_set():
            raise LocalMatcherCancelledError("Hash extraction cancelled by user.")

        if not audio_paths:
            return []

        # Prepare PATH and ASTERISMO_FFMPEG_BIN once before worker threads spawn FFmpeg decoders
        self._ensure_environment()

        if len(audio_paths) == 1:
            return [self._extract_hashes_without_env_check(audio_paths[0], density=density)]

        default_workers = min(DEFAULT_FP_WORKER_COUNT, os.cpu_count() or 1)
        requested_workers = max_workers if max_workers is not None else default_workers
        effective_workers = max(1, min(requested_workers, len(audio_paths)))

        results: list[np.ndarray | None] = [None] * len(audio_paths)
        # Manage executor manually so cancellation does not block in shutdown(wait=True)
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=effective_workers)
        try:
            future_to_idx: dict[concurrent.futures.Future[np.ndarray], int] = {}
            for idx, audio_path in enumerate(audio_paths):
                if cancel_event is not None and cancel_event.is_set():
                    raise LocalMatcherCancelledError("Hash extraction cancelled by user.")
                fut = pool.submit(
                    self._extract_hashes_without_env_check,
                    audio_path,
                    density,
                )
                future_to_idx[fut] = idx

            pending: set[concurrent.futures.Future[np.ndarray]] = set(future_to_idx.keys())
            while pending:
                if cancel_event is not None and cancel_event.is_set():
                    raise LocalMatcherCancelledError("Hash extraction cancelled by user.")
                done, pending = concurrent.futures.wait(
                    pending,
                    timeout=STREAM_POLL_INTERVAL_SECONDS,
                    return_when=concurrent.futures.FIRST_COMPLETED,
                )
                for fut in done:
                    idx = future_to_idx[fut]
                    results[idx] = fut.result()
        except LocalMatcherCancelledError:
            pool.shutdown(wait=False, cancel_futures=True)
            self._terminate_active_audio_read_decoders()
            raise
        except Exception:
            pool.shutdown(wait=False, cancel_futures=True)
            raise
        else:
            pool.shutdown(wait=True)

        return [
            item if item is not None else np.empty((0, 2), dtype=np.int32)
            for item in results
        ]

    def _terminate_active_audio_read_decoders(self) -> None:
        """Terminate any in-flight vendored audio_read FFmpeg subprocesses on cancellation."""
        try:
            import audio_read  # type: ignore[import-not-found]

            terminate_fn = getattr(audio_read, "terminate_active_ffmpeg_processes", None)
            if callable(terminate_fn):
                terminate_fn()
        except Exception as exc:
            logger.debug("Ignoring audio_read FFmpeg cleanup error: %s", exc)

    def extract_hashes_from_pcm(
        self,
        pcm_bytes: bytes,
        sample_rate: int = AUDFPRINT_DEFAULT_SAMPLERATE,
        density: float = AUDFPRINT_DEFAULT_DENSITY,
    ) -> np.ndarray:
        """Extract deduplicated acoustic landmark hashes directly from mono s16le PCM bytes."""
        if len(pcm_bytes) < 2:
            return np.empty((0, 2), dtype=np.int32)

        ensure_audfprint_importable()
        import audfprint_analyze  # type: ignore[import-not-found]

        try:
            even_bytes = pcm_bytes[: len(pcm_bytes) & ~1]
            samples = np.frombuffer(even_bytes, dtype="<i2").astype(np.float32) / 32768.0

            analyzer = audfprint_analyze.Analyzer(density=density)
            analyzer.target_sr = sample_rate
            peaks = analyzer.find_peaks(samples, sample_rate)
            if len(peaks) == 0:
                return np.empty((0, 2), dtype=np.int32)

            landmarks = analyzer.peaks2landmarks(peaks)
            if len(landmarks) == 0:
                return np.empty((0, 2), dtype=np.int32)

            query_hashes = audfprint_analyze.landmarks2hashes(landmarks)
            if len(query_hashes) == 0:
                return np.empty((0, 2), dtype=np.int32)

            hashes_hashes = (
                (query_hashes[:, 0].astype(np.uint64) << 32)
                + query_hashes[:, 1].astype(np.uint64)
            )
            unique_hash_hash = np.sort(np.unique(hashes_hashes))
            unique_hashes = np.hstack([
                (unique_hash_hash >> 32)[:, np.newaxis],
                (unique_hash_hash & ((1 << 32) - 1))[:, np.newaxis],
            ]).astype(np.int32)
            return unique_hashes
        except Exception as exc:
            raise LocalMatcherError(
                f"Failed extracting landmark hashes from PCM buffer: {exc}"
            ) from exc

    def _match_hashes_against_loaded_table(
        self,
        query_hashes: np.ndarray,
        ht: Any,
        db_name: str,
        candidate_id: int | None,
        min_aligned_hashes: int,
        hop_time: float,
    ) -> list[ScanMatchRecord]:
        """Match pre-extracted hashes against an already-loaded HashTable with deduplication and dominance filtering."""
        if len(query_hashes) == 0:
            return []

        import audfprint_match  # type: ignore[import-not-found]

        matcher = audfprint_match.Matcher()
        matcher.threshcount = min_aligned_hashes
        matcher.max_alignments_per_id = LOCAL_MATCH_MAX_ALIGNMENTS_PER_ID

        results = matcher.match_hashes(ht, query_hashes)
        if results is None or len(results) == 0:
            return []

        # Deduplicate by track ID, preserving the single highest-scoring alignment
        best_by_hit_id: dict[int, tuple[int, float, int]] = {}
        for row in results:
            hit_id = int(row[0])
            aligned_count = int(row[1])
            time_skew = float(row[2])
            raw_count = int(row[3])

            if aligned_count < min_aligned_hashes:
                continue

            if hit_id not in best_by_hit_id or aligned_count > best_by_hit_id[hit_id][0]:
                best_by_hit_id[hit_id] = (aligned_count, time_skew, raw_count)

        if not best_by_hit_id:
            return []

        # Relative dominance filtering against secondary hits when top hit is conclusive
        max_aligned = max(v[0] for v in best_by_hit_id.values())
        min_cutoff = (
            max_aligned * LOCAL_MATCH_DOMINANCE_RATIO
            if max_aligned >= LOCAL_MATCH_EARLY_STOP_THRESHOLD
            else 0.0
        )

        matches: list[ScanMatchRecord] = []
        for hit_id, (aligned_count, time_skew, raw_count) in best_by_hit_id.items():
            if aligned_count < min_cutoff:
                continue

            track_title = (
                str(ht.names[hit_id])
                if hit_id < len(ht.names) and ht.names[hit_id] is not None
                else f"Track_{hit_id}"
            )
            offset_sec = round(time_skew * hop_time, 2)
            confidence = round(min(1.0, aligned_count / 30.0), 3)

            matches.append(
                ScanMatchRecord(
                    id=None,
                    candidate_id=candidate_id or 1,
                    engine="audfprint",
                    matched_track=track_title,
                    matched_database=db_name,
                    aligned_hashes=aligned_count,
                    raw_hashes=raw_count,
                    offset_seconds=offset_sec,
                    confidence=confidence,
                )
            )

        matches.sort(key=lambda m: m.aligned_hashes, reverse=True)
        return matches

    def match_hashes_against_database(
        self,
        query_hashes: np.ndarray,
        database_path: Path,
        candidate_id: int | None = None,
        min_aligned_hashes: int = LOCAL_MATCH_MIN_HASH_THRESHOLD,
        density: float = AUDFPRINT_DEFAULT_DENSITY,
    ) -> list[ScanMatchRecord]:
        """Query in-memory hashes against a single .pklz hash table and return matching hits."""
        import audfprint_analyze  # type: ignore[import-not-found]
        import hash_table  # type: ignore[import-not-found]

        resolved_db = database_path.resolve()
        if not resolved_db.is_file():
            raise LocalMatcherError(
                f"Target database file not found: {resolved_db}")

        if len(query_hashes) == 0:
            return []

        ht = None
        try:
            ht = hash_table.HashTable(str(resolved_db))
            analyzer = audfprint_analyze.Analyzer(density=density)
            hop_time = analyzer.n_hop / float(analyzer.target_sr)
            return self._match_hashes_against_loaded_table(
                query_hashes=query_hashes,
                ht=ht,
                db_name=resolved_db.name,
                candidate_id=candidate_id,
                min_aligned_hashes=min_aligned_hashes,
                hop_time=hop_time,
            )
        except Exception as exc:
            raise LocalMatcherError(
                f"Matching failed against {database_path.name}: {exc}"
            ) from exc
        finally:
            del ht

    def match_batch_against_databases(
        self,
        query_items: Sequence[BatchQueryItem],
        target_databases: Sequence[Path],
        options: MatchOptions | None = None,
        cancel_event: threading.Event | None = None,
        on_database_matched: Callable[
            [Path, dict[str, list[ScanMatchRecord]]], None
        ] | None = None,
        density: float = AUDFPRINT_DEFAULT_DENSITY,
    ) -> dict[str, list[ScanMatchRecord]]:
        """Match pre-extracted query items against target .pklz databases in O(D) outer-DB order.

        Each valid .pklz database is deserialized at most once across all active query items.
        When ``options.stop_on_first_match`` is enabled, a conclusive hit marks only that item's
        ``candidate_key`` as early-stopped so remaining variations and databases are skipped for
        that candidate while other candidates continue matching.
        """
        opts = options or MatchOptions()
        if cancel_event is not None and cancel_event.is_set():
            raise LocalMatcherCancelledError("Batch scan cancelled by user.")

        results_by_item: dict[str, list[ScanMatchRecord]] = {
            item.item_key: [] for item in query_items
        }
        if not query_items or not any(len(item.query_hashes) > 0 for item in query_items):
            return results_by_item

        ensure_audfprint_importable()
        import audfprint_analyze  # type: ignore[import-not-found]
        import hash_table  # type: ignore[import-not-found]

        analyzer = audfprint_analyze.Analyzer(density=density)
        hop_time = analyzer.n_hop / float(analyzer.target_sr)
        early_stopped_candidates: set[str] = set()

        for db_path in target_databases:
            if cancel_event is not None and cancel_event.is_set():
                raise LocalMatcherCancelledError("Batch scan cancelled by user.")

            active_items = [
                item
                for item in query_items
                if item.candidate_key not in early_stopped_candidates
                and len(item.query_hashes) > 0
            ]
            if not active_items:
                break

            resolved_db = db_path.resolve()
            if not resolved_db.is_file():
                logger.warning(
                    "Target database file not found, skipping: %s", resolved_db
                )
                continue

            ht = None
            try:
                ht = hash_table.HashTable(str(resolved_db))
                db_hits_by_item: dict[str, list[ScanMatchRecord]] = {}

                for item in active_items:
                    if cancel_event is not None and cancel_event.is_set():
                        raise LocalMatcherCancelledError("Batch scan cancelled by user.")
                    if item.candidate_key in early_stopped_candidates:
                        continue

                    item_hits = self._match_hashes_against_loaded_table(
                        query_hashes=item.query_hashes,
                        ht=ht,
                        db_name=resolved_db.name,
                        candidate_id=item.candidate_id,
                        min_aligned_hashes=opts.min_aligned_hashes,
                        hop_time=hop_time,
                    )
                    if item_hits:
                        results_by_item[item.item_key].extend(item_hits)
                        db_hits_by_item[item.item_key] = item_hits
                        if opts.stop_on_first_match:
                            top_hit = max(m.aligned_hashes for m in item_hits)
                            if top_hit >= opts.early_stop_threshold:
                                early_stopped_candidates.add(item.candidate_key)

                if on_database_matched is not None:
                    on_database_matched(db_path, db_hits_by_item)
            except LocalMatcherCancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "Skipping corrupt or unreadable database %s: %s",
                    db_path.name,
                    exc,
                )
            finally:
                del ht

        return results_by_item

    def match_single_candidate(
        self,
        candidate: ScanCandidateRecord,
        target_databases: Sequence[Path],
        options: MatchOptions | None = None,
        cancel_event: threading.Event | None = None,
        on_database_checked: Callable[[
            Path, list[ScanMatchRecord]], None] | None = None,
        persist: bool = True,
    ) -> LocalMatchResult:
        """Execute identification matching for a single audio candidate across target databases.

        When ``persist`` is False (e.g. when called inside an orchestrated multi-variation scan),
        database cleanup, match insertion, and timestamp recording are skipped so the caller owns persistence.
        """
        opts = options or MatchOptions()
        t0 = time.monotonic()

        if cancel_event is not None and cancel_event.is_set():
            raise LocalMatcherCancelledError("Scan cancelled by user.")

        query_hashes = self.extract_hashes(candidate.file_path)
        all_matches: list[ScanMatchRecord] = []
        early_stopped = False
        dbs_searched = 0

        # Purge stale match history on standalone rescan when caller does not own persistence
        if persist and candidate.id is not None:
            self._repo.clear_matches_for_candidate(candidate.id)

        for db_path in target_databases:
            if cancel_event is not None and cancel_event.is_set():
                raise LocalMatcherCancelledError("Scan cancelled by user.")

            resolved_db = db_path.resolve()
            if not resolved_db.is_file():
                logger.warning(
                    "Target database file not found, skipping: %s", resolved_db)
                if on_database_checked is not None:
                    on_database_checked(db_path, [])
                continue

            dbs_searched += 1
            try:
                db_matches = self.match_hashes_against_database(
                    query_hashes=query_hashes,
                    database_path=resolved_db,
                    candidate_id=candidate.id,
                    min_aligned_hashes=opts.min_aligned_hashes,
                )
            except LocalMatcherError as err:
                logger.warning("Error matching against %s: %s",
                               db_path.name, err)
                db_matches = []

            if db_matches:
                for match in db_matches:
                    if persist and candidate.id is not None:
                        saved_match = self._repo.add_match(
                            candidate_id=candidate.id,
                            matched_track=match.matched_track,
                            matched_database=match.matched_database,
                            engine=match.engine,
                            aligned_hashes=match.aligned_hashes,
                            raw_hashes=match.raw_hashes,
                            offset_seconds=match.offset_seconds,
                            confidence=match.confidence,
                            details_json=match.details_json,
                        )
                        all_matches.append(saved_match)
                    else:
                        all_matches.append(match)

            if on_database_checked is not None:
                on_database_checked(db_path, db_matches)

            # Evaluate early stopping condition
            if opts.stop_on_first_match and db_matches:
                top_hit = max(m.aligned_hashes for m in db_matches)
                if top_hit >= opts.early_stop_threshold:
                    early_stopped = True
                    break

        if persist and candidate.id is not None:
            self._repo.record_quick_scan(candidate.id)

        elapsed = round(time.monotonic() - t0, 3)
        return LocalMatchResult(
            candidate_path=candidate.file_path,
            candidate_id=candidate.id,
            matches=tuple(all_matches),
            databases_searched=dbs_searched,
            elapsed_seconds=elapsed,
            early_stopped=early_stopped,
        )

    def batch_match(
        self,
        candidates: Sequence[ScanCandidateRecord],
        target_databases: Sequence[Path],
        options: MatchOptions | None = None,
        cancel_event: threading.Event | None = None,
        progress_callback: Callable[[
            int, int, ScanCandidateRecord, LocalMatchResult], None] | None = None,
    ) -> list[LocalMatchResult]:
        """Orchestrate outer-DB O(D) matching across a sequence of candidate tracks."""
        if cancel_event is not None and cancel_event.is_set():
            raise LocalMatcherCancelledError("Batch scan cancelled by user.")

        total_candidates = len(candidates)
        if total_candidates == 0:
            return []

        opts = options or MatchOptions()
        t0 = time.monotonic()

        # Pre-extract query hashes across candidates concurrently before loading any .pklz
        extracted_hashes = self.extract_hashes_parallel(
            [cand.file_path for cand in candidates],
            cancel_event=cancel_event,
        )

        query_items = [
            BatchQueryItem(
                item_key=str(idx),
                candidate_key=str(idx),
                candidate_id=cand.id,
                query_hashes=extracted_hashes[idx],
            )
            for idx, cand in enumerate(candidates)
        ]

        dbs_searched_per_idx: dict[int, int] = {idx: 0 for idx in range(total_candidates)}
        early_stopped_indices: set[int] = set()

        def _on_db_matched(
            _db_path: Path, db_hits_by_item: dict[str, list[ScanMatchRecord]]
        ) -> None:
            for idx in range(total_candidates):
                if idx in early_stopped_indices:
                    continue
                if len(extracted_hashes[idx]) == 0:
                    continue
                dbs_searched_per_idx[idx] += 1
                item_hits = db_hits_by_item.get(str(idx), [])
                if opts.stop_on_first_match and item_hits:
                    if max(m.aligned_hashes for m in item_hits) >= opts.early_stop_threshold:
                        early_stopped_indices.add(idx)

        matches_by_item = self.match_batch_against_databases(
            query_items=query_items,
            target_databases=target_databases,
            options=opts,
            cancel_event=cancel_event,
            on_database_matched=_on_db_matched,
        )

        elapsed = round(time.monotonic() - t0, 3)
        results: list[LocalMatchResult] = []
        for idx, candidate in enumerate(candidates):
            if cancel_event is not None and cancel_event.is_set():
                raise LocalMatcherCancelledError("Batch scan cancelled by user.")

            raw_matches = matches_by_item.get(str(idx), [])
            persisted_matches: list[ScanMatchRecord] = []

            if candidate.id is not None:
                self._repo.clear_matches_for_candidate(candidate.id)
                for match in raw_matches:
                    saved_match = self._repo.add_match(
                        candidate_id=candidate.id,
                        matched_track=match.matched_track,
                        matched_database=match.matched_database,
                        engine=match.engine,
                        aligned_hashes=match.aligned_hashes,
                        raw_hashes=match.raw_hashes,
                        offset_seconds=match.offset_seconds,
                        confidence=match.confidence,
                        details_json=match.details_json,
                    )
                    persisted_matches.append(saved_match)
                self._repo.record_quick_scan(candidate.id)
            else:
                persisted_matches = list(raw_matches)

            match_result = LocalMatchResult(
                candidate_path=candidate.file_path,
                candidate_id=candidate.id,
                matches=tuple(persisted_matches),
                databases_searched=dbs_searched_per_idx[idx],
                elapsed_seconds=elapsed,
                early_stopped=idx in early_stopped_indices,
            )
            results.append(match_result)

            if progress_callback is not None:
                progress_callback(idx + 1, total_candidates, candidate, match_result)

        return results
