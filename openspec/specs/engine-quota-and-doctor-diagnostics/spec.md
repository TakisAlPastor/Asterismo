# engine-quota-and-doctor-diagnostics Specification

## Purpose

Defines accurate UI synchronization for the AudioTag quota circuit-breaker state in the scanner view and reliable subprocess exit-code diagnostics for the vendored `audfprint` probe in the dependency doctor.

## Requirements

### Requirement: AudioTag Quota Circuit-Breaker UI State Synchronization
When refreshing credential and engine availability status, the scanner view SHALL inspect the AudioTag adapter's `is_quota_exhausted` state so an exhausted credit balance or invalid/expired API key activates the quota-exhausted badge and disables the AudioTag engine.

#### Scenario: Exhausted AudioTag adapter disables engine and displays Quota Exhausted badge
- **GIVEN** a configured AudioTag API key and an active AudioTag adapter whose `is_quota_exhausted` property is `True`
- **WHEN** the scanner view refreshes credential status (on initialization, view show, or after scan worker teardown)
- **THEN** the AudioTag status badge SHALL display `"Quota Exhausted"`, the AudioTag checkbox SHALL be disabled and unchecked with a quota-exhausted tooltip, and AudioTag SHALL be excluded from enabled scan engines.

#### Scenario: Non-exhausted AudioTag adapter with configured key remains enabled
- **GIVEN** a configured AudioTag API key and an active AudioTag adapter whose `is_quota_exhausted` property is `False`
- **WHEN** the scanner view refreshes credential status
- **THEN** the AudioTag status badge SHALL display `"Configured"` and the AudioTag checkbox SHALL remain enabled.

#### Scenario: Missing AudioTag key without exhaustion displays Key Missing
- **GIVEN** no configured AudioTag API key and no exhausted AudioTag adapter
- **WHEN** the scanner view refreshes credential status
- **THEN** the AudioTag status badge SHALL display `"Key Missing"`, the AudioTag checkbox SHALL be disabled and unchecked, and AudioTag SHALL be excluded from enabled scan engines.

#### Scenario: Other cloud adapters do not trigger AudioTag quota exhaustion
- **GIVEN** active Shazam or AcoustID adapters without an exhausted AudioTag adapter
- **WHEN** the scanner view refreshes credential status
- **THEN** AudioTag quota exhaustion SHALL evaluate to `False`.

### Requirement: Audfprint Probe Exit-Code Diagnostics
After verifying the vendored `audfprint` directory, required files, and integrity markers, the dependency doctor SHALL evaluate the `--version` probe exit code, reporting `OK` only on exit code `0` and `BROKEN` with diagnostic details on any non-zero exit code or execution error.

#### Scenario: Zero exit code reports OK with extracted version
- **GIVEN** a valid vendored `audfprint` directory containing all required files and integrity markers and a `--version` probe returning exit code `0` with stdout `"20150406"`
- **WHEN** `check_audfprint()` executes on Windows, Linux, or macOS
- **THEN** it SHALL return `DependencyState.OK` with version `"20150406"`.

#### Scenario: Non-zero probe exit code with stderr reports BROKEN
- **GIVEN** a valid vendored `audfprint` directory containing all required files and integrity markers and a `--version` probe returning non-zero exit code `1` with stderr `"ImportError: broken"`
- **WHEN** `check_audfprint()` executes
- **THEN** it SHALL return `DependencyState.BROKEN` with `details` including both the non-zero return code `1` and `"ImportError: broken"`.

#### Scenario: Non-zero probe exit code with empty stderr falls back to stdout or generic context
- **GIVEN** a valid vendored `audfprint` directory and a `--version` probe returning non-zero exit code `2` with empty stderr and error output on stdout (or empty output)
- **WHEN** `check_audfprint()` executes
- **THEN** it SHALL return `DependencyState.BROKEN` with `details` including return code `2` and the captured stdout or a non-empty fallback message.

#### Scenario: Subprocess execution exception or timeout reports BROKEN
- **GIVEN** a valid vendored `audfprint` directory and a probe execution that raises an exception (such as `OSError`, `TimeoutExpired`, or `RuntimeError`)
- **WHEN** `check_audfprint()` executes
- **THEN** it SHALL return `DependencyState.BROKEN` with the exception message recorded in `details`.

#### Scenario: Probe-failure unit test genuinely exercises subprocess execution
- **GIVEN** unit test fixtures for `check_audfprint()` verifying probe failures
- **WHEN** each required file is populated with its integrity marker string verbatim rather than character-split lines
- **THEN** the integrity-marker check SHALL pass and the mocked subprocess runner SHALL be invoked exactly once to verify non-zero exit-code handling.
