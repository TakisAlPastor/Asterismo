# live-scan-progress-reporting Specification

## Purpose

Provides real-time, step-by-step progress calculation, borderless slim progress bar rendering, and visible active-scan phase status in the Scanner workbench across single-track and batch scans.

## Requirements

### Requirement: Monotonic Step-Based Scan Progress Calculation
Identification scans MUST compute total work units upfront across active stages and advance progress monotonically from 0% to 100% as extraction, database matching, cloud engine queries, and Long Scan synthesis steps complete, crediting skipped work when early-stop or error skipping occurs.

#### Scenario: Single-candidate Quick Scan advances per stage and per database
- **GIVEN** a single candidate audio track and `D` target `.pklz` databases in Quick Scan mode
- **WHEN** the identification scan executes
- **THEN** progress SHALL report fingerprint extraction start and completion and SHALL advance incrementally across target databases `1..D` rather than remaining at 0% until the entire run finishes.

#### Scenario: Batch scan reports progress across parallel extraction, outer-database matching, and cloud queries
- **GIVEN** a batch of `C > 1` candidate tracks, `D` target `.pklz` databases, and enabled cloud recognition engines
- **WHEN** the batch scan executes
- **THEN** progress SHALL advance as candidate fingerprints are extracted, SHALL report each target database `1..D` as it starts and finishes with balanced phase weighting so large candidate counts do not jump near 100% before database matching, and SHALL advance across cloud queries.

#### Scenario: Long Scan and Both modes advance through variations, local matching, and permitted cloud queries
- **GIVEN** a scan in Long or Both mode with configured pitch and speed-drift variations
- **WHEN** the Long Scan phase executes
- **THEN** progress SHALL advance across variation synthesis and extraction, outer-database local matching, and any permitted cloud variation queries.

#### Scenario: Early-stop advances progress monotonically to completion
- **GIVEN** early-stop enabled and a conclusive match found before all databases, cloud engines, or Long Scan phases finish
- **WHEN** remaining work for matched candidates is skipped
- **THEN** skipped work units SHALL be credited immediately so progress never moves backward and reaches 100% cleanly on scan completion.

#### Scenario: Missing, corrupt, or quota-exhausted targets do not stall progress
- **GIVEN** a scan encountering missing or unreadable `.pklz` archives or failing or quota-exhausted cloud engines
- **WHEN** those targets are skipped
- **THEN** progress SHALL still advance through their budgeted work units and complete at 100%.

#### Scenario: Zero-work or empty-variation edge cases complete safely
- **GIVEN** a scan configured with zero non-zero Long Scan variations or no available cloud engines
- **WHEN** progress is computed and reported
- **THEN** progress calculation SHALL avoid division-by-zero errors and complete cleanly at 100%.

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

### Requirement: Borderless Slim Progress Bar Rendering Across Themes and DPI Scales
The Scanner's slim progress indicator SHALL use a dedicated borderless 4px visual variant with full Light and Dark palette parity so the fill remains crisp and unclipped across Windows, Linux, and macOS DPI scales without altering standard-height progress bars in other views.

#### Scenario: Borderless 4px progress bar renders cleanly in Light and Dark themes
- **GIVEN** the application is running in either Light or Dark theme
- **WHEN** an identification scan is active
- **THEN** the slim progress bar SHALL render borderless at 4px height using the active theme's neutral track color and primary accent fill.

#### Scenario: High-DPI scaling preserves visible fill across Windows, Linux, and macOS
- **GIVEN** 100%, 125%, 150%, or 200% display scaling on Windows, Linux, or macOS
- **WHEN** scan progress advances from 1% to 100%
- **THEN** zero-border and zero-radius styling SHALL prevent vertical border clipping and keep the progress fill visibly proportional.

#### Scenario: Standard progress bars in other views remain unchanged
- **GIVEN** another workbench view using the standard full-height progress bar with text overlay
- **WHEN** the slim progress variant is applied to the Scanner
- **THEN** standard progress bars SHALL retain their full height, border, and readable percentage text.

### Requirement: Responsive Cancellation and Clean Lifecycle Teardown
Cancelling an active scan or closing the window mid-scan SHALL update visible status promptly, disconnect progress signals cleanly, and restore idle UI controls without orphaned background work.

#### Scenario: User cancellation updates status and restores idle state
- **GIVEN** an active identification scan in progress
- **WHEN** the user triggers Cancel
- **THEN** the visible status SHALL immediately indicate cancellation in progress, cooperative cancellation SHALL halt subsequent stages and databases, and teardown SHALL re-enable Start Scan while hiding the status strip and slim progress bar.

#### Scenario: Window close mid-scan shuts down cleanly without dangling progress signals
- **GIVEN** an active identification scan emitting live progress updates
- **WHEN** the application window closes
- **THEN** progress signals SHALL be disconnected, cancellation SHALL be requested, and background worker teardown SHALL complete within the bounded shutdown timeout without UI errors.
