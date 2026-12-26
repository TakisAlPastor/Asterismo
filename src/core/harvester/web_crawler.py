"""Open web directory crawler and direct HTTP file downloader."""
from __future__ import annotations

from collections import deque
import datetime
from email.utils import parsedate_to_datetime
import hashlib
import html.parser
import posixpath
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit
import threading
import time

import httpx

from src.core.config.constants import (
    DIRECTORY_INDEX_SIGNATURES,
    IIS_PARENT_DIR_TEXT,
    PART_FILE_SUFFIX,
    SUPPORTED_AUDIO_EXTENSIONS,
    UTF8_ENCODING,
    WEB_CRAWLER_MAX_DEPTH,
    WEB_CRAWLER_MAX_FOLDERS,
    WEB_CRAWLER_MAX_PAGE_BYTES,
)
from src.core.config.models import DownloadResilienceConfig

_IPV4_BIND_ADDRESS: str = "0.0.0.0"
_CONNECT_POOL_TIMEOUT_CAP_SECONDS: float = 15.0
_RETRY_BACKOFF_CAP_SECONDS: float = 20.0
_RETRY_AFTER_MAX_SECONDS: float = 120.0
_HTTP_STATUS_PARTIAL_CONTENT: int = 206
_HTTP_STATUS_RANGE_NOT_SATISFIABLE: int = 416
_RETRYABLE_HTTP_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})
_RETRY_AFTER_STATUS_CODES: frozenset[int] = frozenset({429, 503})
_TRANSIENT_HTTPX_ERRORS: tuple[type[Exception], ...] = (
    httpx.TimeoutException,
    httpx.NetworkError,
    httpx.RemoteProtocolError,
)

