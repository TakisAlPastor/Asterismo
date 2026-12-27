"""URL normalization, source classification, and identifier utilities for Harvester."""
from __future__ import annotations

import hashlib
import posixpath
import re
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from src.core.config.constants import (
    SUPPORTED_AUDIO_EXTENSIONS,
    TRACKING_QUERY_PARAMS,
    TRACKING_QUERY_PREFIX,
    YOUTUBE_DEFAULT_BASE_URL,
)
from src.core.config.models import HarvestSourceType

_YOUTUBE_STANDARD_HOSTS: frozenset[str] = frozenset(
    {"youtube.com", "m.youtube.com"})
_YOUTUBE_DOMAINS: frozenset[str] = frozenset(
    {"youtube.com", "m.youtube.com", "youtu.be", "music.youtube.com"})
_YOUTUBE_BARE_CHANNEL_REGEX: re.Pattern[str] = re.compile(
    r"^(/(?:@[^/?#]+|channel/UC[\w-]+|c/[^/?#]+|user/[^/?#]+))/?$"
)
_YOUTUBE_EXPLICIT_TAB_TRAILING_SLASH_REGEX: re.Pattern[str] = re.compile(
    r"^(/(?:@[^/?#]+|channel/UC[\w-]+|c/[^/?#]+|user/[^/?#]+)"
    r"/(?:videos|shorts|streams|live|playlists|releases|podcasts|featured))/+$",
    re.IGNORECASE,
)
_YOUTUBE_CHANNEL_ROOT_OR_VIDEOS_REGEX: re.Pattern[str] = re.compile(
    r"^(/(?:@[^/?#]+|channel/UC[\w-]+|c/[^/?#]+|user/[^/?#]+))(?:/videos)?/?$",
    re.IGNORECASE,
)
_SLUG_INVALID_CHARS_REGEX: re.Pattern[str] = re.compile(
    r"[^\w\s-]", re.UNICODE)
_SLUG_WHITESPACE_REGEX: re.Pattern[str] = re.compile(r"[-\s]+")


def _strip_www(netloc: str) -> str:
    """Return lowercase netloc without a leading 'www.' prefix."""
    lowered = netloc.lower()
    return lowered[4:] if lowered.startswith("www.") else lowered


def clean_tracking_params(url: str) -> str:
    """Strip known tracking and analytics parameters from a URL."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return url

    if not parts.query:
        return url

    pairs = parse_qsl(parts.query, keep_blank_values=True)
    kept_pairs = [
        (k, v)
        for k, v in pairs
        if k.lower() not in TRACKING_QUERY_PARAMS and not k.lower().startswith(TRACKING_QUERY_PREFIX)
    ]

    if len(kept_pairs) == len(pairs):
        return url

    new_query = urlencode(kept_pairs)
    return urlunsplit(parts._replace(query=new_query))


def normalize_url(raw_url: str) -> str:
    """Normalize input URL for canonical deduplication and consistent crawler/yt-dlp handling.

    - Strips whitespace.
    - Expands bare '@channel' to 'https://www.youtube.com/@channel/videos'.
    - Canonicalizes scheme to https if missing.
    - Normalizes youtu.be/<id> to https://www.youtube.com/watch?v=<id>.
    - Strips tracking parameters (utm_*, si, fbclid, etc.).
    - Canonicalizes bare standard YouTube channels to their '/videos' tab while
      preserving explicit tabs (stripping any trailing slash).
    """
    url = raw_url.strip()
    if not url:
        return ""

    if url.startswith("@"):
        url = f"{YOUTUBE_DEFAULT_BASE_URL}/{url}"
    elif "://" not in url:
        url = f"https://{url}"

    cleaned = clean_tracking_params(url)
    try:
        parts = urlsplit(cleaned)
    except ValueError:
        return cleaned

    scheme = parts.scheme.lower()
    netloc = parts.netloc.lower()
    path = parts.path
    query = parts.query

    # Strip default ports if present
    if netloc.endswith(":80") and scheme == "http":
        netloc = netloc[:-3]
    elif netloc.endswith(":443") and scheme == "https":
        netloc = netloc[:-4]

    # Normalize youtu.be shortlinks
    clean_host = _strip_www(netloc)
    if clean_host == "youtu.be" and path.strip("/"):
        video_id = path.strip("/")
        netloc = "www.youtube.com"
        path = "/watch"
        query_pairs = parse_qsl(query)
        query = urlencode([("v", video_id)] + [(k, v)
                          for k, v in query_pairs if k != "v"])
        clean_host = "youtube.com"

    # Lowercase YouTube handles: /@Handle -> /@handle
    if clean_host in _YOUTUBE_DOMAINS:
        path = re.sub(r"^/@[^/?#]+", lambda m: m.group(0).lower(), path)

    # Canonicalize bare standard YouTube channels to /videos and strip trailing slash on explicit tabs
    if clean_host in _YOUTUBE_STANDARD_HOSTS:
        bare_match = _YOUTUBE_BARE_CHANNEL_REGEX.match(path)
        if bare_match:
            path = f"{bare_match.group(1)}/videos"
        else:
            tab_match = _YOUTUBE_EXPLICIT_TAB_TRAILING_SLASH_REGEX.match(path)
            if tab_match:
                path = tab_match.group(1)

    # Normalize empty path
    if not path:
        path = "/"

    return urlunsplit((scheme, netloc, path, query, ""))


def canonicalize_youtube_channel_videos_url(url: str) -> str:
    """Resolve a bare standard YouTube channel URL to its canonical '/videos' tab URL.

    Explicit channel tabs (e.g., '/shorts', '/streams'), 'music.youtube.com',
    and non-YouTube URLs are returned unchanged.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return url

    if _strip_www(parts.netloc) not in _YOUTUBE_STANDARD_HOSTS:
        return url

    bare_match = _YOUTUBE_BARE_CHANNEL_REGEX.match(parts.path)
    if not bare_match:
        return url

    return urlunsplit(parts._replace(path=f"{bare_match.group(1)}/videos"))


