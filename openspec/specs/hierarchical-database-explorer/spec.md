# hierarchical-database-explorer Specification

## Purpose

Provides a shared, filesystem-mirrored `.pklz` library hierarchy across Multi-Engine Scanner and Database Catalog, with deterministic ordering, recursive tri-state selection, dual Tree/Flat catalog browsing, and archive/folder inspection.

## Requirements

### Requirement: Filesystem-Mirrored Library Hierarchy and Deterministic Ordering
The system SHALL organize indexed `.pklz` archives into a pure in-memory folder hierarchy mirroring linked root sources and nested subdirectories without virtual prefix-group nodes, placing standalone linked files under a `Standalone Files` root only when present, omitting empty roots, resolving overlapping linked folders by deepest enclosing root, sorting naturally with folders before files, and normalizing paths lexically without filesystem I/O.

#### Scenario: Nested linked folders render 1:1 with natural ordering and rolled-up metrics
- **GIVEN** a linked root folder `DB` containing a subdirectory `watzatsong` with `watzatsong-10.pklz`, `watzatsong-2.pklz`, and a nested folder `archive` containing `extra.pklz`, plus a built-in library containing `builtin.pklz` and an empty linked folder `EmptyRoot`
- **WHEN** the library hierarchy is built in memory on Windows, Linux, or macOS
- **THEN** `Built-in Library` SHALL appear first followed by `DB` (with `EmptyRoot` omitted), `DB` SHALL expand to `watzatsong` which SHALL list subdirectory `archive` before files `watzatsong-2.pklz` then `watzatsong-10.pklz`, and every folder node SHALL expose aggregated database count, track count, online track count, hash count, total size, and offline count without executing disk syscalls.

#### Scenario: Overlapping nested linked folders deduplicate by deepest root
- **GIVEN** both `DB/` and `DB/watzatsong/` registered as linked folder sources and an archive `DB/watzatsong/pack-1.pklz` indexed in the catalog
- **WHEN** the library hierarchy is constructed
- **THEN** `pack-1.pklz` SHALL appear exactly once under the `watzatsong` root source and SHALL NOT be duplicated or double-counted under `DB`.

#### Scenario: Standalone files and cross-platform lexical path matching avoid disk I/O
- **GIVEN** a catalog containing a standalone `.pklz` outside any folder source and an offline archive under a linked Windows drive path with mixed casing (or a POSIX path with differing case)
- **WHEN** the library hierarchy is constructed while the external drive or path is unreachable
- **THEN** standalone archives SHALL group under a `Standalone Files` root placed after folder sources, Windows path matching SHALL match linked roots case-insensitively while POSIX matching SHALL remain case-sensitive, and zero filesystem existence or resolution calls SHALL occur.

### Requirement: Recursive Tri-State Scanner Selection and Scoped Filtering
Multi-Engine Scanner SHALL present the Target `.pklz` Databases pane as a collapsible multi-level folder tree starting collapsed at roots with clickable disclosure chevrons, seamless theme-consistent selection across indentation, recursive tri-state checkboxes, offline locking, live filtering with scoped `All`/`None`, session expand-state memory, and node context actions.

#### Scenario: Multi-level tri-state checkboxes exclude offline archives from armed selection
- **GIVEN** a linked root `DB` containing subdirectory `watzatsong` with two online `.pklz` archives and one `[Offline]` archive
- **WHEN** the user toggles the checkbox on `DB` or `watzatsong`
- **THEN** all online descendant `.pklz` archives SHALL toggle together, the `[Offline]` archive SHALL remain unchecked and non-checkable in amber text, the parent folder checkbox SHALL reflect checked/partial/unchecked state based strictly on its online descendants, and the armed summary SHALL count only checked online archives and their tracks.

#### Scenario: Filtering auto-expands matches, preserves hidden checks, and scopes All/None
- **GIVEN** Scanner displaying roots `DB` (with `watzatsong/pack-1.pklz` checked) and `Built-in Library` (with `retro.pklz` checked) collapsed at roots
- **WHEN** the user types `watzatsong` into the database filter, clicks `None`, and then clears the filter
- **THEN** matching folder names SHALL retain all descendant archives under that folder and auto-expand matching branches during filtering, `None` SHALL uncheck only visible matching online databases (`pack-1.pklz`) while preserving `retro.pklz` as checked, and clearing the filter SHALL restore the user's prior expand/collapse state.

