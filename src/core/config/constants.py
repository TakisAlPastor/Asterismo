"""Application constants and default configuration tokens."""

from __future__ import annotations

# Application metadata
APP_NAME: str = "Asterismo"
APP_VERSION: str = "0.3.0"  # x-release-please-version
MIN_PYTHON_VERSION: tuple[int, int] = (3, 12)

# File and directory names
STATE_DIRNAME: str = ".state"
STATE_DB_FILENAME: str = "asterismo_state.db"
SECRETS_FILENAME: str = ".secrets.json"
SECRETS_TEMP_SUFFIX: str = ".secrets.json.tmp"
DEFAULT_ARCHIVE_DIRNAME: str = "archive"
DEFAULT_DB_DIRNAME: str = "databases"
DEFAULT_OUTPUT_DIRNAME: str = "output"
DEFAULT_LOGS_DIRNAME: str = "logs"
BIN_DIRNAME: str = "bin"
BIN_STAGING_DIRNAME: str = ".staging"

# Audio slicing and processing domain defaults
DEFAULT_SPLIT_LONG_AUDIO: bool = True
DEFAULT_SPLIT_THRESHOLD_SECONDS: int = 720  # 12 minutes
DEFAULT_SPLIT_SEGMENT_SECONDS: int = 360    # 6 minutes
DEFAULT_MAX_CONCURRENT_DOWNLOADS: int = 2
DEFAULT_DOWNLOAD_SOCKET_TIMEOUT_SECONDS: int = 30
MIN_DOWNLOAD_SOCKET_TIMEOUT_SECONDS: int = 5
MAX_DOWNLOAD_SOCKET_TIMEOUT_SECONDS: int = 300
DEFAULT_DOWNLOAD_MAX_RETRIES: int = 5
MIN_DOWNLOAD_MAX_RETRIES: int = 0
MAX_DOWNLOAD_MAX_RETRIES: int = 20
DEFAULT_DOWNLOAD_FORCE_IPV4: bool = True
DEFAULT_DOWNLOAD_REQUEST_DELAY_SECONDS: float = 0.5
MIN_DOWNLOAD_REQUEST_DELAY_SECONDS: float = 0.0
MAX_DOWNLOAD_REQUEST_DELAY_SECONDS: float = 30.0
DEFAULT_FP_WORKER_COUNT: int = 4
DEFAULT_BATCH_SIZE: int = 1000
MIN_POSITIVE_INT: int = 1

# Masking & Security
REDACTED_SECRET_PLACEHOLDER: str = "***REDACTED***"

# SQLite configuration pragmas (ADR-002 & sqlite-database-expert)
SQLITE_JOURNAL_MODE: str = "WAL"
SQLITE_SYNCHRONOUS: str = "NORMAL"
SQLITE_TEMP_STORE: str = "MEMORY"
SQLITE_BUSY_TIMEOUT_MS: int = 5000
SQLITE_CACHE_SIZE_KB: int = -16000  # 16 MB
SQLITE_FOREIGN_KEYS_ON: int = 1
SQLITE_IN_CLAUSE_CHUNK_SIZE: int = 500
MEMORY_DB_TARGET: str = ":memory:"
APP_SETTINGS_ROW_KEY: str = "global_app_settings"
MIGRATION_V1_VERSION: int = 1
MIGRATION_V1_NAME: str = "001_initial_app_settings"
MIGRATION_V2_VERSION: int = 2
MIGRATION_V2_NAME: str = "002_milestone2_harvester_and_catalog"
MIGRATION_V3_VERSION: int = 3
MIGRATION_V3_NAME: str = "003_scan_candidates_and_matches"
MIGRATION_V4_VERSION: int = 4
MIGRATION_V4_NAME: str = "004_pklz_track_cache"
MIGRATION_V5_VERSION: int = 5
MIGRATION_V5_NAME: str = "005_pklz_library_sources"
MIGRATION_V6_VERSION: int = 6
MIGRATION_V6_NAME: str = "006_harvester_resilience_tracking"

# Local Matcher & Candidate Scanning Constants
LOCAL_MATCH_MIN_HASH_THRESHOLD: int = 5
LOCAL_MATCH_EARLY_STOP_THRESHOLD: int = 15
LOCAL_MATCH_MAX_ALIGNMENTS_PER_ID: int = 1
LOCAL_MATCH_DOMINANCE_RATIO: float = 0.10
RAW_AUDIO_VARIATION_LABEL: str = "Raw Audio"
MATCH_METADATA_VARIATION_KEY: str = "variation"
AUDIO_EXTENSIONS_SUPPORTED: tuple[str, ...] = (
    ".mp3",
    ".mp4",
    ".wav",
    ".ogg",
    ".flac",
    ".m4a",
    ".aac",
    ".opus",
    ".wma",
    ".webm",
)

