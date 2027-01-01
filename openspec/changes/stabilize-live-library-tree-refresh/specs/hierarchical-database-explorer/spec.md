# Spec Delta

## ADDED Requirements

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

## MODIFIED Requirements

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
