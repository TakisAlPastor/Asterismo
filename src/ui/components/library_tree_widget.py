"""Shared Qt tree sorting item and virtualized track list model for library views."""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from PySide6.QtCore import (
    QAbstractListModel,
    QEvent,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QRect,
    Qt,
)
from PySide6.QtGui import QColor, QCursor, QMouseEvent, QPainter
from PySide6.QtWidgets import QTreeWidget, QTreeWidgetItem, QWidget

from src.core.config.models import ThemeMode
from src.core.fingerprinter.library_tree import LibraryNodeKind, natural_sort_key
from src.ui import icons
from src.ui.theme import TREE_INDENTATION_PX, get_palette

SORT_KEY_ROLE: int = int(Qt.ItemDataRole.UserRole) + 1
SORT_GROUP_ROLE: int = int(Qt.ItemDataRole.UserRole) + 2

_CHEVRON_ICON_SIZE_PX: int = 12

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


class LibraryTreeWidget(QTreeWidget):
    """Theme-aware QTreeWidget with crisp HiDPI SVG disclosure chevrons and seamless branch selection."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        theme: ThemeMode = ThemeMode.DARK,
    ) -> None:
        super().__init__(parent)
        self._theme: ThemeMode = theme
        self._hovered_index: QPersistentModelIndex = QPersistentModelIndex()
        self.setIndentation(TREE_INDENTATION_PX)
        self.setUniformRowHeights(True)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)

        model = self.model()
        if model is not None:
            model.modelAboutToBeReset.connect(self._clear_hovered_index)
            model.modelReset.connect(self._clear_hovered_index)
            model.rowsAboutToBeRemoved.connect(self._clear_hovered_index)
            model.layoutAboutToBeChanged.connect(self._clear_hovered_index)
            model.layoutChanged.connect(self._sync_hovered_index_from_cursor)
            model.rowsRemoved.connect(self._sync_hovered_index_from_cursor)

    @property
    def theme(self) -> ThemeMode:
        """Return the currently synchronized theme mode."""
        return self._theme

    @property
    def hovered_index(self) -> QModelIndex:
        """Return the currently hovered column-0 model index, or an invalid index if none."""
        return (
            QModelIndex(self._hovered_index)
            if self._hovered_index.isValid()
            else QModelIndex()
        )

    def apply_theme(self, theme: ThemeMode) -> None:
        """Synchronize branch selection and chevron colors with the active theme."""
        self._theme = theme
        self.viewport().update()

    def _clear_hovered_index(self, *_args: object) -> None:
        """Invalidate cached hover index before or during structural model mutations."""
        had_hover = self._hovered_index.isValid()
        self._hovered_index = QPersistentModelIndex()
        viewport = self.viewport()
        if had_hover and viewport is not None:
            viewport.update()

    def _sync_hovered_index_from_cursor(self, *_args: object) -> None:
        """Re-sync hovered row from the live cursor after layout changes or row removals."""
        viewport = self.viewport()
        if viewport is None or not viewport.underMouse():
            return
        local_pos = viewport.mapFromGlobal(QCursor.pos())
        idx = self.indexAt(local_pos)
        normalized = idx.siblingAtColumn(0) if idx.isValid() else QModelIndex()
        old_idx = (
            QModelIndex(self._hovered_index)
            if self._hovered_index.isValid()
            else QModelIndex()
        )
        if normalized != old_idx:
            self._hovered_index = (
                QPersistentModelIndex(normalized)
                if normalized.isValid()
                else QPersistentModelIndex()
            )
            if old_idx.isValid():
                old_rect = self._row_update_rect(old_idx)
                if not old_rect.isEmpty():
                    viewport.update(old_rect)
            if normalized.isValid():
                new_rect = self._row_update_rect(normalized)
                if not new_rect.isEmpty():
                    viewport.update(new_rect)

    def _row_update_rect(self, index: QModelIndex) -> QRect:
        """Compute full-width viewport rectangle covering branch gutter and row cells."""
        if not index.isValid():
            return QRect()
        vrect = self.visualRect(index)
        if vrect.isEmpty():
            return QRect()
        return QRect(0, vrect.top(), self.viewport().width(), vrect.height())

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override
        super().mouseMoveEvent(event)
        idx = self.indexAt(event.position().toPoint())
        normalized = idx.siblingAtColumn(0) if idx.isValid() else QModelIndex()
        old_idx = (
            QModelIndex(self._hovered_index)
            if self._hovered_index.isValid()
            else QModelIndex()
        )
        if normalized != old_idx:
            self._hovered_index = (
                QPersistentModelIndex(normalized)
                if normalized.isValid()
                else QPersistentModelIndex()
            )
            if old_idx.isValid():
                old_rect = self._row_update_rect(old_idx)
                if not old_rect.isEmpty():
                    self.viewport().update(old_rect)
            if normalized.isValid():
                new_rect = self._row_update_rect(normalized)
                if not new_rect.isEmpty():
                    self.viewport().update(new_rect)

    def leaveEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt override
        super().leaveEvent(event)
        if self._hovered_index.isValid():
            old_idx = QModelIndex(self._hovered_index)
            self._hovered_index = QPersistentModelIndex()
            old_rect = self._row_update_rect(old_idx)
            if not old_rect.isEmpty():
                self.viewport().update(old_rect)
        else:
            self._hovered_index = QPersistentModelIndex()

    def drawBranches(  # noqa: N802 - Qt override
        self,
        painter: QPainter,
        rect: QRect,
        index: QModelIndex,
    ) -> None:
        """Paint seamless opaque branch selection and crisp SVG chevrons on expandable nodes."""
        if rect.isEmpty() or rect.width() <= 0 or not index.isValid():
            return

        pal = get_palette(self._theme)
        row_index = index.siblingAtColumn(0)
        sel_model = self.selectionModel()
        is_selected = sel_model is not None and sel_model.isSelected(row_index)
        is_hovered = (
            self._hovered_index.isValid()
            and row_index == QModelIndex(self._hovered_index)
        )

        painter.save()
        if is_selected:
            painter.fillRect(rect, QColor(pal.bg_selected))
        elif is_hovered:
            painter.fillRect(rect, QColor(pal.bg_surface_alt))

        # Extend the subtle 1px bottom row separator seamlessly across the branch gutter.
        painter.fillRect(
            rect.left(),
            rect.bottom(),
            rect.width(),
            1,
            QColor(pal.border_subtle),
        )

        model = self.model()
        if model is not None and model.hasChildren(row_index):
            indent = max(self.indentation(), 1)
            indicator_width = min(indent, rect.width())
            indicator_x = rect.right() - indicator_width + 1
            icon_name = "chevron_down" if self.isExpanded(row_index) else "chevron_right"
            chevron_color = (
                pal.text_primary if (is_hovered or is_selected) else pal.text_secondary
            )
            dpr = max(1.0, float(self.devicePixelRatioF()))
            pixel_size = max(1, int(round(_CHEVRON_ICON_SIZE_PX * dpr)))
            pixmap = icons.get_svg_pixmap(icon_name, chevron_color, pixel_size)
            target_x = indicator_x + (indicator_width - _CHEVRON_ICON_SIZE_PX) // 2
            target_y = rect.top() + (rect.height() - _CHEVRON_ICON_SIZE_PX) // 2
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.drawPixmap(
                QRect(target_x, target_y, _CHEVRON_ICON_SIZE_PX, _CHEVRON_ICON_SIZE_PX),
                pixmap,
            )

        painter.restore()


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
