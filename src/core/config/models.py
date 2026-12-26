"""Strongly-typed domain models, enums, and configuration structures."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Mapping

from src.core.config.constants import (
    DEFAULT_ARCHIVE_DIRNAME,
    DEFAULT_DB_DIRNAME,
    DEFAULT_DOWNLOAD_FORCE_IPV4,
    DEFAULT_DOWNLOAD_MAX_RETRIES,
    DEFAULT_DOWNLOAD_REQUEST_DELAY_SECONDS,
    DEFAULT_DOWNLOAD_SOCKET_TIMEOUT_SECONDS,
    DEFAULT_FP_WORKER_COUNT,
    DEFAULT_LOGS_DIRNAME,
    DEFAULT_MAX_CONCURRENT_DOWNLOADS,
    DEFAULT_OUTPUT_DIRNAME,
    DEFAULT_SPLIT_LONG_AUDIO,
    DEFAULT_SPLIT_SEGMENT_SECONDS,
    DEFAULT_SPLIT_THRESHOLD_SECONDS,
    BIN_DIRNAME,
    MAX_DOWNLOAD_MAX_RETRIES,
    MAX_DOWNLOAD_REQUEST_DELAY_SECONDS,
    MAX_DOWNLOAD_SOCKET_TIMEOUT_SECONDS,
    MIN_DOWNLOAD_MAX_RETRIES,
    MIN_DOWNLOAD_REQUEST_DELAY_SECONDS,
    MIN_DOWNLOAD_SOCKET_TIMEOUT_SECONDS,
    MIN_POSITIVE_INT,
    REDACTED_SECRET_PLACEHOLDER,
    LOCAL_MATCH_MIN_HASH_THRESHOLD,
    LOCAL_MATCH_EARLY_STOP_THRESHOLD,
    ALL_RECOGNITION_ENGINES,
    ENGINE_NAME_AUDFPRINT,
    DEFAULT_LONG_SCAN_SEMITONE_STEPS,
    DEFAULT_LONG_SCAN_SPEED_DRIFT_STEPS,
    DEFAULT_ALLOW_CLOUD_LONG_SCAN,
)


class ConfigurationError(ValueError):
    """Raised when configuration validation or deserialization fails."""


class ThemeMode(StrEnum):
    """Supported UI theme modes."""

    DARK = "dark"
    LIGHT = "light"
    SYSTEM = "system"


class ScanMode(StrEnum):
    """Supported identification scan modes."""

    QUICK = "quick"
    LONG = "long"
    BOTH = "both"


class ScanPhase(StrEnum):
    """Active execution phase of an acoustic identification scan."""

    EXTRACTING = "extracting"
    MATCHING_DB = "matching_db"
    CLOUD_QUERY = "cloud_query"
    SYNTHESIZING = "synthesizing"
    LONG_MATCHING_DB = "long_matching_db"
    LONG_CLOUD_QUERY = "long_cloud_query"


PROGRESS_PERCENT_MIN: int = 0
PROGRESS_PERCENT_MAX: int = 100


@dataclass(frozen=True, slots=True)
class ScanProgressUpdate:
    """Structured, UI-agnostic snapshot of active scan progress."""

    phase: ScanPhase
    completed_steps: int
    total_steps: int
    phase_current: int = 0
    phase_total: int = 0
    detail_label: str = ""
    candidate_name: str = ""

    def __post_init__(self) -> None:
        """Coerce string phases safely into ScanPhase enum values."""
        if not isinstance(self.phase, ScanPhase):
            try:
                object.__setattr__(
                    self, "phase", ScanPhase(str(self.phase).lower())
                )
            except ValueError as err:
                raise ConfigurationError(
                    f"Invalid scan phase: {self.phase}"
                ) from err

    @property
    def percent(self) -> int:
        """Return integer completion percentage clamped to 0..100."""
        if self.total_steps <= 0 or self.completed_steps <= 0:
            return PROGRESS_PERCENT_MIN
        raw_percent = (self.completed_steps * PROGRESS_PERCENT_MAX) // self.total_steps
        return max(PROGRESS_PERCENT_MIN, min(PROGRESS_PERCENT_MAX, raw_percent))


class HarvestTaskStatus(StrEnum):
    """Lifecycle status of a harvest job in the queue."""

    PENDING = "pending"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"
    SKIPPED = "skipped"
    STOPPED = "stopped"


class HarvestSourceType(StrEnum):
    """Source classification of audio input for harvesting."""

    YTDLP_URL = "ytdlp_url"
    WEB_DIRECTORY = "web_directory"
    LOCAL_DISK = "local_disk"


class HarvestItemStatus(StrEnum):
    """Processing status of an individual audio track within a harvest task."""

    PENDING = "pending"
    DOWNLOADED = "downloaded"
    FINGERPRINTED = "fingerprinted"
    SKIPPED = "skipped"
    FAILED = "failed"


class BrowserCookieSource(StrEnum):
    """Supported browsers for cookie extraction in yt-dlp."""

    NONE = "none"
    FIREFOX = "firefox"
    CHROME = "chrome"
    EDGE = "edge"
    BRAVE = "brave"


class DependencyState(StrEnum):
    """State of an external binary or package dependency."""

    OK = "ok"
    MISSING = "missing"
    BROKEN = "broken"
    WRONG_VERSION = "wrong_version"


@dataclass(frozen=True, slots=True)
class DependencyStatus:
    """Detailed health check status of an external dependency or tool."""

    name: str
    state: DependencyState
    path: Path | None = None
    version: str | None = None
    details: str = ""

    @property
    def is_ok(self) -> bool:
        """Convenience check if dependency is operational."""
        return self.state == DependencyState.OK


@dataclass(frozen=True, slots=True)
class WorkspacePaths:
    """Explicit filesystem paths used across Asterismo services."""

    db_dir: Path
    output_dir: Path
    logs_dir: Path
    bin_dir: Path
    archive_dir: Path

    @classmethod
    def default(cls, base_dir: Path) -> WorkspacePaths:
        """Derive standard default directory layout relative to base_dir."""
        resolved = base_dir.resolve()
        return cls(
            archive_dir=resolved / DEFAULT_ARCHIVE_DIRNAME,
            db_dir=resolved / DEFAULT_DB_DIRNAME,
            output_dir=resolved / DEFAULT_OUTPUT_DIRNAME,
            logs_dir=resolved / DEFAULT_LOGS_DIRNAME,
            bin_dir=resolved / BIN_DIRNAME,
        )

    def ensure_directories(self) -> None:
        """Ensure all configured workspace directories exist on disk."""
        for path in (
            self.archive_dir,
            self.db_dir,
            self.output_dir,
            self.logs_dir,
            self.bin_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)

    def to_dict(self) -> dict[str, str]:
        """Serialize paths to string dictionary."""
        return {
            "archive_dir": str(self.archive_dir),
            "db_dir": str(self.db_dir),
            "output_dir": str(self.output_dir),
            "logs_dir": str(self.logs_dir),
            "bin_dir": str(self.bin_dir),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], base_dir: Path) -> WorkspacePaths:
        """Construct WorkspacePaths from mapping with fallback to base_dir defaults."""
        defaults = cls.default(base_dir)
        return cls(
            archive_dir=Path(data.get("archive_dir", defaults.archive_dir)),
            db_dir=Path(data.get("db_dir", defaults.db_dir)),
            output_dir=Path(data.get("output_dir", defaults.output_dir)),
            logs_dir=Path(data.get("logs_dir", defaults.logs_dir)),
            bin_dir=defaults.bin_dir,
        )


@dataclass(frozen=True, slots=True)
class DownloadResilienceConfig:
    """Validated network resilience parameters for media and web downloads."""

    socket_timeout_seconds: int = DEFAULT_DOWNLOAD_SOCKET_TIMEOUT_SECONDS
    max_retries: int = DEFAULT_DOWNLOAD_MAX_RETRIES
    force_ipv4: bool = DEFAULT_DOWNLOAD_FORCE_IPV4
    request_delay_seconds: float = DEFAULT_DOWNLOAD_REQUEST_DELAY_SECONDS

    def __post_init__(self) -> None:
        """Validate download resilience bounds and normalize scalar types."""
        if (
            self.socket_timeout_seconds < MIN_DOWNLOAD_SOCKET_TIMEOUT_SECONDS
            or self.socket_timeout_seconds > MAX_DOWNLOAD_SOCKET_TIMEOUT_SECONDS
        ):
            raise ConfigurationError(
                f"socket_timeout_seconds must be between {MIN_DOWNLOAD_SOCKET_TIMEOUT_SECONDS} "
                f"and {MAX_DOWNLOAD_SOCKET_TIMEOUT_SECONDS}, got {self.socket_timeout_seconds}"
            )
        if (
            self.max_retries < MIN_DOWNLOAD_MAX_RETRIES
            or self.max_retries > MAX_DOWNLOAD_MAX_RETRIES
        ):
            raise ConfigurationError(
                f"max_retries must be between {MIN_DOWNLOAD_MAX_RETRIES} "
                f"and {MAX_DOWNLOAD_MAX_RETRIES}, got {self.max_retries}"
            )
        delay = float(self.request_delay_seconds)
        if (
            delay < MIN_DOWNLOAD_REQUEST_DELAY_SECONDS
            or delay > MAX_DOWNLOAD_REQUEST_DELAY_SECONDS
        ):
            raise ConfigurationError(
                f"request_delay_seconds must be between {MIN_DOWNLOAD_REQUEST_DELAY_SECONDS} "
                f"and {MAX_DOWNLOAD_REQUEST_DELAY_SECONDS}, got {self.request_delay_seconds}"
            )
        object.__setattr__(self, "force_ipv4", bool(self.force_ipv4))
        object.__setattr__(self, "request_delay_seconds", delay)


@dataclass(slots=True)
class AppSettings:
    """Portable application configuration stored in SQLite state store."""

    paths: WorkspacePaths
    theme: ThemeMode = ThemeMode.SYSTEM
    scan_mode: ScanMode = ScanMode.QUICK
    split_long_audio: bool = DEFAULT_SPLIT_LONG_AUDIO
    split_threshold_seconds: int = DEFAULT_SPLIT_THRESHOLD_SECONDS
    split_segment_seconds: int = DEFAULT_SPLIT_SEGMENT_SECONDS
    max_concurrent_downloads: int = DEFAULT_MAX_CONCURRENT_DOWNLOADS
    download_socket_timeout_seconds: int = DEFAULT_DOWNLOAD_SOCKET_TIMEOUT_SECONDS
    download_max_retries: int = DEFAULT_DOWNLOAD_MAX_RETRIES
    download_force_ipv4: bool = DEFAULT_DOWNLOAD_FORCE_IPV4
    download_request_delay_seconds: float = DEFAULT_DOWNLOAD_REQUEST_DELAY_SECONDS
    fp_worker_count: int = DEFAULT_FP_WORKER_COUNT
    keep_downloaded_audio: bool = False
    cookies_browser: BrowserCookieSource = BrowserCookieSource.NONE
    skip_already_fingerprinted: bool = True
    long_scan_semitones: tuple[float, ...] = DEFAULT_LONG_SCAN_SEMITONE_STEPS
    long_scan_speed_drifts: tuple[float,
                                  ...] = DEFAULT_LONG_SCAN_SPEED_DRIFT_STEPS
    allow_cloud_long_scan: bool = DEFAULT_ALLOW_CLOUD_LONG_SCAN

    def __post_init__(self) -> None:
        """Validate bounds and coerce string enums safely."""
        if not isinstance(self.long_scan_semitones, tuple):
            try:
                self.long_scan_semitones = tuple(
                    float(x) for x in self.long_scan_semitones)
            except (ValueError, TypeError) as err:
                raise ConfigurationError(
                    f"Invalid long_scan_semitones: {self.long_scan_semitones}") from err

        if not isinstance(self.long_scan_speed_drifts, tuple):
            try:
                self.long_scan_speed_drifts = tuple(
                    float(x) for x in self.long_scan_speed_drifts)
            except (ValueError, TypeError) as err:
                raise ConfigurationError(
                    f"Invalid long_scan_speed_drifts: {self.long_scan_speed_drifts}") from err

        self.allow_cloud_long_scan = bool(self.allow_cloud_long_scan)
        if not isinstance(self.theme, ThemeMode):
            try:
                self.theme = ThemeMode(str(self.theme).lower())
            except ValueError as err:
                raise ConfigurationError(
                    f"Invalid theme mode: {self.theme}") from err

        if not isinstance(self.scan_mode, ScanMode):
            try:
                self.scan_mode = ScanMode(str(self.scan_mode).lower())
            except ValueError as err:
                raise ConfigurationError(
                    f"Invalid scan mode: {self.scan_mode}") from err

        if not isinstance(self.cookies_browser, BrowserCookieSource):
            try:
                self.cookies_browser = BrowserCookieSource(
                    str(self.cookies_browser).lower())
            except ValueError as err:
                raise ConfigurationError(
                    f"Invalid browser cookie source: {self.cookies_browser}") from err

        if self.split_threshold_seconds < MIN_POSITIVE_INT:
            raise ConfigurationError(
                f"split_threshold_seconds must be >= {MIN_POSITIVE_INT}, got {self.split_threshold_seconds}"
            )

        if self.split_segment_seconds < MIN_POSITIVE_INT:
            raise ConfigurationError(
                f"split_segment_seconds must be >= {MIN_POSITIVE_INT}, got {self.split_segment_seconds}"
            )

        if self.split_segment_seconds > self.split_threshold_seconds:
            raise ConfigurationError(
                f"split_segment_seconds ({self.split_segment_seconds}) cannot exceed "
                f"split_threshold_seconds ({self.split_threshold_seconds})"
            )

        if self.max_concurrent_downloads < MIN_POSITIVE_INT:
            raise ConfigurationError(
                f"max_concurrent_downloads must be >= {MIN_POSITIVE_INT}, got {self.max_concurrent_downloads}"
            )

        if (
            self.download_socket_timeout_seconds < MIN_DOWNLOAD_SOCKET_TIMEOUT_SECONDS
            or self.download_socket_timeout_seconds > MAX_DOWNLOAD_SOCKET_TIMEOUT_SECONDS
        ):
            raise ConfigurationError(
                f"download_socket_timeout_seconds must be between {MIN_DOWNLOAD_SOCKET_TIMEOUT_SECONDS} "
                f"and {MAX_DOWNLOAD_SOCKET_TIMEOUT_SECONDS}, got {self.download_socket_timeout_seconds}"
            )

        if (
            self.download_max_retries < MIN_DOWNLOAD_MAX_RETRIES
            or self.download_max_retries > MAX_DOWNLOAD_MAX_RETRIES
        ):
            raise ConfigurationError(
                f"download_max_retries must be between {MIN_DOWNLOAD_MAX_RETRIES} "
                f"and {MAX_DOWNLOAD_MAX_RETRIES}, got {self.download_max_retries}"
            )

        self.download_force_ipv4 = bool(self.download_force_ipv4)
        self.download_request_delay_seconds = float(
            self.download_request_delay_seconds
        )
        if (
            self.download_request_delay_seconds < MIN_DOWNLOAD_REQUEST_DELAY_SECONDS
            or self.download_request_delay_seconds > MAX_DOWNLOAD_REQUEST_DELAY_SECONDS
        ):
            raise ConfigurationError(
                f"download_request_delay_seconds must be between {MIN_DOWNLOAD_REQUEST_DELAY_SECONDS} "
                f"and {MAX_DOWNLOAD_REQUEST_DELAY_SECONDS}, got {self.download_request_delay_seconds}"
            )

        if self.fp_worker_count < MIN_POSITIVE_INT:
            raise ConfigurationError(
                f"fp_worker_count must be >= {MIN_POSITIVE_INT}, got {self.fp_worker_count}"
            )

    @property
    def download_resilience(self) -> DownloadResilienceConfig:
        """Build a DownloadResilienceConfig snapshot from current settings."""
        return DownloadResilienceConfig(
            socket_timeout_seconds=self.download_socket_timeout_seconds,
            max_retries=self.download_max_retries,
            force_ipv4=self.download_force_ipv4,
            request_delay_seconds=self.download_request_delay_seconds,
        )

    @classmethod
    def default(cls, base_dir: Path) -> AppSettings:
        """Create default settings populated relative to base_dir."""
        return cls(paths=WorkspacePaths.default(base_dir))

    def to_dict(self) -> dict[str, Any]:
        """Serialize settings to JSON-compatible dictionary."""
        return {
            "paths": self.paths.to_dict(),
            "theme": str(self.theme.value),
            "scan_mode": str(self.scan_mode.value),
            "split_long_audio": self.split_long_audio,
            "split_threshold_seconds": self.split_threshold_seconds,
            "split_segment_seconds": self.split_segment_seconds,
            "max_concurrent_downloads": self.max_concurrent_downloads,
            "download_socket_timeout_seconds": self.download_socket_timeout_seconds,
            "download_max_retries": self.download_max_retries,
            "download_force_ipv4": self.download_force_ipv4,
            "download_request_delay_seconds": self.download_request_delay_seconds,
            "fp_worker_count": self.fp_worker_count,
            "keep_downloaded_audio": self.keep_downloaded_audio,
            "cookies_browser": str(self.cookies_browser.value),
            "skip_already_fingerprinted": self.skip_already_fingerprinted,
            "long_scan_semitones": list(self.long_scan_semitones),
            "long_scan_speed_drifts": list(self.long_scan_speed_drifts),
            "allow_cloud_long_scan": self.allow_cloud_long_scan,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], base_dir: Path) -> AppSettings:
        """Construct AppSettings from dictionary."""
        raw_paths = data.get("paths", {})
        if not isinstance(raw_paths, Mapping):
            raw_paths = {}

        paths = WorkspacePaths.from_dict(raw_paths, base_dir=base_dir)
        defaults = cls.default(base_dir)

        return cls(
            paths=paths,
            theme=data.get("theme", defaults.theme),
            scan_mode=data.get("scan_mode", defaults.scan_mode),
            split_long_audio=bool(
                data.get("split_long_audio", defaults.split_long_audio)),
            split_threshold_seconds=int(
                data.get("split_threshold_seconds", defaults.split_threshold_seconds)),
            split_segment_seconds=int(
                data.get("split_segment_seconds", defaults.split_segment_seconds)),
            max_concurrent_downloads=int(
                data.get("max_concurrent_downloads", defaults.max_concurrent_downloads)),
            download_socket_timeout_seconds=int(
                data.get(
                    "download_socket_timeout_seconds",
                    defaults.download_socket_timeout_seconds,
                )
            ),
            download_max_retries=int(
                data.get("download_max_retries", defaults.download_max_retries)
            ),
            download_force_ipv4=bool(
                data.get("download_force_ipv4", defaults.download_force_ipv4)
            ),
            download_request_delay_seconds=float(
                data.get(
                    "download_request_delay_seconds",
                    defaults.download_request_delay_seconds,
                )
            ),
            fp_worker_count=int(
                data.get("fp_worker_count", defaults.fp_worker_count)),
            keep_downloaded_audio=bool(
                data.get("keep_downloaded_audio", defaults.keep_downloaded_audio)),
            cookies_browser=data.get(
                "cookies_browser", defaults.cookies_browser),
            skip_already_fingerprinted=bool(
                data.get("skip_already_fingerprinted", defaults.skip_already_fingerprinted)),
            long_scan_semitones=tuple(float(x) for x in data.get(
                "long_scan_semitones", defaults.long_scan_semitones)),
            long_scan_speed_drifts=tuple(float(x) for x in data.get(
                "long_scan_speed_drifts", defaults.long_scan_speed_drifts)),
            allow_cloud_long_scan=bool(data.get(
                "allow_cloud_long_scan", defaults.allow_cloud_long_scan)),
        )


@dataclass(frozen=True, slots=True)
class SecretCredentials:
    """Sensitive API keys and external webhook URLs."""
    acoustid_api_key: str = field(default="")
    audiotag_api_key: str = field(default="")
    discord_webhook_url: str = field(default="")

    def __post_init__(self) -> None:
        """Normalize inputs by stripping accidental whitespace."""
        object.__setattr__(self, "acoustid_api_key",
                           self.acoustid_api_key.strip())
        object.__setattr__(self, "audiotag_api_key",
                           self.audiotag_api_key.strip())
        object.__setattr__(self, "discord_webhook_url",
                           self.discord_webhook_url.strip())

    @property
    def has_acoustid(self) -> bool:
        """Check if AcoustID key is configured."""
        return bool(self.acoustid_api_key)

    @property
    def has_audiotag(self) -> bool:
        """Check if AudioTag key is configured."""
        return bool(self.audiotag_api_key)

    @property
    def has_discord_webhook(self) -> bool:
        """Check if Discord Webhook URL is configured."""
        return bool(self.discord_webhook_url)

    def to_dict(self) -> dict[str, str]:
        """Serialize credentials to dictionary for storage."""
        return {
            "acoustid_api_key": self.acoustid_api_key,
            "audiotag_api_key": self.audiotag_api_key,
            "discord_webhook_url": self.discord_webhook_url,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SecretCredentials:
        """Construct SecretCredentials from mapping."""
        return cls(
            acoustid_api_key=str(data.get("acoustid_api_key", "")),
            audiotag_api_key=str(data.get("audiotag_api_key", "")),
            discord_webhook_url=str(data.get("discord_webhook_url", "")),
        )

    def __repr__(self) -> str:
        """Ensure secrets are never leaked to logs or console representations."""
        return (
            f"SecretCredentials("
            f"acoustid_api_key={REDACTED_SECRET_PLACEHOLDER if self.has_acoustid else '""'}, "
            f"audiotag_api_key={REDACTED_SECRET_PLACEHOLDER if self.has_audiotag else '""'}, "
            f"discord_webhook_url={REDACTED_SECRET_PLACEHOLDER if self.has_discord_webhook else '""'}"
            f")"
        )

    def __str__(self) -> str:
        """Same masking behavior for string conversion."""
        return self.__repr__()


@dataclass(frozen=True, slots=True)
class HarvestTask:
    """Representation of an audio ingestion job in the harvest queue."""

    id: int | None
    raw_url: str
    normalized_url: str
    source_type: HarvestSourceType
    prefix_label: str
    title: str = ""
    status: HarvestTaskStatus = HarvestTaskStatus.PENDING
    total_items: int = 0
    completed_items: int = 0
    skipped_items: int = 0
    failed_items: int = 0
    error_message: str = ""
    created_at: str = ""
    updated_at: str = ""

    def __post_init__(self) -> None:
        """Validate URLs and bounds."""
        if not self.raw_url.strip():
            raise ConfigurationError("raw_url cannot be empty")
        if not self.normalized_url.strip():
            raise ConfigurationError("normalized_url cannot be empty")
        if not self.prefix_label.strip():
            raise ConfigurationError("prefix_label cannot be empty")
        if self.total_items < 0:
            raise ConfigurationError(
                f"total_items must be >= 0, got {self.total_items}")
        if self.completed_items < 0:
            raise ConfigurationError(
                f"completed_items must be >= 0, got {self.completed_items}")
        if self.skipped_items < 0:
            raise ConfigurationError(
                f"skipped_items must be >= 0, got {self.skipped_items}")
        if self.failed_items < 0:
            raise ConfigurationError(
                f"failed_items must be >= 0, got {self.failed_items}")


@dataclass(frozen=True, slots=True)
class HarvestItemRecord:
    """Representation of an individual audio item tracked under a harvest task."""

    id: int | None
    task_id: int
    item_key: str
    title: str = ""
    source_url: str = ""
    duration_seconds: float | None = None
    status: HarvestItemStatus = HarvestItemStatus.PENDING
    pklz_filename: str = ""
    fingerprinted_at: str | None = None
    error_message: str = ""
    local_path: str = ""

    def __post_init__(self) -> None:
        """Validate item key and task reference."""
        if not self.item_key.strip():
            raise ConfigurationError("item_key cannot be empty")
        if self.task_id < 1:
            raise ConfigurationError(
                f"task_id must be >= 1, got {self.task_id}")
        if self.duration_seconds is not None and self.duration_seconds < 0:
            raise ConfigurationError(
                f"duration_seconds must be >= 0, got {self.duration_seconds}"
            )


@dataclass(frozen=True, slots=True)
class PklzCatalogEntry:
    """Indexed metadata for an acoustic landmark .pklz database file."""

    file_path: Path
    file_name: str
    prefix_label: str
    batch_index: int = 1
    track_count: int = 0
    total_hashes: int = 0
    file_size_bytes: int = 0
    sha256_hash: str = ""
    created_at: str = ""
    updated_at: str = ""
    id: int | None = None

    def __post_init__(self) -> None:
        """Validate positive counts and hash string."""
        if not str(self.file_path).strip() or not self.file_path.name:
            raise ConfigurationError("file_path cannot be empty")
        if not self.file_name.strip():
            raise ConfigurationError("file_name cannot be empty")
        if not self.prefix_label.strip():
            raise ConfigurationError("prefix_label cannot be empty")
        if self.batch_index < 1:
            raise ConfigurationError(
                f"batch_index must be >= 1, got {self.batch_index}")
        if self.track_count < 0:
            raise ConfigurationError(
                f"track_count must be >= 0, got {self.track_count}")
        if self.total_hashes < 0:
            raise ConfigurationError(
                f"total_hashes must be >= 0, got {self.total_hashes}")
        if self.file_size_bytes < 0:
            raise ConfigurationError(
                f"file_size_bytes must be >= 0, got {self.file_size_bytes}")


class LibrarySourceType(StrEnum):
    """Source classification for a registered .pklz library entry."""

    FOLDER = "folder"
    FILE = "file"


@dataclass(frozen=True, slots=True)
class LibrarySourceRecord:
    """Registered .pklz library source (built-in folder, linked folder, or standalone file)."""

    source_path: Path
    source_type: LibrarySourceType
    is_builtin: bool = False
    created_at: str = ""
    updated_at: str = ""
    id: int | None = None

    def __post_init__(self) -> None:
        """Validate source path, type, and built-in folder invariant."""
        if not str(self.source_path).strip() or str(self.source_path) == ".":
            raise ConfigurationError("source_path cannot be empty")
        if not isinstance(self.source_type, LibrarySourceType):
            try:
                object.__setattr__(
                    self,
                    "source_type",
                    LibrarySourceType(str(self.source_type).lower()),
                )
            except ValueError as err:
                raise ConfigurationError(
                    f"Invalid library source type: {self.source_type}"
                ) from err
        if self.is_builtin and self.source_type != LibrarySourceType.FOLDER:
            raise ConfigurationError(
                "Built-in library source must have source_type='folder'"
            )


@dataclass(frozen=True, slots=True)
class LibrarySyncResult:
    """Summary metrics and availability snapshot of a multi-source .pklz sync."""

    discovered_files: int = 0
    new_or_updated: int = 0
    skipped_unchanged: int = 0
    offline_entries: int = 0
    failed_files: tuple[Path, ...] = ()
    added_paths: tuple[Path, ...] = ()
    availability_map: dict[Path, bool] = field(default_factory=dict)
    total_tracks: int = 0
    total_hashes: int = 0
    total_size_bytes: int = 0


class ScanCandidateStatus(StrEnum):
    """Lifecycle status for an audio candidate file."""

    PENDING = "pending"
    SCANNED = "scanned"
    MISSING = "missing"


@dataclass(frozen=True, slots=True)
class ScanCandidateRecord:
    """Represents a candidate audio track on disk with identification scan history."""

    file_path: Path
    file_name: str
    relative_path: str
    file_size_bytes: int
    duration_seconds: float | None = None
    status: ScanCandidateStatus = ScanCandidateStatus.PENDING
    quick_scanned_at: str | None = None
    long_scanned_at: str | None = None
    created_at: str = ""
    updated_at: str = ""
    id: int | None = None

    def __post_init__(self) -> None:
        """Validate paths and numbers."""
        if not str(self.file_path).strip() or str(self.file_path) == ".":
            raise ConfigurationError("file_path cannot be empty")
        if not self.file_name.strip():
            raise ConfigurationError("file_name cannot be empty")
        if not self.relative_path.strip():
            raise ConfigurationError("relative_path cannot be empty")
        if self.file_size_bytes < 0:
            raise ConfigurationError(
                f"file_size_bytes must be >= 0, got {self.file_size_bytes}"
            )
        if self.duration_seconds is not None and self.duration_seconds < 0:
            raise ConfigurationError(
                f"duration_seconds must be >= 0, got {self.duration_seconds}"
            )


@dataclass(frozen=True, slots=True)
class ScanMatchRecord:
    """Represents a single acoustic fingerprint or recognition hit for a candidate."""

    candidate_id: int
    matched_track: str
    matched_database: str
    engine: str = "audfprint"
    aligned_hashes: int = 0
    raw_hashes: int = 0
    offset_seconds: float = 0.0
    confidence: float = 0.0
    details_json: str = "{}"
    matched_at: str = ""
    id: int | None = None

    def __post_init__(self) -> None:
        """Validate identifiers and counts."""
        if self.candidate_id < 1:
            raise ConfigurationError(
                f"candidate_id must be >= 1, got {self.candidate_id}"
            )
        if not self.matched_track.strip():
            raise ConfigurationError("matched_track cannot be empty")
        if not self.matched_database.strip():
            raise ConfigurationError("matched_database cannot be empty")
        if self.aligned_hashes < 0:
            raise ConfigurationError(
                f"aligned_hashes must be >= 0, got {self.aligned_hashes}"
            )
        if self.raw_hashes < 0:
            raise ConfigurationError(
                f"raw_hashes must be >= 0, got {self.raw_hashes}"
            )


@dataclass(frozen=True, slots=True)
class LocalMatchResult:
    """Aggregated result of matching a single candidate file against target databases."""

    candidate_path: Path
    candidate_id: int | None = None
    matches: tuple[ScanMatchRecord, ...] = ()
    databases_searched: int = 0
    elapsed_seconds: float = 0.0
    early_stopped: bool = False

    def __post_init__(self) -> None:
        if not str(self.candidate_path).strip() or not self.candidate_path.name:
            raise ConfigurationError("candidate_path cannot be empty")
        if self.databases_searched < 0:
            raise ConfigurationError(
                f"databases_searched must be >= 0, got {self.databases_searched}"
            )
        if self.elapsed_seconds < 0:
            raise ConfigurationError(
                f"elapsed_seconds must be >= 0, got {self.elapsed_seconds}"
            )


@dataclass(frozen=True, slots=True)
class MatchOptions:
    """Runtime options for the local acoustic matcher."""

    target_databases: tuple[Path, ...] = ()
    stop_on_first_match: bool = False
    min_aligned_hashes: int = LOCAL_MATCH_MIN_HASH_THRESHOLD
    early_stop_threshold: int = LOCAL_MATCH_EARLY_STOP_THRESHOLD
    enabled_engines: tuple[str, ...] = (ENGINE_NAME_AUDFPRINT,)
    scan_mode: ScanMode = ScanMode.QUICK
    semitone_steps: tuple[float, ...] = DEFAULT_LONG_SCAN_SEMITONE_STEPS
    speed_drift_steps: tuple[float, ...] = DEFAULT_LONG_SCAN_SPEED_DRIFT_STEPS
    allow_cloud_long_scan: bool = DEFAULT_ALLOW_CLOUD_LONG_SCAN

    def __post_init__(self) -> None:
        if not isinstance(self.scan_mode, ScanMode):
            try:
                object.__setattr__(self, "scan_mode", ScanMode(
                    str(self.scan_mode).lower()))
            except ValueError as err:
                raise ConfigurationError(
                    f"Invalid scan mode in MatchOptions: {self.scan_mode}") from err

        if not isinstance(self.semitone_steps, tuple):
            try:
                object.__setattr__(self, "semitone_steps", tuple(
                    float(s) for s in self.semitone_steps))
            except (ValueError, TypeError) as err:
                raise ConfigurationError(
                    f"Invalid semitone_steps: {self.semitone_steps}") from err

        if not isinstance(self.speed_drift_steps, tuple):
            try:
                object.__setattr__(self, "speed_drift_steps", tuple(
                    float(d) for d in self.speed_drift_steps))
            except (ValueError, TypeError) as err:
                raise ConfigurationError(
                    f"Invalid speed_drift_steps: {self.speed_drift_steps}") from err

        object.__setattr__(self, "allow_cloud_long_scan",
                           bool(self.allow_cloud_long_scan))

        if self.min_aligned_hashes < 1:
            raise ConfigurationError(
                f"min_aligned_hashes must be >= 1, got {self.min_aligned_hashes}"
            )
        if self.early_stop_threshold < self.min_aligned_hashes:
            raise ConfigurationError(
                f"early_stop_threshold ({self.early_stop_threshold}) must be >= min_aligned_hashes ({self.min_aligned_hashes})"
            )
        if any(e not in ALL_RECOGNITION_ENGINES for e in self.enabled_engines):
            raise ConfigurationError(
                f"Invalid engine in enabled_engines: {self.enabled_engines}. Must be subset of {ALL_RECOGNITION_ENGINES}"
            )