# Harvester & Web Crawler Constants
MAX_QUEUE_LINKS: int = 1000
COMMENT_LINE_PREFIX: str = "#"
WEB_CRAWLER_MAX_DEPTH: int = 25
WEB_CRAWLER_MAX_FOLDERS: int = 5000
WEB_CRAWLER_MAX_PAGE_BYTES: int = 2 * 1024 * \
    1024  # 2 MiB HTML parse safety limit
DEFAULT_HTTP_TIMEOUT_SEC: float = 30.0
BUFFER_CHUNK_SIZE_BYTES: int = 64 * 1024  # 64 KiB streaming chunk
DIRECTORY_INDEX_SIGNATURES: tuple[str, ...] = (
    "index of", "directory listing for")
IIS_PARENT_DIR_TEXT: str = "[to parent directory]"
YTDLP_BEST_AUDIO_FORMAT: str = (
    "bestaudio[ext=m4a]/bestaudio/best[ext=mp4][acodec!=none][height<=?480]"
    "/best[ext=mp4][acodec!=none]/best[acodec!=none]"
)
YTDLP_FILENAME_TEMPLATE: str = "%(title).120B [%(id)s].%(ext)s"
YOUTUBE_DEFAULT_BASE_URL: str = "https://www.youtube.com"
ARCHIVE_ORG_HOST_SUBSTRING: str = "archive.org"
BACKOFF_INITIAL_SECONDS: float = 30.0
BACKOFF_MAX_SECONDS: float = 600.0
BACKOFF_MULTIPLIER: float = 2.0
SUPPORTED_AUDIO_EXTENSIONS: tuple[str, ...] = (
    ".mp3",
    ".mp4",
    ".wav",
    ".flac",
    ".m4a",
    ".wma",
    ".webm",
    ".ogg",
    ".aac",
    ".opus",
)
TRACKING_QUERY_PARAMS: frozenset[str] = frozenset({
    "si",
    "pp",
    "feature",
    "fbclid",
    "gclid",
    "igshid",
    "ref_src",
    "ref_url",
})
TRACKING_QUERY_PREFIX: str = "utm_"

# Audio Splitter & .pklz Builder Constants
PART_FILE_SUFFIX: str = ".part"
PKLZ_EXTENSION: str = ".pklz"
PKLZ_TEMP_SUFFIX: str = ".pklz.tmp"
PKLZ_HASH_BUNDLE_SUFFIX: str = ".afhb"
PKLZ_DEFAULT_COMPRESSLEVEL: int = 2
PKLZ_STREAM_READ_CHUNK_BYTES: int = 4 * 1024 * 1024  # 4 MiB bounded gzip stream read chunk
PKLZ_STATS_MARKER_PREFIX: str = "ASTERISMO_PKLZ_STATS "
FFMPEG_SLICE_TIMEOUT_SEC: float = 300.0
FFPROBE_TIMEOUT_SEC: float = 30.0
DEFAULT_PROBE_WORKER_COUNT: int = 4
AUDFPRINT_BATCH_TIMEOUT_SEC: float = 7200.0
AUDFPRINT_PROBE_TIMEOUT_SEC: float = 90.0
SPLIT_TOLERANCE_SECONDS: float = 0.5
SPLIT_MUXER_MAP: dict[str, str] = {
    ".m4a": "ipod",
    ".mp4": "mp4",
    ".mp3": "mp3",
    ".flac": "flac",
    ".wav": "wav",
    ".ogg": "ogg",
    ".opus": "opus",
    ".aac": "adts",
    ".webm": "webm",
    ".wma": "asf",
}
AUDFPRINT_DEFAULT_DENSITY: float = 20.0
AUDFPRINT_DEFAULT_HASHBITS: int = 20
AUDFPRINT_DEFAULT_BUCKETSIZE: int = 100
AUDFPRINT_DEFAULT_MAXTIME: int = 16384
AUDFPRINT_DEFAULT_SAMPLERATE: int = 11025
AUDFPRINT_DEFAULT_SHIFTS: int = 1
AUDFPRINT_DEFAULT_FANOUT: int = 3
AUDFPRINT_DEFAULT_PKS_PER_FRAME: int = 5
AUDFPRINT_DEFAULT_FREQ_SD: float = 30.0
AUDFPRINT_MIN_FILES_FOR_MULTIPART: int = 16
AUDFPRINT_MIN_FILES_PER_PART: int = 8
AUDFPRINT_WORKER_FLAG: str = "--audfprint-worker"

