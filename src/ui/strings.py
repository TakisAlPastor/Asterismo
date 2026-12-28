"""Centralized user-facing UI strings for Asterismo.

Structured for straightforward internationalization (i18n) without scattering
hardcoded user-facing copy across widgets and dialogs.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# App Shell & Navigation
# ---------------------------------------------------------------------------
NAV_SCANNER = "Multi-Engine Scanner"
NAV_HARVESTER = "Media Harvester"
NAV_CATALOG = "Database Catalog"
NAV_SETTINGS = "Settings"

SHELL_STATUS_READY = "Ready"
SHELL_STATUS_SETTINGS_SAVED = "Settings saved."
SHELL_LOG_INITIALIZED_FMT = "{app_name} desktop workbench initialized."
SHELL_LOG_CLOSING = "Closing application, stopping active workers and subprocesses..."
SHELL_DOCTOR_OK = "External Binaries: Ready"
SHELL_DOCTOR_MISSING_FMT = "Binaries Missing ({count})"
SHELL_LOGS_TOGGLE_SHOW_FMT = "Logs ({count})"
SHELL_LOGS_TOGGLE_HIDE_FMT = "Hide Logs ({count})"

# ---------------------------------------------------------------------------
# Log Console
# ---------------------------------------------------------------------------
LOG_TITLE = "Activity & Diagnostics Log"
LOG_BTN_CLEAR = "Clear"
LOG_BTN_COPY = "Copy All"
LOG_BTN_COLLAPSE = "Hide"
LOG_BTN_EXPAND = "Show"

# ---------------------------------------------------------------------------
# Dependency Doctor View & Dialog
# ---------------------------------------------------------------------------
DOCTOR_DIALOG_TITLE = "System Diagnostics & External Binaries"
DOCTOR_VIEW_TITLE = "External Binary Dependencies"
DOCTOR_VIEW_DESCRIPTION = (
    "Checks local and system PATH binaries required for audio extraction, "
    "splitting, and acoustic fingerprinting. Missing tools can be downloaded "
    "directly with SHA-256 verification (no admin rights required)."
)

DOCTOR_BTN_RUN_CHECK = "Run Binary Check"
DOCTOR_BTN_DOWNLOAD_MISSING = "Download Missing Binaries"
DOCTOR_BTN_CANCEL_DOWNLOAD = "Cancel"
DOCTOR_BTN_COPY_COMMAND = "Copy Command"
DOCTOR_BTN_COPY_DIAGNOSTICS = "Copy"
DOCTOR_BTN_COPY_DIAGNOSTICS_TOOLTIP = "Copy diagnostic details to clipboard"
DOCTOR_BTN_COPIED = "Copied!"

DOCTOR_CARD_FFMPEG_TITLE = "FFmpeg Audio Engine"
DOCTOR_CARD_FFPROBE_TITLE = "FFprobe Media Analyzer"
DOCTOR_CARD_FPCALC_TITLE = "Chromaprint fpcalc (AcoustID)"
DOCTOR_CARD_JS_RUNTIME_TITLE = "JavaScript Runtime (YouTube)"

DOCTOR_CARD_BADGE_UNKNOWN = "UNKNOWN"
DOCTOR_CARD_PATH_NOT_CHECKED = "Path: Not checked"
DOCTOR_CARD_PATH_NONE = "Path: None"
DOCTOR_CARD_PATH_FMT = "Path: {path}"
DOCTOR_CARD_VERSION_INITIAL = "Version: -"
DOCTOR_CARD_VERSION_FMT = "Version: {version}"

DOCTOR_UNSUPPORTED_PLATFORM_TOOLTIP = (
    "Direct verified downloads are currently available for Windows x64 and Linux x64. "
    "Install ffmpeg, chromaprint, and a JavaScript runtime (deno or node) via your "
    "system package manager and re-run the check."
)
DOCTOR_ALL_BINARIES_PRESENT_TOOLTIP = "All external binaries are already operational."

DOCTOR_LOG_START_SWEEP = "Initiating binary dependency diagnostic sweep..."
DOCTOR_LOG_START_DOWNLOAD = "Starting SHA-256 verified download of missing binaries..."
DOCTOR_LOG_CANCEL_REQUESTED = "Cancellation requested. Cleaning up temporary download files..."
DOCTOR_LOG_DOWNLOAD_CANCELLED = "Binary download cancelled. Existing files were not modified."
DOCTOR_LOG_DOWNLOAD_SUCCESS_FMT = "Verified binaries installed successfully: {message}"
DOCTOR_LOG_DOWNLOAD_FAILED_FMT = "Verified binary download failed: {message}"

DOCTOR_STATUS_IDLE = ""
DOCTOR_STATUS_PREPARING = "Preparing verified download..."
DOCTOR_STATUS_PROGRESS_FMT = "{stage} ({done_mb:.1f} / {total_mb:.1f} MB)"
DOCTOR_STATUS_PROGRESS_INDETERMINATE_FMT = "{stage} ({done_mb:.1f} MB)"
DOCTOR_STATUS_CANCELLED = "Download cancelled."
DOCTOR_STATUS_FAILED_FMT = "Download failed: {message}"
DOCTOR_STATUS_COMPLETE = "Download complete. Re-checking dependencies..."

# Non-privileged system package-manager hints (shown on unsupported platforms)
DOCTOR_NATIVE_INSTALL_LABEL = "Install via your system package manager:"
DOCTOR_CMD_LINUX_APT = "sudo apt install ffmpeg libchromaprint-tools nodejs"
DOCTOR_CMD_LINUX_DNF = "sudo dnf install ffmpeg chromaprint-tools nodejs"
DOCTOR_CMD_LINUX_PACMAN = "sudo pacman -S ffmpeg chromaprint deno"
DOCTOR_CMD_MACOS_BREW = "brew install ffmpeg chromaprint deno"

# ---------------------------------------------------------------------------
# MainWindow Startup Missing-Binary Banner
# ---------------------------------------------------------------------------
STARTUP_BANNER_MESSAGE_FMT = (
    "Missing required external binaries ({missing}). "
    "Audio analysis and Long Scan require FFmpeg and FFprobe."
)
STARTUP_BANNER_BTN_SETUP = "Open Dependency Doctor"
STARTUP_BANNER_BTN_DISMISS = "Dismiss"

# ---------------------------------------------------------------------------
# Multi-Engine Scanner View
# ---------------------------------------------------------------------------
SCANNER_TITLE = "Multi-Engine Scanner"
SCANNER_SCOPE_FMT = "{selected} of {total} candidates selected · {dbs} .pklz DBs armed"
SCANNER_MODE_QUICK = "Quick Scan"
SCANNER_MODE_LONG = "Long Scan"
SCANNER_BTN_ADVANCED = "Advanced Options"
SCANNER_BTN_EXPORT = "Export Report"
SCANNER_BTN_START = "Start Scan"
SCANNER_BTN_CANCEL = "Cancel"
SCANNER_BTN_SELECT_ALL = "Select All"
SCANNER_BTN_SELECT_UNSCANNED = "Select Unscanned"
SCANNER_BTN_ADD_FILES = "+ Add Files"
SCANNER_BTN_ADD_FILES_DIALOG = "+ Add Files..."
SCANNER_BTN_ADD_FOLDER = "+ Add Folder"
SCANNER_BTN_ADD_FOLDER_DIALOG = "+ Add Folder..."
SCANNER_BTN_CLEAR_MENU = "Clear"
SCANNER_ACTION_REMOVE_SELECTED = "Remove Selected"
SCANNER_ACTION_CLEAR_SCANNED = "Clear Scanned"
SCANNER_ACTION_CLEAR_MISSING = "Clear Missing"
SCANNER_ACTION_CLEAR_ALL = "Clear All"
SCANNER_BTN_REFRESH_FILES = "Refresh Files"
SCANNER_BTN_PURGE_MISSING = "Purge Missing"
SCANNER_BTN_DB_ADD = "+ Add"
SCANNER_ACTION_ADD_PKLZ = "Add .pklz Files..."
SCANNER_ACTION_LINK_FOLDER = "Link Folder..."
SCANNER_BTN_DB_ALL = "All"
SCANNER_BTN_DB_NONE = "None"
SCANNER_BTN_DB_SYNC = "Sync"
SCANNER_BTN_DB_REFRESH = "Refresh"
SCANNER_DB_COL_NAME = "Database / Folder"
SCANNER_DB_COL_TRACKS = "Tracks"
SCANNER_DB_FILTER_PLACEHOLDER = "Filter databases or folders..."
SCANNER_DB_FOLDER_COUNT_FMT = "{name} ({count})"
SCANNER_DB_CTX_CHECK_ONLY_FOLDER = "Check only this folder"
SCANNER_DB_CTX_REVEAL = "Reveal in File Manager"

SCANNER_SECTION_CANDIDATES = "Candidate Queue"
SCANNER_SECTION_MATCHES = "Match Evidence"
SCANNER_SECTION_DATABASES = "Target .pklz Databases"
SCANNER_ADVANCED_ENGINES_LABEL = "Active Engines"
SCANNER_ADVANCED_BEHAVIOR_LABEL = "Scan Guardrails"

SCANNER_CB_LOCAL = "Local .pklz"
SCANNER_CB_SHAZAM = "Shazam"
SCANNER_CB_ACOUSTID = "AcoustID"
SCANNER_CB_AUDIOTAG = "AudioTag"
SCANNER_CB_EARLY_STOP = "Early stop on high-confidence match"
SCANNER_CB_ALLOW_CLOUD_LONG = "Allow cloud engines during Long Scan"

SCANNER_EMPTY_CANDIDATES_TITLE = "Drop audio files or folders here"
SCANNER_EMPTY_CANDIDATES_HINT = (
    "Supports MP3, WAV, FLAC, OGG, M4A, Opus, MP4, and WebM. "
)
SCANNER_EMPTY_CANDIDATES = (
    "No candidate audio files queued. Drop audio snippets here or click + Add Files."
)
SCANNER_EMPTY_MATCHES = (
    "Select a scanned candidate to inspect engine hits, timecode offsets, and confidence."
)
SCANNER_EMPTY_DBS_TITLE = "No .pklz databases linked"
SCANNER_EMPTY_DBS_HINT = (
    "Drop .pklz files or link a folder to arm local acoustic fingerprint matching."
)
SCANNER_EMPTY_DBS = (
    "No .pklz databases available. Add .pklz files, link a folder, or build one in Media Harvester."
)

SCANNER_DIALOG_ADD_FILES_TITLE = "Add Audio Candidates"
SCANNER_DIALOG_ADD_FOLDER_TITLE = "Add Audio Folder"
SCANNER_DIALOG_ADD_PKLZ_TITLE = "Add .pklz Databases"
SCANNER_DIALOG_LINK_FOLDER_TITLE = "Link .pklz Library Folder"
SCANNER_DIALOG_EXPORT_TITLE = "Export Scan Report"
SCANNER_DIALOG_MIXED_DROP_TITLE = "Mixed Folder Dropped"
SCANNER_DIALOG_MIXED_DROP_BODY = (
    "The dropped folder contains both audio files and .pklz databases. "
    "How would you like to import it?"
)
SCANNER_MIXED_DROP_ADD_AUDIO = "Add Audio"
SCANNER_MIXED_DROP_LINK_PKLZ = "Link .pklz"
SCANNER_MIXED_DROP_BOTH = "Both"
SCANNER_MIXED_DROP_CANCEL = "Cancel"

SCANNER_DROP_UNSUPPORTED_FMT = "Ignored {count} unsupported item(s) dropped onto Scanner."
SCANNER_DB_OFFLINE_PREFIX = "[Offline]"
SCANNER_CONFIRM_CLEAR_ALL_TITLE = "Clear Candidate Queue"
SCANNER_CONFIRM_CLEAR_ALL_BODY = (
    "Remove all candidates and their scan match history from the queue? "
    "Audio files on disk will not be deleted."
)
SCANNER_CANDIDATES_ADDED_FMT = "Added {added} candidate(s) ({total} total in queue)."
SCANNER_CANDIDATES_VERIFIED_FMT = (
    "Verified {total} candidate(s) ({missing} missing on disk)."
)
SCANNER_RECONCILING_CANDIDATES = "Reconciling candidate files..."
SCANNER_INGESTING_CANDIDATES = "Adding audio candidates..."
SCANNER_VERIFYING_CANDIDATES = "Verifying candidate files..."
SCANNER_RECONCILE_COMPLETE_FMT = "Candidates refreshed ({total} files)."
SCANNER_RECONCILE_ERROR_FMT = "Error reconciling candidates: {error}"

SCANNER_STATUS_READY = "Scanner ready"
SCANNER_STATUS_STARTING_FMT = "Starting identification scan ({total} candidates)..."
SCANNER_STATUS_SCANNING_SINGLE_FMT = "Scanning (1/1): {candidate}"
SCANNER_STATUS_SCANNING_BATCH_FMT = "Scanning batch ({total} candidates)..."
SCANNER_STATUS_VARIATION_FMT = "Scanning '{candidate}' [{variation}]..."
SCANNER_STATUS_CANCELLING = "Cancelling scan..."
SCANNER_STATUS_CANCELLED = "Scan cancelled."
SCANNER_STATUS_COMPLETED = "Scan completed successfully."
SCANNER_STATUS_FINISHED_FMT = "Scan finished. Processed {count} tracks."

SCANNER_PHASE_EXTRACTING = "Extracting fingerprints"
SCANNER_PHASE_EXTRACTING_FMT = "Extracting fingerprints: {detail}"
SCANNER_PHASE_MATCHING_DB = "Matching database"
SCANNER_PHASE_MATCHING_DB_FMT = "Matching database: {detail}"
SCANNER_PHASE_CLOUD_QUERY = "Querying cloud engine"
SCANNER_PHASE_CLOUD_QUERY_FMT = "Querying {detail}"
SCANNER_PHASE_CLOUD_QUERY_CANDIDATE_FMT = "Querying {detail}: {candidate}"
SCANNER_PHASE_SYNTHESIZING = "Synthesizing variations"
SCANNER_PHASE_SYNTHESIZING_FMT = "Synthesizing {detail}"
SCANNER_PHASE_SYNTHESIZING_CANDIDATE_FMT = "Synthesizing {candidate} [{detail}]"
SCANNER_PHASE_LONG_MATCHING_DB = "Long Scan matching database"
SCANNER_PHASE_LONG_MATCHING_DB_FMT = "Long Scan matching: {detail}"
SCANNER_PHASE_LONG_CLOUD_QUERY = "Long Scan cloud query"
SCANNER_PHASE_LONG_CLOUD_QUERY_FMT = "Long Scan querying {detail}"
SCANNER_PHASE_LONG_CLOUD_QUERY_CANDIDATE_FMT = "Long Scan querying {detail}: {candidate}"

SCANNER_PROGRESS_PCT_FMT = "{percent}%"
SCANNER_PROGRESS_DB_METRIC_FMT = "DB {current}/{total} · {percent}%"
SCANNER_PROGRESS_VAR_METRIC_FMT = "Var {current}/{total} · {percent}%"
SCANNER_PROGRESS_COUNTER_METRIC_FMT = "{current}/{total} · {percent}%"

# ---------------------------------------------------------------------------
# Media Harvester View
# ---------------------------------------------------------------------------
HARVESTER_TITLE = "Media Harvester"
HARVESTER_SUBTITLE = "Download archives, split long audio, and compile local .pklz fingerprint databases."
HARVESTER_BTN_OPTIONS = "Harvest Options"
HARVESTER_OPT_COOKIES_LABEL = "Browser Cookies:"
HARVESTER_OPT_KEEP_AUDIO = "Keep Downloaded Audio"
HARVESTER_OPT_SPLIT_LONG = "Split Long Audio"
HARVESTER_OPT_THRESHOLD_LABEL = "Threshold (s):"
HARVESTER_OPT_SEGMENT_LABEL = "Segment (s):"
HARVESTER_BTN_START = "Start Harvest"
HARVESTER_BTN_START_QUEUE = "Start Queue"
HARVESTER_BTN_RETRY_FAILED = "Retry Failed"
HARVESTER_BTN_PAUSE = "Pause"
HARVESTER_BTN_RESUME = "Resume"
HARVESTER_BTN_SKIP_LINK = "Skip Link"
HARVESTER_BTN_STOP = "Stop"
HARVESTER_BTN_CANCEL = "Cancel"
HARVESTER_BTN_ADD = "Add to Queue"
HARVESTER_BTN_IMPORT = "Import .txt..."
HARVESTER_BTN_EXPORT = "Export .txt..."
HARVESTER_BTN_REMOVE = "Remove Selected"
HARVESTER_BTN_CLEAR = "Clear Queue"
HARVESTER_BTN_CLEAR_COMPLETED = "Clear Completed"
HARVESTER_SECTION_QUEUE = "Harvest Queue"
HARVESTER_URL_PLACEHOLDER = "Paste YouTube, SoundCloud, or web directory URL..."
HARVESTER_PREFIX_PLACEHOLDER = "Database prefix (e.g. euro_80s_radio)"
HARVESTER_DISK_FOLDER_PLACEHOLDER = "Choose an audio folder to split and compile..."
HARVESTER_EMPTY_QUEUE = (
    "Queue is empty. Paste a channel, playlist, or archive URL above, or import a .txt list."
)
HARVESTER_STATUS_PENDING = "PENDING"
HARVESTER_STATUS_DISCOVERING = "DISCOVERING"
HARVESTER_STATUS_RUNNING = "RUNNING"
HARVESTER_STATUS_PAUSED = "PAUSED"
HARVESTER_STATUS_COMPLETED = "COMPLETED"
HARVESTER_STATUS_PARTIAL = "PARTIAL"
HARVESTER_STATUS_FAILED = "FAILED"
HARVESTER_STATUS_SKIPPED = "SKIPPED"
HARVESTER_STATUS_STOPPED = "STOPPED"
HARVESTER_PROGRESS_FMT = "{completed}/{total}"
HARVESTER_PROGRESS_FAILED_FMT = "{completed}/{total} · {failed} failed"
HARVESTER_DISCOVERY_PROGRESS_PLACEHOLDER = "..."
HARVESTER_DISCOVERY_DETAILS = "Discovering videos..."
HARVESTER_STATUS_STARTING_QUEUE = "Starting harvest queue..."
HARVESTER_STATUS_STARTING_DISK_FMT = "Starting local build: {prefix}..."
HARVESTER_PHASE_DISCOVERING_FMT = "Discovering videos: {detail}..."
HARVESTER_PHASE_DISCOVERING_GENERIC = "Discovering videos..."
HARVESTER_PHASE_DOWNLOADING_FMT = "Downloading: {detail}..."
HARVESTER_PHASE_SPLITTING_FMT = "Splitting long audio: {detail}..."
HARVESTER_PHASE_BUILDING_FMT = "Compiling .pklz: {detail}..."
HARVESTER_METRIC_DISCOVERING_FMT = "Task {current}/{total} · Discovering"
HARVESTER_METRIC_CRAWL_FMT = "{files} file(s) found"
HARVESTER_METRIC_PROGRESS_FMT = "{current}/{total} · {percent}%"
HARVESTER_BACKOFF_BANNER_FMT = "Rate limited: backing off for {seconds:.1f}s ({reason})"
HARVESTER_CTX_RETRY_FAILED = "Retry Failed Tracks"
HARVESTER_CTX_RESET_PENDING = "Reset to Pending"
HARVESTER_CTX_REMOVE = "Remove"
HARVESTER_LOG_RETRY_FAILED_START = "Initiating targeted retry of failed/partial harvester tasks..."
HARVESTER_LOG_RETRY_TASK_FMT = "Initiating targeted retry for task #{task_id}..."
HARVESTER_LOG_TASK_RESET_FMT = "Reset task #{task_id} to pending."
HARVESTER_LOG_TASK_REMOVED_FMT = "Removed task #{task_id} from queue."

# ---------------------------------------------------------------------------
# Database Catalog View
# ---------------------------------------------------------------------------
CATALOG_TITLE = "Database Catalog"
CATALOG_BTN_BROWSE = "Browse..."
CATALOG_BTN_RECONCILE = "Reconcile Disk"
CATALOG_BTN_SYNC_ALL = "Sync All"
CATALOG_BTN_ADD_PKLZ = "+ Add .pklz..."
CATALOG_BTN_LINK_FOLDER = "+ Link Folder..."
CATALOG_BTN_CLEAN_MISSING = "Clean Missing"
CATALOG_SOURCES_LABEL = "Library Sources"
CATALOG_SOURCE_BUILTIN = "Built-in Library"
CATALOG_SOURCE_STANDALONE = "Standalone Files"
CATALOG_LOCATION_BUILTIN = "Built-in"
CATALOG_LOCATION_STANDALONE = "Standalone"
CATALOG_SOURCE_FILTER_TOOLTIP = "Click to filter catalog to this source"
CATALOG_SOURCE_OPEN_TOOLTIP = "Open folder in file manager"
CATALOG_SOURCE_UNLINK_TOOLTIP = "Unlink folder from catalog (files on disk stay untouched)"
CATALOG_VIEW_TREE = "Tree"
CATALOG_VIEW_FLAT = "Flat"
CATALOG_COL_NAME = "Name"
CATALOG_COL_FILE_NAME = "File Name"
CATALOG_COL_LOCATION = "Location"
CATALOG_COL_TRACKS = "Tracks"
CATALOG_COL_HASHES = "Hashes"
CATALOG_COL_SIZE = "Size"
CATALOG_DB_SEARCH_PLACEHOLDER = "Filter databases or folders..."
CATALOG_METRIC_DBS = "Databases"
CATALOG_METRIC_TRACKS = "Total Tracks"
CATALOG_METRIC_MISSING = "Offline / Missing"
CATALOG_METRIC_SIZE = "Total Size"
CATALOG_SECTION_DATABASES = "Compiled .pklz Archives"
CATALOG_SECTION_TRACKS = "Track Inspector"
CATALOG_SEARCH_PLACEHOLDER = "Filter tracks in selected database..."
CATALOG_EMPTY_DBS_TITLE = "No .pklz databases in your library"
CATALOG_EMPTY_DBS_HINT = (
    "Drop .pklz files or folders here, add existing files in place, or compile one in Media Harvester."
)
CATALOG_EMPTY_TRACKS = "Select a .pklz database on the left to inspect its registered tracks."
CATALOG_EMPTY_INSPECTOR = "Select a database or folder on the left to inspect its details."
CATALOG_LOADING_TRACKS = "Loading tracks..."
CATALOG_TRACKS_COUNT_FMT = "Registered Tracks: {count:,}"
CATALOG_TRACKS_FILTERED_COUNT_FMT = "{visible:,} of {total:,} matching"
CATALOG_TRACKS_OFFLINE_BADGE = "Cached (Offline)"
CATALOG_TRACKS_ERROR_FMT = "Error loading tracks: {error}"
CATALOG_TRACKS_FILE_NOT_FOUND = "Error: Database file not found on disk."
CATALOG_INSPECTOR_TITLE_ARCHIVE = "Archive Inspector"
CATALOG_INSPECTOR_TITLE_FOLDER = "Folder Summary"
CATALOG_INSPECTOR_META_PATH = "Path"
CATALOG_INSPECTOR_META_SHA256 = "SHA-256"
CATALOG_INSPECTOR_META_HASHES = "Hashes"
CATALOG_INSPECTOR_META_SIZE = "Size"
CATALOG_INSPECTOR_BTN_REVEAL = "Reveal"
CATALOG_INSPECTOR_BTN_COPY_BUILTIN = "Copy to Built-in"
CATALOG_INSPECTOR_BTN_REMOVE = "Remove"
CATALOG_INSPECTOR_BTN_OPEN = "Open"
CATALOG_INSPECTOR_BTN_SYNC = "Sync"
CATALOG_INSPECTOR_BTN_UNLINK = "Unlink"
CATALOG_INSPECTOR_BTN_COPY_SHA256 = "Copy SHA-256"
CATALOG_INSPECTOR_BTN_COPIED = "Copied!"
CATALOG_INSPECTOR_CTX_COPY_TRACK = "Copy Track Name"
CATALOG_FOLDER_METRIC_DBS = "Databases"
CATALOG_FOLDER_METRIC_TRACKS = "Total Tracks"
CATALOG_FOLDER_METRIC_HASHES = "Total Hashes"
CATALOG_FOLDER_METRIC_SIZE = "Total Size"
CATALOG_FOLDER_METRIC_OFFLINE = "Offline"
CATALOG_CTX_REMOVE = "Remove from Catalog"
CATALOG_CTX_COPY_BUILTIN = "Copy to Built-in Library"
CATALOG_CTX_REVEAL = "Reveal in File Manager"
CATALOG_SYNCING_ALL = "Synchronizing linked .pklz libraries..."
CATALOG_ADDING_FILES = "Linking .pklz files..."
CATALOG_LINKING_FOLDER_FMT = "Linking folder '{folder}'..."
CATALOG_STATUS_READY = "Catalog ready"
CATALOG_INDEXING_ITEM_FMT = "Indexing: {filename}"
CATALOG_PROGRESS_METRIC_FMT = "{current}/{total} · {percent}%"
CATALOG_CLEANED_MISSING_FMT = "Cleaned {count} missing database record(s)."
CATALOG_SYNC_COMPLETE_FMT = (
    "Library synced: {indexed} indexed, {skipped} unchanged, {offline} offline."
)
CATALOG_SYNC_CANCELLED = "Library sync cancelled."
CATALOG_COPYING_FMT = "Copying '{name}' to Built-in Library..."
CATALOG_COPY_COMPLETE_FMT = "Copied '{name}' into Built-in Library."
CATALOG_COPY_CANCELLED = "Copy to Built-in Library cancelled."
CATALOG_MUTATION_BUSY = "Another library operation is already in progress. Please wait."
CATALOG_DROP_UNSUPPORTED_FMT = "Ignored {count} non-.pklz item(s) dropped onto Database Catalog."

# ---------------------------------------------------------------------------
# Settings View
# ---------------------------------------------------------------------------
SETTINGS_TITLE = "Settings"
SETTINGS_SECTION_GENERAL = "Appearance & Scan Defaults"
SETTINGS_SECTION_DOWNLOAD_RESILIENCE = "Download Resilience"
SETTINGS_SECTION_PATHS = "Storage & Output Locations"
SETTINGS_SECTION_LONG_SCAN = "Long Scan Acoustic Variations"
SETTINGS_SECTION_SECRETS = "Cloud Recognition & Notifications"
SETTINGS_SECTION_DIAGNOSTICS = "External Binaries"

SETTINGS_LABEL_THEME = "Interface Theme"
SETTINGS_LABEL_SCAN_MODE = "Default Scan Mode"
SETTINGS_LABEL_MAX_DOWNLOADS = "Max Concurrent Downloads"
SETTINGS_LABEL_FP_WORKERS = "Fingerprint Workers"
SETTINGS_DOWNLOAD_RESILIENCE_DESC = (
    "Configure network timeouts, retry budgets, request pacing, and IPv4 routing "
    "for Media Harvester."
)
SETTINGS_LABEL_SOCKET_TIMEOUT = "Socket Timeout (s)"
SETTINGS_LABEL_MAX_RETRIES = "Max Retries"
SETTINGS_LABEL_REQUEST_DELAY = "Request Delay (s)"
SETTINGS_LABEL_FORCE_IPV4 = "Force IPv4"
SETTINGS_FORCE_IPV4_TOOLTIP = (
    "Bind outbound downloads to IPv4 (0.0.0.0). Disable on IPv6-only networks."
)

SETTINGS_PATH_BUILTIN_DB = "Built-in Library (.pklz):"
SETTINGS_PATH_ARCHIVE = "Harvested Audio Archive:"
SETTINGS_PATH_OUTPUT = "Default Export Folder:"
SETTINGS_PATH_LOGS = "Application Logs:"
SETTINGS_DIALOG_SELECT_DIR = "Select Directory"

SETTINGS_LONG_SCAN_DESC = (
    "Configure pitch shifts (semitones) and coupled analog speed drift "
    "percentages applied during Long Scan."
)
SETTINGS_LABEL_SEMITONES = "Semitone Shifts"
SETTINGS_SEMITONES_PLACEHOLDER = "-2.0, -1.0, -0.5, 0.5, 1.0, 2.0"
SETTINGS_SEMITONES_TOOLTIP = (
    "Semitone offsets for independent pitch shifts (rubberband/atempo)."
)
SETTINGS_LABEL_SPEED_DRIFTS = "Speed Drift (%)"
SETTINGS_SPEED_DRIFTS_PLACEHOLDER = "-4.0, -2.0, 2.0, 4.167"
SETTINGS_SPEED_DRIFTS_TOOLTIP = (
    "Coupled speed drift percentages (asetrate/aresample, e.g. -4.0, -2.0, 2.0, 4.167)."
)

SETTINGS_LABEL_ACOUSTID = "AcoustID API Key"
SETTINGS_LABEL_AUDIOTAG = "AudioTag API Key"
SETTINGS_LABEL_DISCORD_WEBHOOK = "Discord Webhook URL"

SETTINGS_BTN_SAVE = "Save Settings"
SETTINGS_BTN_RESET = "Reset to Defaults"
SETTINGS_BTN_BROWSE = "Browse..."
SETTINGS_BTN_OPEN = "Open"
SETTINGS_BTN_SHOW = "Show"
SETTINGS_BTN_HIDE = "Hide"
SETTINGS_BTN_TEST_WEBHOOK = "Test"
SETTINGS_BTN_TESTING_WEBHOOK = "Testing..."
SETTINGS_BTN_OPEN_DOCTOR = "Open Dependency Doctor"

SETTINGS_STATUS_UNSAVED = "Unsaved changes"
SETTINGS_STATUS_SAVED = "Settings saved"
SETTINGS_STATUS_SAVE_FAILED = "Save failed"
SETTINGS_CREDENTIAL_CONFIGURED = "Configured"
SETTINGS_CREDENTIAL_NOT_SET = "Not set"
SETTINGS_WEBHOOK_VERIFIED = "Webhook verified"
SETTINGS_WEBHOOK_FAILED = "Webhook failed"
SETTINGS_WEBHOOK_EMPTY_WARNING = "Enter a webhook URL first"

SETTINGS_LOG_SAVED = "Application settings and secret credentials saved successfully."
SETTINGS_LOG_SAVE_FAILED_FMT = "Failed to save settings: {error}"
SETTINGS_LOG_WEBHOOK_EMPTY = "[!] Discord Webhook URL is empty."
SETTINGS_LOG_WEBHOOK_SUCCESS_FMT = "[+] Discord Webhook Test: {message}"
SETTINGS_LOG_WEBHOOK_FAILED_FMT = "[!] Discord Webhook Test Failed: {message}"
SETTINGS_LOG_WEBHOOK_ERROR_FMT = "[!] Discord Webhook Test Error: {message}"
SETTINGS_LOG_DOCTOR_UNAVAILABLE = "Dependency Doctor service is unavailable."

SETTINGS_DIAG_DESCRIPTION = (
    "Inspect and download external binary dependencies "
    "(FFmpeg, FFprobe, Chromaprint fpcalc, JavaScript Runtime / Deno) "
    "with SHA-256 verification."
)
