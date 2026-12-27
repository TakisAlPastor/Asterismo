"""Shared Qt tree sorting item and virtualized track list model for library views."""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from PySide6.QtCore import QAbstractListModel, QModelIndex, QObject, QPersistentModelIndex, Qt
from PySide6.QtWidgets import QTreeWidgetItem

from src.core.fingerprinter.library_tree import LibraryNodeKind, natural_sort_key

SORT_KEY_ROLE: int = int(Qt.ItemDataRole.UserRole) + 1
SORT_GROUP_ROLE: int = int(Qt.ItemDataRole.UserRole) + 2

_ROOT_GROUP_BUILTIN = 0
_ROOT_GROUP_EXTERNAL = 1
_ROOT_GROUP_STANDALONE = 2
_CHILD_GROUP_DIRECTORY = 0
_CHILD_GROUP_ARCHIVE = 1


def sort_group_for_node(kind: LibraryNodeKind, *, is_builtin: bool = False) -> int:
    """Return a stable grouping priority so roots and folders stay ordered across sort directions."""
    if kind is LibraryNodeKind.SOURCE_ROOT:
        return _ROOT_GROUP_BUILTIN if is_builtin else _ROOT_GROUP_EXTERNAL
    if kind is LibraryNodeKind.STANDALONE_ROOT:
        return _ROOT_GROUP_STANDALONE
    if kind is LibraryNodeKind.DIRECTORY:
        return _CHILD_GROUP_DIRECTORY
    return _CHILD_GROUP_ARCHIVE


def extract_clean_track_name(raw_path: str) -> str:
    """Extract the bare filename from mixed Windows/POSIX track paths purely lexically."""
    stripped = raw_path.strip().rstrip("/\\")
    if not stripped:
        return raw_path
    normalized = stripped.replace("\\", "/")
    parts = [segment for segment in normalized.split("/") if segment]
    return parts[-1] if parts else raw_path


class SortableTreeWidgetItem(QTreeWidgetItem):
    """QTreeWidgetItem supporting typed numeric/natural sort keys and direction-stable node groups."""

    def __init__(
        self,
        strings: Sequence[str] = (),
        *,
        sort_group: int = _CHILD_GROUP_ARCHIVE,
    ) -> None:
        super().__init__(list(strings))
        self.set_sort_group(sort_group)

    def set_sort_key(self, column: int, value: Any) -> None:
        """Attach a typed sort key (numeric or natural_sort_key tuple) to a column."""
        self.setData(column, SORT_KEY_ROLE, value)

    def set_sort_group(self, group: int) -> None:
        """Set the structural priority group (e.g. directories before archives)."""
        self.setData(0, SORT_GROUP_ROLE, int(group))

    def _sort_group(self) -> int:
        raw = self.data(0, SORT_GROUP_ROLE)
        return int(raw) if isinstance(raw, int) else _CHILD_GROUP_ARCHIVE

    def __lt__(self, other: QTreeWidgetItem) -> bool:
        tree = self.treeWidget()
        column = tree.sortColumn() if tree is not None else 0
        if column < 0:
            column = 0

        descending = (
            tree is not None
            and tree.header() is not None
            and tree.header().sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
        )

        if isinstance(other, SortableTreeWidgetItem):
            group_a = self._sort_group()
            group_b = other._sort_group()
            if group_a != group_b:
                # Invert group comparison on descending sort so folders/built-in roots stay first.
                return group_a > group_b if descending else group_a < group_b

        left = self.data(column, SORT_KEY_ROLE)
        right = other.data(column, SORT_KEY_ROLE)
        if left is not None and right is not None:
            try:
                return bool(left < right)
            except TypeError:
                pass

        return natural_sort_key(self.text(column)) < natural_sort_key(other.text(column))


class TrackListModel(QAbstractListModel):
    """Lightweight list model exposing clean track filenames with raw paths in tooltips."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._items: tuple[tuple[str, str], ...] = ()

    def set_tracks(self, raw_tracks: Sequence[str]) -> None:
        """Replace all tracks with precomputed (clean_name, raw_path) pairs."""
        self.beginResetModel()
        self._items = tuple(
            (extract_clean_track_name(raw), raw) for raw in raw_tracks
        )
        self.endResetModel()

    def clear(self) -> None:
        """Remove all tracks from the model."""
        if not self._items:
            return
        self.beginResetModel()
        self._items = ()
        self.endResetModel()

    def rowCount(  # noqa: N802 - Qt override
        self,
        parent: QModelIndex | QPersistentModelIndex = QModelIndex(),
    ) -> int:
        if parent.isValid():
            return 0
        return len(self._items)

    def data(
        self,
        index: QModelIndex | QPersistentModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if not index.isValid():
            return None
        row = index.row()
        if row < 0 or row >= len(self._items):
            return None
        clean_name, raw_path = self._items[row]
        if role == Qt.ItemDataRole.DisplayRole:
            return clean_name
        if role in (Qt.ItemDataRole.ToolTipRole, Qt.ItemDataRole.UserRole):
            return raw_path
        return None
