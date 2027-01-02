"""Shared keyed in-place QTreeWidget reconciler for live library tree refreshes."""
from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import QItemSelectionModel
from PySide6.QtWidgets import QTreeWidget, QTreeWidgetItem

from src.core.fingerprinter.library_tree import LibraryNodeKind, LibraryTreeNode


def _child_count(parent: QTreeWidget | QTreeWidgetItem) -> int:
    if isinstance(parent, QTreeWidget):
        return parent.topLevelItemCount()
    return parent.childCount()


def _child_at(parent: QTreeWidget | QTreeWidgetItem, index: int) -> QTreeWidgetItem | None:
    if isinstance(parent, QTreeWidget):
        return parent.topLevelItem(index)
    return parent.child(index)


def _take_child(parent: QTreeWidget | QTreeWidgetItem, index: int) -> QTreeWidgetItem | None:
    if isinstance(parent, QTreeWidget):
        return parent.takeTopLevelItem(index)
    return parent.takeChild(index)


def _add_child(parent: QTreeWidget | QTreeWidgetItem, item: QTreeWidgetItem) -> None:
    if isinstance(parent, QTreeWidget):
        parent.addTopLevelItem(item)
    else:
        parent.addChild(item)


def _insert_child(
    parent: QTreeWidget | QTreeWidgetItem,
    index: int,
    item: QTreeWidgetItem,
) -> None:
    if isinstance(parent, QTreeWidget):
        parent.insertTopLevelItem(index, item)
    else:
        parent.insertChild(index, item)


def _index_of_child(
    parent: QTreeWidget | QTreeWidgetItem,
    item: QTreeWidgetItem,
) -> int:
    if isinstance(parent, QTreeWidget):
        return parent.indexOfTopLevelItem(item)
    return parent.indexOfChild(item)


def _snapshot_subtree_state(
    tree: QTreeWidget,
    root: QTreeWidgetItem,
) -> tuple[list[QTreeWidgetItem], list[QTreeWidgetItem], QTreeWidgetItem | None]:
    """Recursively capture expanded items, selected items, and currentItem inside root."""
    expanded: list[QTreeWidgetItem] = []
    selected: list[QTreeWidgetItem] = []
    current = tree.currentItem()
    saved_current: QTreeWidgetItem | None = None

    stack: list[QTreeWidgetItem] = [root]
    while stack:
        node_item = stack.pop()
        if node_item.isExpanded():
            expanded.append(node_item)
        if node_item.isSelected():
            selected.append(node_item)
        if current is node_item:
            saved_current = node_item
        for idx in range(node_item.childCount() - 1, -1, -1):
            child = node_item.child(idx)
            if child is not None:
                stack.append(child)

    return expanded, selected, saved_current


def _restore_subtree_state(
    tree: QTreeWidget,
    expanded: Sequence[QTreeWidgetItem],
    selected: Sequence[QTreeWidgetItem],
    saved_current: QTreeWidgetItem | None,
) -> None:
    """Restore recursively captured expand, currentItem, and selection state after a move."""
    for item in expanded:
        item.setExpanded(True)
    if saved_current is not None:
        tree.setCurrentItem(
            saved_current,
            0,
            QItemSelectionModel.SelectionFlag.NoUpdate,
        )
    for item in selected:
        item.setSelected(True)


def _move_child(
    tree: QTreeWidget,
    parent: QTreeWidget | QTreeWidgetItem,
    from_index: int,
    to_index: int,
) -> None:
    """Move a direct child from from_index to to_index while preserving subtree UI state."""
    if from_index == to_index or from_index < 0:
        return
    item = _child_at(parent, from_index)
    if item is None:
        return
    expanded, selected, saved_current = _snapshot_subtree_state(tree, item)
    taken = _take_child(parent, from_index)
    if taken is None:
        return
    _insert_child(parent, to_index, taken)
    _restore_subtree_state(tree, expanded, selected, saved_current)


def _node_key_of(item: QTreeWidgetItem, meta_role: int) -> str | None:
    raw = item.data(0, meta_role)
    if isinstance(raw, LibraryTreeNode):
        return raw.node_key
    return None


def _reconcile_level(
    tree: QTreeWidget,
    parent: QTreeWidget | QTreeWidgetItem,
    desired_nodes: Sequence[LibraryTreeNode],
    *,
    meta_role: int,
    create_item: Callable[[LibraryTreeNode], QTreeWidgetItem],
    update_item: Callable[[QTreeWidgetItem, LibraryTreeNode], None],
    on_item_created: Callable[[QTreeWidgetItem, LibraryTreeNode], None] | None,
    preserve_order: bool,
    result_map: dict[str, QTreeWidgetItem],
) -> None:
    desired_keys = {node.node_key for node in desired_nodes}
    existing_by_key: dict[str, QTreeWidgetItem] = {}

    # Prune obsolete or unkeyed direct children in reverse index order to avoid index shifts.
    for idx in range(_child_count(parent) - 1, -1, -1):
        child = _child_at(parent, idx)
        if child is None:
            continue
        key = _node_key_of(child, meta_role)
        if key is None or key not in desired_keys or key in existing_by_key:
            _take_child(parent, idx)
            continue
        existing_by_key[key] = child

    for target_index, node in enumerate(desired_nodes):
        item = existing_by_key.get(node.node_key)
        if item is not None:
            if preserve_order:
                current_index = _index_of_child(parent, item)
                if current_index != target_index:
                    _move_child(tree, parent, current_index, target_index)
            update_item(item, node)
        else:
            item = create_item(node)
            if preserve_order:
                _insert_child(parent, target_index, item)
            else:
                _add_child(parent, item)
            if on_item_created is not None:
                on_item_created(item, node)

        result_map[node.node_key] = item

        if node.kind is not LibraryNodeKind.ARCHIVE:
            _reconcile_level(
                tree,
                item,
                node.children,
                meta_role=meta_role,
                create_item=create_item,
                update_item=update_item,
                on_item_created=on_item_created,
                preserve_order=preserve_order,
                result_map=result_map,
            )


def reconcile_tree_nodes(
    tree: QTreeWidget,
    desired_nodes: Sequence[LibraryTreeNode],
    *,
    meta_role: int,
    create_item: Callable[[LibraryTreeNode], QTreeWidgetItem],
    update_item: Callable[[QTreeWidgetItem, LibraryTreeNode], None],
    on_item_created: Callable[[QTreeWidgetItem, LibraryTreeNode], None] | None = None,
    preserve_order: bool = True,
) -> dict[str, QTreeWidgetItem]:
    """Reconcile a QTreeWidget in place against desired LibraryTreeNodes keyed by node_key.

    Returns a mapping of every reconciled node_key to its live QTreeWidgetItem.
    """
    result_map: dict[str, QTreeWidgetItem] = {}
    _reconcile_level(
        tree,
        tree,
        desired_nodes,
        meta_role=meta_role,
        create_item=create_item,
        update_item=update_item,
        on_item_created=on_item_created,
        preserve_order=preserve_order,
        result_map=result_map,
    )
    return result_map
