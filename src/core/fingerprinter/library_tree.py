"""Pure in-memory filesystem-mirrored library tree for indexed .pklz archives."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
import ntpath
import os
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
import posixpath
import re

from src.core.config.models import (
    LibrarySourceRecord,
    LibrarySourceType,
    PklzCatalogEntry,
)

_NATURAL_SORT_TOKEN_RE = re.compile(r"(\d+)")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_DEFAULT_BUILTIN_LABEL = "Built-in Library"
_DEFAULT_STANDALONE_LABEL = "Standalone Files"
_LOCATION_SEPARATOR = " / "


class LibraryNodeKind(StrEnum):
    """Node kind within the hierarchical .pklz library tree."""

    SOURCE_ROOT = "source_root"
    STANDALONE_ROOT = "standalone_root"
    DIRECTORY = "directory"
    ARCHIVE = "archive"


@dataclass(frozen=True, slots=True)
class LibraryTreeNode:
    """Immutable node representing a linked root, subdirectory, standalone bucket, or archive."""

    node_key: str
    kind: LibraryNodeKind
    name: str
    path: Path | None
    is_builtin: bool = False
    entry: PklzCatalogEntry | None = None
    is_available: bool = True
    children: tuple[LibraryTreeNode, ...] = ()
    db_count: int = 0
    track_count: int = 0
    online_track_count: int = 0
    total_hashes: int = 0
    file_size_bytes: int = 0
    offline_count: int = 0


def natural_sort_key(text: str) -> tuple[tuple[int, int | str], ...]:
    """Return a natural-ordering sort key splitting digit runs from casefolded text."""
    parts: list[tuple[int, int | str]] = []
    for token in _NATURAL_SORT_TOKEN_RE.split(text):
        if not token:
            continue
        if token.isdigit():
            parts.append((0, int(token)))
        else:
            parts.append((1, token.casefold()))
    return tuple(parts)


@dataclass(slots=True)
class _NormalizedPath:
    pure: PurePath
    cmp_parts: tuple[str, ...]
    key: str


@dataclass(slots=True)
class _NormalizedSource:
    record: LibrarySourceRecord
    normalized: _NormalizedPath
    display_name: str


@dataclass(slots=True)
class _MutableFolder:
    node_key: str
    kind: LibraryNodeKind
    name: str
    path: Path | None
    is_builtin: bool
    subdirs: dict[str, _MutableFolder] = field(default_factory=dict)
    archives: list[LibraryTreeNode] = field(default_factory=list)


def _is_windows_syntax(raw_path: str) -> bool:
    return bool(_WINDOWS_DRIVE_RE.match(raw_path)) or raw_path.startswith("\\\\")


def _should_use_windows(raw_path: str, case_insensitive: bool | None) -> bool:
    if case_insensitive is not None:
        return case_insensitive
    return os.name == "nt" or _is_windows_syntax(raw_path)


def _normalize_lexical(
    path: Path | str, *, case_insensitive: bool | None
) -> _NormalizedPath:
    """Normalize a path purely lexically without touching the filesystem."""
    raw = str(path)
    use_windows = _should_use_windows(raw, case_insensitive)
    if use_windows:
        norm_str = ntpath.normpath(raw)
        pure: PurePath = PureWindowsPath(norm_str)
        cmp_parts = tuple(part.casefold() for part in pure.parts)
        key = str(pure).casefold()
    else:
        posix_raw = path.as_posix() if isinstance(path, PurePath) else raw
        norm_str = posixpath.normpath(posix_raw)
        pure = PurePosixPath(norm_str)
        cmp_parts = pure.parts
        key = str(pure)
    return _NormalizedPath(pure=pure, cmp_parts=cmp_parts, key=key)


def _prepare_folder_sources(
    sources: Sequence[LibrarySourceRecord],
    *,
    builtin_label: str,
    case_insensitive: bool | None,
) -> list[_NormalizedSource]:
    prepared: list[_NormalizedSource] = []
    for src in sources:
        if src.source_type != LibrarySourceType.FOLDER:
            continue
        norm = _normalize_lexical(src.source_path, case_insensitive=case_insensitive)
        display_name = (
            builtin_label if src.is_builtin else (norm.pure.name or str(norm.pure))
        )
        prepared.append(
            _NormalizedSource(record=src, normalized=norm, display_name=display_name)
        )
    # Sort deepest folder sources first so overlapping linked roots resolve by deepest match.
    prepared.sort(
        key=lambda item: (
            -len(item.normalized.cmp_parts),
            not item.record.is_builtin,
            item.normalized.key,
        )
    )
    return prepared


def _match_deepest_source(
    norm_entry: _NormalizedPath,
    prepared_sources: Sequence[_NormalizedSource],
) -> _NormalizedSource | None:
    entry_parts = norm_entry.cmp_parts
    for candidate in prepared_sources:
        root_parts = candidate.normalized.cmp_parts
        if (
            len(entry_parts) > len(root_parts)
            and entry_parts[: len(root_parts)] == root_parts
        ):
            return candidate
    return None


def _freeze_folder(folder: _MutableFolder) -> LibraryTreeNode:
    dir_nodes = [
        _freeze_folder(sub)
        for sub in sorted(
            folder.subdirs.values(),
            key=lambda s: (natural_sort_key(s.name), s.node_key),
        )
    ]
    archive_nodes = sorted(
        folder.archives,
        key=lambda a: (natural_sort_key(a.name), a.node_key),
    )
    children = tuple(dir_nodes + archive_nodes)
    db_count = sum(child.db_count for child in children)
    track_count = sum(child.track_count for child in children)
    online_track_count = sum(child.online_track_count for child in children)
    total_hashes = sum(child.total_hashes for child in children)
    file_size_bytes = sum(child.file_size_bytes for child in children)
    offline_count = sum(child.offline_count for child in children)
    return LibraryTreeNode(
        node_key=folder.node_key,
        kind=folder.kind,
        name=folder.name,
        path=folder.path,
        is_builtin=folder.is_builtin,
        entry=None,
        is_available=(db_count == 0 or offline_count < db_count),
        children=children,
        db_count=db_count,
        track_count=track_count,
        online_track_count=online_track_count,
        total_hashes=total_hashes,
        file_size_bytes=file_size_bytes,
        offline_count=offline_count,
    )


def build_library_tree(
    entries: Sequence[PklzCatalogEntry],
    sources: Sequence[LibrarySourceRecord],
    availability_map: Mapping[Path, bool] | None = None,
    *,
    builtin_label: str = _DEFAULT_BUILTIN_LABEL,
    standalone_label: str = _DEFAULT_STANDALONE_LABEL,
    case_insensitive: bool | None = None,
) -> tuple[LibraryTreeNode, ...]:
    """Build a pure in-memory folder hierarchy mirroring linked folder sources and archives."""
    avail = availability_map or {}
    prepared_sources = _prepare_folder_sources(
        sources,
        builtin_label=builtin_label,
        case_insensitive=case_insensitive,
    )

    root_folders: dict[str, _MutableFolder] = {}
    for prep in prepared_sources:
        root_key = f"root:{prep.normalized.key}"
        if root_key in root_folders:
            continue
        root_folders[root_key] = _MutableFolder(
            node_key=root_key,
            kind=LibraryNodeKind.SOURCE_ROOT,
            name=prep.display_name,
            path=prep.record.source_path,
            is_builtin=prep.record.is_builtin,
        )

    standalone_folder = _MutableFolder(
        node_key="standalone",
        kind=LibraryNodeKind.STANDALONE_ROOT,
        name=standalone_label,
        path=None,
        is_builtin=False,
    )

    for entry in entries:
        norm_entry = _normalize_lexical(
            entry.file_path, case_insensitive=case_insensitive
        )
        matched = _match_deepest_source(norm_entry, prepared_sources)

        is_avail = bool(avail.get(entry.file_path, True))
        archive_node = LibraryTreeNode(
            node_key=f"archive:{norm_entry.key}",
            kind=LibraryNodeKind.ARCHIVE,
            name=entry.file_name,
            path=entry.file_path,
            is_builtin=matched.record.is_builtin if matched is not None else False,
            entry=entry,
            is_available=is_avail,
            db_count=1,
            track_count=entry.track_count,
            online_track_count=entry.track_count if is_avail else 0,
            total_hashes=entry.total_hashes,
            file_size_bytes=entry.file_size_bytes,
            offline_count=0 if is_avail else 1,
        )

        if matched is None:
            standalone_folder.archives.append(archive_node)
            continue

        root_key = f"root:{matched.normalized.key}"
        current = root_folders[root_key]
        root_depth = len(matched.normalized.cmp_parts)
        rel_dir_parts = norm_entry.pure.parts[root_depth:-1]
        current_pure = matched.normalized.pure
        use_windows = isinstance(current_pure, PureWindowsPath)
        for part in rel_dir_parts:
            current_pure = current_pure / part
            dir_norm_key = str(current_pure).casefold() if use_windows else str(current_pure)
            dir_key = f"dir:{dir_norm_key}"
            if dir_key not in current.subdirs:
                current.subdirs[dir_key] = _MutableFolder(
                    node_key=dir_key,
                    kind=LibraryNodeKind.DIRECTORY,
                    name=part,
                    path=Path(str(current_pure)),
                    is_builtin=matched.record.is_builtin,
                )
            current = current.subdirs[dir_key]

        current.archives.append(archive_node)

    non_empty_roots = [
        root for root in root_folders.values() if root.subdirs or root.archives
    ]
    ordered_roots = sorted(
        non_empty_roots,
        key=lambda r: (0 if r.is_builtin else 1, natural_sort_key(r.name), r.node_key),
    )
    frozen_roots = [_freeze_folder(root) for root in ordered_roots]
    if standalone_folder.archives:
        frozen_roots.append(_freeze_folder(standalone_folder))
    return tuple(frozen_roots)


def format_relative_location(
    entry: PklzCatalogEntry,
    sources: Sequence[LibrarySourceRecord],
    *,
    builtin_label: str = _DEFAULT_BUILTIN_LABEL,
    standalone_label: str = _DEFAULT_STANDALONE_LABEL,
    case_insensitive: bool | None = None,
) -> str:
    """Return a compact relative folder location string for Flat catalog view."""
    prepared_sources = _prepare_folder_sources(
        sources,
        builtin_label=builtin_label,
        case_insensitive=case_insensitive,
    )
    norm_entry = _normalize_lexical(entry.file_path, case_insensitive=case_insensitive)
    matched = _match_deepest_source(norm_entry, prepared_sources)
    if matched is None:
        return standalone_label

    root_depth = len(matched.normalized.cmp_parts)
    rel_dir_parts = norm_entry.pure.parts[root_depth:-1]
    if not rel_dir_parts:
        return matched.display_name
    return _LOCATION_SEPARATOR.join((matched.display_name, *rel_dir_parts))


def find_enclosing_source_path(
    file_path: Path,
    sources: Sequence[LibrarySourceRecord],
    *,
    case_insensitive: bool | None = None,
) -> Path | None:
    """Return the deepest enclosing FOLDER source path for file_path purely lexically, or None."""
    prepared_sources = _prepare_folder_sources(
        sources,
        builtin_label=_DEFAULT_BUILTIN_LABEL,
        case_insensitive=case_insensitive,
    )
    norm_entry = _normalize_lexical(file_path, case_insensitive=case_insensitive)
    matched = _match_deepest_source(norm_entry, prepared_sources)
    return matched.record.source_path if matched is not None else None
