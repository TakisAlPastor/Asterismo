# Spec Delta

## MODIFIED Requirements

### Requirement: Scanner and Harvester Audio Discovery Parity
Scanner candidate discovery (`AUDIO_EXTENSIONS_SUPPORTED`) SHALL support the same audio/container extensions as Harvester (`SUPPORTED_AUDIO_EXTENSIONS`, including `.mp4` and `.webm`), and `CandidateReconciler.ingest_paths()` SHALL skip hidden and staging subdirectories whose path components start with `.`.

#### Scenario: CandidateReconciler discovers .mp4 and .webm alongside standard audio formats
- **GIVEN** a folder containing `.mp3`, `.wav`, `.mp4`, and `.webm` files
- **WHEN** `CandidateReconciler.ingest_paths()` ingests that folder
- **THEN** all four files SHALL be discovered and registered as scan candidates consistently across Windows, Linux, and macOS.

#### Scenario: CandidateReconciler ignores Harvester .staging_task_* directories inside input_dir
- **GIVEN** a folder containing a normal candidate file `clip.mp3` and a hidden or staging folder `.staging_task_1_channel/temp.m4a`
- **WHEN** `CandidateReconciler.ingest_paths()` ingests that folder
- **THEN** `clip.mp3` SHALL be discovered while files inside `.staging_task_1_channel/` (or any hidden `.`-prefixed subdirectory) SHALL be ignored.
