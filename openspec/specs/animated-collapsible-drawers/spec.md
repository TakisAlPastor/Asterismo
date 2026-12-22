# animated-collapsible-drawers Specification

## Purpose

Provides reusable, interruptible height-animated progressive-disclosure drawers with synchronized directional chevron indicators, hidden-at-rest focus hygiene, and cross-platform Light and Dark theme parity for secondary option panels.

## Requirements

### Requirement: Interruptible Height-Animated Progressive-Disclosure Drawer
Progressive-disclosure option drawers SHALL support smooth height-animated expansion (180 ms decelerating curve) and faster collapse (140 ms ease-in-out curve), maintain a synchronous logical expanded state with immediate state-change notifications, hide when settled in the collapsed state, release height constraints once expanded, handle mid-flight interruption cleanly, and support an instant zero-duration transition mode.

#### Scenario: Drawer initializes collapsed, hidden, and excluded from keyboard focus
- **GIVEN** a newly constructed collapsible drawer containing interactive form controls
- **WHEN** the host view renders without user interaction
- **THEN** the drawer's logical expanded state SHALL be collapsed (`False`), the drawer SHALL be hidden with a height cap of `0`, no double `1px` hairline border SHALL appear beneath the top action bar, and child controls inside the drawer SHALL be excluded from keyboard `Tab` focus order.

#### Scenario: Expanding animates height smoothly and releases height limit on completion
- **GIVEN** a collapsed collapsible drawer with animations enabled
- **WHEN** the drawer is expanded
- **THEN** the drawer SHALL become visible immediately, update its logical expanded state to `True`, emit its state-change notification synchronously, animate its height from `0` to the natural height of its inner content container over `180 ms` with a decelerating ease-out curve, and release its maximum height constraint to unconstrained upon completion so High-DPI scaling, dynamic status badges, or window resizing never clip content.

#### Scenario: Collapsing animates faster than expansion and hides at rest
- **GIVEN** an expanded collapsible drawer with animations enabled
- **WHEN** the drawer is collapsed
- **THEN** the drawer SHALL update its logical expanded state to `False`, emit its state-change notification synchronously, animate its height from its current height to `0` over `140 ms` with an ease-in-out curve, and hide itself with a height cap of `0` upon completion so hidden controls leave the keyboard `Tab` focus order and no double bottom border remains.

#### Scenario: Rapid mid-flight toggle interrupts smoothly without locking height
- **GIVEN** a collapsible drawer currently mid-way through either an expand or collapse animation
- **WHEN** the user triggers a toggle in the opposite direction before the active animation completes
- **THEN** the drawer SHALL stop the in-flight animation cleanly, flip its logical expanded state and emit its state-change notification synchronously, animate smoothly from its current intermediate height to the new target height without jumping, and settle to the proper final visibility and height limit (unconstrained if expanded, hidden at `0` if collapsed).

#### Scenario: Instant zero-duration mode settles state synchronously
- **GIVEN** a collapsible drawer configured with animations disabled or toggled with instant mode requested
- **WHEN** the drawer is expanded or collapsed
- **THEN** the drawer SHALL synchronously update its logical expanded state, emit its state-change notification, set its final visibility (`True` when expanded, `False` when collapsed), and apply its final height limit (unconstrained when expanded, `0` when collapsed) without waiting on animation timers.

#### Scenario: Idempotent transitions, empty content, and mid-animation teardown fail safely
- **GIVEN** a collapsible drawer on Windows, Linux, or macOS
- **WHEN** the drawer is set to its already-active logical state, holds empty or zero-height content, or has its host window closed and destroyed while an animation is in flight
- **THEN** redundant state requests SHALL be a no-op without emitting duplicate state-change notifications, empty content SHALL settle cleanly without negative or invalid heights, and mid-animation teardown SHALL stop and dispose of the animation without raising dangling callback or C++ object errors.