#### Scenario: Context menu supports checking only one folder and revealing on disk
- **GIVEN** a multi-root Scanner tree with folders `DB/watzatsong`, `Built-in Library`, and a virtual `Standalone Files` root
- **WHEN** the user invokes the context menu on `watzatsong` and triggers `Check only this folder`, or opens the context menu on an online folder/file vs an offline item or `Standalone Files`
- **THEN** `Check only this folder` SHALL check all online archives inside `watzatsong` and uncheck all other archives across the tree, `Reveal in File Manager` SHALL open the existing target directory cross-platform without creating directories on disk and SHALL be omitted or disabled for offline items and `Standalone Files`, and destructive unlink or delete actions SHALL remain excluded from Scanner.

### Requirement: Database Catalog Dual Tree and Flat Navigation with Numeric Sorting
Database Catalog SHALL provide a session-scoped `Tree | Flat` segmented toggle defaulting to `Tree`, rendering explicit single-click disclosure chevrons on expandable folder/root nodes and continuous theme-consistent selection across indentation without OS highlight bleed in `Tree` mode, rolled-up folder metrics in `Tree` mode, a relative `Location` column in `Flat` mode, and true numeric and natural sorting across all columns in both modes.

#### Scenario: Tree and Flat modes display distinct columns and true numeric sorting
- **GIVEN** Database Catalog populated with `DB/watzatsong/batch-2.pklz` (20 tracks, 900 KB) and `DB/watzatsong/batch-10.pklz` (100 tracks, 2.0 MB)
- **WHEN** the user views `Tree` mode (`Name`, `Tracks`, `Hashes`, `Size`) and toggles to `Flat` mode (`File Name`, `Location`, `Tracks`, `Hashes`, `Size`) and sorts by `Tracks`, `Size`, or `Name`
- **THEN** `Tree` mode SHALL start collapsed at roots showing rolled-up folder totals, `Flat` mode SHALL show `DB / watzatsong` in `Location`, sorting by `Tracks` or `Size` SHALL order numerically (`20` before `100`, `900 KB` before `2.0 MB`), and sorting by name SHALL order naturally (`batch-2.pklz` before `batch-10.pklz`).

#### Scenario: Offline archives remain inspectable in both Tree and Flat modes
- **GIVEN** an indexed `.pklz` archive whose file is currently offline on disk with cached track names in SQLite
- **WHEN** the user views Database Catalog in either `Tree` or `Flat` mode and selects the offline entry
- **THEN** the entry SHALL remain visible with an `[Offline]` indicator in amber text and selecting it SHALL still display its cached metadata and cached track list with an offline badge without disk I/O.

### Requirement: Database Catalog Dual Archive and Folder Inspector
Database Catalog's right-hand Inspector SHALL adapt to the active tree selection: displaying compact metadata (wrapped path without clipping, abbreviated SHA-256 with full-hash tooltip and copy action), inline archive actions, and a live clean-name track filter when an archive is selected, or a folder/root summary with scoped actions when a folder or source root is selected, and SHALL synchronize live during catalog refreshes without disrupting active user filters.

#### Scenario: Selecting a .pklz archive shows metadata header, inline actions, and live track search
- **GIVEN** a `.pklz` archive selected in Database Catalog containing tracks stored with mixed Windows/POSIX paths (such as `C:\rips\Unknown 1986.mp3` and `/home/user/Demo.flac`)
- **WHEN** the Inspector renders and the user filters tracks by `1986`, copies the SHA-256 digest, or copies a track name
- **THEN** the Inspector SHALL display inline `Reveal` (enabled only when online and never creating directories on disk), `Copy to Built-in` (enabled only for online external archives), and `Remove` actions alongside full path wrapped cleanly without vertical clipping at minimum window width (`1120x740`) across Windows and POSIX paths, hashes, size, and an abbreviated SHA-256 digest (first 8 and last 8 hex characters) exposing the full 64-character hash in its tooltip and copying the full 64-character digest on click, and the track list SHALL filter in memory over clean bare filenames (preserving raw path in tooltip) with a copy-track-name action.

