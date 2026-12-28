"""Unit tests for the pure in-memory library tree builder."""
from __future__ import annotations

from pathlib import Path, PureWindowsPath
import pytest

from src.core.config.models import (
    LibrarySourceRecord,
    LibrarySourceType,
    PklzCatalogEntry,
)
from src.core.fingerprinter.library_tree import (
    LibraryNodeKind,
    LibraryTreeNode,
    build_library_tree,
    format_relative_location,
    natural_sort_key,
)


def _make_entry(
    file_path: Path | str,
    *,
    file_name: str | None = None,
    prefix_label: str = "pack",
    track_count: int = 10,
    total_hashes: int = 1000,
    file_size_bytes: int = 4096,
) -> PklzCatalogEntry:
    path = file_path if isinstance(file_path, Path) else Path(file_path)
    return PklzCatalogEntry(
        file_path=path,
        file_name=file_name or path.name,
        prefix_label=prefix_label,
        batch_index=1,
        track_count=track_count,
        total_hashes=total_hashes,
        file_size_bytes=file_size_bytes,
        sha256_hash="abc123",
    )


def _make_source(
    source_path: Path | str,
    *,
    source_type: LibrarySourceType = LibrarySourceType.FOLDER,
    is_builtin: bool = False,
) -> LibrarySourceRecord:
    path = source_path if isinstance(source_path, Path) else Path(source_path)
    return LibrarySourceRecord(
        source_path=path,
        source_type=source_type,
        is_builtin=is_builtin,
    )


def test_natural_sort_key_orders_numeric_runs_and_ignores_case() -> None:
    """natural_sort_key should place batch-2 before batch-10 and sort case-insensitively."""
    names = [
        "batch-10.pklz",
        "Batch-2.pklz",
        "batch-1.pklz",
        "alpha-20.pklz",
        "Alpha-3.pklz",
    ]
    assert sorted(names, key=natural_sort_key) == [
        "Alpha-3.pklz",
        "alpha-20.pklz",
        "batch-1.pklz",
        "Batch-2.pklz",
        "batch-10.pklz",
    ]


def test_build_library_tree_single_root_hierarchy_folders_before_files_and_natural_order() -> None:
    """Hierarchy mirrors SOURCE_ROOT -> DIRECTORY -> ARCHIVE with built-in first, folders before files, and natural order."""
    builtin_root = Path("/data/builtin")
    db_root = Path("/media/DB")

    sources = [
        _make_source(db_root, is_builtin=False),
        _make_source(builtin_root, is_builtin=True),
    ]
    entries = [
        _make_entry(db_root / "watzatsong" / "watzatsong-10.pklz"),
        _make_entry(db_root / "watzatsong" / "watzatsong-2.pklz"),
        _make_entry(db_root / "watzatsong" / "archive" / "extra.pklz"),
        _make_entry(builtin_root / "builtin.pklz"),
    ]

    roots = build_library_tree(
        entries,
        sources,
        {},
        builtin_label="Built-in Library",
        standalone_label="Standalone Files",
        case_insensitive=False,
    )

    assert [root.name for root in roots] == ["Built-in Library", "DB"]
    assert all(isinstance(root, LibraryTreeNode) for root in roots)

    builtin_node, db_node = roots
    assert builtin_node.kind is LibraryNodeKind.SOURCE_ROOT
    assert builtin_node.is_builtin is True
    assert builtin_node.path == builtin_root
    assert [child.name for child in builtin_node.children] == ["builtin.pklz"]
    assert builtin_node.children[0].kind is LibraryNodeKind.ARCHIVE
    assert builtin_node.children[0].entry == entries[3]

    assert db_node.kind is LibraryNodeKind.SOURCE_ROOT
    assert db_node.is_builtin is False
    assert db_node.path == db_root
    assert [child.name for child in db_node.children] == ["watzatsong"]

    wzs_node = db_node.children[0]
    assert wzs_node.kind is LibraryNodeKind.DIRECTORY
    assert wzs_node.path == db_root / "watzatsong"
    assert [child.name for child in wzs_node.children] == [
        "archive",
        "watzatsong-2.pklz",
        "watzatsong-10.pklz",
    ]
    assert [child.kind for child in wzs_node.children] == [
        LibraryNodeKind.DIRECTORY,
        LibraryNodeKind.ARCHIVE,
        LibraryNodeKind.ARCHIVE,
    ]
    archive_dir = wzs_node.children[0]
    assert archive_dir.path == db_root / "watzatsong" / "archive"
    assert [child.name for child in archive_dir.children] == ["extra.pklz"]
    assert archive_dir.children[0].kind is LibraryNodeKind.ARCHIVE