_ISO_DATE_REGEX: re.Pattern[str] = re.compile(
    r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
_DMY_DATE_REGEX: re.Pattern[str] = re.compile(
    r"(?<!\d)(\d{1,2})-([A-Za-z]{3})-(\d{4})(?!\d)")
_MONTH_NAME_MAP: dict[str, int] = {
    month: index
    for index, month in enumerate(
        ("jan", "feb", "mar", "apr", "may", "jun",
         "jul", "aug", "sep", "oct", "nov", "dec"),
        start=1,
    )
}
_SAFE_URL_CHARS: str = "/%:@!$&'()*+,;=~"


class WebCrawlerError(Exception):
    """Raised when web crawling or direct file downloading fails."""


class WebCrawlerCancelledError(WebCrawlerError):
    """Raised when an ongoing crawl or download is cancelled by the caller."""


@dataclass(frozen=True)
class WebCrawlerListingResult:
    """Parsed items from an open web directory HTML page."""

    files: tuple[tuple[str, str | None], ...]  # (url, optional YYYYMMDD date)
    folders: tuple[str, ...]
    signature: str


def sanitize_web_url(url: str) -> str | None:
    """Ensure URL is valid HTTP/HTTPS, percent-encoded where necessary, without fragments."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None

    scheme_lower = parts.scheme.lower()
    if scheme_lower not in ("http", "https") or not parts.netloc:
        return None

    path = re.sub(r"%(?![0-9A-Fa-f]{2})", "%25", parts.path or "/")
    encoded_path = quote(path, safe=_SAFE_URL_CHARS)
    return urlunsplit((scheme_lower, parts.netloc, encoded_path, parts.query, ""))


def ensure_folder_url(url: str) -> str:
    """Ensure a directory listing URL ends with a trailing slash."""
    parts = urlsplit(url)
    if parts.path.endswith("/"):
        return url
    return urlunsplit((parts.scheme, parts.netloc, parts.path + "/", parts.query, ""))


def parse_listing_date(text: str) -> str | None:
    """Extract a YYYYMMDD date from Apache/nginx/IIS table row text."""
    iso_match = _ISO_DATE_REGEX.search(text)
    if iso_match:
        year, month, day = int(iso_match.group(1)), int(
            iso_match.group(2)), int(iso_match.group(3))
    else:
        dmy_match = _DMY_DATE_REGEX.search(text)
        if not dmy_match:
            return None
        month_name = dmy_match.group(2).lower()
        if month_name not in _MONTH_NAME_MAP:
            return None
        year = int(dmy_match.group(3))
        month = _MONTH_NAME_MAP[month_name]
        day = int(dmy_match.group(1))

    try:
        return datetime.date(year, month, day).strftime("%Y%m%d")
    except ValueError:
        return None


class _DirectoryAnchorParser(html.parser.HTMLParser):
    """HTML parser extracting links and contextual date text from directory indexes."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title: str = ""
        self.heading: str = ""
        # href, link text, text after link, text before link
        self.links: list[list[str]] = []
        self._current_tag: str = ""
        self._captured_tags: set[str] = set()
        self._in_anchor: bool = False
        self._after_anchor: bool = False
        self._before_buffer: str = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("title", "h1") and tag not in self._captured_tags:
            self._current_tag = tag
        elif tag == "a":
            href = dict(attrs).get("href")
            self._after_anchor = False
            if href:
                self.links.append([href, "", "", self._before_buffer])
                self._in_anchor = True
            self._before_buffer = ""
        elif tag == "tr":
            self._after_anchor = False

    def handle_endtag(self, tag: str) -> None:
        if tag == self._current_tag:
            self._captured_tags.add(tag)
            self._current_tag = ""
        elif tag == "a" and self._in_anchor:
            self._in_anchor = False
            self._after_anchor = True
        elif tag == "tr":
            self._after_anchor = False

    def handle_data(self, data: str) -> None:
        if self._current_tag == "title":
            self.title += data
        elif self._current_tag == "h1":
            self.heading += data

        if self._in_anchor and self.links:
            self.links[-1][1] += data
            return
        if self._after_anchor and self.links:
            self.links[-1][2] += data
        self._before_buffer += data


def _parse_retry_after(header_value: str | None) -> float | None:
    """Parse an HTTP Retry-After header (delta-seconds or HTTP-date), capped at 120s."""
    if not header_value:
        return None
    stripped = header_value.strip()
    if not stripped:
        return None
    try:
        seconds = float(stripped)
        return max(0.0, min(_RETRY_AFTER_MAX_SECONDS, seconds))
    except ValueError:
        pass
    try:
        target_dt = parsedate_to_datetime(stripped)
        if target_dt.tzinfo is None:
            target_dt = target_dt.replace(tzinfo=datetime.timezone.utc)
        delta = (target_dt - datetime.datetime.now(datetime.timezone.utc)).total_seconds()
        return max(0.0, min(_RETRY_AFTER_MAX_SECONDS, delta))
    except (TypeError, ValueError):
        return None


def _parse_content_length(header_value: str | None) -> int:
    """Safely parse Content-Length into a non-negative integer, returning 0 if invalid."""
    if header_value is None:
        return 0
    try:
        parsed = int(header_value.strip())
        return parsed if parsed > 0 else 0
    except (ValueError, TypeError):
        return 0


def _cooperative_wait(
    seconds: float,
    cancel_event: threading.Event | None,
    cancel_message: str = "Operation cancelled by user.",
) -> None:
    """Sleep cooperatively, raising WebCrawlerCancelledError promptly if cancel_event is set."""
    if cancel_event is not None and cancel_event.is_set():
        raise WebCrawlerCancelledError(cancel_message)
    if seconds <= 0.0:
        return
    if cancel_event is not None:
        if cancel_event.wait(seconds):
            raise WebCrawlerCancelledError(cancel_message)
    else:
        time.sleep(seconds)


def _compute_retry_delay(
    attempt: int,
    retry_after_header: str | None = None,
) -> float:
    """Compute bounded retry delay, honoring Retry-After when available."""
    parsed_retry_after = _parse_retry_after(retry_after_header)
    if parsed_retry_after is not None:
        return parsed_retry_after
    return min(_RETRY_BACKOFF_CAP_SECONDS, float(2 ** max(0, attempt)))


class WebDirectoryCrawler:
    """Crawler for open web directories (Apache, nginx, IIS) and direct audio streaming."""

    def __init__(
        self,
        http_client: httpx.Client | None = None,
        resilience: DownloadResilienceConfig | None = None,
    ) -> None:
        self._external_client = http_client
        self._resilience = resilience or DownloadResilienceConfig()
        self._owned_client: httpx.Client | None = None
        self._client_lock = threading.Lock()

    def _get_client(self) -> httpx.Client:
        if self._external_client is not None:
            return self._external_client
        with self._client_lock:
            if self._owned_client is None or self._owned_client.is_closed:
                socket_timeout = float(self._resilience.socket_timeout_seconds)
                timeout = httpx.Timeout(
                    connect=min(_CONNECT_POOL_TIMEOUT_CAP_SECONDS, socket_timeout),
                    read=socket_timeout,
                    write=socket_timeout,
                    pool=_CONNECT_POOL_TIMEOUT_CAP_SECONDS,
                )
                client_kwargs: dict[str, object] = {
                    "timeout": timeout,
                    "follow_redirects": True,
                    "headers": {
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Asterismo/0.1.0"
                    },
                }
                if self._resilience.force_ipv4:
                    client_kwargs["transport"] = httpx.HTTPTransport(
                        local_address=_IPV4_BIND_ADDRESS
                    )
                self._owned_client = httpx.Client(**client_kwargs)  # type: ignore[arg-type]
            return self._owned_client

    def close(self) -> None:
        """Close and reset the internally owned httpx.Client without touching external clients."""
        with self._client_lock:
            client = self._owned_client
            self._owned_client = None
        if client is not None and not client.is_closed:
            client.close()

    def __enter__(self) -> WebDirectoryCrawler:
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self.close()

    def parse_directory_page(self, html_text: str, base_url: str) -> WebCrawlerListingResult | None:
        """Parse HTML directory page text and return contained files and subfolders."""
        parser = _DirectoryAnchorParser()
        try:
            parser.feed(html_text)
            parser.close()
        except Exception:
            return None

        is_iis = any(link[1].strip().lower() ==
                     IIS_PARENT_DIR_TEXT for link in parser.links)
        title_lower = parser.title.lower().strip()
        heading_lower = parser.heading.lower().strip()
        is_directory_index = (
            any(title_lower.startswith(sig)
                for sig in DIRECTORY_INDEX_SIGNATURES)
            or any(heading_lower.startswith(sig) for sig in DIRECTORY_INDEX_SIGNATURES)
            or is_iis
        )
        if not is_directory_index:
            return None

        clean_base = sanitize_web_url(base_url) or base_url
        here = urlsplit(ensure_folder_url(clean_base))

        files: list[tuple[str, str | None]] = []
        folders: list[str] = []
        seen_links: set[str] = set()

        for href, _text, after, before in parser.links:
            href_clean = href.strip()
            if not href_clean or href_clean.startswith(("?", "#")):
                continue

            try:
                candidate_url = sanitize_web_url(
                    urljoin(urlunsplit(here), href_clean))
            except ValueError:
                continue

            if candidate_url is None or candidate_url in seen_links:
                continue

            parts = urlsplit(candidate_url)
            # Enforce same-host and subpath containment
            if (
                parts.query
                or parts.netloc.lower() != here.netloc.lower()
                or not parts.path.startswith(here.path)
                or parts.path == here.path
                or any(seg in (".", "..") for seg in unquote(parts.path).split("/"))
            ):
                continue

            seen_links.add(candidate_url)
            if parts.path.endswith("/"):
                folders.append(candidate_url)
            else:
                ext = posixpath.splitext(unquote(parts.path))[1].lower()
                if ext in SUPPORTED_AUDIO_EXTENSIONS:
                    date_context = before if is_iis else after
                    files.append(
                        (candidate_url, parse_listing_date(date_context)))

        signature_data = (
            [(posixpath.basename(urlsplit(f).path), d) for f, d in files],
            [posixpath.basename(urlsplit(f).path.rstrip("/"))
             for f in folders],
        )
        signature = hashlib.sha1(repr(signature_data).encode(
            UTF8_ENCODING, "surrogatepass")).hexdigest()

        return WebCrawlerListingResult(
            files=tuple(files),
            folders=tuple(folders),
            signature=signature,
        )

    def crawl(
        self,
        start_url: str,
        max_depth: int = WEB_CRAWLER_MAX_DEPTH,
        max_folders: int = WEB_CRAWLER_MAX_FOLDERS,
        cancel_event: threading.Event | None = None,
        progress_callback: Callable[[str, int, int], None] | None = None,
    ) -> list[tuple[str, str | None]]:
        """Recursively crawl an open directory structure to discover all audio tracks.

        Returns list of (file_url, optional_date_str) tuples.
        """
        client = self._get_client()

        queue: deque[tuple[str, int]] = deque([(ensure_folder_url(start_url), 0)])
        discovered_files: list[tuple[str, str | None]] = []
        visited_urls: set[str] = set()
        seen_signatures: set[str] = set()
        folders_processed = 0

        while queue:
            if cancel_event is not None and cancel_event.is_set():
                raise WebCrawlerCancelledError("Crawl cancelled by user.")

            if folders_processed >= max_folders:
                break

            current_url, current_depth = queue.popleft()
            if current_url in visited_urls or current_depth > max_depth:
                continue

            visited_urls.add(current_url)
            folders_processed += 1

            if progress_callback is not None:
                progress_callback(
                    current_url, folders_processed, len(discovered_files))

            response = self._fetch_directory_response(
                client=client,
                url=current_url,
                is_root=(current_depth == 0),
                cancel_event=cancel_event,
            )
            if response is None:
                continue
            html_content = response.text[:WEB_CRAWLER_MAX_PAGE_BYTES]

            listing = self.parse_directory_page(
                html_content, str(response.url))
            if listing is None:
                continue

            if listing.signature in seen_signatures:
                # Loop detected (symlink or duplicate listing structure)
                continue
            seen_signatures.add(listing.signature)

            discovered_files.extend(listing.files)

            if current_depth + 1 <= max_depth:
                for subfolder in listing.folders:
                    if subfolder not in visited_urls:
                        queue.append((subfolder, current_depth + 1))

        return discovered_files

    def _fetch_directory_response(
        self,
        client: httpx.Client,
        url: str,
        is_root: bool,
        cancel_event: threading.Event | None,
    ) -> httpx.Response | None:
        """Fetch a directory listing page, retrying transient errors on the root URL."""
        max_attempts = (self._resilience.max_retries + 1) if is_root else 1
        last_exc: Exception | None = None

        for attempt in range(max_attempts):
            _cooperative_wait(
                self._resilience.request_delay_seconds,
                cancel_event,
                "Crawl cancelled by user.",
            )
            try:
                response = client.get(url)
                if (
                    is_root
                    and response.status_code in _RETRYABLE_HTTP_STATUS_CODES
                    and attempt + 1 < max_attempts
                ):
                    retry_after = (
                        response.headers.get("retry-after")
                        if response.status_code in _RETRY_AFTER_STATUS_CODES
                        else None
                    )
                    delay = _compute_retry_delay(attempt, retry_after)
                    _cooperative_wait(delay, cancel_event, "Crawl cancelled by user.")
                    continue
                response.raise_for_status()
                return response
            except WebCrawlerCancelledError:
                raise
            except _TRANSIENT_HTTPX_ERRORS as exc:
                last_exc = exc
                if is_root and attempt + 1 < max_attempts:
                    delay = _compute_retry_delay(attempt)
                    _cooperative_wait(delay, cancel_event, "Crawl cancelled by user.")
                    continue
                if is_root:
                    raise WebCrawlerError(
                        f"Failed to crawl root directory {url}: {exc}"
                    ) from exc
                return None
            except Exception as exc:
                if is_root:
                    raise WebCrawlerError(
                        f"Failed to crawl root directory {url}: {exc}"
                    ) from exc
                return None

        if is_root:
            raise WebCrawlerError(
                f"Failed to crawl root directory {url}: {last_exc}"
            ) from last_exc
        return None

    def download_file(
        self,
        url: str,
        target_path: Path,
        cancel_event: threading.Event | None = None,
        progress_callback: Callable[[int, int], None] | None = None,
    ) -> Path:
        """Stream download a direct web file with HTTP Range resume and cooperative retries."""
        if cancel_event is not None and cancel_event.is_set():
            raise WebCrawlerCancelledError("Download cancelled by user.")

        client = self._get_client()
        target_path.parent.mkdir(parents=True, exist_ok=True)
        part_path = target_path.with_name(target_path.name + PART_FILE_SUFFIX)

        max_attempts = self._resilience.max_retries + 1
        restarted_after_416 = False
        attempt = 0

        while attempt < max_attempts:
            _cooperative_wait(
                self._resilience.request_delay_seconds,
                cancel_event,
                "Download cancelled by user.",
            )

            existing_size = (
                part_path.stat().st_size
                if not restarted_after_416 and part_path.exists()
                else 0
            )
            request_headers: dict[str, str] = {}
            if existing_size > 0:
                request_headers["Range"] = f"bytes={existing_size}-"

            retry_delay: float | None = None
            try:
                with client.stream("GET", url, headers=request_headers) as response:
                    if response.status_code == _HTTP_STATUS_RANGE_NOT_SATISFIABLE:
                        if not restarted_after_416:
                            restarted_after_416 = True
                            if part_path.exists():
                                try:
                                    part_path.unlink()
                                except OSError:
                                    pass
                            continue
                        response.raise_for_status()

                    if (
                        response.status_code in _RETRYABLE_HTTP_STATUS_CODES
                        and attempt + 1 < max_attempts
                    ):
                        retry_after = (
                            response.headers.get("retry-after")
                            if response.status_code in _RETRY_AFTER_STATUS_CODES
                            else None
                        )
                        retry_delay = _compute_retry_delay(attempt, retry_after)
                    else:
                        response.raise_for_status()
                        content_length = _parse_content_length(
                            response.headers.get("content-length")
                        )
                        if (
                            response.status_code == _HTTP_STATUS_PARTIAL_CONTENT
                            and existing_size > 0
                        ):
                            file_mode = "ab"
                            downloaded_bytes = existing_size
                            total_bytes = (
                                existing_size + content_length
                                if content_length > 0
                                else 0
                            )
                        else:
                            file_mode = "wb"
                            downloaded_bytes = 0
                            total_bytes = content_length

                        with open(part_path, file_mode) as file_out:
                            for chunk in response.iter_bytes():
                                if cancel_event is not None and cancel_event.is_set():
                                    raise WebCrawlerCancelledError(
                                        "Download cancelled by user."
                                    )
                                file_out.write(chunk)
                                downloaded_bytes += len(chunk)
                                if progress_callback is not None:
                                    progress_callback(downloaded_bytes, total_bytes)

                if retry_delay is not None:
                    _cooperative_wait(
                        retry_delay, cancel_event, "Download cancelled by user."
                    )
                    attempt += 1
                    continue

                # Both HTTP stream and file handle are closed before atomic replace.
                if part_path.exists():
                    part_path.replace(target_path)
                return target_path

            except WebCrawlerCancelledError:
                # Preserve .part on disk for future resume without unlinking.
                raise
            except _TRANSIENT_HTTPX_ERRORS:
                if attempt + 1 < max_attempts:
                    delay = _compute_retry_delay(attempt)
                    _cooperative_wait(
                        delay, cancel_event, "Download cancelled by user."
                    )
                    attempt += 1
                    continue
                raise

        raise WebCrawlerError(f"Failed downloading {url} after {max_attempts} attempts.")
