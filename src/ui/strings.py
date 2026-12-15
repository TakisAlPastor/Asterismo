"""Centralized user-facing UI strings for Asterismo.

Structured for straightforward internationalization (i18n) without scattering
hardcoded user-facing copy across widgets and dialogs.
"""

from __future__ import annotations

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

DOCTOR_CARD_BADGE_UNKNOWN = "UNKNOWN"
DOCTOR_CARD_PATH_NOT_CHECKED = "Path: Not checked"
DOCTOR_CARD_PATH_NONE = "Path: None"
DOCTOR_CARD_PATH_FMT = "Path: {path}"
DOCTOR_CARD_VERSION_INITIAL = "Version: -"
DOCTOR_CARD_VERSION_FMT = "Version: {version}"

DOCTOR_UNSUPPORTED_PLATFORM_TOOLTIP = (
    "Direct verified downloads are currently available for Windows x64 and Linux x64. "
    "Install ffmpeg and chromaprint via your system package manager and re-run the check."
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
DOCTOR_CMD_LINUX_APT = "sudo apt install ffmpeg libchromaprint-tools"
DOCTOR_CMD_LINUX_DNF = "sudo dnf install ffmpeg chromaprint-tools"
DOCTOR_CMD_LINUX_PACMAN = "sudo pacman -S ffmpeg chromaprint"
DOCTOR_CMD_MACOS_BREW = "brew install ffmpeg chromaprint"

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
# Settings View
# ---------------------------------------------------------------------------
SETTINGS_DIAG_DESCRIPTION = (
    "Inspect and download external binary dependencies "
    "(FFmpeg, FFprobe, Chromaprint fpcalc) with SHA-256 verification."
)

# ---------------------------------------------------------------------------
# Database Catalog View
# ---------------------------------------------------------------------------
CATALOG_LOADING_TRACKS = "Loading tracks..."
CATALOG_TRACKS_COUNT_FMT = "Registered Tracks: {count:,}"
CATALOG_TRACKS_ERROR_FMT = "Error loading tracks: {error}"
CATALOG_TRACKS_FILE_NOT_FOUND = "Error: Database file not found on disk."

# ---------------------------------------------------------------------------
# Scanner View
# ---------------------------------------------------------------------------
SCANNER_RECONCILING_CANDIDATES = "Reconciling candidate files..."
SCANNER_RECONCILE_COMPLETE_FMT = "Candidates refreshed ({total} files)."
SCANNER_RECONCILE_ERROR_FMT = "Error reconciling candidates: {error}"
