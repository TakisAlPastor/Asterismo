# Design

## Context

See `proposal.md` for motivation and `specs/` for behavioral contracts.

Currently:
- `src/ui/views/scanner_view.py` (`_render_database_tree`) groups `PklzCatalogEntry` rows flatly by `prefix_label`, hardcodes 2-level parent/child iteration for checkboxes (`_capture_db_check_states`, `get_selected_database_paths`, `_select_all_databases`, `_deselect_all_databases`), and calls `expandAll()` on every render.
- `src/ui/views/database_catalog_view.py` renders `_tree_widget` as a flat 6-column table (`setRootIsDecorated(False)`) with string-based sorting, a stretched `SHA256` column, a single-row `QHBoxLayout` for `Library Sources` chips, and a Track Inspector (`QListWidget`) without search, metadata summary, or inline action buttons.
- `CatalogRepository` already persists both `library_sources` (`source_path`, `source_type`, `is_builtin`) and `pklz_catalog` (`file_path`, `file_name`, `prefix_label`, `track_count`, `total_hashes`, `file_size_bytes`, `sha256_hash`). `ScannerView` receives `catalog_repo` (and optional `catalog_service=None`).
- `DatabaseCatalogView` enforces a single `list_catalog()` query per `refresh_catalog()` and zero filesystem I/O inside `_apply_filter()` (`tests/unit/test_database_catalog_view.py`).

## Goals / Non-Goals

**Goals:**
- Provide one pure, framework-free domain tree builder (`src/core/fingerprinter/library_tree.py`) shared by Scanner and Database Catalog.
- Guarantee zero main-thread filesystem I/O during tree construction, filtering, and rendering across Windows, Linux, and macOS.
- Keep Light and Dark theme parity, centralized copy (`src/ui/strings.py`), and crisp SVG vector icons (`src/ui/icons.py`) compliant with `DESIGN.md`.
- Define clear public seams for vertical-slice TDD on pure domain logic and behavioral state/lifecycle testing on Qt views.

**Non-Goals:**
- No SQLite schema changes or modifications to `prefix_label` semantics.
- No persistence of `Tree | Flat` mode or tree expand/collapse state across application restarts (session-scoped only).
- No custom `QAbstractItemModel` rewrite of the entire application; keep lightweight `QTreeWidget` + custom sortable item subclass to stay idiomatic and concise.

## Decisions

### 1. Pure In-Memory Library Tree Builder (`src/core/fingerprinter/library_tree.py`)
Create an immutable, PySide6-free domain module exposing:
- `LibraryNodeKind(Enum)`: `SOURCE_ROOT`, `STANDALONE_ROOT`, `DIRECTORY`, `ARCHIVE`.
- `LibraryTreeNode` (frozen dataclass): `node_key: str`, `kind: LibraryNodeKind`, `name: str`, `path: Path | None`, `is_builtin: bool`, `entry: PklzCatalogEntry | None`, `is_available: bool`, `children: tuple[LibraryTreeNode, ...]`, plus rolled-up aggregates (`db_count`, `track_count`, `online_track_count`, `total_hashes`, `file_size_bytes`, `offline_count`).
- `natural_sort_key(text: str) -> tuple[tuple[int, int | str], ...]`: splits runs of digits vs casefolded text so `batch-2.pklz` precedes `batch-10.pklz`.
- `build_library_tree(entries, sources, availability_map, *, builtin_label, standalone_label, case_insensitive=...) -> tuple[LibraryTreeNode, ...]`:
  - Matches each entry to the deepest enclosing `LibrarySourceType.FOLDER` source using **pure lexical path comparison** — using `ntpath.normpath` / `PureWindowsPath` when `case_insensitive=True` (or when Windows drive/UNC syntax is detected) and `posixpath.normpath` / `PurePosixPath` otherwise — requiring strict descendant containment (`len(entry_parts) > len(root_parts)`) to prevent sibling-prefix collisions, and NEVER calling `Path.resolve()`, `exists()`, or `is_file()`.
  - Falls back to `str(source_path)` when a root's `.name` is empty (such as drive roots `D:\` or `/`).
  - Builds intermediate `DIRECTORY` nodes from relative parent parts.
  - Places entries without an enclosing folder source under a single `STANDALONE_ROOT` (`node_key="standalone"`, `path=None`).
  - Omits folder roots with zero entries and omits `STANDALONE_ROOT` when empty.
  - Sorts roots: `is_builtin` first, external folder roots by `natural_sort_key(name)` then normalized path, `STANDALONE_ROOT` last. Inside every folder, sorts child directories before archives, each using `natural_sort_key`.
  - Computes rolled-up metrics bottom-up in a single pass.
