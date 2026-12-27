"""Adapter for yt-dlp library operations with browser cookies and cooperative cancellation."""
from __future__ import annotations

import logging
import os
import random
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

import yt_dlp
from yt_dlp.networking.impersonate import ImpersonateTarget

from src.core.config.constants import (
    ARCHIVE_ORG_HOST_SUBSTRING,
    REDACTED_SECRET_PLACEHOLDER,
    YTDLP_BEST_AUDIO_FORMAT,
    YTDLP_FILENAME_TEMPLATE,
)
from src.core.config.models import BrowserCookieSource, DownloadResilienceConfig

logger = logging.getLogger(__name__)

_IPV4_BIND_ADDRESS: str = "0.0.0.0"
_RETRY_BACKOFF_CAP_SECONDS: float = 20.0
_RETRY_BACKOFF_JITTER_MAX_SECONDS: float = 0.5
_MIN_FRAGMENT_RETRIES: int = 10
_MAX_EXTRACTOR_RETRIES: int = 3
_MIN_FILE_ACCESS_RETRIES: int = 5
_RETRY_SLEEP_CATEGORIES: tuple[str, ...] = (
    "http",
    "fragment",
    "extractor",
    "file_access",
)
_URL_USERINFO_REGEX: re.Pattern[str] = re.compile(
    r"(https?://)([^/\s@]+)@",
    re.IGNORECASE,
)
_SENSITIVE_QUERY_PARAM_REGEX: re.Pattern[str] = re.compile(
    r"([?&][^=&\s]*(?:token|key|auth|sig|cookie|password|secret)[^=&\s]*=)([^&\s]*)",
    re.IGNORECASE,
)
_DEBUG_RETRY_KEYWORDS: tuple[str, ...] = (
    "retrying",
    "retry",
    "timed out",
    "timeout",
    "sleeping",
    "got error",
)


def _redact_log_message(message: str) -> str:
    """Redact URL credentials and sensitive query parameter values from log lines."""
    redacted = _URL_USERINFO_REGEX.sub(
        rf"\1{REDACTED_SECRET_PLACEHOLDER}@", message
    )
    redacted = _SENSITIVE_QUERY_PARAM_REGEX.sub(
        rf"\1{REDACTED_SECRET_PLACEHOLDER}", redacted
    )
    return redacted


class _YtDlpLogger:
    """Custom yt-dlp logger forwarding redacted retry diagnostics and warnings."""

    def __init__(self, on_log: Callable[[str], None] | None = None) -> None:
        self._on_log = on_log

    def debug(self, msg: str) -> None:
        """Forward retry and timeout notices emitted via to_screen/debug."""
        if self._on_log is None or not msg:
            return
        lower_msg = msg.lower()
        if any(keyword in lower_msg for keyword in _DEBUG_RETRY_KEYWORDS):
            self._on_log(_redact_log_message(msg))

    def warning(self, msg: str) -> None:
        """Forward warnings after redacting embedded credentials and tokens."""
        if self._on_log is not None and msg:
            self._on_log(_redact_log_message(msg))

    def error(self, msg: str) -> None:
        """Forward errors after redacting embedded credentials and tokens."""
        if self._on_log is not None and msg:
            self._on_log(_redact_log_message(msg))


def _make_cooperative_retry_sleep(
    cancel_event: threading.Event | None,
) -> Callable[[int], float]:
    """Return a yt-dlp retry_sleep_function that aborts promptly on cancel_event."""

    def _sleep(retry_number: int) -> float:
        if cancel_event is not None and cancel_event.is_set():
            raise YtDlpCancelledError("Retry wait cancelled by user.")
        delay = min(_RETRY_BACKOFF_CAP_SECONDS, float(2 ** max(0, int(retry_number))))
        delay += random.uniform(0.0, _RETRY_BACKOFF_JITTER_MAX_SECONDS)
        if cancel_event is not None:
            if cancel_event.wait(delay):
                raise YtDlpCancelledError("Retry wait cancelled by user.")
        else:
            time.sleep(delay)
        # Return 0 so yt-dlp does not invoke blocking time.sleep() itself.
        return 0.0

    return _sleep


