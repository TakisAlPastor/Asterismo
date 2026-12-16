"""Presentation views."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from src.ui.views.database_catalog_view import DatabaseCatalogView
    from src.ui.views.dependency_doctor_view import (
        DependencyDoctorDialog,
        DependencyDoctorView,
    )
    from src.ui.views.harvester_view import HarvesterView
    from src.ui.views.scanner_view import ScannerView
    from src.ui.views.settings_view import SettingsView

__all__ = [
    "DatabaseCatalogView",
    "DependencyDoctorDialog",
    "DependencyDoctorView",
    "HarvesterView",
    "ScannerView",
    "SettingsView",
]


def __getattr__(name: str) -> Any:
    if name == "DatabaseCatalogView":
        from src.ui.views.database_catalog_view import DatabaseCatalogView
        return DatabaseCatalogView
    if name in ("DependencyDoctorDialog", "DependencyDoctorView"):
        from src.ui.views import dependency_doctor_view
        return getattr(dependency_doctor_view, name)
    if name == "HarvesterView":
        from src.ui.views.harvester_view import HarvesterView
        return HarvesterView
    if name == "ScannerView":
        from src.ui.views.scanner_view import ScannerView
        return ScannerView
    if name == "SettingsView":
        from src.ui.views.settings_view import SettingsView
        return SettingsView
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