- `format_relative_location(entry, sources, *, builtin_label, standalone_label, case_insensitive=...) -> str`: produces compact `Location` strings for Database Catalog's `Flat` mode (e.g., `DB / watzatsong`, `Built-in`, `Standalone`) using the same deepest-source-wins lexical rule.
- Also add a zero-disk-I/O cache lookup path in `CatalogRepository.get_track_cache(file_path, *, resolve_path: bool = True)` and `CatalogService.get_cached_database_track_names(file_path, allow_offline=False, skip_disk_check=False)` so selecting an offline archive in `DatabaseCatalogView` reads `pklz_track_cache` directly using the stored path without calling `Path.resolve()`, `is_file()`, or `stat()`.

*Alternatives considered:*
- *Store parent folder IDs in SQLite*: rejected because it adds schema migration complexity and duplicates information already derivable in O(N) from `library_sources` + `file_path`.
- *Use `Path.resolve().is_relative_to(...)`*: rejected because `Path.resolve()` performs filesystem syscalls that block the Qt main thread on disconnected drives or UNC paths.

### 2. Shared `LibraryTreeWidget`, Sortable Tree Item & Wrapping Chip Layout (`src/ui/components/`)
- Introduce a reusable `LibraryTreeWidget(QTreeWidget)` in `src/ui/components/library_tree_widget.py` shared by `ScannerView._db_tree` and `DatabaseCatalogView._tree_widget`.
  - **Root causes addressed**: In Qt QSS, declaring any `QTreeWidget::branch` subcontrol rule suppresses Qt's native `PE_IndicatorBranch` disclosure arrows (making folders appear non-expandable). Additionally, `QTreeView::drawRow()` fills the selected row's branch gutter with the OS `QPalette.Highlight` color (e.g., red on Linux GTK/Cinnamon) underneath semi-transparent `QTreeWidget::branch:selected { background-color: rgba(...); }`, producing a mismatched colored indent block.
  - **Solution**: Override `drawBranches()` in `LibraryTreeWidget` (with `apply_theme(theme)` synchronization) to paint an opaque blended selection surface (`bg_selected` = `#232e45` Dark / `#e8f0fe` Light; `bg_surface_alt` on hover) seamlessly across the branch gutter and render crisp HiDPI SVG chevrons (`chevron_right` when collapsed, `chevron_down` when expanded from `src/ui/icons.py`, subtly brightened on hover) strictly on nodes with children. Raise `TREE_INDENTATION_PX` to `18` for comfortable single-click hit targets, keep the existing `folder` icon clean across collapsed/expanded states, remove conflicting `QTreeWidget::branch` QSS rules, and set `selection-background-color: {pal.bg_selected}` so OS `QPalette.Highlight` never bleeds on any platform.
- Introduce a small reusable `SortableTreeWidgetItem(QTreeWidgetItem)` in `src/ui/components/library_tree_widget.py` that stores typed sort keys in `Qt.ItemDataRole.UserRole + 1` and overrides `__lt__` so `Tracks`, `Hashes`, and `Size` sort numerically and `Name`/`Location` sort naturally. When comparing two nodes of different kinds (e.g., `DIRECTORY` vs `ARCHIVE`, or `SOURCE_ROOT` vs `STANDALONE_ROOT`), `__lt__` inspects `tree.header().sortIndicatorOrder()` so folders remain above files (and root ordering stays stable) in both ascending and descending sort directions.
- Introduce a compact `FlowLayout(QLayout)` in `src/ui/components/flow_layout.py` for Database Catalog's `Library Sources` chip strip so multiple linked folders wrap cleanly onto a second line at `1120x740` without horizontal overflow or scrollbars.

*Alternatives considered:*
- *Horizontal `QScrollArea` for source chips*: rejected because clipped chips hide linked folders and add cramped horizontal scrollbars inside a compact strip.