class YtDlpError(Exception):
    """Base exception for yt-dlp adapter errors."""


class YtDlpCancelledError(YtDlpError):
    """Raised when an ongoing extraction or download is cancelled by user request."""


class YtDlpAdapter:
    """Encapsulates yt-dlp operations with browser cookie and cancellation support."""

    def __init__(
        self,
        cookie_source: BrowserCookieSource = BrowserCookieSource.NONE,
        impersonate_target: str = "",
        extra_opts: dict[str, Any] | None = None,
        ffmpeg_location: Path | None = None,
        resilience: DownloadResilienceConfig | None = None,
        on_log: Callable[[str], None] | None = None,
        js_runtimes: dict[str, dict[str, str]] | None = None,
    ) -> None:
        self._cookie_source = cookie_source
        self._impersonate_target = impersonate_target.strip()
        self._extra_opts = dict(extra_opts) if extra_opts else {}
        self._ffmpeg_location = ffmpeg_location
        self._resilience = resilience or DownloadResilienceConfig()
        self._on_log = on_log
        self._js_runtimes: dict[str, dict[str, str]] = (
            dict(js_runtimes) if js_runtimes else {}
        )

    def _build_opts(
        self,
        outtmpl: str | None = None,
        flat_playlist: bool = False,
        progress_hook: Callable[[dict[str, Any]], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Construct a baseline options dictionary for YoutubeDL."""
        max_retries = self._resilience.max_retries
        fragment_retries = (
            max(max_retries * 2, _MIN_FRAGMENT_RETRIES) if max_retries > 0 else 0
        )
        extractor_retries = (
            min(max(max_retries, 1), _MAX_EXTRACTOR_RETRIES) if max_retries > 0 else 0
        )
        file_access_retries = (
            max(max_retries, _MIN_FILE_ACCESS_RETRIES) if max_retries > 0 else 0
        )
        retry_sleep_fn = _make_cooperative_retry_sleep(cancel_event)

        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": False,
            "logger": _YtDlpLogger(on_log=self._on_log),
            "format": YTDLP_BEST_AUDIO_FORMAT,
            "noplaylist": True,
            "ignoreerrors": False,
            "windowsfilenames": True,
            "restrictfilenames": False,
            "socket_timeout": self._resilience.socket_timeout_seconds,
            "retries": max_retries,
            "fragment_retries": fragment_retries,
            "extractor_retries": extractor_retries,
            "file_access_retries": file_access_retries,
            "continuedl": True,
            "retry_sleep_functions": {
                category: retry_sleep_fn for category in _RETRY_SLEEP_CATEGORIES
            },
        }

        if self._resilience.force_ipv4:
            opts["source_address"] = _IPV4_BIND_ADDRESS

        if flat_playlist:
            opts["extract_flat"] = "in_playlist"
            opts["noplaylist"] = False

        if outtmpl:
            opts["outtmpl"] = outtmpl

        if progress_hook:
            opts["progress_hooks"] = [progress_hook]

        if self._cookie_source != BrowserCookieSource.NONE:
            opts["cookiesfrombrowser"] = (self._cookie_source.value,)

        if self._impersonate_target:
            try:
                target_obj = ImpersonateTarget.from_str(
                    self._impersonate_target)
                opts["impersonate"] = target_obj
            except Exception as exc:
                logger.warning(
                    "Failed to configure impersonate target '%s': %s",
                    self._impersonate_target,
                    exc,
                )

        if self._ffmpeg_location is not None:
            opts["ffmpeg_location"] = str(self._ffmpeg_location)

        if self._js_runtimes:
            opts["js_runtimes"] = dict(self._js_runtimes)

        opts.update(self._extra_opts)
        return opts

    @staticmethod
    def disambiguate_archive_org_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Disambiguate Archive.org items where multiple tracks share the parent webpage_url.

        In multi-file Archive.org uploads, each file entry receives the parent item's
        webpage_url by default. When downloading by webpage_url, yt-dlp attempts to fetch
        the whole collection repeatedly without finding direct audio codecs. Replacing
        shared webpage_url with the direct file url forces yt-dlp to download individual files.
        """
        shared_urls: dict[str, int] = {}
        for entry in entries:
            if isinstance(entry, dict) and entry.get("webpage_url"):
                webpage = str(entry["webpage_url"])
                shared_urls[webpage] = shared_urls.get(webpage, 0) + 1

        for entry in entries:
            if isinstance(entry, dict):
                webpage = str(entry.get("webpage_url") or "")
                file_url = str(entry.get("url") or "")
                if shared_urls.get(webpage, 0) > 1 and "://" in file_url:
                    entry["webpage_url"] = file_url

        return entries

    def extract_info(
        self,
        url: str,
        download: bool = False,
        process: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Extract metadata and item listings from a URL without downloading media files."""
        if cancel_event is not None and cancel_event.is_set():
            raise YtDlpCancelledError("Extraction cancelled before starting.")

        opts = self._build_opts(flat_playlist=True, cancel_event=cancel_event)
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(
                    url, download=download, process=process)
        except YtDlpCancelledError:
            raise
        except Exception as exc:
            raise YtDlpError(
                f"Failed to extract info from {url}: {exc}") from exc

        if not isinstance(info, dict):
            raise YtDlpError(
                f"Expected dict info metadata, got {type(info).__name__}")

        if cancel_event is not None and cancel_event.is_set():
            raise YtDlpCancelledError("Extraction cancelled after completion.")

        # Disambiguate multi-track items on Archive.org
        if ARCHIVE_ORG_HOST_SUBSTRING in url.lower():
            raw_entries = info.get("entries")
            if isinstance(raw_entries, list):
                self.disambiguate_archive_org_entries(raw_entries)

        return info

    def download_track(
        self,
        url: str,
        output_dir: Path,
        filename_template: str = YTDLP_FILENAME_TEMPLATE,
        cancel_event: threading.Event | None = None,
        progress_callback: Callable[[int, int], None] | None = None,
    ) -> Path:
        """Download a single audio track using yt-dlp into output_dir.

        Raises YtDlpCancelledError if cancel_event is set during download.
        Returns Path to the downloaded audio file.
        """
        if cancel_event is not None and cancel_event.is_set():
            raise YtDlpCancelledError("Download cancelled before starting.")

        output_dir.mkdir(parents=True, exist_ok=True)
        outtmpl = str(output_dir / filename_template)
        downloaded_filepath: list[str] = []

        def _hook(status_dict: dict[str, Any]) -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise YtDlpCancelledError("Download cancelled by user.")

            status = status_dict.get("status")
            if status == "downloading" and progress_callback is not None:
                downloaded = int(status_dict.get("downloaded_bytes") or 0)
                total = int(
                    status_dict.get("total_bytes")
                    or status_dict.get("total_bytes_estimate")
                    or 0
                )
                progress_callback(downloaded, total)
            elif status == "finished":
                filename = status_dict.get("filename")
                if filename and os.path.exists(filename):
                    downloaded_filepath.append(filename)

        def _postprocessor_hook(status_dict: dict[str, Any]) -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise YtDlpCancelledError("Download cancelled by user.")
            filepath = status_dict.get("filepath")
            if filepath and os.path.exists(filepath):
                downloaded_filepath.append(filepath)

        opts = self._build_opts(
            outtmpl=outtmpl,
            progress_hook=_hook,
            cancel_event=cancel_event,
        )
        opts["postprocessor_hooks"] = [_postprocessor_hook]

        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([url])
                if cancel_event is not None and cancel_event.is_set():
                    raise YtDlpCancelledError("Download cancelled by user.")
        except YtDlpCancelledError:
            raise
        except Exception as exc:
            raise YtDlpError(f"Failed downloading {url}: {exc}") from exc

        if cancel_event is not None and cancel_event.is_set():
            raise YtDlpCancelledError("Download cancelled by user.")

        # Prefer the most recently recorded valid path (often transformed by post-processors)
        for cand in reversed(downloaded_filepath):
            if os.path.isfile(cand):
                return Path(cand)

        # Fallback only if hook/prepare_filename missed extension switch
        candidates = [p for p in output_dir.glob("*") if p.is_file()]
        if candidates:
            candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
            return candidates[0]

        raise YtDlpError(
            f"File was not found in {output_dir} after yt-dlp reported success.")
