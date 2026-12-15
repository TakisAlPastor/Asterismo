"""Candidate Reconciler discovering and synchronizing audio files into CandidateRepository."""
from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
import threading
from typing import Callable, Sequence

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
    """Raised when candidate reconciliation is cancelled by user request."""


@dataclass(frozen=True, slots=True)
class CandidateReconciliationResult:
    """Summary metrics of candidate audio reconciliation."""

    discovered_files: int
    new_candidates: int
    updated_candidates: int
    missing_candidates: int
    total_candidates: int
    pruned_candidates: int = 0


class CandidateReconciler:
    """Discovers audio files from input directory and synchronizes records in SQLite."""

    def __init__(
        self,
        candidate_repo: CandidateRepository,
        splitter: AudioSplitterService | None = None,
        supported_extensions: tuple[str, ...] = AUDIO_EXTENSIONS_SUPPORTED,
    ) -> None:
        self._repo = candidate_repo
        self._splitter = splitter
        self._extensions = tuple(ext.lower() for ext in supported_extensions)

    def reconcile_directory(
        self,
        input_dir: Path,
        probe_durations: bool = True,
        prune_missing: bool = False,
        cancel_event: threading.Event | None = None,
        progress_callback: Callable[[int, int, str], None] | None = None,
    ) -> CandidateReconciliationResult:
        """Scan input_dir recursively, register candidates, and mark or prune removed files."""
        if not input_dir.is_dir():
            raise CandidateReconcilerError(
                f"Input audio directory not found: {input_dir}")

        resolved_root = input_dir.resolve()
        discovered: list[Path] = []
        for path in resolved_root.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in self._extensions:
                continue
            rel_parent_parts = path.relative_to(resolved_root).parts[:-1]
            if any(part.startswith(".") for part in rel_parent_parts):
                continue
            discovered.append(path.resolve())

        discovered.sort()
        total_discovered = len(discovered)

        # Single-query preload of all existing candidates
        all_candidates = self._repo.list_candidates()
        existing_by_path: dict[Path, ScanCandidateRecord] = {
            cand.file_path.resolve(): cand for cand in all_candidates
        }

        if cancel_event is not None and cancel_event.is_set():
            raise CandidateReconcilerCancelledError(
                "Candidate reconciliation cancelled.")

        probed_durations: dict[Path, float | None] = {}
        if probe_durations and self._splitter is not None:
            files_to_probe = [
                file_path
                for file_path in discovered
                if (
                    existing_by_path.get(file_path) is None
                    or existing_by_path[file_path].duration_seconds is None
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
                        "Candidate reconciliation cancelled."
                    ) from exc

        new_count = 0
        updated_count = 0
        upserts: list[CandidateUpsertSpec] = []
        restore_ids: list[int] = []

        for idx, file_path in enumerate(discovered):
            if cancel_event is not None and cancel_event.is_set():
                raise CandidateReconcilerCancelledError(
                    "Candidate reconciliation cancelled.")

            if progress_callback is not None:
                progress_callback(idx + 1, total_discovered, file_path.name)

            try:
                rel_path = file_path.relative_to(resolved_root).as_posix()
            except ValueError:
                rel_path = file_path.name

            curr_size = file_path.stat().st_size
            existing = existing_by_path.get(file_path)

            duration: float | None = (
                existing.duration_seconds if existing is not None else None
            )
            if duration is None and file_path in probed_durations:
                duration = probed_durations[file_path]

            if existing is None:
                upserts.append(
                    CandidateUpsertSpec(
                        file_path=file_path,
                        file_name=file_path.name,
                        relative_path=rel_path,
                        file_size_bytes=curr_size,
                        duration_seconds=duration,
                        status=ScanCandidateStatus.PENDING,
                    )
                )
                new_count += 1
            else:
                if existing.file_size_bytes != curr_size or (
                    existing.duration_seconds is None and duration is not None
                ):
                    upserts.append(
                        CandidateUpsertSpec(
                            file_path=file_path,
                            file_name=file_path.name,
                            relative_path=rel_path,
                            file_size_bytes=curr_size,
                            duration_seconds=duration or existing.duration_seconds,
                            status=ScanCandidateStatus.PENDING,
                        )
                    )
                    updated_count += 1
                elif existing.status == ScanCandidateStatus.MISSING:
                    restore_ids.append(existing.id)
                    updated_count += 1

        # Identify candidates under input_dir that no longer exist on disk in O(N)
        discovered_set = set(discovered)
        delete_ids: list[int] = []
        mark_missing_ids: list[int] = []

        for cand in all_candidates:
            resolved_cand = cand.file_path.resolve()
            try:
                resolved_cand.relative_to(resolved_root)
            except ValueError:
                # Not under this input_dir, leave untouched
                continue

            if resolved_cand not in discovered_set and not cand.file_path.is_file():
                if prune_missing:
                    delete_ids.append(cand.id)
                elif cand.status != ScanCandidateStatus.MISSING:
                    mark_missing_ids.append(cand.id)

        batch_result = self._repo.apply_reconciliation_batch(
            upserts=upserts,
            restore_ids=restore_ids,
            mark_missing_ids=mark_missing_ids,
            delete_ids=delete_ids,
        )

        return CandidateReconciliationResult(
            discovered_files=total_discovered,
            new_candidates=new_count,
            updated_candidates=updated_count,
            missing_candidates=batch_result.missing_marked,
            total_candidates=batch_result.total_candidates,
            pruned_candidates=batch_result.pruned,
        )
