# discord-scan-notifications Specification

## Purpose

Delivers consolidated per-candidate Discord webhook scan summaries with automatic hybrid Markdown attachments, deterministic match ranking and grouping, cross-platform path sanitization, and secret-safe delivery reliability.

## Requirements

### Requirement: One Consolidated Notification Per Completed Scanned Audio
The system SHALL dispatch at most one Discord webhook notification per completed scanned audio candidate when a webhook URL is configured and the candidate produces at least one match. Candidates with zero matches SHALL remain silent, and candidates cancelled mid-scan SHALL NOT emit partial notifications.

#### Scenario: Single candidate scan with multiple matches sends one summary
- **GIVEN** a configured Discord webhook URL and a single scanned audio candidate that matches across multiple databases, engines, or Long Scan variations
- **WHEN** the candidate finishes scanning without cancellation
- **THEN** the system SHALL dispatch exactly one Discord webhook message containing the consolidated summary for that candidate while continuing to emit real-time UI match events and logs during scanning

#### Scenario: Candidate with zero matches remains silent
- **GIVEN** a configured Discord webhook URL and a scanned audio candidate (or direct summary dispatch) with zero matches
- **WHEN** the candidate finishes scanning or summary dispatch is invoked with an empty match collection
- **THEN** the system SHALL return without dispatching any Discord webhook request or performing HTTP I/O

#### Scenario: Multi-candidate batch dispatches per completed candidate immediately
- **GIVEN** a configured Discord webhook URL and a batch of multiple audio candidates where some produce matches and others produce zero matches
- **WHEN** each candidate completes its scan lifecycle (either after Quick Scan or after Long Scan)
- **THEN** the system SHALL immediately dispatch one Discord webhook summary for each completed candidate with matches and skip zero-match candidates

#### Scenario: Mid-scan cancellation suppresses partial summaries without dropping completed candidates
- **GIVEN** a configured Discord webhook URL and an active batch scan where candidate A has already completed with matches and candidate B is interrupted mid-scan after partial hits
- **WHEN** the user cancels the scan
- **THEN** the system SHALL allow candidate A's already-scheduled summary to complete delivery and SHALL NOT dispatch any partial summary for cancelled candidate B

#### Scenario: Local-only legacy scan path uses the same per-candidate summary behavior
- **GIVEN** a configured Discord webhook URL and a local-only scan producing multiple matches for a candidate
- **WHEN** the candidate finishes matching
- **THEN** the system SHALL dispatch exactly one consolidated Discord summary for that candidate instead of one message per match

### Requirement: Match Ranking, Grouping, and Variation Provenance
The system SHALL rank all matches for a candidate by confidence descending, then aligned hashes descending, with deterministic tie-breaking. In the Embed, the system SHALL group duplicate hits sharing the same normalized clean track name, engine, and database/source, displaying the highest-ranked hit with an extra-hit count while keeping cross-engine and cross-database matches separate.

#### Scenario: Cloud and local matches rank by confidence then aligned hashes
- **GIVEN** a completed candidate with a cloud match at 98% confidence (0 aligned hashes), a local match at 88% confidence (22 aligned hashes), and a local match at 88% confidence (26 aligned hashes)
- **WHEN** the Discord summary is constructed
- **THEN** the cloud match (98%) SHALL rank first, followed by the 26-hash local match, followed by the 22-hash local match

#### Scenario: Repeated Long Scan variations collapse in the Embed while cross-engine hits stay separate
- **GIVEN** a candidate where the same track matched in the same local database across four Long Scan variations (`Raw Audio`, `+0.5 st`, `-0.5 st`, `+2%`) and also matched in a cloud engine
- **WHEN** the Embed summary is rendered
- **THEN** the four local hits SHALL collapse into one Embed entry showing the highest-ranked hit plus an indicator of 3 additional variations, and the cloud match SHALL appear as a separate Embed entry

#### Scenario: Variation provenance is read from persisted match metadata safely
- **GIVEN** matches whose metadata JSON includes a non-raw variation label, omits the variation key, contains non-dict JSON, contains a non-string or whitespace-only variation value, or contains malformed JSON
- **WHEN** the summary is built
- **THEN** non-raw variation labels SHALL be shown on the corresponding match entry, `Raw Audio` SHALL be omitted from Embed rows to reduce noise, and missing, non-dict, non-string, blank, or malformed metadata SHALL safely fall back to `Raw Audio` without raising an error

### Requirement: Hybrid Embed and Automatic Markdown Attachment
The system SHALL render up to 10 unique match groups inline in the Embed within a safe character budget below Discord's embed limits. The system SHALL automatically attach a full Markdown (`.md`) file containing all ungrouped raw hits in the same webhook request only when unique groups exceed 10 or the Embed description reaches its safe character budget.

#### Scenario: Ten or fewer unique groups send a JSON Embed without attachment
- **GIVEN** a completed candidate with 14 raw matches across Long Scan variations that collapse into 6 unique `(track, engine, database)` groups fitting within the safe Embed character budget
- **WHEN** the Discord summary is dispatched
- **THEN** the system SHALL send a single JSON webhook request with the Embed only and SHALL NOT attach a Markdown file

#### Scenario: More than ten unique groups trigger an automatic Markdown attachment
- **GIVEN** a completed candidate whose matches produce 12 unique `(track, engine, database)` groups
- **WHEN** the Discord summary is dispatched
- **THEN** the system SHALL send a single `multipart/form-data` webhook request containing the Embed with the top 10 unique groups, a notice naming the attached file, and a `.md` attachment listing all ungrouped raw hits in ranked order