def test_build_library_tree_deepest_source_wins_and_omits_empty_roots() -> None:
    """Overlapping nested linked folders assign archives to the deepest root and omit empty roots."""
    parent_root = Path("/media/DB")
    nested_root = Path("/media/DB/watzatsong")
    empty_root = Path("/media/EmptyRoot")

    sources = [
        _make_source(parent_root),
        _make_source(nested_root),
        _make_source(empty_root),
    ]
    entries = [
        _make_entry(nested_root / "pack-1.pklz", track_count=15, total_hashes=500, file_size_bytes=2000),
        _make_entry(parent_root / "general.pklz", track_count=5, total_hashes=100, file_size_bytes=1000),
    ]

    roots = build_library_tree(entries, sources, {}, case_insensitive=False)
    assert [root.name for root in roots] == ["DB", "watzatsong"]

    db_node, wzs_node = roots
    assert [child.name for child in db_node.children] == ["general.pklz"]
    assert db_node.db_count == 1
    assert db_node.track_count == 5

    assert [child.name for child in wzs_node.children] == ["pack-1.pklz"]
    assert wzs_node.db_count == 1
    assert wzs_node.track_count == 15


def test_build_library_tree_standalone_bucketing_and_drive_root_fallback() -> None:
    """Standalone entries group under STANDALONE_ROOT last; root sources with empty .name fall back to str(path)."""
    posix_root = Path("/")
    standalone_a = Path("/isolated/single-10.pklz")
    standalone_b = Path("/other/single-2.pklz")

    # Root "/" has empty .name; only entries under it when registered.
    roots_with_posix_root = build_library_tree(
        [_make_entry(Path("/top.pklz"))],
        [_make_source(posix_root)],
        {},
        case_insensitive=False,
    )
    assert len(roots_with_posix_root) == 1
    assert roots_with_posix_root[0].name == "/"

    # Standalone entries outside any folder source go into STANDALONE_ROOT placed last.
    db_root = Path("/media/DB")
    sources = [
        _make_source(db_root),
        _make_source(standalone_a, source_type=LibrarySourceType.FILE),
    ]
    entries = [
        _make_entry(db_root / "a.pklz", track_count=4, total_hashes=40, file_size_bytes=400),
        _make_entry(standalone_a, track_count=10, total_hashes=100, file_size_bytes=1000),
        _make_entry(standalone_b, track_count=2, total_hashes=20, file_size_bytes=200),
    ]

    roots = build_library_tree(
        entries,
        sources,
        {},
        standalone_label="Standalone Files",
        case_insensitive=False,
    )
    assert [r.kind for r in roots] == [
        LibraryNodeKind.SOURCE_ROOT,
        LibraryNodeKind.STANDALONE_ROOT,
    ]
    standalone_node = roots[1]
    assert standalone_node.node_key == "standalone"
    assert standalone_node.name == "Standalone Files"
    assert standalone_node.path is None
    assert [c.name for c in standalone_node.children] == ["single-2.pklz", "single-10.pklz"]
    assert standalone_node.db_count == 2
    assert standalone_node.track_count == 12


