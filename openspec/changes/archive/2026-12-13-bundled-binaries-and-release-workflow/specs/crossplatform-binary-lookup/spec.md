# Spec Delta

## ADDED Requirements

### Requirement: Bundled FFmpeg Location Propagation to yt-dlp
`YtDlpAdapter` SHALL accept an optional `ffmpeg_location: Path | None = None` parameter and pass `ffmpeg_location` in `YoutubeDL` options when provided, and `HarvesterService` SHALL propagate the `BinaryLocator`-resolved `BIN_NAME_FFMPEG` parent directory to `YtDlpAdapter` so bundled FFmpeg works without system `PATH`.

#### Scenario: YtDlpAdapter configures ffmpeg_location when provided
- **GIVEN** a `YtDlpAdapter` constructed with `ffmpeg_location=Path("/bundle/_internal/bin")` (or a Windows path such as `Path("C:/Asterismo/_internal/bin")`)
- **WHEN** `YtDlpAdapter` builds `YoutubeDL` options
- **THEN** the options dictionary SHALL include `"ffmpeg_location": str(ffmpeg_location)`.

#### Scenario: YtDlpAdapter omits ffmpeg_location when absent
- **GIVEN** a `YtDlpAdapter` constructed with `ffmpeg_location=None` (default)
- **WHEN** `YtDlpAdapter` builds `YoutubeDL` options
- **THEN** `"ffmpeg_location"` SHALL NOT be added to the options dictionary (unless explicitly supplied in `extra_opts`), preserving backwards-compatible default `yt-dlp` discovery.

#### Scenario: HarvesterService propagates BinaryLocator ffmpeg directory on Windows and Linux
- **GIVEN** a `HarvesterService` whose splitter's `BinaryLocator` resolves `BIN_NAME_FFMPEG` to a bundled executable path on Windows or Linux
- **WHEN** `HarvesterService` constructs its default `YtDlpAdapter`
- **THEN** it SHALL pass the resolved FFmpeg executable's parent directory as `ffmpeg_location`, and if `BinaryLocator.locate(BIN_NAME_FFMPEG)` returns `None`, it SHALL pass `None` without raising an error.
