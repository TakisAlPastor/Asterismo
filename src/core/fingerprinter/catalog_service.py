"""Catalog Service managing .pklz library reconciliation, inspection, and track introspection."""
from __future__ import annotations

from dataclasses import dataclass
import inspect
import logging
import os
from pathlib import Path
import re
import threading
from typing import Any, Callable, Sequence

from src.core.config.constants import BUFFER_CHUNK_SIZE_BYTES, PKLZ_EXTENSION
from src.core.config.models import (
    LibrarySourceRecord,
    LibrarySourceType,
    LibrarySyncResult,
    PklzCatalogEntry,
)
from src.core.database.catalog_repository import CatalogRepository
from src.core.fingerprinter.builder import (
    FingerprintBuilderCancelledError,
    FingerprintBuilderError,
    FingerprintBuilderService,
    PklzInspectionStats,
    ensure_audfprint_importable,
)
from src.core.fingerprinter.memory_coordinator import (
    HeavyLoadCancelledError,
    PklzMemoryCoordinator,
    get_default_pklz_memory_coordinator,
)
from src.core.process.binary_locator import BinaryLocator
from src.core.process.runner import SilentProcessRunner

logger = logging.getLogger(__name__)

# Matches <prefix>-<batch>.pklz, <prefix>_<batch>.pklz, <prefix>.part<batch>.pklz, and collision duplicates (<prefix>-1_2.pklz)
_BATCH_INDEX_REGEX = re.compile(
    r"(?:[-_.]part[-_.]?|[-_])(\d+)(?:_\d+)?\.pklz$", re.IGNORECASE
)


class CatalogServiceError(Exception):
    """Base exception for CatalogService failures."""


class CatalogServiceCancelledError(CatalogServiceError):
    """Raised when reconciliation is cancelled by user request."""


@dataclass(frozen=True, slots=True)
class ReconciliationResult:
    """Summary metrics of a directory reconciliation run."""

    discovered_files: int
    new_or_updated: int
    pruned_entries: int
    failed_files: tuple[Path, ...]
    total_tracks: int
    total_hashes: int
    total_size_bytes: int


def extract_prefix_and_batch(file_path: Path, root_dir: Path | None = None) -> tuple[str, int]:
    """Derive prefix label and batch index from file path and optional root directory."""
    name = file_path.name
    match = _BATCH_INDEX_REGEX.search(name)
    if match:
        batch_idx = int(match.group(1))
        prefix = name[: match.start()]
    else:
        batch_idx = 1
        prefix = file_path.stem

    if root_dir is not None:
        try:
            rel_parent = file_path.parent.relative_to(root_dir)
            if str(rel_parent) != ".":
                prefix = f"{rel_parent.as_posix()}/{prefix}"
        except ValueError:
            pass

    return prefix, batch_idx


def call_with_optional_cancel_event(
    func: Callable[..., Any],
    *args: Any,
    cancel_event: threading.Event | None = None,
    **kwargs: Any,
) -> Any:
    """Invoke ``func``, forwarding ``cancel_event`` only when non-None and accepted by signature."""
    if cancel_event is None:
        return func(*args, **kwargs)

    side_effect = getattr(func, "side_effect", None)
    if (
        callable(side_effect)
        and not (isinstance(side_effect, type) and issubclass(side_effect, BaseException))
    ):
        target = side_effect
    else:
        target = func

    accepts_cancel = False
    try:
        sig = inspect.signature(target)
        accepts_cancel = "cancel_event" in sig.parameters or any(
            param.kind == inspect.Parameter.VAR_KEYWORD
            for param in sig.parameters.values()
        )
    except (TypeError, ValueError):
        accepts_cancel = False

    if accepts_cancel:
        return func(*args, cancel_event=cancel_event, **kwargs)
    return func(*args, **kwargs)