def test_build_library_tree_rolls_up_aggregates_bottom_up_with_offline_counts() -> None:
    """Folder and root nodes roll up db_count, track_count, online_track_count, total_hashes, file_size_bytes, and offline_count."""
    db_root = Path("/media/DB")
    online_top = db_root / "top.pklz"
    online_nested = db_root / "sub" / "deep" / "a.pklz"
    offline_nested = db_root / "sub" / "deep" / "b.pklz"

    sources = [_make_source(db_root)]
    entries = [
        _make_entry(online_top, track_count=10, total_hashes=100, file_size_bytes=1000),
        _make_entry(online_nested, track_count=20, total_hashes=200, file_size_bytes=2000),
        _make_entry(offline_nested, track_count=30, total_hashes=300, file_size_bytes=3000),
    ]
    availability = {
        online_top: True,
        online_nested: True,
        offline_nested: False,
    }

    (db_node,) = build_library_tree(entries, sources, availability, case_insensitive=False)

    assert db_node.db_count == 3
    assert db_node.track_count == 60
    assert db_node.online_track_count == 30
    assert db_node.total_hashes == 600
    assert db_node.file_size_bytes == 6000
    assert db_node.offline_count == 1

    sub_node = db_node.children[0]
    assert sub_node.name == "sub"
    assert sub_node.db_count == 2
    assert sub_node.track_count == 50
    assert sub_node.online_track_count == 20
    assert sub_node.total_hashes == 500
    assert sub_node.file_size_bytes == 5000
    assert sub_node.offline_count == 1

    deep_node = sub_node.children[0]
    assert deep_node.name == "deep"
    assert deep_node.db_count == 2
    assert deep_node.offline_count == 1
    assert deep_node.online_track_count == 20
    assert deep_node.children[1].is_available is False
    assert deep_node.children[1].offline_count == 1
    assert deep_node.children[1].online_track_count == 0


def test_build_library_tree_windows_case_insensitive_and_drive_root_fallback() -> None:
    """Windows paths match case-insensitively across mixed slashes/case and fall back to drive root str."""
    drive_root = Path(r"D:\\")
    db_root = Path(r"C:\Audio\DB")
    sources = [
        _make_source(drive_root),
        _make_source(db_root),
    ]
    entries = [
        _make_entry(r"d:\top-1.pklz", file_name="top-1.pklz"),
        _make_entry(r"c:/audio/db/WatZatSong/pack-1.pklz", file_name="pack-1.pklz"),
        # Sibling prefix collision: C:\Audio\DB2 must NOT match C:\Audio\DB
        _make_entry(r"C:\Audio\DB2\other.pklz", file_name="other.pklz"),
    ]

    roots = build_library_tree(entries, sources, {}, case_insensitive=True)
    assert [r.name for r in roots] == ["D:\\", "DB", "Standalone Files"]

    drive_node, db_node, standalone_node = roots
    assert [c.name for c in drive_node.children] == ["top-1.pklz"]
    assert [c.name for c in db_node.children] == ["WatZatSong"]
    assert [c.name for c in db_node.children[0].children] == ["pack-1.pklz"]
    assert [c.name for c in standalone_node.children] == ["other.pklz"]


def test_build_library_tree_posix_case_sensitive_and_strict_descendant() -> None:
    """POSIX paths remain case-sensitive and enforce strict descendant containment."""
    db_root = Path("/media/DB")
    sources = [_make_source(db_root)]
    entries = [
        _make_entry("/media/DB/sub/ok.pklz"),
        # Differing case on POSIX must NOT match /media/DB
        _make_entry("/media/db/sub/wrong_case.pklz"),
        # Sibling prefix /media/DB_extra must NOT match /media/DB
        _make_entry("/media/DB_extra/sibling.pklz"),
        # Equal path (not a strict descendant) must NOT match /media/DB
        _make_entry("/media/DB", file_name="DB"),
    ]

    roots = build_library_tree(entries, sources, {}, case_insensitive=False)
    assert [r.name for r in roots] == ["DB", "Standalone Files"]
    db_node, standalone_node = roots
    assert db_node.db_count == 1
    assert standalone_node.db_count == 3


