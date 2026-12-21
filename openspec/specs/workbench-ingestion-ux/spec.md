# workbench-ingestion-ux Specification

## Purpose

Defines the Operate-mode desktop workbench UX for adding audio candidates, managing linked `.pklz` library sources, handling smart drag-and-drop, exporting reports via native Save As dialogs, and simplifying storage settings with full Light and Dark theme parity.

## Requirements

### Requirement: Scanner Explicit Queue, Actionable Empty States, and Smart Drag-and-Drop
The Multi-Engine Scanner view SHALL provide direct file/folder ingestion controls, keyboard shortcuts, actionable empty dropzones for both Candidates and Target Databases, smart drag-and-drop routing, context actions, and native Save As report export without depending on an internal `input` folder.

#### Scenario: Empty Scanner teaches ingestion with actionable dropzones
- **GIVEN** a Multi-Engine Scanner view with zero candidates and zero `.pklz` databases registered
- **WHEN** the view renders in either Dark or Light theme
- **THEN** the Candidate Queue pane SHALL display an actionable empty dropzone with `+ Add Files...` (`Ctrl+O`) and `+ Add Folder...` (`Ctrl+Shift+O`) buttons, and the Target Databases pane SHALL display an actionable empty state with `+ Add .pklz...` and `+ Link Folder...` actions.

#### Scenario: Single-type drag-and-drop routes automatically without modal interruption
- **GIVEN** the Multi-Engine Scanner view accepting drops with some databases previously unchecked by the user
- **WHEN** the user drags and drops audio files or an audio-only folder, OR drops `.pklz` files or a `.pklz`-only folder
- **THEN** the drop target SHALL show a subtle drag-active highlight while hovering, audio drops SHALL ingest into Candidates asynchronously (queuing cleanly if startup verification is in progress), `.pklz` drops SHALL link into the Catalog asynchronously and auto-check only the newly added databases while preserving existing user checkbox states, and unsupported files SHALL log a clear non-blocking notice.

#### Scenario: Mixed folder drop prompts concisely before ingesting
- **GIVEN** a folder containing both supported audio files and `.pklz` databases
- **WHEN** the user drops that folder onto the Multi-Engine Scanner view
- **THEN** a concise prompt SHALL let the user choose between adding audio as candidates, linking the folder as `.pklz` databases, both, or cancelling.

#### Scenario: Export Report opens native Save As dialog defaulting to output directory
- **GIVEN** scanned candidates with matches in Multi-Engine Scanner
- **WHEN** the user triggers Export as CSV, JSON, or Markdown from the Export menu
- **THEN** a native Save As file dialog SHALL open pre-filled with a timestamped filename inside the configured default export folder, writing directly to the chosen path, cancelling the dialog SHALL abort export cleanly without writing a file, and programmatic `export_report(format_type, target_path=...)` calls SHALL remain non-modal.

#### Scenario: Scanner keyboard shortcuts stay scoped to the active Scanner view
- **GIVEN** `Ctrl+O` and `Ctrl+Shift+O` registered for adding candidate files and folders
- **WHEN** the user presses `Ctrl+O` or `Ctrl+Shift+O` while focused in Media Harvester, Database Catalog, or Settings
- **THEN** Scanner's file/folder dialogs SHALL NOT open outside the Scanner view.

### Requirement: Database Catalog Source Strip and Row Context Actions
The Database Catalog view SHALL replace its single archive folder textbox with an inline Library Sources strip, direct `+ Add .pklz...` and `+ Link Folder...` controls, `Sync All`, drag-and-drop support, and row-level actions including metadata-only removal and async copy-to-library.

#### Scenario: Library Sources strip displays built-in and linked external folders
- **GIVEN** a Database Catalog with the built-in library and one linked external `.pklz` folder
- **WHEN** `DatabaseCatalogView` renders
- **THEN** the inline sources strip SHALL show a non-removable `Built-in Library` chip (with an open-folder action) and a removable chip for the linked external folder, and unlinking that chip SHALL remove the source and update both Catalog and Scanner trees.

#### Scenario: Row context menu supports Remove, Reveal, and Copy to Built-in Library
- **GIVEN** an external linked `.pklz` entry selected in `DatabaseCatalogView`
- **WHEN** the user opens the row context menu or presses `Delete`
- **THEN** `Remove from Catalog` (and `Delete`) SHALL remove only the catalog record without deleting the file on disk, `Reveal in File Manager` SHALL open the enclosing directory cross-platform, and `Copy to Built-in Library` SHALL be enabled only for external entries and execute asynchronously off the Qt main thread.

### Requirement: Simplified Storage Settings and Design System Parity
The Settings view SHALL remove the `Input Audio` directory field, present storage locations with both `Browse...` and `Open` buttons, render inline save, persisted credential, and webhook verification feedback pills in an aligned Operate-mode layout, and route all new and touched UI copy, icons, and styles through centralized strings, vector icons, and Light/Dark theme tokens.

#### Scenario: Settings view exposes simplified storage paths without Input Audio
- **GIVEN** the Settings view opened by a user
- **WHEN** the Storage & Output Locations section renders
- **THEN** no `Input Audio` field SHALL appear, the remaining paths (`Built-in Library (.pklz)`, `Harvested Audio Archive`, `Default Export Folder`, `Application Logs`) SHALL each offer `Browse...` and `Open` buttons, and saving settings SHALL update the built-in library source when `db_dir` changes.

#### Scenario: All new UI controls preserve Light and Dark theme parity and centralized strings
- **GIVEN** the updated Scanner, Database Catalog, Settings, and Harvester views
- **WHEN** switching between Dark and Light themes
- **THEN** all dropzones, drag-active borders, source chips, and SVG icons SHALL adapt cleanly to the active palette tokens in `src/ui/theme.py` and `src/ui/icons.py`, and all new user-facing labels and prompts SHALL be sourced from `src/ui/strings.py`.

#### Scenario: Settings inline feedback and credential controls preserve centralized strings and theme parity
- **GIVEN** `SettingsView` rendered in Dark or Light theme at or above the minimum window size (`1120x740`) on Windows, Linux, or macOS
- **WHEN** the topbar save-status pill, the aligned Cloud Recognition & Notifications credential status pills, and the Discord webhook test action row render
- **THEN** all user-facing `SettingsView` labels, tooltips, buttons, and feedback copy SHALL come from `src/ui/strings.py`, semantic status pills SHALL reuse Light/Dark `pill-*` tokens from `src/ui/theme.py` with explicit text labels, disabled controls (including `Testing...`) SHALL drop the primary accent to neutral disabled styling, and the layout SHALL avoid nested bordered cards and horizontal overflow.
