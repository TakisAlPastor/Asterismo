"""Application Entrypoint."""

from __future__ import annotations

import multiprocessing
import os
import sys
from pathlib import Path
from typing import Sequence

from src.core.config.constants import (
    APP_NAME,
    AUDFPRINT_WORKER_FLAG,
    SECRETS_FILENAME,
    STATE_DB_FILENAME,
    STATE_DIRNAME,
)

# Early headless worker gate: must execute before importing PySide6, UI, or SQLite
# so frozen audfprint subprocesses never initialize Qt or open asterismo_state.db.
if __name__ == "__main__":
    multiprocessing.freeze_support()
    if len(sys.argv) > 1 and sys.argv[1] == AUDFPRINT_WORKER_FLAG:
        from src.core.fingerprinter.audfprint_runtime import run_audfprint_worker

        sys.exit(run_audfprint_worker(sys.argv[2:]))

from PySide6.QtWidgets import QApplication

from src.core.config.models import WorkspacePaths

from src.core.config.secrets_store import SecretsStore
from src.core.database.connection import DatabaseManager
from src.core.database.harvest_repository import HarvestRepository
from src.core.database.catalog_repository import CatalogRepository
from src.core.database.migrations import MigrationManager
from src.core.database.settings_repository import SettingsRepository
from src.core.database.candidate_repository import CandidateRepository
from src.core.matcher.candidate_reconciler import CandidateReconciler
from src.core.matcher.local_matcher import LocalMatcherService
from src.core.fingerprinter.builder import FingerprintBuilderService
from src.core.fingerprinter.catalog_service import CatalogService
from src.core.fingerprinter.memory_coordinator import PklzMemoryCoordinator
from src.core.harvester.audio_splitter import AudioSplitterService
from src.core.harvester.service import HarvesterService
from src.core.harvester.web_crawler import WebDirectoryCrawler
from src.core.process.binary_locator import BinaryLocator
from src.core.process.dependency_doctor import DependencyDoctorService
from src.core.process.runner import SilentProcessRunner
from src.ui.main_window import MainWindow
from src.ui.theme import build_stylesheet


def resolve_runtime_base_dir() -> Path:
    """Resolve the writable runtime base directory for source, portable, and AppImage launches."""
    if not getattr(sys, "frozen", False):
        return Path(__file__).resolve().parent.parent

    # Linux AppImage mounts SquashFS read-only (/tmp/.mount_*), so store writable state in XDG data dir.
    if sys.platform != "win32" and os.environ.get("APPIMAGE", "").strip():
        xdg_data_home = os.environ.get("XDG_DATA_HOME", "").strip()
        if xdg_data_home:
            return (Path(xdg_data_home) / APP_NAME).resolve()
        return (Path.home() / ".local" / "share" / APP_NAME).resolve()

    return Path(sys.executable).resolve().parent


def _bootstrap_with_resources(
    base_dir: Path | None = None,
) -> tuple[QApplication, MainWindow, DatabaseManager]:
    """Initialize core databases, services, and MainWindow, wiring deterministic DB shutdown."""
    if base_dir is None:
        base_dir = resolve_runtime_base_dir()

    # 1. Initialize Database and run migrations (V1, V2, V3)
    state_dir = base_dir.resolve() / STATE_DIRNAME
    db_file = state_dir / STATE_DB_FILENAME

    db_manager = DatabaseManager(db_file)
    try:
        migration_manager = MigrationManager(db_manager)
        migration_manager.apply_all()

        # 2. Instantiate repositories and load application settings
        settings_repo = SettingsRepository(db=db_manager, base_dir=base_dir)
        harvest_repo = HarvestRepository(db=db_manager)
        catalog_repo = CatalogRepository(db=db_manager)
        secrets_store = SecretsStore(base_dir / SECRETS_FILENAME)
        app_settings = settings_repo.load()

        # 3. Ensure configured active workspace directories exist
        app_settings.paths.ensure_directories()

        process_runner = SilentProcessRunner()
        doctor_process_runner = SilentProcessRunner()
        binary_locator = BinaryLocator(bin_dir=app_settings.paths.bin_dir)
        doctor_service = DependencyDoctorService(
            binary_locator=binary_locator,
            process_runner=doctor_process_runner,
        )

        memory_coordinator = PklzMemoryCoordinator()
        audio_splitter = AudioSplitterService(
            runner=process_runner,
            locator=binary_locator,
        )
        builder_service = FingerprintBuilderService(
            runner=process_runner,
            locator=binary_locator,
            catalog_repo=catalog_repo,
            memory_coordinator=memory_coordinator,
        )
        web_crawler = WebDirectoryCrawler()

        harvester_service = HarvesterService(
            harvest_repo=harvest_repo,
            catalog_repo=catalog_repo,
            settings_repo=settings_repo,
            splitter=audio_splitter,
            builder=builder_service,
            crawler=web_crawler,
        )
        catalog_service = CatalogService(
            catalog_repo=catalog_repo,
            builder=builder_service,
            memory_coordinator=memory_coordinator,
        )
        catalog_service.ensure_builtin_source(app_settings.paths.db_dir)
        candidate_repo = CandidateRepository(db=db_manager)
        candidate_reconciler = CandidateReconciler(
            candidate_repo=candidate_repo,
            splitter=audio_splitter,
        )
        matcher_service = LocalMatcherService(
            candidate_repo=candidate_repo,
            locator=binary_locator,
            runner=process_runner,
            memory_coordinator=memory_coordinator,
        )
        # 4. Initialize Qt Application
        app = QApplication.instance()
        if app is None:
            app = QApplication(sys.argv)
        app.setApplicationName(APP_NAME)
        app.setStyleSheet(build_stylesheet(app_settings.theme))

        # 5. Build Main Window
        window = MainWindow(
            base_dir=base_dir,
            settings_repo=settings_repo,
            secrets_store=secrets_store,
            doctor_service=doctor_service,
            process_runner=process_runner,
            harvester_service=harvester_service,
            catalog_service=catalog_service,
            candidate_repo=candidate_repo,
            catalog_repo=catalog_repo,
            matcher_service=matcher_service,
            candidate_reconciler=candidate_reconciler,
            binary_locator=binary_locator,
        )

        app.aboutToQuit.connect(db_manager.close)
        return app, window, db_manager
    except Exception:
        db_manager.close()
        raise


def bootstrap_application(base_dir: Path | None = None) -> tuple[QApplication, MainWindow]:
    """Initialize core databases, services, and MainWindow shell."""
    app, window, _ = _bootstrap_with_resources(base_dir=base_dir)
    return app, window


def main(argv: Sequence[str] | None = None) -> int:
    """Run GUI desktop event loop or headless audfprint worker mode."""
    effective_argv = list(sys.argv[1:] if argv is None else argv)
    if effective_argv and effective_argv[0] == AUDFPRINT_WORKER_FLAG:
        from src.core.fingerprinter.audfprint_runtime import run_audfprint_worker

        return run_audfprint_worker(effective_argv[1:])

    app, window, db_manager = _bootstrap_with_resources()
    try:
        window.show()
        return app.exec()
    finally:
        db_manager.close()


if __name__ == "__main__":
    sys.exit(main())
