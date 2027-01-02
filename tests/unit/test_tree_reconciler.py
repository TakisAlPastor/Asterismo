"""Unit tests for the shared keyed in-place QTreeWidget reconciler."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QTreeWidget, QTreeWidgetItem

from src.core.fingerprinter.library_tree import LibraryNodeKind, LibraryTreeNode
from src.ui.components.tree_reconciler import reconcile_tree_nodes

_META_ROLE: int = int(Qt.ItemDataRole.UserRole) + 3


def _make_archive(
    name: str,
    *,
    key: str | None = None,
    track_count: int = 10,
) -> LibraryTreeNode:
    norm = key or f"archive:/lib/{name}"
    return LibraryTreeNode(
        node_key=norm,
        kind=LibraryNodeKind.ARCHIVE,
        name=name,
        path=Path(f"/lib/{name}"),
        track_count=track_count,
        db_count=1,
    )


def _make_folder(
    name: str,
    children: tuple[LibraryTreeNode, ...] = (),
    *,
    kind: LibraryNodeKind = LibraryNodeKind.DIRECTORY,
    key: str | None = None,
) -> LibraryTreeNode:
    prefix = "root" if kind is LibraryNodeKind.SOURCE_ROOT else "dir"
    norm = key or f"{prefix}:/lib/{name}"
    return LibraryTreeNode(
        node_key=norm,
        kind=kind,
        name=name,
        path=Path(f"/lib/{name}"),
        children=children,
        db_count=sum(c.db_count for c in children),
        track_count=sum(c.track_count for c in children),
    )


def _create_item(node: LibraryTreeNode) -> QTreeWidgetItem:
    item = QTreeWidgetItem([node.name, str(node.track_count)])
    item.setData(0, _META_ROLE, node)
    return item


def _update_item(item: QTreeWidgetItem, node: LibraryTreeNode) -> None:
    item.setText(0, node.name)
    item.setText(1, str(node.track_count))
    item.setData(0, _META_ROLE, node)


def test_reconcile_preserves_item_identity_updates_in_place_and_prunes_obsolete_nodes(
    qapp: QApplication,
) -> None:
    """Reconciliation reuses existing QTreeWidgetItem instances, updates them, and prunes obsolete nodes cleanly."""
    _ = qapp
    tree = QTreeWidget()
    tree.setColumnCount(2)

    a1 = _make_archive("a.pklz", track_count=5)
    b1 = _make_archive("b.pklz", track_count=10)
    c1 = _make_archive("c.pklz", track_count=15)
    folder1 = _make_folder("sub", (a1, b1, c1))
    root1 = _make_folder("DB", (folder1,), kind=LibraryNodeKind.SOURCE_ROOT)

    created_keys: list[str] = []
    updated_keys: list[str] = []

    def on_created(item: QTreeWidgetItem, node: LibraryTreeNode) -> None:
        created_keys.append(node.node_key)
        if node.kind is not LibraryNodeKind.ARCHIVE:
            item.setExpanded(True)

    def update(item: QTreeWidgetItem, node: LibraryTreeNode) -> None:
        updated_keys.append(node.node_key)
        _update_item(item, node)

    initial_map = reconcile_tree_nodes(
        tree,
        (root1,),
        meta_role=_META_ROLE,
        create_item=_create_item,
        update_item=update,
        on_item_created=on_created,
        preserve_order=False,
    )

    assert len(created_keys) == 5
    assert updated_keys == []
    root_item = initial_map[root1.node_key]
    folder_item = initial_map[folder1.node_key]
    b_item = initial_map[b1.node_key]
    assert root_item.isExpanded()
    assert folder_item.isExpanded()

    # Second pass: prune a.pklz and c.pklz (multiple obsolete indices), update b.pklz, add d.pklz
    created_keys.clear()
    updated_keys.clear()

    b2 = _make_archive("b.pklz", track_count=42)
    d2 = _make_archive("d.pklz", track_count=7)
    folder2 = _make_folder("sub", (b2, d2))
    root2 = _make_folder("DB", (folder2,), kind=LibraryNodeKind.SOURCE_ROOT)

    second_map = reconcile_tree_nodes(
        tree,
        (root2,),
        meta_role=_META_ROLE,
        create_item=_create_item,
        update_item=update,
        on_item_created=on_created,
        preserve_order=False,
    )

    # Existing items keep exact Python/Qt identity and expand state
    assert second_map[root2.node_key] is root_item
    assert second_map[folder2.node_key] is folder_item
    assert second_map[b2.node_key] is b_item
    assert b_item.text(1) == "42"
    assert root_item.isExpanded()
    assert folder_item.isExpanded()

    # Only d.pklz was newly created; obsolete a.pklz and c.pklz were pruned
    assert created_keys == [d2.node_key]
    assert set(updated_keys) == {root2.node_key, folder2.node_key, b2.node_key}
    assert folder_item.childCount() == 2
    child_names = {folder_item.child(i).text(0) for i in range(folder_item.childCount())}
    assert child_names == {"b.pklz", "d.pklz"}

    # Third pass: empty desired list prunes all top-level nodes cleanly
    empty_map = reconcile_tree_nodes(
        tree,
        (),
        meta_role=_META_ROLE,
        create_item=_create_item,
        update_item=update,
        on_item_created=on_created,
        preserve_order=False,
    )
    assert empty_map == {}
    assert tree.topLevelItemCount() == 0


def test_reconcile_preserve_order_inserts_without_detaching_ordered_siblings(
    qapp: QApplication,
) -> None:
    """With preserve_order=True, inserting a new sibling in the middle never detaches already-ordered siblings."""
    _ = qapp
    tree = QTreeWidget()
    tree.setColumnCount(2)

    a = _make_archive("a.pklz")
    c = _make_archive("c.pklz")
    root1 = _make_folder("DB", (a, c), kind=LibraryNodeKind.SOURCE_ROOT)

    first_map = reconcile_tree_nodes(
        tree,
        (root1,),
        meta_role=_META_ROLE,
        create_item=_create_item,
        update_item=_update_item,
        preserve_order=True,
    )
    root_item = first_map[root1.node_key]
    a_item = first_map[a.node_key]
    c_item = first_map[c.node_key]
    root_item.setExpanded(True)

    removals: list[tuple[int, int]] = []
    tree.model().rowsAboutToBeRemoved.connect(
        lambda _parent, first, last: removals.append((first, last))
    )

    b = _make_archive("b.pklz")
    root2 = _make_folder("DB", (a, b, c), kind=LibraryNodeKind.SOURCE_ROOT)

    second_map = reconcile_tree_nodes(
        tree,
        (root2,),
        meta_role=_META_ROLE,
        create_item=_create_item,
        update_item=_update_item,
        preserve_order=True,
    )

    assert removals == []
    assert [root_item.child(i).text(0) for i in range(root_item.childCount())] == [
        "a.pklz",
        "b.pklz",
        "c.pklz",
    ]
    assert second_map[a.node_key] is a_item
    assert second_map[c.node_key] is c_item
    assert root_item.isExpanded()


def test_reconcile_preserve_order_move_preserves_recursive_expand_and_selection(
    qapp: QApplication,
) -> None:
    """When preserve_order=True moves an existing folder, nested isExpanded(), currentItem(), and selection survive."""
    _ = qapp
    tree = QTreeWidget()
    tree.setColumnCount(2)

    deep_leaf = _make_archive("deep.pklz", track_count=3)
    inner_expanded = _make_folder("inner_open", (deep_leaf,))
    inner_collapsed = _make_folder(
        "inner_closed", (_make_archive("hidden.pklz", track_count=1),)
    )
    moving_folder = _make_folder("folder_b", (inner_expanded, inner_collapsed))
    first_folder = _make_folder(
        "folder_a", (_make_archive("other.pklz", track_count=2),)
    )

    # Initial order: [folder_a, folder_b]
    first_map = reconcile_tree_nodes(
        tree,
        (first_folder, moving_folder),
        meta_role=_META_ROLE,
        create_item=_create_item,
        update_item=_update_item,
        preserve_order=True,
    )

    moving_item = first_map[moving_folder.node_key]
    inner_open_item = first_map[inner_expanded.node_key]
    inner_closed_item = first_map[inner_collapsed.node_key]
    deep_leaf_item = first_map[deep_leaf.node_key]

    moving_item.setExpanded(True)
    inner_open_item.setExpanded(True)
    inner_closed_item.setExpanded(False)
    tree.setCurrentItem(deep_leaf_item)
    deep_leaf_item.setSelected(True)

    # Reorder top-level folders to [folder_b, folder_a] so folder_b must be moved
    second_map = reconcile_tree_nodes(
        tree,
        (moving_folder, first_folder),
        meta_role=_META_ROLE,
        create_item=_create_item,
        update_item=_update_item,
        preserve_order=True,
    )

    assert [tree.topLevelItem(i).text(0) for i in range(tree.topLevelItemCount())] == [
        "folder_b",
        "folder_a",
    ]
    assert second_map[moving_folder.node_key] is moving_item
    assert second_map[inner_expanded.node_key] is inner_open_item
    assert second_map[deep_leaf.node_key] is deep_leaf_item

    # Recursive expand state preserved accurately (open stays open, closed stays closed)
    assert moving_item.isExpanded() is True
    assert inner_open_item.isExpanded() is True
    assert inner_closed_item.isExpanded() is False

    # currentItem() and selection inside the moved subtree are preserved
    assert tree.currentItem() is deep_leaf_item
    assert deep_leaf_item.isSelected() is True
    assert tree.selectedItems() == [deep_leaf_item]
