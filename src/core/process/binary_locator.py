"""Binary locator resolving local bundled tools before falling back to system PATH."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from src.core.config.constants import BIN_DIRNAME


class BinaryLocator:
    """Discovers binaries prioritizing workspace local directories over system PATH."""

    def __init__(self, bin_dir: Path | None = None) -> None:
        self._bin_dir = bin_dir.resolve() if bin_dir else None

    @property
    def bin_dir(self) -> Path | None:
        """Configured local binary directory."""
        return self._bin_dir

    @bin_dir.setter
    def bin_dir(self, new_dir: Path | None) -> None:
        """Update configured local binary directory."""
        self._bin_dir = new_dir.resolve() if new_dir else None

    @staticmethod
    def _normalize_candidate_names(binary_name: str) -> list[str]:
        """Normalize a binary name into ordered OS-appropriate candidate filenames."""
        cleaned = binary_name.strip()
        if not cleaned or cleaned.lower() == ".exe":
            return []

        if sys.platform == "win32":
            if cleaned.lower().endswith(".exe"):
                return [cleaned]
            return [f"{cleaned}.exe", cleaned]

        # On POSIX, strip any Windows .exe suffix and never match .exe files
        if cleaned.lower().endswith(".exe"):
            cleaned = cleaned[:-4]
            if not cleaned:
                return []
        return [cleaned]

    def _search_directories(self) -> list[Path]:
        """Build deduplicated local search directories in deterministic priority order."""
        candidates: list[Path] = []
        if self._bin_dir is not None:
            candidates.append(self._bin_dir)

        if getattr(sys, "frozen", False):
            meipass = getattr(sys, "_MEIPASS", None)
            if meipass:
                candidates.append((Path(meipass) / BIN_DIRNAME).resolve())

        candidates.append(Path(BIN_DIRNAME).resolve())

        unique_dirs: list[Path] = []
        for directory in candidates:
            if directory not in unique_dirs:
                unique_dirs.append(directory)
        return unique_dirs

    def locate(self, binary_name: str) -> Path | None:
        """Find the absolute path to an executable binary.

        Search order:
        1. Configured local `bin_dir`
        2. Frozen PyInstaller bundle `Path(sys._MEIPASS) / "bin"` (when `sys.frozen`)
        3. CWD fallback `Path("bin").resolve()`
        4. System PATH via `shutil.which`

        Returns:
            Resolved absolute Path if executable is found and verified, None otherwise.
        """
        names_to_try = self._normalize_candidate_names(binary_name)
        if not names_to_try:
            return None

        for directory in self._search_directories():
            if not directory.is_dir():
                continue
            for name in names_to_try:
                candidate = directory / name
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    return candidate.resolve()

        # Final fallback: system PATH
        for name in names_to_try:
            found_str = shutil.which(name)
            if found_str:
                found_path = Path(found_str)
                if found_path.is_file() and os.access(found_path, os.X_OK):
                    return found_path.resolve()

        return None

    def locate_all(self, binary_name: str) -> list[Path]:
        """Return all unique resolved executable candidates in local-to-PATH priority order.

        Search order matches ``locate()``:
        1. Configured local `bin_dir`
        2. Frozen PyInstaller bundle `Path(sys._MEIPASS) / "bin"` (when `sys.frozen`)
        3. CWD fallback `Path("bin").resolve()`
        4. System PATH via `shutil.which`
        """
        names_to_try = self._normalize_candidate_names(binary_name)
        if not names_to_try:
            return []

        results: list[Path] = []
        seen: set[Path] = set()

        def _append_if_valid(candidate: Path) -> None:
            if candidate.is_file() and os.access(candidate, os.X_OK):
                resolved = candidate.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    results.append(resolved)

        for directory in self._search_directories():
            if not directory.is_dir():
                continue
            for name in names_to_try:
                _append_if_valid(directory / name)

        for name in names_to_try:
            found_str = shutil.which(name)
            if found_str:
                _append_if_valid(Path(found_str))

        return results
