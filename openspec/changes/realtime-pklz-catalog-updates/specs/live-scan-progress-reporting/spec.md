# Spec Delta

## MODIFIED Requirements

### Requirement: Active-Scan Topbar Phase Status and Idle Restraint
During an active identification scan (or an active catalog sync mutation when no identification scan is running), the Scanner SHALL display a concise live status strip indicating the current phase, active database, engine, or variation, and a tabular monospace counter and percentage using centralized UI strings, while hiding the status strip and progress bar whenever both identification scanning and catalog sync mutations are idle.

#### Scenario: Active scan surfaces phase label and tabular counter and percentage
- **GIVEN** a user starts an identification scan in the Scanner
- **WHEN** extraction, database matching, or cloud lookup executes
- **THEN** the active-scan status strip and slim progress bar SHALL become visible, showing the active phase and bare target filename on the left and a tabular monospace counter and percentage on the right.

#### Scenario: Long Scan variation transitions update visible status
- **GIVEN** an active Long Scan synthesizing or matching pitch or speed-drift variations
- **WHEN** a new variation begins processing
- **THEN** the visible status text SHALL update to include the active variation label without cancelling or interrupting the scan.

#### Scenario: Idle, completed, cancelled, and failed states keep chrome uncluttered
- **GIVEN** a scan completes, is cancelled by the user, or terminates with an error with no active catalog sync mutation running
- **WHEN** scan teardown completes
- **THEN** both the active-scan status strip and the slim progress bar SHALL hide so idle Scanner chrome remains uncluttered, while final outcome details remain recorded in the activity log.

#### Scenario: Long filenames or database names preserve minimum window width across platforms
- **GIVEN** a candidate track or `.pklz` archive with a very long filename on Windows, Linux, or macOS at minimum window width
- **WHEN** displayed in the active-scan status strip
- **THEN** the status label SHALL truncate gracefully without expanding the window width or clipping topbar action controls, and SHALL expose the full untruncated text via tooltip.

#### Scenario: Centralized localization copy
- **GIVEN** any active-scan phase label, counter format, percentage format, or cancellation status
- **WHEN** rendered in the Scanner interface
- **THEN** all user-facing strings SHALL originate from the centralized UI strings layer.

#### Scenario: Active identification scan takes precedence over concurrent catalog sync on the shared status strip
- **GIVEN** an active identification scan running concurrently with a `.pklz` catalog sync mutation in `ScannerView` on Windows, Linux, or macOS
- **WHEN** catalog sync emits progress or finishes while the scan is active, OR the scan finishes while the catalog sync mutation is still active
- **THEN** the identification scan SHALL retain ownership of the status strip and slim progress bar while running without being overwritten or prematurely hidden by catalog sync, and if the scan tears down while catalog sync is still active, the status strip and slim progress bar SHALL remain visible displaying the active catalog sync progress until catalog sync also finishes.