class CatalogService:
    """Domain service orchestrating .pklz reference database discovery, inspection, and catalog synchronization."""

    def __init__(
        self,
        catalog_repo: CatalogRepository,
        builder: FingerprintBuilderService | None = None,
        runner: SilentProcessRunner | None = None,
        locator: BinaryLocator | None = None,
        memory_coordinator: PklzMemoryCoordinator | None = None,
    ) -> None:
        self._repo = catalog_repo
        self._mutation_lock = threading.Lock()
        if builder is not None:
            self._builder = builder
            builder_coord = getattr(builder, "memory_coordinator", None)
            self._memory_coordinator = (
                memory_coordinator
                or (
                    builder_coord
                    if isinstance(builder_coord, PklzMemoryCoordinator)
                    else None
                )
                or get_default_pklz_memory_coordinator()
            )
        else:
            self._memory_coordinator = (
                memory_coordinator or get_default_pklz_memory_coordinator()
            )
            effective_runner = runner or SilentProcessRunner()
            effective_locator = locator or BinaryLocator()
            self._builder = FingerprintBuilderService(
                runner=effective_runner,
                locator=effective_locator,
                catalog_repo=catalog_repo,
                memory_coordinator=self._memory_coordinator,
            )

    @property
    def memory_coordinator(self) -> PklzMemoryCoordinator:
        """Shared coordinator serializing heavy full-table .pklz fallback loads."""
        return self._memory_coordinator

    # ------------------- Concurrency Mutation Gate -------------------

    def try_acquire_mutation(self) -> bool:
        """Attempt to acquire the non-blocking cross-view catalog mutation gate."""
        return self._mutation_lock.acquire(blocking=False)

    def release_mutation(self) -> None:
        """Release the cross-view catalog mutation gate."""
        if self._mutation_lock.locked():
            self._mutation_lock.release()

    # ------------------- Multi-Source Library Management -------------------

    def ensure_builtin_source(self, db_dir: Path) -> LibrarySourceRecord:
        """Idempotently register or promote db_dir as the sole built-in folder source."""
        return self._repo.set_builtin_source(db_dir)

    def list_sources(
        self, source_type: LibrarySourceType | None = None
    ) -> list[LibrarySourceRecord]:
        """Return registered library sources ordered with built-in first."""
        return self._repo.list_sources(source_type=source_type)

    def probe_availability(self) -> dict[Path, bool]:
        """Probe on-disk availability for every catalog entry (call off the UI thread)."""
        entries = self._repo.list_entries()
        return {entry.file_path.resolve(): entry.file_path.is_file() for entry in entries}

    def add_pklz_files(
        self,
        paths: Sequence[Path],
        force_reindex: bool = False,
        cancel_event: threading.Event | None = None,
        progress_callback: Callable[[int, int, str], None] | None = None,
        on_entry_indexed: Callable[[PklzCatalogEntry], None] | None = None,
    ) -> LibrarySyncResult:
        """Link and index standalone .pklz files in place without copying data."""
        if cancel_event is not None and cancel_event.is_set():
            raise CatalogServiceCancelledError("Catalog linking cancelled by user.")

        folder_sources = self._repo.list_sources(source_type=LibrarySourceType.FOLDER)
        seen: set[Path] = set()
        unique_paths: list[Path] = []
        for raw in paths:
            p = Path(raw)
            key = p.resolve() if p.exists() else p
            if key not in seen:
                seen.add(key)
                unique_paths.append(p)

        total_files = len(unique_paths)
        new_or_updated = 0
        skipped_unchanged = 0
        failed_files: list[Path] = []
        added_paths: list[Path] = []

        for idx, raw_path in enumerate(unique_paths):
            if cancel_event is not None and cancel_event.is_set():
                raise CatalogServiceCancelledError("Catalog linking cancelled by user.")

            if progress_callback is not None:
                progress_callback(idx + 1, total_files, raw_path.name)

            if (
                not raw_path.is_file()
                or raw_path.suffix.lower() != PKLZ_EXTENSION.lower()
                or raw_path.name.lower().endswith(".tmp")
            ):
                failed_files.append(raw_path)
                continue

            resolved_file = raw_path.resolve()
            enclosing_folder = self._find_enclosing_folder(resolved_file, folder_sources)

            try:
                entry = self._index_single_pklz(
                    resolved_file,
                    root_dir=enclosing_folder,
                    force_reindex=force_reindex,
                    cancel_event=cancel_event,
                )
                if enclosing_folder is None:
                    self._repo.upsert_source(
                        resolved_file, LibrarySourceType.FILE, is_builtin=False
                    )
                added_paths.append(resolved_file)
                if entry is not None:
                    new_or_updated += 1
                    if on_entry_indexed is not None:
                        on_entry_indexed(entry)
                else:
                    skipped_unchanged += 1
            except FingerprintBuilderCancelledError as exc:
                raise CatalogServiceCancelledError(str(exc)) from exc
            except (FingerprintBuilderError, OSError) as exc:
                logger.warning(
                    "Failed to inspect %s during add_pklz_files: %s",
                    raw_path.name,
                    exc,
                )
                failed_files.append(resolved_file)

        return self._build_sync_result(
            discovered_files=total_files - len(failed_files),
            new_or_updated=new_or_updated,
            skipped_unchanged=skipped_unchanged,
            failed_files=failed_files,
            added_paths=added_paths,
        )

    def link_folder(
        self,
        folder: Path,
        force_reindex: bool = False,
        cancel_event: threading.Event | None = None,
        progress_callback: Callable[[int, int, str], None] | None = None,
        on_entry_indexed: Callable[[PklzCatalogEntry], None] | None = None,
    ) -> LibrarySyncResult:
        """Register an external folder as a linked library source and index its .pklz files."""
        if not folder.is_dir():
            raise CatalogServiceError(f"Directory not found: {folder}")

        resolved_folder = folder.resolve()
        existing_source = self._repo.get_source_by_path(resolved_folder)
        if existing_source is None or not existing_source.is_builtin:
            self._repo.upsert_source(
                resolved_folder, LibrarySourceType.FOLDER, is_builtin=False
            )

        discovered, walk_failed = self._scan_folder(
            resolved_folder, cancel_event=cancel_event
        )
        total_files = len(discovered)
        new_or_updated = 0
        skipped_unchanged = 0
        failed_files: list[Path] = list(walk_failed)
        added_paths: list[Path] = []

        for idx, resolved_file in enumerate(discovered):
            if cancel_event is not None and cancel_event.is_set():
                raise CatalogServiceCancelledError("Catalog folder link cancelled by user.")

            if progress_callback is not None:
                progress_callback(idx + 1, total_files, resolved_file.name)

            try:
                entry = self._index_single_pklz(
                    resolved_file,
                    root_dir=resolved_folder,
                    force_reindex=force_reindex,
                    cancel_event=cancel_event,
                )
                added_paths.append(resolved_file)
                if entry is not None:
                    new_or_updated += 1
                    if on_entry_indexed is not None:
                        on_entry_indexed(entry)
                else:
                    skipped_unchanged += 1
            except FingerprintBuilderCancelledError as exc:
                raise CatalogServiceCancelledError(str(exc)) from exc
            except (FingerprintBuilderError, OSError) as exc:
                logger.warning(
                    "Failed to inspect %s during link_folder: %s",
                    resolved_file.name,
                    exc,
                )
                failed_files.append(resolved_file)

        return self._build_sync_result(
            discovered_files=total_files,
            new_or_updated=new_or_updated,
            skipped_unchanged=skipped_unchanged,
            failed_files=failed_files,
            added_paths=added_paths,
        )

    def unlink_source(
        self,
        source_path: Path,
        remove_entries: bool = True,
    ) -> int:
        """Unlink a non-built-in source and optionally remove its uncovered catalog rows without touching disk."""
        resolved_source = source_path.resolve()
        source = self._repo.get_source_by_path(resolved_source)
        if source is None:
            return 0
        if source.is_builtin:
            raise CatalogServiceError(
                f"Cannot unlink the built-in library source: {resolved_source}"
            )

        self._repo.delete_source_by_path(resolved_source)
        if not remove_entries:
            return 0

        remaining_sources = self._repo.list_sources()
        to_delete: list[Path] = []
        for entry in self._repo.list_entries():
            entry_resolved = entry.file_path.resolve()
            if not self._is_covered_by_source(entry_resolved, source):
                continue
            if any(
                self._is_covered_by_source(entry_resolved, other)
                for other in remaining_sources
            ):
                continue
            to_delete.append(entry_resolved)

        if to_delete:
            return self._repo.delete_by_paths(to_delete)
        return 0

    def sync_all_sources(
        self,
        builtin_db_dir: Path,
        force_reindex: bool = False,
        cancel_event: threading.Event | None = None,
        progress_callback: Callable[[int, int, str], None] | None = None,
        on_entry_indexed: Callable[[PklzCatalogEntry], None] | None = None,
    ) -> LibrarySyncResult:
        """Synchronize all registered library sources while preserving offline entries."""
        if cancel_event is not None and cancel_event.is_set():
            raise CatalogServiceCancelledError("Catalog sync cancelled by user.")

        self.ensure_builtin_source(builtin_db_dir)
        sources = self._repo.list_sources()
        folder_sources = [
            src for src in sources if src.source_type == LibrarySourceType.FOLDER
        ]

        # Map resolved .pklz file -> root_dir (deepest folder source wins)
        discovered_map: dict[Path, Path | None] = {}
        failed_files: list[Path] = []

        for src in sources:
            if cancel_event is not None and cancel_event.is_set():
                raise CatalogServiceCancelledError("Catalog sync cancelled by user.")

            if src.source_type == LibrarySourceType.FOLDER:
                if not src.source_path.is_dir():
                    # Offline folder source: keep existing catalog rows intact.
                    continue
                files, walk_failed = self._scan_folder(
                    src.source_path, cancel_event=cancel_event
                )
                failed_files.extend(walk_failed)
                for file_path in files:
                    prev_root = discovered_map.get(file_path)
                    if prev_root is None or len(src.source_path.parts) > len(prev_root.parts):
                        discovered_map[file_path] = src.source_path
            else:
                if not src.source_path.is_file():
                    continue
                resolved_file = src.source_path.resolve()
                if resolved_file not in discovered_map:
                    enclosing = self._find_enclosing_folder(resolved_file, folder_sources)
                    discovered_map[resolved_file] = enclosing

        sorted_items = sorted(discovered_map.items(), key=lambda item: str(item[0]))
        total_files = len(sorted_items)
        new_or_updated = 0
        skipped_unchanged = 0
        added_paths: list[Path] = []

        for idx, (resolved_file, root_dir) in enumerate(sorted_items):
            if cancel_event is not None and cancel_event.is_set():
                raise CatalogServiceCancelledError("Catalog sync cancelled by user.")

            if progress_callback is not None:
                progress_callback(idx + 1, total_files, resolved_file.name)

            try:
                entry = self._index_single_pklz(
                    resolved_file,
                    root_dir=root_dir,
                    force_reindex=force_reindex,
                    cancel_event=cancel_event,
                )
                if entry is not None:
                    new_or_updated += 1
                    added_paths.append(resolved_file)
                    if on_entry_indexed is not None:
                        on_entry_indexed(entry)
                else:
                    skipped_unchanged += 1
            except FingerprintBuilderCancelledError as exc:
                raise CatalogServiceCancelledError(str(exc)) from exc
            except (FingerprintBuilderError, OSError) as exc:
                logger.warning(
                    "Failed to inspect %s during sync_all_sources: %s",
                    resolved_file.name,
                    exc,
                )
                failed_files.append(resolved_file)

        return self._build_sync_result(
            discovered_files=total_files,
            new_or_updated=new_or_updated,
            skipped_unchanged=skipped_unchanged,
            failed_files=failed_files,
            added_paths=added_paths,
        )

    def remove_entry(self, file_path: Path) -> bool:
        """Remove one pklz_catalog row and any matching standalone file source without touching disk."""
        resolved_path = file_path.resolve()
        removed = self._repo.delete_by_path(resolved_path)
        source = self._repo.get_source_by_path(resolved_path)
        if source is not None and source.source_type == LibrarySourceType.FILE:
            self._repo.delete_source_by_path(resolved_path)
        return removed

    def copy_to_library(
        self,
        file_path: Path,
        builtin_db_dir: Path,
        cancel_event: threading.Event | None = None,
    ) -> PklzCatalogEntry:
        """Atomically copy an external .pklz archive into builtin_db_dir without deleting the original."""
        if cancel_event is not None and cancel_event.is_set():
            raise CatalogServiceCancelledError("Copy to built-in library cancelled.")

        if not file_path.is_file() or file_path.suffix.lower() != PKLZ_EXTENSION.lower():
            raise CatalogServiceError(f"Source .pklz file not found: {file_path}")

        resolved_source = file_path.resolve()
        resolved_builtin = builtin_db_dir.resolve()
        if resolved_source.is_relative_to(resolved_builtin):
            raise CatalogServiceError(
                f"Archive is already inside the built-in library: {resolved_source}"
            )

        resolved_builtin.mkdir(parents=True, exist_ok=True)
        self.ensure_builtin_source(resolved_builtin)

        dest_path = self._resolve_non_colliding_path(resolved_builtin, resolved_source.name)
        tmp_path = dest_path.with_name(f"{dest_path.name}.tmp")

        # Stream copy outside any SQLite transaction/lock so DB stays responsive
        try:
            with resolved_source.open("rb") as src_fh, tmp_path.open("wb") as dst_fh:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise CatalogServiceCancelledError(
                            "Copy to built-in library cancelled."
                        )
                    chunk = src_fh.read(BUFFER_CHUNK_SIZE_BYTES)
                    if not chunk:
                        break
                    dst_fh.write(chunk)
                dst_fh.flush()
                os.fsync(dst_fh.fileno())

            if cancel_event is not None and cancel_event.is_set():
                raise CatalogServiceCancelledError("Copy to built-in library cancelled.")

            os.replace(tmp_path, dest_path)
        except CatalogServiceCancelledError:
            tmp_path.unlink(missing_ok=True)
            raise
        except OSError as exc:
            tmp_path.unlink(missing_ok=True)
            raise CatalogServiceError(
                f"Failed to copy {resolved_source.name} to built-in library: {exc}"
            ) from exc

        try:
            stats = call_with_optional_cancel_event(
                self._builder.inspect_pklz,
                dest_path,
                compute_sha256=True,
                cancel_event=cancel_event,
            )
        except FingerprintBuilderCancelledError as exc:
            dest_path.unlink(missing_ok=True)
            raise CatalogServiceCancelledError(str(exc)) from exc
        except (FingerprintBuilderError, OSError) as exc:
            dest_path.unlink(missing_ok=True)
            raise CatalogServiceError(
                f"Copied archive failed inspection: {exc}"
            ) from exc

        prefix, batch_idx = extract_prefix_and_batch(dest_path, resolved_builtin)
        existing_source = self._repo.get_source_by_path(resolved_source)
        replace_standalone = (
            resolved_source
            if existing_source is not None
            and existing_source.source_type == LibrarySourceType.FILE
            else None
        )

        return self._repo.commit_library_copy(
            file_path=stats.file_path,
            prefix_label=prefix,
            batch_index=batch_idx,
            track_count=stats.track_count,
            total_hashes=stats.total_hashes,
            file_size_bytes=stats.file_size_bytes,
            sha256_hash=stats.sha256_hash,
            track_names=stats.track_names,
            replace_standalone_source_path=replace_standalone,
        )

    def reconcile_directory(
        self,
        root_dir: Path,
        prune_missing: bool = True,
        force_reindex: bool = False,
        cancel_event: threading.Event | None = None,
        progress_callback: Callable[[int, int, str], None] | None = None,
        on_entry_indexed: Callable[[PklzCatalogEntry], None] | None = None,
    ) -> ReconciliationResult:
        """Scan root_dir recursively for .pklz databases, extract metadata, and synchronize the catalog."""
        if not root_dir.is_dir():
            raise CatalogServiceError(f"Directory not found: {root_dir}")

        resolved_root = root_dir.resolve()
        discovered, walk_failed = self._scan_folder(
            resolved_root, cancel_event=cancel_event
        )
        total_files = len(discovered)

        new_or_updated = 0
        failed_files: list[Path] = list(walk_failed)

        for idx, resolved_file in enumerate(discovered):
            if cancel_event is not None and cancel_event.is_set():
                raise CatalogServiceCancelledError(
                    "Catalog reconciliation cancelled by user.")

            if progress_callback is not None:
                progress_callback(idx + 1, total_files, resolved_file.name)

            try:
                entry = self._index_single_pklz(
                    resolved_file,
                    root_dir=resolved_root,
                    force_reindex=force_reindex,
                    cancel_event=cancel_event,
                )
                if entry is not None:
                    new_or_updated += 1
                    if on_entry_indexed is not None:
                        on_entry_indexed(entry)
            except FingerprintBuilderCancelledError as exc:
                raise CatalogServiceCancelledError(str(exc)) from exc
            except (FingerprintBuilderError, OSError) as exc:
                logger.warning(
                    "Failed to inspect %s during reconciliation: %s",
                    resolved_file.name,
                    exc,
                )
                failed_files.append(resolved_file)

        pruned_count = 0
        if prune_missing:
            pruned_count = self.prune_nonexistent(
                root_dir=resolved_root,
                global_prune=True,
            )

        summary = self.get_catalog_summary()
        return ReconciliationResult(
            discovered_files=total_files,
            new_or_updated=new_or_updated,
            pruned_entries=pruned_count,
            failed_files=tuple(failed_files),
            total_tracks=summary["total_tracks"],
            total_hashes=summary["total_hashes"],
            total_size_bytes=summary["total_size_bytes"],
        )

    def inspect_database(
        self,
        file_path: Path,
        compute_sha256: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> PklzInspectionStats:
        """Inspect a single .pklz database directly from disk."""
        try:
            return call_with_optional_cancel_event(
                self._builder.inspect_pklz,
                file_path,
                compute_sha256=compute_sha256,
                cancel_event=cancel_event,
            )
        except FingerprintBuilderCancelledError as exc:
            raise CatalogServiceCancelledError(str(exc)) from exc
        except FingerprintBuilderError as exc:
            raise CatalogServiceError(
                f"Inspection failed for {file_path.name}: {exc}") from exc

    def get_cached_database_track_names(
        self,
        file_path: Path,
        allow_offline: bool = False,
        skip_disk_check: bool = False,
    ) -> list[str] | None:
        """Return cached track names from SQLite, optionally avoiding disk syscalls for offline entries."""
        if skip_disk_check:
            cached = self._repo.get_track_cache(file_path, resolve_path=False)
            return cached[1] if cached is not None else None

        resolved_path = file_path.resolve()
        if not resolved_path.is_file():
            if not allow_offline:
                return None
            cached = self._repo.get_track_cache(resolved_path, resolve_path=False)
            return cached[1] if cached is not None else None
        cached = self._repo.get_track_cache(resolved_path, resolve_path=False)
        if cached is None:
            return None
        cached_size, cached_names = cached
        try:
            current_size = resolved_path.stat().st_size
        except OSError:
            return None
        if current_size != cached_size:
            return None
        return cached_names

    def get_database_track_names(
        self,
        file_path: Path,
        cancel_event: threading.Event | None = None,
    ) -> list[str]:
        """Load and extract track title strings from SQLite cache or a target .pklz archive."""
        if cancel_event is not None and cancel_event.is_set():
            raise CatalogServiceCancelledError("Track inspection cancelled by user.")

        resolved_path = file_path.resolve()
        if not resolved_path.is_file():
            raise CatalogServiceError(
                f"Database file not found: {resolved_path}")

        cached = self.get_cached_database_track_names(resolved_path)
        if cached is not None:
            return cached

        ensure_audfprint_importable()
        import hash_table  # type: ignore[import-not-found]

        names: list[str] | None = None
        if resolved_path.suffix.lower() != ".mat":
            try:
                meta = hash_table.load_pkl_metadata(str(resolved_path))
                names = [str(n) for n in getattr(meta, "names", []) if n is not None]
            except hash_table._MetadataFallbackRequired as exc:
                logger.debug(
                    "Falling back to coordinated full load for track names in %s: %s",
                    file_path.name,
                    exc,
                )
            except Exception as exc:
                raise CatalogServiceError(
                    f"Failed to read track names from {file_path.name}: {exc}"
                ) from exc

        if names is None:
            try:
                with self._memory_coordinator.acquire_heavy_load(
                    cancel_event=cancel_event,
                    owner="catalog.get_database_track_names_fallback",
                ):
                    ht = None
                    try:
                        ht = hash_table.HashTable(str(resolved_path))
                        names = [
                            str(n) for n in getattr(ht, "names", []) if n is not None
                        ]
                    except Exception as exc:
                        raise CatalogServiceError(
                            f"Failed to read track names from {file_path.name}: {exc}"
                        ) from exc
                    finally:
                        del ht
            except HeavyLoadCancelledError as exc:
                raise CatalogServiceCancelledError(str(exc)) from exc

        # Backfill SQLite track cache when the archive is registered in pklz_catalog
        entry = self._repo.get_by_path(resolved_path)
        if entry is not None:
            self._repo.upsert_track_cache(entry.id, names)
        return names

    def list_catalog(self, prefix_label: str | None = None) -> list[PklzCatalogEntry]:
        """Fetch indexed catalog entries from SQLite."""
        return self._repo.list_entries(prefix_label=prefix_label)

    def get_catalog_summary(self) -> dict[str, int]:
        """Return aggregate track, hash, and size counts across all indexed databases."""
        entries = self._repo.list_entries()
        return {
            "total_databases": len(entries),
            "total_tracks": sum(e.track_count for e in entries),
            "total_hashes": sum(e.total_hashes for e in entries),
            "total_size_bytes": sum(e.file_size_bytes for e in entries),
        }

    def prune_nonexistent(
        self,
        root_dir: Path | None = None,
        global_prune: bool = True,
    ) -> int:
        """Prune database entries whose physical files no longer exist on disk."""
        all_entries = self._repo.list_entries()
        resolved_root = root_dir.resolve() if root_dir is not None else None
        to_prune: list[Path] = []

        for entry in all_entries:
            if not global_prune and resolved_root is not None:
                try:
                    entry.file_path.relative_to(resolved_root)
                except ValueError:
                    continue

            if not entry.file_path.is_file():
                to_prune.append(entry.file_path)

        if to_prune:
            return self._repo.delete_by_paths(to_prune)
        return 0

    def delete_entry_by_path(self, file_path: Path) -> bool:
        """Delete a single catalog record by its file path."""
        return self._repo.delete_by_path(file_path)

    # ------------------- Internal Helpers -------------------

    def _scan_folder(
        self,
        root_dir: Path,
        cancel_event: threading.Event | None = None,
    ) -> tuple[list[Path], list[Path]]:
        """Walk root_dir with os.walk(followlinks=False), pruning dot-prefixed directories."""
        resolved_root = root_dir.resolve()
        discovered: list[Path] = []
        failed: list[Path] = []

        def _on_walk_error(err: OSError) -> None:
            if err.filename:
                failed.append(Path(err.filename))
            logger.warning("Skipping unreadable directory during catalog scan: %s", err)

        for dirpath, dirnames, filenames in os.walk(
            resolved_root, followlinks=False, onerror=_on_walk_error
        ):
            if cancel_event is not None and cancel_event.is_set():
                raise CatalogServiceCancelledError("Catalog scan cancelled by user.")

            # Prune hidden and staging subdirectories in place before descent.
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            dirnames.sort()

            for filename in sorted(filenames):
                lower_name = filename.lower()
                if (
                    lower_name.endswith(PKLZ_EXTENSION.lower())
                    and not lower_name.endswith(".tmp")
                ):
                    file_path = (Path(dirpath) / filename).resolve()
                    if file_path.is_file():
                        discovered.append(file_path)

        discovered.sort()
        return discovered, failed

    def _index_single_pklz(
        self,
        resolved_file: Path,
        root_dir: Path | None,
        force_reindex: bool = False,
        cancel_event: threading.Event | None = None,
    ) -> PklzCatalogEntry | None:
        """Inspect and upsert a single .pklz file. Returns the persisted entry, or None if skipped."""
        curr_size = resolved_file.stat().st_size
        existing = self._repo.get_by_path(resolved_file)

        # Fast path: skip re-reading pickle when already indexed with identical byte size
        if not force_reindex and existing is not None and existing.file_size_bytes == curr_size:
            return None

        stats = call_with_optional_cancel_event(
            self._builder.inspect_pklz,
            resolved_file,
            compute_sha256=True,
            cancel_event=cancel_event,
        )
        prefix, batch_idx = extract_prefix_and_batch(resolved_file, root_dir)

        entry = self._repo.upsert_entry(
            file_path=stats.file_path,
            prefix_label=prefix,
            batch_index=batch_idx,
            track_count=stats.track_count,
            total_hashes=stats.total_hashes,
            file_size_bytes=stats.file_size_bytes,
            sha256_hash=stats.sha256_hash,
        )
        if stats.track_names:
            self._repo.upsert_track_cache(entry.id, stats.track_names)
        return entry

    def _build_sync_result(
        self,
        *,
        discovered_files: int,
        new_or_updated: int,
        skipped_unchanged: int,
        failed_files: Sequence[Path],
        added_paths: Sequence[Path],
    ) -> LibrarySyncResult:
        availability_map = self.probe_availability()
        offline_entries = sum(1 for avail in availability_map.values() if not avail)
        summary = self.get_catalog_summary()
        return LibrarySyncResult(
            discovered_files=discovered_files,
            new_or_updated=new_or_updated,
            skipped_unchanged=skipped_unchanged,
            offline_entries=offline_entries,
            failed_files=tuple(failed_files),
            added_paths=tuple(added_paths),
            availability_map=availability_map,
            total_tracks=summary["total_tracks"],
            total_hashes=summary["total_hashes"],
            total_size_bytes=summary["total_size_bytes"],
        )

    @staticmethod
    def _find_enclosing_folder(
        file_path: Path, folder_sources: Sequence[LibrarySourceRecord]
    ) -> Path | None:
        resolved = file_path.resolve()
        matches = [
            src.source_path.resolve()
            for src in folder_sources
            if resolved.is_relative_to(src.source_path.resolve())
        ]
        if not matches:
            return None
        return max(matches, key=lambda p: len(p.parts))

    @staticmethod
    def _is_covered_by_source(
        resolved_file: Path, source: LibrarySourceRecord
    ) -> bool:
        resolved_source = source.source_path.resolve()
        if source.source_type == LibrarySourceType.FILE:
            return resolved_file == resolved_source
        return resolved_file.is_relative_to(resolved_source)

    @staticmethod
    def _resolve_non_colliding_path(target_dir: Path, filename: str) -> Path:
        """Return a non-colliding destination path inside target_dir (e.g. pack-1_2.pklz)."""
        candidate = target_dir / filename
        if not candidate.exists():
            return candidate
        stem = candidate.stem
        suffix = candidate.suffix
        counter = 2
        while True:
            numbered = target_dir / f"{stem}_{counter}{suffix}"
            if not numbered.exists():
                return numbered
            counter += 1
