"""Behavioral unit tests for SortableTreeWidgetItem, TrackListModel, and FlowLayout."""
from __future__ import annotations

from PySide6.QtCore import QSortFilterProxyModel, Qt
from PySide6.QtWidgets import QApplication, QPushButton, QTreeWidget, QWidget

from src.core.config.models import ThemeMode
from src.core.fingerprinter.library_tree import LibraryNodeKind, natural_sort_key
from src.ui.components.flow_layout import FlowLayout
from src.ui.components.library_tree_widget import (
    LibraryTreeWidget,
    SortableTreeWidgetItem,
    TrackListModel,
    sort_group_for_node,
)
from src.ui.theme import TREE_INDENTATION_PX


def test_sortable_tree_item_numeric_and_natural_sorting_asc_and_desc(
    qapp: QApplication,
) -> None:
    """Numeric columns sort by number and name sorts naturally in both ascending and descending order."""
    _ = qapp
    tree = QTreeWidget()
    tree.setColumnCount(3)
    tree.setHeaderLabels(["Name", "Tracks", "Size"])
    tree.setSortingEnabled(True)

    item_a = SortableTreeWidgetItem(
        ["batch-10.pklz", "100", "2.0 MB"],
        sort_group=sort_group_for_node(LibraryNodeKind.ARCHIVE),
    )
    item_a.set_sort_key(0, natural_sort_key("batch-10.pklz"))
    item_a.set_sort_key(1, 100)
    item_a.set_sort_key(2, 2_000_000)

    item_b = SortableTreeWidgetItem(
        ["batch-2.pklz", "20", "900 KB"],
        sort_group=sort_group_for_node(LibraryNodeKind.ARCHIVE),
    )
    item_b.set_sort_key(0, natural_sort_key("batch-2.pklz"))
    item_b.set_sort_key(1, 20)
    item_b.set_sort_key(2, 900_000)

    tree.addTopLevelItems([item_a, item_b])

    # Ascending by Tracks: 20 before 100 (string sort would invert "100" < "20")
    tree.sortItems(1, Qt.SortOrder.AscendingOrder)
    assert [tree.topLevelItem(i).text(0) for i in range(2)] == [
        "batch-2.pklz",
        "batch-10.pklz",
    ]

    # Descending by Tracks: 100 before 20
    tree.sortItems(1, Qt.SortOrder.DescendingOrder)
    assert [tree.topLevelItem(i).text(0) for i in range(2)] == [
        "batch-10.pklz",
        "batch-2.pklz",
    ]

    # Ascending by Size: 900 KB before 2.0 MB
    tree.sortItems(2, Qt.SortOrder.AscendingOrder)
    assert [tree.topLevelItem(i).text(0) for i in range(2)] == [
        "batch-2.pklz",
        "batch-10.pklz",
    ]

    # Ascending by Name: batch-2 before batch-10
    tree.sortItems(0, Qt.SortOrder.AscendingOrder)
    assert [tree.topLevelItem(i).text(0) for i in range(2)] == [
        "batch-2.pklz",
        "batch-10.pklz",
    ]

    # Descending by Name: batch-10 before batch-2
    tree.sortItems(0, Qt.SortOrder.DescendingOrder)
    assert [tree.topLevelItem(i).text(0) for i in range(2)] == [
        "batch-10.pklz",
        "batch-2.pklz",
    ]


def test_sortable_tree_item_keeps_folders_above_files_and_root_order_stable_both_directions(
    qapp: QApplication,
) -> None:
    """Folders remain above files and root priority stays fixed in both ascending and descending sort."""
    _ = qapp
    tree = QTreeWidget()
    tree.setColumnCount(2)
    tree.setHeaderLabels(["Name", "Tracks"])
    tree.setSortingEnabled(True)

    builtin = SortableTreeWidgetItem(
        ["Built-in Library", "5"],
        sort_group=sort_group_for_node(LibraryNodeKind.SOURCE_ROOT, is_builtin=True),
    )
    builtin.set_sort_key(0, natural_sort_key("Built-in Library"))
    builtin.set_sort_key(1, 5)

    ext_alpha = SortableTreeWidgetItem(
        ["Alpha", "50"],
        sort_group=sort_group_for_node(LibraryNodeKind.SOURCE_ROOT, is_builtin=False),
    )
    ext_alpha.set_sort_key(0, natural_sort_key("Alpha"))
    ext_alpha.set_sort_key(1, 50)

    ext_beta = SortableTreeWidgetItem(
        ["Beta", "10"],
        sort_group=sort_group_for_node(LibraryNodeKind.SOURCE_ROOT, is_builtin=False),
    )
    ext_beta.set_sort_key(0, natural_sort_key("Beta"))
    ext_beta.set_sort_key(1, 10)

    standalone = SortableTreeWidgetItem(
        ["Standalone Files", "999"],
        sort_group=sort_group_for_node(LibraryNodeKind.STANDALONE_ROOT),
    )
    standalone.set_sort_key(0, natural_sort_key("Standalone Files"))
    standalone.set_sort_key(1, 999)

    sub_folder = SortableTreeWidgetItem(
        ["z_folder", "1"],
        sort_group=sort_group_for_node(LibraryNodeKind.DIRECTORY),
    )
    sub_folder.set_sort_key(0, natural_sort_key("z_folder"))
    sub_folder.set_sort_key(1, 1)

    child_file = SortableTreeWidgetItem(
        ["a_file.pklz", "100"],
        sort_group=sort_group_for_node(LibraryNodeKind.ARCHIVE),
    )
    child_file.set_sort_key(0, natural_sort_key("a_file.pklz"))
    child_file.set_sort_key(1, 100)
    ext_alpha.addChildren([child_file, sub_folder])

    tree.addTopLevelItems([standalone, ext_beta, builtin, ext_alpha])

    # Ascending by Tracks: Built-in first, Beta(10) before Alpha(50), Standalone last; folder before file
    tree.sortItems(1, Qt.SortOrder.AscendingOrder)
    assert [tree.topLevelItem(i).text(0) for i in range(4)] == [
        "Built-in Library",
        "Beta",
        "Alpha",
        "Standalone Files",
    ]
    assert [ext_alpha.child(i).text(0) for i in range(2)] == ["z_folder", "a_file.pklz"]

    # Descending by Tracks: Built-in STILL first, Alpha(50) before Beta(10), Standalone STILL last; folder STILL before file
    tree.sortItems(1, Qt.SortOrder.DescendingOrder)
    assert [tree.topLevelItem(i).text(0) for i in range(4)] == [
        "Built-in Library",
        "Alpha",
        "Beta",
        "Standalone Files",
    ]
    assert [ext_alpha.child(i).text(0) for i in range(2)] == ["z_folder", "a_file.pklz"]


