"""Background QObject workers for non-blocking catalog sync, copy, and track inspection."""
from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum
import logging
from pathlib import Path
import threading
from PySide6.QtCore import QObject, Signal, Slot

from src.core.config.models import LibrarySyncResult, PklzCatalogEntry
from src.core.fingerprinter.catalog_service import (
    CatalogService,
    CatalogServiceCancelledError,
    CatalogServiceError,
    call_with_optional_cancel_event,
)
from src.ui import strings as ui_strings

logger = logging.getLogger(__name__)


class CatalogSyncMode(StrEnum):
    """Supported execution modes for CatalogSyncWorker."""

    SYNC_ALL = "sync_all"
    ADD_FILES = "add_files"
    LINK_FOLDER = "link_folder"
    PROBE_AVAILABILITY = "probe_availability"


class CatalogSyncWorker(QObject):
    """QThread worker executing multi-source CatalogService sync and availability probing."""

    progress_updated = Signal(int, int, str)
    status_changed = Signal(str)
    entry_indexed = Signal(object)  # PklzCatalogEntry
    sync_completed = Signal(object)  # LibrarySyncResult
    availability_probed = Signal(object)  # dict[Path, bool]
    error_occurred = Signal(str)
    finished = Signal()

    def __init__(
        self,
        catalog_service: CatalogService,
        mode: CatalogSyncMode | str,
        builtin_db_dir: Path | None = None,
        paths: Sequence[Path] = (),
        folder: Path | None = None,
        force_reindex: bool = False,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = catalog_service
        self._mode = mode
        self._builtin_db_dir = Path(builtin_db_dir) if builtin_db_dir is not None else None
        self._paths = tuple(Path(p) for p in paths)
        self._folder = Path(folder) if folder is not None else None
        self._force_reindex = force_reindex
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        """Signal the worker to halt gracefully."""
        self._cancel_event.set()

    @Slot()
    def run(self) -> None:
        """Execute the configured catalog operation on the dedicated background thread."""
        acquired_gate = False
        try:
            if self._cancel_event.is_set():
                return

            mode = CatalogSyncMode(self._mode)

            if mode == CatalogSyncMode.PROBE_AVAILABILITY:
                availability = self._service.probe_availability()
                if not self._cancel_event.is_set():
                    self.availability_probed.emit(availability)
                return

            if not self._service.try_acquire_mutation():
                if not self._cancel_event.is_set():
                    self.error_occurred.emit(ui_strings.CATALOG_MUTATION_BUSY)
                return
            acquired_gate = True

            result: LibrarySyncResult
            if mode == CatalogSyncMode.SYNC_ALL:
                if self._builtin_db_dir is None:
                    raise CatalogServiceError("Built-in library directory is required for sync_all.")
                self.status_changed.emit(ui_strings.CATALOG_SYNCING_ALL)
                result = self._service.sync_all_sources(
                    builtin_db_dir=self._builtin_db_dir,
                    force_reindex=self._force_reindex,
                    cancel_event=self._cancel_event,
                    progress_callback=self.progress_updated.emit,
                    on_entry_indexed=self.entry_indexed.emit,
                )
            elif mode == CatalogSyncMode.ADD_FILES:
                self.status_changed.emit(ui_strings.CATALOG_ADDING_FILES)
                result = self._service.add_pklz_files(
                    paths=self._paths,
                    force_reindex=self._force_reindex,
                    cancel_event=self._cancel_event,
                    progress_callback=self.progress_updated.emit,
                    on_entry_indexed=self.entry_indexed.emit,
                )
            else:  # CatalogSyncMode.LINK_FOLDER
                if self._folder is None:
                    raise CatalogServiceError("Target folder is required for link_folder.")
                self.status_changed.emit(
                    ui_strings.CATALOG_LINKING_FOLDER_FMT.format(folder=self._folder.name)
                )
                result = self._service.link_folder(
                    folder=self._folder,
                    force_reindex=self._force_reindex,
                    cancel_event=self._cancel_event,
                    progress_callback=self.progress_updated.emit,
                    on_entry_indexed=self.entry_indexed.emit,
                )

            if not self._cancel_event.is_set():
                self.sync_completed.emit(result)
        except CatalogServiceCancelledError:
            logger.info("CatalogSyncWorker (%s) cancelled.", self._mode)
            self.status_changed.emit(ui_strings.CATALOG_SYNC_CANCELLED)
        except (CatalogServiceError, Exception) as exc:
            logger.warning("CatalogSyncWorker (%s) error: %s", self._mode, exc)
            if not self._cancel_event.is_set():
                self.error_occurred.emit(str(exc))
        finally:
            if acquired_gate:
                self._service.release_mutation()
            self.finished.emit()


class CatalogCopyWorker(QObject):
    """QThread worker copying an external .pklz archive into the built-in library."""

    status_changed = Signal(str)
    copy_completed = Signal(object)  # PklzCatalogEntry
    error_occurred = Signal(str)
    finished = Signal()

    def __init__(
        self,
        catalog_service: CatalogService,
        source_path: Path,
        builtin_db_dir: Path,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = catalog_service
        self._source_path = Path(source_path)
        self._builtin_db_dir = Path(builtin_db_dir)
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        """Signal cooperative cancellation for the active copy operation."""
        self._cancel_event.set()

    @Slot()
    def run(self) -> None:
        """Execute atomic copy_to_library off the Qt main thread with mutation gate."""
        acquired_gate = False
        try:
            if self._cancel_event.is_set():
                return

            if not self._service.try_acquire_mutation():
                if not self._cancel_event.is_set():
                    self.error_occurred.emit(ui_strings.CATALOG_MUTATION_BUSY)
                return
            acquired_gate = True

            self.status_changed.emit(
                ui_strings.CATALOG_COPYING_FMT.format(name=self._source_path.name)
            )
            entry: PklzCatalogEntry = self._service.copy_to_library(
                file_path=self._source_path,
                builtin_db_dir=self._builtin_db_dir,
                cancel_event=self._cancel_event,
            )
            if not self._cancel_event.is_set():
                self.copy_completed.emit(entry)
        except CatalogServiceCancelledError:
            logger.info("CatalogCopyWorker cancelled for %s.", self._source_path.name)
            self.status_changed.emit(ui_strings.CATALOG_COPY_CANCELLED)
        except (CatalogServiceError, Exception) as exc:
            logger.warning(
                "CatalogCopyWorker error for %s: %s", self._source_path.name, exc
            )
            if not self._cancel_event.is_set():
                self.error_occurred.emit(str(exc))
        finally:
            if acquired_gate:
                self._service.release_mutation()
            self.finished.emit()


class CatalogTrackLoaderWorker(QObject):
    """QThread worker loading track names from an uncached .pklz archive off the Qt main thread."""

    tracks_loaded = Signal(int, list)  # (request_id, track_names)
    error_occurred = Signal(int, str)  # (request_id, error_message)
    finished = Signal()

    def __init__(
        self,
        catalog_service: CatalogService,
        request_id: int,
        file_path: Path,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = catalog_service
        self._request_id = request_id
        self._file_path = file_path
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        """Signal cooperative cancellation before emitting results."""
        self._cancel_event.set()

    @Slot()
    def run(self) -> None:
        """Load track names via CatalogService and emit generation-tagged results."""
        try:
            if self._cancel_event.is_set():
                return
            track_names = call_with_optional_cancel_event(
                self._service.get_database_track_names,
                self._file_path,
                cancel_event=self._cancel_event,
            )
            if not self._cancel_event.is_set():
                self.tracks_loaded.emit(self._request_id, track_names)
        except CatalogServiceCancelledError:
            logger.info(
                "CatalogTrackLoaderWorker cancelled for %s.", self._file_path.name
            )
        except Exception as exc:
            logger.warning(
                "CatalogTrackLoaderWorker failed for %s: %s", self._file_path.name, exc
            )
            if not self._cancel_event.is_set():
                self.error_occurred.emit(self._request_id, str(exc))
        finally:
            self.finished.emit()
