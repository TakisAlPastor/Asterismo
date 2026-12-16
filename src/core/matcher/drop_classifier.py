"""Pure cross-platform drag-and-drop filesystem path classification."""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from src.core.config.constants import AUDIO_EXTENSIONS_SUPPORTED, PKLZ_EXTENSION

_AUDIO_EXTENSIONS: frozenset[str] = frozenset(
    ext.lower() for ext in AUDIO_EXTENSIONS_SUPPORTED
)
_PKLZ_EXT: str = PKLZ_EXTENSION.lower()


@dataclass(frozen=True, slots=True)
class ClassifiedDrop:
    """Categorized result of inspecting dropped filesystem paths."""

    audio_files: tuple[Path, ...] = ()
    audio_folders: tuple[Path, ...] = ()
    pklz_files: tuple[Path, ...] = ()
    pklz_folders: tuple[Path, ...] = ()
    mixed_folders: tuple[Path, ...] = ()
    ignored_paths: tuple[Path, ...] = ()


def _classify_directory(root: Path) -> tuple[bool, bool]:
    """Walk *root* without following symlinks, pruning hidden dot-directories.

    Short-circuits immediately once both supported audio and ``.pklz`` files
    have been observed so large mixed directory drops stay responsive.
    """
    has_audio = False
    has_pklz = False

    for _dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        # Prune hidden and staging subdirectories in place before descent.
        dirnames[:] = [name for name in dirnames if not name.startswith(".")]

        for filename in filenames:
            suffix = os.path.splitext(filename)[1].lower()
            if suffix in _AUDIO_EXTENSIONS:
                has_audio = True
            elif suffix == _PKLZ_EXT:
                has_pklz = True

            if has_audio and has_pklz:
                return True, True

    return has_audio, has_pklz


def classify_dropped_paths(paths: Sequence[Path]) -> ClassifiedDrop:
    """Classify dropped files and folders into audio, ``.pklz``, mixed, or ignored buckets."""
    audio_files: list[Path] = []
    audio_folders: list[Path] = []
    pklz_files: list[Path] = []
    pklz_folders: list[Path] = []
    mixed_folders: list[Path] = []
    ignored_paths: list[Path] = []

    for raw_path in paths:
        path = Path(raw_path)
        if path.is_file():
            suffix = path.suffix.lower()
            if suffix in _AUDIO_EXTENSIONS:
                audio_files.append(path)
            elif suffix == _PKLZ_EXT:
                pklz_files.append(path)
            else:
                ignored_paths.append(path)
        elif path.is_dir():
            has_audio, has_pklz = _classify_directory(path)
            if has_audio and has_pklz:
                mixed_folders.append(path)
            elif has_audio:
                audio_folders.append(path)
            elif has_pklz:
                pklz_folders.append(path)
            else:
                ignored_paths.append(path)
        else:
            ignored_paths.append(path)

    return ClassifiedDrop(
        audio_files=tuple(audio_files),
        audio_folders=tuple(audio_folders),
        pklz_files=tuple(pklz_files),
        pklz_folders=tuple(pklz_folders),
        mixed_folders=tuple(mixed_folders),
        ignored_paths=tuple(ignored_paths),
    )
