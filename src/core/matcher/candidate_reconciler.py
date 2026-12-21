"""Candidate Reconciler ingesting and verifying arbitrary audio paths in CandidateRepository."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import threading

from src.core.config.constants import AUDIO_EXTENSIONS_SUPPORTED
from src.core.config.models import ScanCandidateRecord, ScanCandidateStatus
from src.core.database.candidate_repository import (
    CandidateRepository,
    CandidateUpsertSpec,
)
from src.core.harvester.audio_splitter import (
    AudioSplitterCancelledError,
    AudioSplitterService,
)

logger = logging.getLogger(__name__)


class CandidateReconcilerError(Exception):
    """Base exception for candidate reconciliation failures."""


class CandidateReconcilerCancelledError(CandidateReconcilerError):
    """Raised when candidate ingestion or verification is cancelled by user request."""


@dataclass(frozen=True, slots=True)
class CandidateReconciliationResult:
    """Legacy summary dataclass retained until async worker migration completes."""

    discovered_files: int
    new_candidates: int
    updated_candidates: int
    missing_candidates: int
    total_candidates: int
    pruned_candidates: int = 0


@dataclass(frozen=True, slots=True)
class CandidateIngestionResult:
    """Summary metrics of explicit candidate path ingestion."""

    discovered_files: int
    new_candidates: int
    updated_candidates: int
    total_candidates: int
    failed_paths: tuple[Path, ...] = ()


@dataclass(frozen=True, slots=True)
class CandidateVerificationResult:
    """Summary metrics of non-destructive candidate existence verification."""

    checked_candidates: int
    missing_candidates: int
    restored_candidates: int
    total_candidates: int


class CandidateReconciler:
    """Ingests explicit audio files/folders and verifies registered candidates in SQLite."""

    def __init__(
        self,
        candidate_repo: CandidateRepository,
        splitter: AudioSplitterService | None = None,
        supported_extensions: tuple[str, ...] = AUDIO_EXTENSIONS_SUPPORTED,
    ) -> None:
        self._repo = candidate_repo
        self._splitter = splitter
        self._extensions = frozenset(ext.lower() for ext in supported_extensions)

    def ingest_paths(
        self,
        paths: Sequence[Path],
        probe_durations: bool = False,
        cancel_event: threading.Event | None = None,
        progress_callback: Callable[[int, int, str], None] | None = None,
    ) -> CandidateIngestionResult:
        """Ingest arbitrary audio files and folders into the candidate queue atomically."""
        if cancel_event is not None and cancel_event.is_set():
            raise CandidateReconcilerCancelledError("Candidate ingestion cancelled.")

        discovered_map: dict[Path, str] = {}
        failed_paths: list[Path] = []

        def _on_walk_error(err: OSError) -> None:
            if err.filename:
                failed_paths.append(Path(err.filename))
            logger.warning("Skipping unreadable directory during ingestion: %s", err)

        for raw_path in paths:
            if cancel_event is not None and cancel_event.is_set():
                raise CandidateReconcilerCancelledError("Candidate ingestion cancelled.")

            path = Path(raw_path)
            if path.is_file():
                if path.suffix.lower() not in self._extensions:
                    continue
                resolved = path.resolve()
                discovered_map.setdefault(resolved, path.name)
            elif path.is_dir():
                for dirpath, dirnames, filenames in os.walk(
                    path, followlinks=False, onerror=_on_walk_error
                ):
                    if cancel_event is not None and cancel_event.is_set():
                        raise CandidateReconcilerCancelledError(
                            "Candidate ingestion cancelled."
                        )
                    # Prune hidden and staging directories in place before descent.
                    dirnames[:] = [d for d in dirnames if not d.startswith(".")]
                    dirnames.sort()

                    for filename in sorted(filenames):
                        if os.path.splitext(filename)[1].lower() not in self._extensions:
                            continue
                        logical_path = Path(dirpath) / filename
                        try:
                            rel = logical_path.relative_to(path)
                        except ValueError:
                            if path.anchor:
                                try:
                                    rel = logical_path.relative_to(logical_path.anchor)
                                except ValueError:
                                    rel = Path(logical_path.name)
                            else:
                                raise
                        rel_str = (
                            f"{path.name}/{rel.as_posix()}"
                            if path.name
                            else rel.as_posix()
                        )
                        resolved = logical_path.resolve()
                        discovered_map.setdefault(resolved, rel_str)
            else:
                failed_paths.append(path)

        discovered_items = sorted(
            discovered_map.items(), key=lambda item: (item[1], str(item[0]))
        )
        total_discovered = len(discovered_items)

        # Single-query preload of existing candidates
        all_candidates = self._repo.list_candidates()
        existing_by_path: dict[Path, ScanCandidateRecord] = {
            cand.file_path.resolve(): cand for cand in all_candidates
        }

        if cancel_event is not None and cancel_event.is_set():
            raise CandidateReconcilerCancelledError("Candidate ingestion cancelled.")

        probed_durations: dict[Path, float | None] = {}
        if probe_durations and self._splitter is not None:
            files_to_probe = [
                resolved_path
                for resolved_path, _rel in discovered_items
                if (
                    existing_by_path.get(resolved_path) is None
                    or existing_by_path[resolved_path].duration_seconds is None
                )
            ]
            if files_to_probe:
                try:
                    probed_durations = self._splitter.probe_durations_parallel(
                        files_to_probe,
                        cancel_event=cancel_event,
                    )
                except AudioSplitterCancelledError as exc:
                    raise CandidateReconcilerCancelledError(
                        "Candidate ingestion cancelled."
                    ) from exc

        new_count = 0
        updated_count = 0
        upserts: list[CandidateUpsertSpec] = []
        restore_ids: list[int] = []
        restore_scanned_ids: list[int] = []

        for idx, (resolved_path, rel_path) in enumerate(discovered_items):
            if cancel_event is not None and cancel_event.is_set():
                raise CandidateReconcilerCancelledError("Candidate ingestion cancelled.")

            if progress_callback is not None:
                progress_callback(idx + 1, total_discovered, resolved_path.name)

            try:
                curr_size = resolved_path.stat().st_size
            except OSError as exc:
                logger.warning("Failed to stat candidate '%s': %s", resolved_path, exc)
                failed_paths.append(resolved_path)
                continue

            existing = existing_by_path.get(resolved_path)
            duration: float | None = (
                existing.duration_seconds if existing is not None else None
            )
            if duration is None and resolved_path in probed_durations:
                duration = probed_durations[resolved_path]

            if existing is None:
                upserts.append(
                    CandidateUpsertSpec(
                        file_path=resolved_path,
                        file_name=resolved_path.name,
                        relative_path=rel_path,
                        file_size_bytes=curr_size,
                        duration_seconds=duration,
                        status=ScanCandidateStatus.PENDING,
                    )
                )
                new_count += 1
            else:
                if (
                    existing.file_size_bytes != curr_size
                    or (existing.duration_seconds is None and duration is not None)
                    or existing.relative_path != rel_path
                ):
                    upserts.append(
                        CandidateUpsertSpec(
                            file_path=resolved_path,
                            file_name=resolved_path.name,
                            relative_path=rel_path,
                            file_size_bytes=curr_size,
                            duration_seconds=duration or existing.duration_seconds,
                            status=ScanCandidateStatus.PENDING,
                        )
                    )
                    updated_count += 1
                elif existing.status == ScanCandidateStatus.MISSING:
                    if (
                        existing.quick_scanned_at is not None
                        or existing.long_scanned_at is not None
                    ):
                        restore_scanned_ids.append(existing.id)
                    else:
                        restore_ids.append(existing.id)
                    updated_count += 1

        batch_result = self._repo.apply_reconciliation_batch(
            upserts=upserts,
            restore_ids=restore_ids,
            restore_scanned_ids=restore_scanned_ids,
        )

        return CandidateIngestionResult(
            discovered_files=total_discovered,
            new_candidates=new_count,
            updated_candidates=updated_count,
            total_candidates=batch_result.total_candidates,
            failed_paths=tuple(failed_paths),
        )

    def verify_existing_candidates(
        self,
        cancel_event: threading.Event | None = None,
    ) -> CandidateVerificationResult:
        """Check on-disk availability of registered candidates without walking any folder."""
        if cancel_event is not None and cancel_event.is_set():
            raise CandidateReconcilerCancelledError(
                "Candidate verification cancelled."
            )

        all_candidates = self._repo.list_candidates()
        mark_missing_ids: list[int] = []
        restore_ids: list[int] = []
        restore_scanned_ids: list[int] = []

        for cand in all_candidates:
            if cancel_event is not None and cancel_event.is_set():
                raise CandidateReconcilerCancelledError(
                    "Candidate verification cancelled."
                )

            if cand.file_path.is_file():
                if cand.status == ScanCandidateStatus.MISSING:
                    if (
                        cand.quick_scanned_at is not None
                        or cand.long_scanned_at is not None
                    ):
                        restore_scanned_ids.append(cand.id)
                    else:
                        restore_ids.append(cand.id)
            else:
                if cand.status != ScanCandidateStatus.MISSING:
                    mark_missing_ids.append(cand.id)

        batch_result = self._repo.apply_reconciliation_batch(
            restore_ids=restore_ids,
            restore_scanned_ids=restore_scanned_ids,
            mark_missing_ids=mark_missing_ids,
        )

        return CandidateVerificationResult(
            checked_candidates=len(all_candidates),
            missing_candidates=batch_result.missing_marked,
            restored_candidates=len(restore_ids) + len(restore_scanned_ids),
            total_candidates=batch_result.total_candidates,
        )
