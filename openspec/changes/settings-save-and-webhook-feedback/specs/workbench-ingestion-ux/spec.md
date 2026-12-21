# Spec Delta

## MODIFIED Requirements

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