### Requirement: Scanner and Harvester Drawer Integration with Directional Chevrons
Multi-Engine Scanner (`Advanced Options`) and Media Harvester (`Harvest Options`) SHALL use the collapsible drawer for their progressive-disclosure option panels paired with synchronized leading directional chevron icons and centralized drawer labels, while leaving the main window Log Console splitter behavior untouched.

#### Scenario: Scanner Advanced Options drawer toggles with synchronized leading chevron
- **GIVEN** the Multi-Engine Scanner view initialized in its default state
- **WHEN** the user clicks the `Advanced Options` toggle button to open and then clicks again to close
- **THEN** the button SHALL start unchecked with a leading down-chevron and collapsed drawer, opening SHALL check the button, immediately switch to a leading up-chevron, and reveal the active engines and scan guardrail controls, and closing SHALL uncheck the button, immediately restore the leading down-chevron, and collapse the drawer.

#### Scenario: Harvester Options drawer toggles with synchronized chevron and centralized labels
- **GIVEN** the Media Harvester view initialized in its default state
- **WHEN** the user clicks the `Harvest Options` toggle button to open, adjusts drawer controls, and clicks again to close
- **THEN** the toggle button SHALL display centralized copy with a leading down-chevron when collapsed and up-chevron when expanded, the drawer SHALL present centralized labels for browser cookies, keep downloaded audio, split long audio, threshold, and segment controls while preserving their settings persistence behavior, and collapsing SHALL hide the drawer and restore the down-chevron.

#### Scenario: Programmatic drawer state changes synchronize toggle buttons without feedback loops
- **GIVEN** a Multi-Engine Scanner or Media Harvester view whose drawer state is changed programmatically rather than by clicking the toggle button
- **WHEN** the drawer transitions between collapsed and expanded states
- **THEN** the associated toggle button's checked state and leading chevron icon SHALL synchronize with the drawer's logical state without re-triggering duplicate transitions or signal feedback loops.

#### Scenario: Log Console splitter behavior remains unaffected
- **GIVEN** the main application window with its vertical splitter housing the view stack and the collapsible Log Console
- **WHEN** the user toggles the Log Console open or closed or drags the splitter handle
- **THEN** the Log Console SHALL continue to be managed directly by the main window splitter without height animation interference.

### Requirement: Cross-Platform Light and Dark Theme Parity for Drawer Controls
Drawer toggle chevron icons and flat hairline drawer surfaces in both Multi-Engine Scanner and Media Harvester SHALL render with distinct collapsed and expanded tint contrast, update immediately across live Light, Dark, and System theme changes, and preserve unclipped layouts across Windows, Linux, and macOS.

#### Scenario: Collapsed and expanded chevrons and flat drawer borders maintain palette parity
- **GIVEN** Multi-Engine Scanner or Media Harvester rendered in either Dark or Light theme
- **WHEN** the drawer toggle button and expanded drawer are displayed
- **THEN** the leading `13px` chevron icon SHALL use the active palette's secondary text color when collapsed (`chevron_down`) and primary text color when expanded (`chevron_up`), and the drawer surface SHALL separate cleanly via a flat `1px` bottom hairline border without drop shadows or nested bordered cards.

#### Scenario: Live theme switching propagates to both Scanner and Harvester drawers
- **GIVEN** the application running with both Multi-Engine Scanner and Media Harvester views instantiated
- **WHEN** the user switches the interface theme in Settings between Dark, Light, or System and saves
- **THEN** both Multi-Engine Scanner and Media Harvester SHALL immediately re-tint their drawer toggle chevron icons to match the newly active palette without requiring an application restart.

#### Scenario: Expanded drawers preserve layout integrity across platforms and display scaling
- **GIVEN** Multi-Engine Scanner and Media Harvester rendered at or above the minimum window size (`1120x740`) under standard or High-DPI display scaling on Windows, Linux, or macOS
- **WHEN** the user expands `Advanced Options` or `Harvest Options` and resizes the window while the drawer remains open
- **THEN** all drawer controls SHALL remain fully visible without vertical clipping or horizontal overflow, and the drawer height SHALL adapt cleanly to any layout or DPI recalculation.
