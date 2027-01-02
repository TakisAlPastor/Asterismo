# Spec Delta

## ADDED Requirements

### Requirement: Candidate Table State Preservation Across Refreshes and Filters
The Scanner candidate queue SHALL preserve selected candidate rows, Match Evidence Inspector state, vertical scroll position, and per-candidate checkbox selections across asynchronous database refreshes, text filtering, and theme switches, without introducing per-row match queries and while keeping scan execution targets scoped to visible checked rows.

#### Scenario: Startup verification and live scan refreshes preserve selected candidate and match inspector
- **GIVEN** a Scanner view populated with existing candidates where the user selects a candidate row to inspect its matches on Windows, Linux, or macOS
- **WHEN** background startup existence verification, candidate ingestion, per-candidate scan completion, or full scan completion finishes and refreshes the candidate table from SQLite regardless of background thread completion timing
- **THEN** the previously selected candidate row SHALL remain selected without clearing the Match Evidence Inspector to zero rows, and the Match Evidence Inspector SHALL refresh once to reflect the latest stored matches for that candidate.

#### Scenario: Text filtering preserves selection without redundant match queries and clears inspector when selection is filtered out
- **GIVEN** a Scanner candidate table with multiple candidates and an active selection in the Match Evidence Inspector
- **WHEN** the user enters a text filter that keeps the selected candidate visible, or filters when no candidate is selected
- **THEN** the selected row SHALL remain selected and zero additional per-row SQLite match queries SHALL execute; when the filter hides the selected candidate or the selected candidate is deleted, the Match Evidence Inspector SHALL clear its rows and reset its section title.

#### Scenario: User checkbox states persist across refreshes, filtering, and theme switches while handling missing and deleted candidates
- **GIVEN** a Scanner candidate queue where the user has unchecked one or more non-missing candidates
- **WHEN** a database refresh, text filter round-trip, theme switch, or temporary transition to and from `MISSING` status occurs
- **THEN** unchecked non-missing candidates SHALL remain unchecked, `MISSING` candidates SHALL render unchecked without discarding prior user preference if the file later returns, newly ingested non-missing candidates SHALL default to checked, and deleted candidates SHALL be pruned from in-memory checkbox state.

#### Scenario: Scan target collection stays scoped to visible checked rows
- **GIVEN** a Scanner candidate queue with two checked candidates (`alpha.mp3` and `beta.mp3`) where the user enters a text filter showing only `alpha.mp3`
- **WHEN** the user starts a scan while the filter is active and later clears the filter
- **THEN** the scan SHALL target only the visible checked candidate (`alpha.mp3`), and clearing the filter SHALL restore `beta.mp3` with its preserved checked state.

#### Scenario: Scroll offset clamping, theme re-tinting, and empty queue transitions behave safely
- **GIVEN** a scrolled Scanner candidate table with a selected candidate displaying matches
- **WHEN** the user switches between Light and Dark themes, or removes candidates so the list shrinks or becomes empty
- **THEN** theme switches SHALL preserve selection, scroll offset, and checkbox states while re-tinting both the candidate table and Match Evidence Inspector; shrinking lists SHALL clamp the vertical scroll offset safely within bounds; and emptying the queue SHALL switch to the empty dropzone and clear the Match Evidence Inspector without error.