def youtube_channel_root_url(url: str) -> str | None:
    """Return the bare channel root URL for a standard YouTube channel or '/videos' URL.

    Returns None for explicit non-videos tabs (e.g., '/shorts'), watch URLs,
    'music.youtube.com', and non-YouTube domains.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return None

    if _strip_www(parts.netloc) not in _YOUTUBE_STANDARD_HOSTS:
        return None

    root_match = _YOUTUBE_CHANNEL_ROOT_OR_VIDEOS_REGEX.match(parts.path)
    if not root_match:
        return None

    return urlunsplit(parts._replace(path=root_match.group(1)))


def is_youtube_url(url: str) -> bool:
    """Return True if the URL targets an exact YouTube domain."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return _strip_www(parts.netloc) in _YOUTUBE_DOMAINS


def classify_url(url: str) -> HarvestSourceType:
    """Classify a normalized URL into its respective harvest source type."""
    normalized = normalize_url(url)
    try:
        parts = urlsplit(normalized)
    except ValueError:
        return HarvestSourceType.YTDLP_URL

    path_lower = parts.path.lower()
    ext = posixpath.splitext(path_lower)[1]

    if ext in SUPPORTED_AUDIO_EXTENSIONS:
        return HarvestSourceType.WEB_DIRECTORY

    host_no_www = _strip_www(parts.netloc)
    if host_no_www in _YOUTUBE_DOMAINS:
        return HarvestSourceType.YTDLP_URL

    if path_lower.endswith("/"):
        return HarvestSourceType.WEB_DIRECTORY

    return HarvestSourceType.YTDLP_URL


def generate_item_key(
    source_type: HarvestSourceType,
    identifier: str,
    normalized_url: str | None = None,
) -> str:
    """Generate a deterministic, clash-free item key for harvest item deduplication.

    - YTDLP_URL: 'ytdlp:<extractor>:<id>' or 'ytdlp:<id>'
    - WEB_DIRECTORY: 'web:<site>-<sha1[:10]>'
    - LOCAL_DISK: 'local:<sha1[:16]>'
    """
    if source_type == HarvestSourceType.YTDLP_URL:
        raw_id = identifier.strip()
        # Canonicalize full URL identifiers if passed instead of bare id
        if "://" in raw_id:
            try:
                parts = urlsplit(raw_id)
                host = parts.netloc.lower()
                host_no_www = host[4:] if host.startswith("www.") else host
                if host_no_www in _YOUTUBE_DOMAINS:
                    query_params = dict(parse_qsl(parts.query))
                    if "v" in query_params:
                        raw_id = query_params["v"]
                    elif parts.path.startswith("/shorts/"):
                        raw_id = parts.path.split("/")[2]
                    elif host_no_www == "youtu.be":
                        raw_id = parts.path.strip("/")
            except Exception:
                pass
        clean_id = raw_id.replace(" ", "_")
        return f"ytdlp:{clean_id}"

    if source_type == HarvestSourceType.WEB_DIRECTORY:
        target_url = normalized_url or identifier
        try:
            parts = urlsplit(target_url)
            host = parts.netloc.lower()
            host = host[4:] if host.startswith("www.") else host
            site = re.sub(r"[^a-z0-9.-]+", "-", host.rsplit("@", 1)
                          [-1].split(":", 1)[0]).strip("-.")[:40] or "web"
            # Normalize path: unquote, collapse multiple slashes, strip trailing slash for item keys
            clean_path = re.sub(r"/+", "/", unquote(parts.path)).rstrip("/")
            raw_target = f"{host}{clean_path}"
        except Exception:
            site = "web"
            raw_target = target_url

        digest = hashlib.sha1(raw_target.encode(
            "utf-8", "surrogatepass")).hexdigest()[:10]
        return f"web:{site}-{digest}"

    # LOCAL_DISK or fallback
    normalized_path = identifier.strip().replace("\\", "/").rstrip("/")
    digest = hashlib.sha1(normalized_path.encode(
        "utf-8", "replace")).hexdigest()[:16]
    return f"local:{digest}"


def slugify_title(title: str, max_length: int = 64) -> str:
    """Create a safe alphanumeric filename / slug string from a title or label.

    Strips filesystem-unsafe characters, normalizes whitespace to underscores,
    and truncates to max_length.
    """
    cleaned = _SLUG_INVALID_CHARS_REGEX.sub("", title.strip()).strip()
    slug = _SLUG_WHITESPACE_REGEX.sub("_", cleaned).strip("-_")
    if not slug:
        slug = "archive"
    return slug[:max_length].rstrip("-_")
