# lightweight-pklz-metadata-inspection Specification

## Purpose

Provides metadata-only `.pklz` acoustic database inspection without allocating the full hash table array, cross-service coordination for heavy full-table loads, and bounded diagnostic buffering for streaming subprocess execution across Windows, Linux, and macOS.

## Requirements

### Requirement: Metadata-Only .pklz Inspection Without Full Table Allocation
The system SHALL extract `.pklz` archive metadata (`names`, `counts`, `hashesperid`, `hashbits`, `depth`, `maxtimebits`/`maxtime`, `ht_version`, and `params`) by streaming through the pickle payload while skipping allocation of the `table` array across pickle protocols 2–5, with safe allowlisted fallback for protocol 0, `.mat` files, or unusual valid layouts.

#### Scenario: Metadata inspection matches full load stats bit-for-bit across protocols 0–5 without allocating table
- **GIVEN** a valid gzip-compressed `.pklz` archive serialized with pickle protocol 0, 2, 3, 4, or 5 (or an uncompressed intermediate pickle), using either `numpy.core.*` or `numpy._core.*` prefixes and either bare `hash_table` or package `src.core.fingerprinter.audfprint.hash_table` module paths
- **WHEN** metadata-only inspection runs on Windows, Linux, or macOS
- **THEN** extracted `names`, `counts`, `hashesperid`, `hashbits`, `depth`, `maxtimebits`, `ht_version`, `params`, `total_hashes`, `stored_hashes`, and `dropped_hashes` SHALL match full archive loading identically, the `table` array buffer SHALL be skipped without full-table allocation for protocols 2–5, and zero `numpy.core` deprecation warnings SHALL be emitted.

#### Scenario: Catalog inspection and uncached track listing avoid full HashTable allocation
- **GIVEN** an uncached or newly added `.pklz` archive on Windows, Linux, or macOS, including archives whose `params` dictionary contains a `"table"` key or nested strings
- **WHEN** catalog inspection or uncached track listing reads the archive from disk
- **THEN** metadata and track names SHALL be extracted through lightweight metadata inspection without instantiating a full `HashTable`, SQLite track cache SHALL be backfilled when the archive is cataloged, and non-table metadata entries named `"table"` SHALL NOT be skipped.

#### Scenario: Pathological oversized pickle frame does not buffer the full table payload
- **GIVEN** a valid protocol 4 or 5 `.pklz` archive whose `FRAME` opcode declares a frame size exceeding the configured streaming chunk bound
- **WHEN** lightweight metadata inspection reads the archive
- **THEN** the reader SHALL bypass full-frame read-ahead buffering for that oversized frame and still extract identical metadata without allocating the full table buffer.

#### Scenario: Unusual valid layout or .mat archive falls back safely to allowlisted full load
- **GIVEN** a legacy `.mat` archive or a valid `.pklz` archive whose pickle layout requires fallback (such as memo-shared buffer reuse outside `table`)
- **WHEN** archive inspection runs
- **THEN** inspection SHALL fall back to the allowlisted full loader coordinated through the heavy-load gate, whereas security rejections SHALL NEVER trigger fallback.

#### Scenario: Legacy ht_version below compatibility threshold or missing file raises domain error
- **GIVEN** a missing `.pklz` path, an archive with `ht_version` below the minimum compatible version, or a corrupted gzip/pickle stream on Windows, Linux, or macOS
- **WHEN** archive inspection or track listing executes
- **THEN** the service SHALL raise its typed domain error cleanly and deterministically close any opened file handles before returning.

### Requirement: Cross-Service Heavy .pklz Load Coordination
Core services SHALL coordinate concurrent heavy full-table `.pklz` loads and builds across local matching, in-process and subprocess compilation/assembly, and full-load inspection fallbacks so at most one heavy hash table operation holds the shared slot at a time, while executing strictly off the UI thread and honoring cooperative cancellation.

#### Scenario: Concurrent heavy scanner load and builder compilation serialize without overlapping full tables
- **GIVEN** a shared memory coordinator injected across local matching, fingerprint building, and catalog fallback inspection on Windows, Linux, or macOS
- **WHEN** a local match database load and an in-process or subprocess (`new` or `assemble`) compilation run concurrently on separate worker threads
- **THEN** at most one heavy operation SHALL hold the shared slot at any instant, while lightweight metadata inspection and multi-part `extract` worker phases SHALL proceed without acquiring the heavy slot.

#### Scenario: Waiting heavy operation aborts promptly on cooperative cancellation
- **GIVEN** worker thread A holding the heavy-load slot and worker thread B waiting to acquire it with a `cancel_event`
- **WHEN** `cancel_event` is set while thread B is waiting
- **THEN** thread B SHALL wake within the configured poll interval, raise its service-specific cancellation error without acquiring the slot, and leave thread A unblocked and deadlock-free.

#### Scenario: Same-thread reentrant acquisition and exception cleanup prevent self-deadlock and slot leaks
- **GIVEN** a worker thread already holding the heavy-load slot or encountering an unhandled exception during a heavy operation
- **WHEN** the same thread re-enters heavy-load acquisition or exits with an error
- **THEN** same-thread reentrancy SHALL succeed without self-deadlocking and exiting the outermost scope SHALL deterministically release the slot so waiting threads proceed.

### Requirement: Bounded Streaming Subprocess Diagnostic Buffers
Streaming subprocess execution SHALL bound retained stdout and stderr diagnostic buffers to a configurable tail window when a line-streaming callback is provided, while delivering every stdout line in order to the callback and preserving full retention by default when no streaming callback is attached.

#### Scenario: Streaming callback receives all lines while returned stdout and stderr retain only bounded tails
- **GIVEN** a subprocess emitting thousands of stdout and stderr lines on Windows, Linux, or macOS executed with a line-streaming callback and default or explicit positive retention cap
- **WHEN** streaming completes normally or exits with a non-zero return code
- **THEN** the callback SHALL receive every stdout line in exact order, returned `stdout` SHALL retain at most the configured tail line count, and returned `stderr` SHALL remain bounded for failure diagnostics.

#### Scenario: Zero retention cap omits stdout buffering without suppressing callback or stderr diagnostics
- **GIVEN** a streaming subprocess invoked with `max_retained_lines=0` and a line-streaming callback
- **WHEN** the subprocess emits stdout and stderr lines
- **THEN** the callback SHALL still receive every stdout line in order, returned `stdout` SHALL be empty, and bounded `stderr` diagnostics SHALL remain available.

#### Scenario: No-callback streaming preserves full output and invalid negative cap is rejected
- **GIVEN** a streaming subprocess call with no line callback and `max_retained_lines=None`, or a call with a negative `max_retained_lines`
- **WHEN** the call is invoked
- **THEN** the no-callback call SHALL retain complete stdout and stderr output for backwards compatibility, and a negative retention cap SHALL raise `ValueError` before spawning any subprocess.