#### Scenario: Long track names hitting the safe Embed character budget trigger an attachment early
- **GIVEN** a completed candidate with 8 unique groups whose formatted lines would exceed the safe Embed description character budget (well under Discord's 4,096-character limit)
- **WHEN** the Discord summary is dispatched
- **THEN** the Embed SHALL include only the entries that fit within the safe character budget, note the attachment, and attach the complete `.md` file in the same multipart request

#### Scenario: Oversized Markdown attachment is safely bounded below Discord's 10 MiB limit
- **GIVEN** an extreme scan producing enough raw matches that the UTF-8 encoded Markdown file would exceed the 8 MiB safety ceiling
- **WHEN** the attachment is generated
- **THEN** the system SHALL track UTF-8 byte length upfront while reserving space for the truncation notice, truncate cleanly at an entry boundary, and append the notice so total UTF-8 size stays strictly at or below 8 MiB

### Requirement: Embed Presentation, Cross-Platform Path Sanitization, and Brand Footer
The system SHALL display clean filenames stripped of local Windows, Linux, and macOS directory paths, include scan summary metadata and confidence-based accent color, escape Discord Markdown control characters in untrusted names, sanitize attachment filenames across OS rules, and use `"Asterismo"` as the embed footer brand across scan summaries and test notifications.

#### Scenario: Windows and POSIX paths are stripped from candidate and track names
- **GIVEN** a scan where the candidate path is `C:\Users\Alice\Audio\mystery_clip.mp3` or `/home/alice/audio/mystery_clip.mp3` and a matched track is `D:\Archive\1984\Mystery_Track.mp3`
- **WHEN** the Embed and any Markdown attachment are constructed
- **THEN** only the clean basenames (`mystery_clip.mp3` and `Mystery_Track.mp3`) SHALL appear, with zero local directory segments exposed

#### Scenario: Attachment filename is sanitized across Windows, Linux, and macOS
- **GIVEN** a candidate filename containing OS-reserved or special characters such as `clip:01*?"<>|test.mp3` or only punctuation
- **WHEN** a Markdown attachment filename is derived
- **THEN** the resulting filename SHALL strip or replace OS-illegal characters, end in `_matches.md`, remain bounded in length, and fall back to `scan_matches.md` if no safe stem remains

#### Scenario: Embed header, color, offset, and Asterismo footer render accurately
- **GIVEN** a completed candidate with matches, queried engines, elapsed duration, and a top hit with confidence >= 80% or >= 15 aligned hashes (or lower confidence otherwise)
- **WHEN** the Embed is constructed
- **THEN** the Embed SHALL show the clean candidate name, raw match count (and unique count when grouped), queried engines, elapsed time, emerald color for high-confidence top hits (amber otherwise), formatted `MM:SS` offset only when offset > 0, and footer `Asterismo • <UTC timestamp>`

#### Scenario: Test webhook notification uses the unified Asterismo footer brand
- **GIVEN** a configured Discord webhook URL
- **WHEN** a webhook test notification is constructed and sent
- **THEN** the test embed footer text SHALL be `"Asterismo"` without `"Lost Media Suite"`

#### Scenario: Untrusted track names with Discord Markdown characters or newlines are safely rendered
- **GIVEN** a matched track or candidate filename containing backslashes, newlines (`\r`/`\n`), backticks, asterisks, underscores, tildes, pipes, or brackets
- **WHEN** the Embed description or Markdown attachment is rendered
- **THEN** newlines SHALL be collapsed to spaces, labels SHALL be bounded before escaping so escape sequences are never split, Discord Markdown metacharacters SHALL be escaped backslash-first in the Embed, and newlines/pipes SHALL be sanitized in the Markdown attachment so formatting remains intact

### Requirement: Delivery Reliability, Rate-Limit Retries, and Secret Redaction
The system SHALL deliver both JSON and multipart webhook requests with serialized pacing, HTTP 429 retry backoff, bounded network retries, secret-redacted error diagnostics, and non-fatal failure isolation so delivery failures never fail an identification scan.

#### Scenario: Multipart delivery retries on HTTP 429 and succeeds
- **GIVEN** a summary requiring a Markdown attachment and a Discord endpoint that responds with HTTP 429 (`retry_after`) on the first attempt and HTTP 200/204 on the second attempt
- **WHEN** the summary is dispatched
- **THEN** the system SHALL wait for the bounded retry-after interval, resend the multipart payload and attachment, and report delivery success

#### Scenario: Network or HTTP failure is logged with redacted webhook URL without failing the scan
- **GIVEN** a configured Discord webhook URL (Discord or custom relay URL) whose endpoint returns HTTP 4xx/5xx or raises a network error containing the raw webhook URL and token
- **WHEN** the summary dispatch fails (immediately on HTTP 4xx/5xx or after bounded retries on network errors and HTTP 429)
- **THEN** the system SHALL scrub the raw webhook URL and token using the redacted placeholder in all logs/errors and allow the scan worker to complete normally

#### Scenario: Unconfigured webhook skips formatting and network I/O
- **GIVEN** an empty or whitespace-only Discord webhook URL
- **WHEN** a candidate finishes scanning with matches
- **THEN** the system SHALL return without performing any HTTP requests