# Subprocess runner tokens (Windows & general)
WIN32_CREATE_NO_WINDOW: int = 0x08000000
WIN32_SW_HIDE: int = 0
DEFAULT_SUBPROCESS_TIMEOUT_SEC: float = 60.0
WORKER_SHUTDOWN_TIMEOUT_MS: int = 5000
CATALOG_LIVE_REFRESH_INTERVAL_MS: int = 175
SETTINGS_SAVED_FEEDBACK_DURATION_MS: int = 3500
STREAM_POLL_INTERVAL_SECONDS: float = 0.05
STREAM_MAX_RETAINED_LINES: int = 200
UTF8_ENCODING: str = "utf-8"
ENCODING_ERROR_POLICY: str = "replace"
ENV_PYTHONUTF8: str = "PYTHONUTF8"
ENV_PYTHONIOENCODING: str = "PYTHONIOENCODING"
ENV_PYTHONUTF8_ENABLED: str = "1"
ENV_LD_LIBRARY_PATH: str = "LD_LIBRARY_PATH"
ENV_LD_LIBRARY_PATH_ORIG: str = "LD_LIBRARY_PATH_ORIG"
ENV_DYLD_LIBRARY_PATH: str = "DYLD_LIBRARY_PATH"
ENV_DYLD_LIBRARY_PATH_ORIG: str = "DYLD_LIBRARY_PATH_ORIG"
ENV_PYINSTALLER_RESET_ENVIRONMENT: str = "PYINSTALLER_RESET_ENVIRONMENT"
ENV_ASTERISMO_FFMPEG_BIN: str = "ASTERISMO_FFMPEG_BIN"

# External Binary & Dependency Names
DEP_KEY_FFMPEG: str = "ffmpeg"
DEP_KEY_FFPROBE: str = "ffprobe"
DEP_KEY_FPCALC: str = "fpcalc"
DEP_KEY_JS_RUNTIME: str = "js_runtime"
DEP_KEY_AUDFPRINT: str = "audfprint"
DEP_KEY_PYTHON: str = "python"
DEP_KEY_WINGET: str = "winget"

BIN_NAME_FFMPEG: str = "ffmpeg"
BIN_NAME_FFPROBE: str = "ffprobe"
BIN_NAME_FPCALC: str = "fpcalc"
BIN_NAME_DENO: str = "deno"
BIN_NAME_WINGET: str = "winget"

# Required Python Packages for Doctor Verification
REQUIRED_PYTHON_PACKAGES: tuple[str, ...] = (
    "PySide6",
    "numpy",
    "scipy",
    "joblib",
    "httpx",
    "yt_dlp",
    "yt_dlp_ejs",
    "curl_cffi",
)

# Vendored audfprint integrity requirements
AUDFPRINT_REQUIRED_FILES: tuple[str, ...] = (
    "__init__.py",
    "audfprint.py",
    "audfprint_analyze.py",
    "audfprint_match.py",
    "audio_read.py",
    "hash_table.py",
    "stft.py",
)

AUDFPRINT_INTEGRITY_MARKERS: dict[str, str] = {
    "audfprint.py": 'reconfigure(encoding="utf-8")',
    "audio_read.py": "-vn",
    "hash_table.py": "_NumpyCoreCompatUnpickler",
}
NUMPY_CORE_LEGACY_PREFIX: str = "numpy.core"
NUMPY_CORE_MODERN_PREFIX: str = "numpy._core"

# Winget Package IDs for anti-AV provisioning
WINGET_FFMPEG_PACKAGE_ID: str = "Gyan.FFmpeg"
WINGET_CHROMAPRINT_PACKAGE_ID: str = "AcoustID.Chromaprint"

# Cloud Recognition Engines & Adapters
ENGINE_NAME_AUDFPRINT: str = "audfprint"
ENGINE_NAME_SHAZAM: str = "shazam"
ENGINE_NAME_ACOUSTID: str = "acoustid"
ENGINE_NAME_AUDIOTAG: str = "audiotag"
ALL_RECOGNITION_ENGINES: tuple[str, ...] = (
    ENGINE_NAME_AUDFPRINT,
    ENGINE_NAME_SHAZAM,
    ENGINE_NAME_ACOUSTID,
    ENGINE_NAME_AUDIOTAG,
)

# Shazam Cloud Adapter Constants
SHAZAM_REQUEST_DELAY_SECONDS: float = 1.5