### 3. Explicit Recursive Tri-State Checkbox Engine in `ScannerView`
- Do **not** use `Qt.ItemFlag.ItemIsAutoTristate` on parent items. When a folder contains both online archives and disabled/non-checkable `[Offline]` archives, Qt's built-in auto-tristate includes disabled children when computing parent state and can get stuck in `PartiallyChecked`.
- Instead, handle `itemChanged` under `QSignalBlocker`:
  - Leaf `.pklz` items: online leaves have `ItemIsUserCheckable | ItemIsEnabled`; offline leaves omit `ItemIsUserCheckable` (always `Unchecked`, amber foreground).
  - Folder/root items: if a folder has at least one online descendant, toggling it sets all **visible** online descendant leaves to the target check state (and updates `_user_db_check_states`), then recomputes ancestor tri-states bottom-up strictly from online descendants. If a folder has zero online descendants (all children offline), it stays `Unchecked` and non-checkable.
- During initial render and live reloads, seed `self._user_db_check_states.setdefault(entry.file_path, True)` for every online entry (unless already recorded) so filtering before toggling any checkbox never drops hidden online entries from `get_selected_database_paths()`.
- `_capture_db_check_states()` and `get_selected_database_paths()` read from `_user_db_check_states` intersected with current online catalog entries (and recurse tree leaves when syncing from widget changes), ensuring hidden filtered-out items never lose their check state.
- Text filtering in Scanner (and Catalog `Tree` mode) matches both archive filenames and folder/root names: when a folder/root name matches the query, that folder and **all of its descendant archives** stay visible so filtering by `"watzatsong"` shows every archive inside `watzatsong/`.
- Scanner node context menu dispatches by `LibraryNodeKind`: `SOURCE_ROOT` and `DIRECTORY` offer `Check only this folder` and `Reveal in File Manager` (disabled if offline); `STANDALONE_ROOT` (`path=None`) offers `Check only this folder` only (no `Reveal`); `ARCHIVE` offers `Reveal in File Manager` (disabled if offline).
- `ScannerView` fetches sources from `self._catalog_repo.list_sources()` (falling back safely to `[]` if a mock or stub returns non-list) so `catalog_service=None` remains fully supported.

### 4. Session Expand/Collapse State & Filter Restoration
- Track expanded node keys in `self._expanded_node_keys: set[str]` (initially empty, so roots start collapsed).
- Connect `itemExpanded` / `itemCollapsed` to update `_expanded_node_keys` **only when no text filter is active**.
- When a filter query becomes non-empty, auto-expand matching branches without mutating `_expanded_node_keys`; when the filter clears, re-apply `_expanded_node_keys` so the user's exact pre-filter tree state is restored.
- Re-renders during throttled live refreshes (`_render_database_tree` / `_apply_filter`) preserve `_expanded_node_keys`, active selection key, and vertical scroll offset.

### 5. Database Catalog `Tree | Flat`, Clickable Source Chips, and Dual Inspector
- **View mode toggle**: Reuse the existing `class="segmented"` / `class="seg-btn"` pattern (`Tree | Flat`, session-scoped, default `Tree`) in the left pane header beside the search input.
- **Columns**:
  - `Tree`: `["Name", "Tracks", "Hashes", "Size"]` (`Name` stretched; numeric columns right-aligned tabular monospace).
  - `Flat`: `["File Name", "Location", "Tracks", "Hashes", "Size"]` (`File Name` stretched; `Location` interactive/resize-to-contents; numeric columns right-aligned tabular monospace).