def test_track_list_model_displays_clean_names_and_preserves_raw_path_tooltips(
    qapp: QApplication,
) -> None:
    """TrackListModel serves clean bare filenames for DisplayRole and raw paths for ToolTipRole."""
    _ = qapp
    model = TrackListModel()
    raw_tracks = [
        r"C:\rips\Unknown 1986.mp3",
        "/home/user/music/Demo.flac",
        "AlreadyBare.wav",
    ]
    model.set_tracks(raw_tracks)

    assert model.rowCount() == 3
    assert model.data(model.index(0, 0), Qt.ItemDataRole.DisplayRole) == "Unknown 1986.mp3"
    assert model.data(model.index(0, 0), Qt.ItemDataRole.ToolTipRole) == r"C:\rips\Unknown 1986.mp3"
    assert model.data(model.index(1, 0), Qt.ItemDataRole.DisplayRole) == "Demo.flac"
    assert model.data(model.index(1, 0), Qt.ItemDataRole.ToolTipRole) == "/home/user/music/Demo.flac"
    assert model.data(model.index(2, 0), Qt.ItemDataRole.DisplayRole) == "AlreadyBare.wav"

    proxy = QSortFilterProxyModel()
    proxy.setSourceModel(model)
    proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
    proxy.setFilterFixedString("1986")

    assert proxy.rowCount() == 1
    idx = proxy.index(0, 0)
    assert proxy.data(idx, Qt.ItemDataRole.DisplayRole) == "Unknown 1986.mp3"
    assert proxy.data(idx, Qt.ItemDataRole.ToolTipRole) == r"C:\rips\Unknown 1986.mp3"


def test_flow_layout_wraps_chips_when_width_is_constrained(qapp: QApplication) -> None:
    """FlowLayout increases height and wraps widgets onto multiple lines when narrow."""
    _ = qapp
    container = QWidget()
    layout = FlowLayout(container, margin=4, h_spacing=6, v_spacing=6)
    buttons = [QPushButton(f"Source Folder {i}", container) for i in range(6)]
    for btn in buttons:
        btn.setFixedSize(110, 26)
        layout.addWidget(btn)

    wide_height = layout.heightForWidth(800)
    narrow_height = layout.heightForWidth(260)
    assert narrow_height > wide_height

    container.resize(260, narrow_height)
    layout.activate()
    y_positions = {btn.geometry().y() for btn in buttons}
    assert len(y_positions) >= 2
    assert all(btn.geometry().right() <= 260 for btn in buttons)


def test_library_tree_widget_renders_branches_and_syncs_theme(
    qapp: QApplication,
) -> None:
    """LibraryTreeWidget syncs theme, uses TREE_INDENTATION_PX, and paints expandable branches cleanly."""
    _ = qapp
    tree = LibraryTreeWidget(theme=ThemeMode.DARK)
    assert tree.theme == ThemeMode.DARK
    assert tree.indentation() == TREE_INDENTATION_PX
    assert tree.uniformRowHeights() is True

    tree.setColumnCount(2)
    tree.setHeaderLabels(["Name", "Tracks"])

    root = SortableTreeWidgetItem(["DB", "10"])
    child_folder = SortableTreeWidgetItem(["watzatsong", "10"])
    leaf = SortableTreeWidgetItem(["pack-1.pklz", "10"])
    child_folder.addChild(leaf)
    root.addChild(child_folder)
    tree.addTopLevelItem(root)

    tree.resize(360, 220)
    tree.show()

    # Collapsed root paint
    pixmap_collapsed = tree.grab()
    assert not pixmap_collapsed.isNull()

    # Expanded nested branch with selected child paint in both Dark and Light themes
    root.setExpanded(True)
    child_folder.setExpanded(True)
    tree.setCurrentItem(leaf)
    pixmap_dark = tree.grab()
    assert not pixmap_dark.isNull()

    tree.apply_theme(ThemeMode.LIGHT)
    assert tree.theme == ThemeMode.LIGHT
    pixmap_light = tree.grab()
    assert not pixmap_light.isNull()

    tree.close()