# AcoustID & MusicBrainz Adapter Constants
ACOUSTID_LOOKUP_ENDPOINT: str = "https://api.acoustid.org/v2/lookup"
ACOUSTID_TRACK_ENDPOINT: str = "https://acoustid.org/track"
ACOUSTID_MIN_SCORE_THRESHOLD: float = 0.60
ACOUSTID_RATE_LIMIT_DELAY_SECONDS: float = 0.60
ACOUSTID_FPCALC_MAX_DURATION_SECONDS: int = 120
ACOUSTID_BLACKLISTED_REGEX: str = r"^94765\d{3}$"

# AudioTag Adapter Constants
AUDIOTAG_ENDPOINT: str = "https://audiotag.info/api"
AUDIOTAG_MIN_DURATION_SECONDS: float = 20.0
AUDIOTAG_LOOP_TARGET_SECONDS: float = 25.0
AUDIOTAG_MAX_UPLOAD_DURATION_SECONDS: float = 90.0
AUDIOTAG_POLL_INTERVAL_SECONDS: float = 0.50
AUDIOTAG_MAX_POLL_ATTEMPTS: int = 50
AUDIOTAG_COOLDOWN_MIN_SECONDS: float = 2.0
AUDIOTAG_COOLDOWN_MAX_SECONDS: float = 5.0
AUDIOTAG_ERROR_CREDIT_EXHAUSTED: str = "CREDIT_EXHAUSTED"
AUDIOTAG_ERROR_KEY_INVALID: str = "KEY_INVALID"
AUDIOTAG_STATUS_FOUND: str = "found"
AUDIOTAG_STATUS_NOT_FOUND: str = "not found"
AUDIOTAG_STATUS_WAIT: str = "wait"

# Long Scan (Tempo & Pitch Permutation) Constants
DEFAULT_LONG_SCAN_SEMITONE_STEPS: tuple[float, ...] = (
    -2.0,
    -1.0,
    -0.5,
    0.5,
    1.0,
    2.0,
)
DEFAULT_LONG_SCAN_SPEED_DRIFT_STEPS: tuple[float, ...] = (
    -4.0,
    -2.0,
    2.0,
    4.167,
)
DEFAULT_ALLOW_CLOUD_LONG_SCAN: bool = False
SYNTH_TEMP_DIRNAME: str = ".tmp_variations"
SYNTH_DEFAULT_SAMPLERATE: int = 44100
SYNTH_FFMPEG_TIMEOUT_SEC: float = 120.0
DEFAULT_SYNTH_MAX_WORKERS: int = 4
FILTER_NAME_AFORMAT: str = "aformat"
FILTER_NAME_RUBBERBAND: str = "rubberband"
FILTER_NAME_ASETRATE: str = "asetrate"
FILTER_NAME_ARESAMPLE: str = "aresample"
FILTER_NAME_ATEMPO: str = "atempo"

# Discord Webhook & Alerts Constants
DISCORD_MAX_RETRIES: int = 3
DISCORD_DEFAULT_TIMEOUT_SEC: float = 10.0
DISCORD_MIN_DISPATCH_INTERVAL_SEC: float = 0.50
DISCORD_MAX_RETRY_AFTER_SEC: float = 60.0
DISCORD_EMBED_COLOR_HIGH_CONFIDENCE: int = 0x10B981  # Emerald green
DISCORD_EMBED_COLOR_MEDIUM_CONFIDENCE: int = 0xF59E0B  # Amber
DISCORD_EMBED_COLOR_TEST: int = 0x3B82F6  # Blue
DISCORD_SUMMARY_MAX_INLINE_GROUPS: int = 10
DISCORD_EMBED_DESCRIPTION_MAX_CHARS: int = 3500
DISCORD_EMBED_TITLE_MAX_CHARS: int = 256
DISCORD_EMBED_MAX_LABEL_CHARS: int = 160
DISCORD_ATTACHMENT_MAX_BYTES: int = 8 * 1024 * 1024  # 8 MiB ceiling below Discord's 10 MiB limit
DISCORD_ATTACHMENT_MAX_STEM_CHARS: int = 80
DISCORD_EMBED_FOOTER_BRAND: str = APP_NAME
DISCORD_HIGH_CONFIDENCE_THRESHOLD: float = 0.80
DISCORD_HIGH_CONFIDENCE_HASH_THRESHOLD: int = 15

# Scan Report Exporter Constants
REPORT_FILENAME_PREFIX: str = "asterismo_scan_report"
REPORT_FORMAT_JSON: str = "json"
REPORT_FORMAT_CSV: str = "csv"
REPORT_FORMAT_MD: str = "md"
SUPPORTED_REPORT_FORMATS: tuple[str, ...] = (
    REPORT_FORMAT_JSON,
    REPORT_FORMAT_CSV,
    REPORT_FORMAT_MD,
)