def test_format_relative_location_uses_deepest_source_wins() -> None:
    """format_relative_location formats relative folder chains for Flat mode using deepest-source-wins."""
    builtin_root = Path("/data/builtin")
    db_root = Path("/media/DB")
    nested_root = Path("/media/DB/watzatsong")
    sources = [
        _make_source(builtin_root, is_builtin=True),
        _make_source(db_root),
        _make_source(nested_root),
    ]

    e_builtin_top = _make_entry(builtin_root / "a.pklz")
    e_builtin_sub = _make_entry(builtin_root / "retro" / "b.pklz")
    e_db_sub = _make_entry(db_root / "youtube" / "2024" / "c.pklz")
    e_nested = _make_entry(nested_root / "archive" / "d.pklz")
    e_standalone = _make_entry("/tmp/lonely.pklz")

    assert (
        format_relative_location(
            e_builtin_top,
            sources,
            builtin_label="Built-in",
            standalone_label="Standalone",
            case_insensitive=False,
        )
        == "Built-in"
    )
    assert (
        format_relative_location(
            e_builtin_sub,
            sources,
            builtin_label="Built-in",
            standalone_label="Standalone",
            case_insensitive=False,
        )
        == "Built-in / retro"
    )
    assert (
        format_relative_location(
            e_db_sub,
            sources,
            builtin_label="Built-in",
            standalone_label="Standalone",
            case_insensitive=False,
        )
        == "DB / youtube / 2024"
    )
    assert (
        format_relative_location(
            e_nested,
            sources,
            builtin_label="Built-in",
            standalone_label="Standalone",
            case_insensitive=False,
        )
        == "watzatsong / archive"
    )
    assert (
        format_relative_location(
            e_standalone,
            sources,
            builtin_label="Built-in",
            standalone_label="Standalone",
            case_insensitive=False,
        )
        == "Standalone"
    )


def test_library_tree_performs_zero_filesystem_syscalls(monkeypatch: pytest.MonkeyPatch) -> None:
    """build_library_tree and format_relative_location must never call Path.resolve/is_file/exists."""

    def _forbid(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("Filesystem syscall forbidden in pure lexical library_tree")

    db_root = Path("/offline/drive/DB")
    sources = [_make_source(db_root)]
    entry = _make_entry(db_root / "watzatsong" / "pack-1.pklz")

    with monkeypatch.context() as mp:
        mp.setattr(Path, "resolve", _forbid)
        mp.setattr(Path, "is_file", _forbid)
        mp.setattr(Path, "exists", _forbid)
        roots = build_library_tree(
            [entry], sources, {entry.file_path: False}, case_insensitive=False
        )
        location = format_relative_location(entry, sources, case_insensitive=False)

    assert len(roots) == 1
    assert roots[0].offline_count == 1
    assert location == "DB / watzatsong"


def test_build_library_tree_posix_mode_normalizes_windows_path_separators() -> None:
    """POSIX mode (case_insensitive=False) handles WindowsPath instances created from POSIX literals."""
    db_root = PureWindowsPath("/media/DB")
    entry_path = db_root / "watzatsong" / "pack-1.pklz"
    sources = [LibrarySourceRecord(source_path=db_root, source_type=LibrarySourceType.FOLDER)]  # type: ignore[arg-type]
    entry = PklzCatalogEntry(
        file_path=entry_path,  # type: ignore[arg-type]
        file_name="pack-1.pklz",
        prefix_label="pack",
        batch_index=1,
        track_count=10,
        total_hashes=1000,
        file_size_bytes=4096,
        sha256_hash="abc123",
    )

    roots = build_library_tree([entry], sources, {}, case_insensitive=False)
    assert [r.name for r in roots] == ["DB"]
    assert [c.name for c in roots[0].children] == ["watzatsong"]
    assert [c.name for c in roots[0].children[0].children] == ["pack-1.pklz"]
    assert format_relative_location(entry, sources, case_insensitive=False) == "DB / watzatsong"

    root_only = PureWindowsPath("/")
    root_sources = [LibrarySourceRecord(source_path=root_only, source_type=LibrarySourceType.FOLDER)]  # type: ignore[arg-type]
    top_entry = PklzCatalogEntry(
        file_path=root_only / "top.pklz",  # type: ignore[arg-type]
        file_name="top.pklz",
        prefix_label="pack",
        batch_index=1,
        track_count=1,
        total_hashes=10,
        file_size_bytes=100,
        sha256_hash="def456",
    )
    posix_roots = build_library_tree([top_entry], root_sources, {}, case_insensitive=False)
    assert [r.name for r in posix_roots] == ["/"]