#### Scenario: Selecting a root source, subfolder, or Standalone Files displays aggregated summary and scoped actions
- **GIVEN** Database Catalog in `Tree` mode with external root `DB` containing subfolder `watzatsong`, `Built-in Library`, and a virtual `Standalone Files` root
- **WHEN** the user selects `DB`, then selects `watzatsong`, then selects `Built-in Library`, then selects `Standalone Files`
- **THEN** the Inspector SHALL display aggregated database count, total tracks, total hashes, total size, and offline count (plus full path for filesystem-backed nodes), offering `Open`, `Sync` (running library sync), and `Unlink` on external root `DB`, `Open` and `Sync` (without `Unlink`) on `Built-in Library`, `Open` only on non-root subfolder `watzatsong`, and summary metrics only (without path, `Open`, `Sync`, or `Unlink`) on `Standalone Files`.

#### Scenario: Minimum window size and cross-platform tree affordances
- **GIVEN** Multi-Engine Scanner and Database Catalog rendered at minimum window size (`1120x740`) in Dark or Light theme on Windows, Linux, or macOS with nested folders and long archive/folder paths
- **WHEN** the user browses collapsed/expanded folders, selects indented tree rows, and inspects an archive or folder in the Inspector
- **THEN** expandable folder and root nodes SHALL display clickable disclosure chevrons (`▸`/`▾`) with continuous opaque row selection across the indented branch area (free of OS highlight color bleed), long Windows and POSIX paths in both Archive and Folder Inspectors SHALL wrap cleanly with zero vertical clipping, and Inspector inline destructive actions (`Remove`, `Unlink`) SHALL align in height with sibling inline buttons.

#### Scenario: Live catalog refreshes update a selected folder Inspector in place
- **GIVEN** Database Catalog in `Tree` mode with a linked folder root, nested subfolder, or `Standalone Files` node selected in the right-hand Folder Inspector
- **WHEN** new `.pklz` archives stream into that subtree, existing archives are updated or removed, or availability changes during live indexing or availability probing
- **THEN** the Folder Inspector SHALL immediately update its displayed database count, total tracks, total hashes, total size, offline count, and enabled action states without losing the active tree selection or performing synchronous disk I/O on the UI thread.

#### Scenario: Live catalog refreshes preserve active Archive Inspector track filters and update changed archives
- **GIVEN** Database Catalog with a `.pklz` archive selected and the user actively filtering its track list in the Archive Inspector
- **WHEN** an unrelated `.pklz` archive streams in during live indexing, OR when the selected archive itself is re-indexed or transitions between offline and online
- **THEN** unrelated updates SHALL leave the Archive Inspector's active track filter, track list, and copy feedback untouched, updates to the selected archive SHALL refresh its metadata header, offline badge, action buttons, and track list while preserving and re-applying the active track filter text, and removal or filtering out of the selected node SHALL transition the Inspector to its empty state.

### Requirement: Memory-Safe Hover and Branch Rendering Across Structural Tree Mutations
The shared library tree widget MUST track hovered rows using lifecycle-safe model references that invalidate automatically on model resets, row removals, and layout changes, preventing invalid visual-rect lookups, stale hover highlights, or native crashes across Windows, Linux, and macOS.

#### Scenario: Rapid hover, expand, clear, and leave cycles under structural resets never crash
- **GIVEN** a library tree widget displaying nested folders and `.pklz` archives on Windows, Linux, or macOS with pointer hover active over a nested row
- **WHEN** the tree undergoes rapid full clears, row removals, or repopulations (including while widget signals are blocked) interleaved with pointer movement, branch expansion, painting, and pointer leave events
- **THEN** the widget SHALL invalidate stale hover references automatically without dereferencing freed tree items, SHALL skip invalid or empty repaint regions safely, and SHALL complete all pointer and paint events without native crashes or runtime errors.

#### Scenario: Model resets, row removals, and sort layout changes clear stale hover highlights
- **GIVEN** a library tree widget with an active hover highlight on a folder or archive row
- **WHEN** the underlying tree resets, removes the hovered row, or reorders rows via column sorting
- **THEN** stale hover state SHALL be cleared cleanly and the branch gutter SHALL repaint without leaving a lingering hover highlight on a shifted or removed row.