- **Source chips**: Store `self._active_source_filter: Path | None = None`. Each chip uses a separate clickable label `QPushButton` isolated from `open_source_btn` and `unlink_source_btn`; clicking the label toggles `_active_source_filter` (highlighted via `[active="true"]` using `accent_subtle` + `border_focus`, while inactive `source-chip-builtin` uses a neutral surface so active vs inactive states remain visually distinct). When active, source-chip filtering matches entries assigned to that root via **deepest-source-wins** consistently in both `Tree` and `Flat` modes. Unlinking the active source clears `_active_source_filter`.
- **Single-query refresh invariant & zero main-thread disk I/O**: `refresh_catalog()` calls `self._service.list_catalog()` once and `self._service.list_sources()` once, caching `self._entries` and `self._sources` in memory. `_apply_filter()` never calls SQLite or filesystem APIs. `_can_copy_to_builtin()` computes containment purely lexically against the cached built-in source in `self._sources` (zero `Path.resolve()` calls). `_open_directory()` removes `folder.mkdir(parents=True, exist_ok=True)` so reveal/open actions never mutate disk or stall on offline/UNC paths.
- **Typed node metadata, availability updates, and `Delete` safety**: Store typed node metadata (`LibraryTreeNode` or `(LibraryNodeKind, node_key, path)`) in `Qt.ItemDataRole.UserRole` so `remove_selected_entry()` (`Delete` shortcut) is a no-op on non-archive nodes and `_on_tree_context_menu()` dispatches cleanly by `LibraryNodeKind`. `_on_availability_probed()` re-renders via `_apply_filter()` and refreshes the active Inspector page so nested `.pklz` leaves, rolled-up folder offline counts, and Inspector badges/button states stay synchronized in `Tree` and `Flat` modes.
- **Dual right-hand Inspector**: Use a `QStackedWidget` with 3 pages inside the flat `class="panel"` right pane (no nested bordered cards):
  1. **Empty page**: centered muted prompt (`CATALOG_EMPTY_INSPECTOR`).
  2. **Archive page**: header with filename + offline badge + inline action buttons (`Reveal` disabled when offline, `Copy to Built-in` enabled only for online external archives, and `Remove` styled with compact `class="ghost-danger"` matching the `30px` height and `12px` font size of sibling `ghost` buttons); compact metadata section featuring a full-width reliable height-for-width wrapped `Path` widget (handling unbroken Windows `\` and POSIX `/` segments with zero vertical clipping at `1120x740`, mouse-selectable with full-path tooltip), abbreviated `SHA-256` (`first8…last8`, keeping the full 64-character digest in `toolTip()` and clipboard on `Copy` so the unbroken hex string never inflates `QStackedWidget.minimumSizeHint()` to `679px`), a parented transient copy-feedback `QTimer` stopped in `request_cancel()` / `shutdown_worker()`, plus `Hashes` and `Size`; live track filter `QLineEdit` (using `CATALOG_SEARCH_PLACEHOLDER`) + track count label (`Registered Tracks: X` / `X of Y matching`); `QListView` backed by a minimal `QAbstractListModel` holding `tuple[tuple[str, str], ...]` (`clean_name`, `raw_path`) returning `clean_name` for `DisplayRole` and `raw_path` for `ToolTipRole`, wrapped by `QSortFilterProxyModel` with a copy-track-name action so 20,000-track archives filter smoothly with zero main-thread lag.
  3. **Folder / Source Root page**: node title + full-width wrapped path using the same reliable wrapped `Path` widget (omitted for `STANDALONE_ROOT`), tabular monospace summary metrics (`Databases`, `Total Tracks`, `Total Hashes`, `Total Size`, `Offline`), and level-scoped buttons: `Open` (disabled when offline), `Sync` (delegating to `start_sync_all()` / `CatalogSyncMode.SYNC_ALL` so offline grace, unchanged skips, and deepest-root deduplication are reused without duplicating sync modes), and `Unlink` (compact `class="ghost-danger"`) on external roots; `Open` and `Sync` (without `Unlink`) on `Built-in Library`; `Open` only on non-root subdirectories; and metrics only (no path, `Open`, `Sync`, or `Unlink`) on `STANDALONE_ROOT`. All Inspector mutation buttons (`Sync`, `Unlink`, `Remove`, `Copy to Built-in`) are gated inside `_set_mutation_controls_enabled()`.

### 6. Impeccable Operate-Mode UI Craft (`DESIGN.md` Parity)
- Add missing 1.75px-stroke SVG icons to `src/ui/icons.py`: `database`, `folder`, `folder_root`, `folder_standalone`, `chevron_right` (for collapsed tree branches alongside `chevron_down`), and `copy` (already exists). Never use Unicode emojis as icons.
- Route all new labels, headers, tooltips, and context-menu entries through `src/ui/strings.py`.
- Polish Dark and Light palettes in `src/ui/theme.py` while preserving Flat Separation, Accent Drop, and Quarantined Semantics:
  - Add opaque `bg_selected` (`#232e45` Dark / `#e8f0fe` Light), `accent_pressed`, and restrained danger hover/pressed tokens (`danger_hover_bg`, `danger_hover_border`, `danger_pressed_bg`).
  - Refine destructive buttons (`class="danger"` for topbar abort controls `Cancel Scan`, `Stop Harvest`, `Cancel Download`; and compact `class="ghost-danger"` for Inspector inline `Remove`/`Unlink`): neutral surface + hairline `1px` neutral border + restrained semantic red text at rest (eliminating translucent red fill and neon red borders), soft crimson tint + muted crimson hairline border on hover, and deeper tint on press.
  - Add missing `QPushButton[class="primary"]:pressed` rule (eliminating gray press flash) and lighten `QPushButton[class="ghost"]` to transparent background + hairline `1px` neutral border at rest (`bg_surface_alt` on hover) so `primary > secondary > ghost` hierarchy reads cleanly.
  - Set `TREE_INDENTATION_PX = 18` and remove conflicting `QTreeWidget::branch` QSS rules in favor of `LibraryTreeWidget.drawBranches()`.

### 7. Threading, Packaging, and Migration Plan
- **Qt Threading**: All background workers (`CatalogSyncWorker`, `CatalogCopyWorker`, `CatalogTrackLoaderWorker`, `MatcherWorker`) remain unchanged in ownership and lifecycle. Tree construction, filtering, and track-list filtering execute purely in memory on cached data with zero disk I/O.
- **PyInstaller Packaging**: Zero new third-party dependencies (stdlib + existing PySide6 only); no `asterismo.spec` changes required.
- **Migration Plan**: No SQLite schema migration is required. Existing V5 databases work immediately on upgrade and rollback cleanly without data transformation.

### 8. Testing & TDD Seams
- **Seam 1 (TDD vertical slices — `tests/unit/test_library_tree.py`)**: Public functions in `src/core/fingerprinter/library_tree.py` (`build_library_tree`, `natural_sort_key`, `format_relative_location`). Catches hierarchy building, deepest-source-wins, empty-root pruning, standalone bucketing, Windows/POSIX lexical normalization, offline rollups, and natural sorting; misses Qt widget rendering.
- **Seam 2 (Behavioral Qt state/lifecycle — `tests/unit/test_scanner_view.py` & `tests/unit/test_library_tree_widget.py`)**: `ScannerView` public API and state (`reload_databases`, `get_selected_database_paths`, recursive tri-state check propagation, offline non-checkability, filter + scoped `All`/`None`, expand-state preservation across live streaming, `Check only this folder`, `catalog_service=None`), plus `LibraryTreeWidget` theme/branch setup and `SortableTreeWidgetItem` / `TrackListModel` behavior.
- **Seam 3 (Behavioral Qt state/lifecycle — `tests/unit/test_database_catalog_view.py`)**: `DatabaseCatalogView` public API and state (`refresh_catalog` single-query invariant, `Tree | Flat` toggle, numeric/natural sorting, clickable source-chip filtering, dual Archive/Folder Inspector including abbreviated SHA-256 display with full-digest tooltip and full-digest clipboard copy, live track search over clean names, offline cached inspection with zero `is_file()` in filter, live-streaming state preservation).
- **Visual / Theme / Responsive Verification**: Verified manually at `1120x740` in Dark and Light themes (no source-text or QSS string-matching unit tests).

## Risks / Trade-offs

- **Main-thread I/O via `Path.resolve()`** → Mitigation: strictly forbid `Path.resolve()`, `exists()`, and `is_file()` in `library_tree.py` and UI filters; cover with monkeypatched `Path.is_file` / `Path.resolve` assertions in unit tests.
- **Qt `ItemIsAutoTristate` glitch with non-checkable offline children** → Mitigation: disable `ItemIsAutoTristate` and manage tri-state propagation explicitly via online-descendant counts.
- **Deeply nested folders narrowing column 0 at `1120x740` in Scanner's 420px right pane** → Mitigation: use compact tree indentation (`setIndentation(14)`), keep only 2 concise columns (`Database / Folder`, numeric `Tracks`), and expose full path via tooltips.
- **Large `.pklz` track lists (10k–20k tracks) stuttering on keystroke filtering** → Mitigation: use `QListView` + `QStringListModel` + `QSortFilterProxyModel` (or throttled in-memory filtering) instead of rebuilding thousands of `QListWidgetItem` widgets per keystroke.
- **Existing unit tests tightly coupled to flat `topLevelItem(i)` traversal** → Mitigation: update affected assertions in `tests/unit/test_scanner_view.py` and `tests/unit/test_database_catalog_view.py` using clean recursive traversal helpers while keeping every existing behavioral guarantee intact.
