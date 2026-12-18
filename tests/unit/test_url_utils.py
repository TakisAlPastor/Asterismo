"""Unit tests for harvester URL normalization, classification, and key generation."""
from __future__ import annotations

from src.core.config.models import HarvestSourceType
from src.core.harvester.url_utils import (
    classify_url,
    clean_tracking_params,
    generate_item_key,
    normalize_url,
    slugify_title,
)


def test_clean_tracking_params() -> None:
    url_with_tracking = (
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ&utm_source=twitter&utm_medium=social&si=12345&feature=share"
    )
    assert clean_tracking_params(url_with_tracking) == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

    url_without_tracking = "https://archive.org/details/test_item?key=value"
    assert clean_tracking_params(url_without_tracking) == url_without_tracking


def test_normalize_url_bare_handle() -> None:
    assert normalize_url("@LostMediaChannel") == "https://www.youtube.com/@lostmediachannel"
    assert (
        normalize_url("https://www.youtube.com/@ArtistName/videos")
        == "https://www.youtube.com/@artistname"
    )


def test_normalize_url_shortlink_and_case() -> None:
    assert normalize_url("https://youtu.be/dQw4w9WgXcQ?si=abcdef") == (
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    )
    assert normalize_url("HTTPS://WWW.YOUTUBE.COM/watch?v=ABCDEF12345") == (
        "https://www.youtube.com/watch?v=ABCDEF12345"
    )


def test_classify_url() -> None:
    assert classify_url("https://example.com/audio/track01.mp3") == HarvestSourceType.WEB_DIRECTORY
    assert classify_url("https://example.com/audio/song.FLAC") == HarvestSourceType.WEB_DIRECTORY
    assert classify_url("https://example.com/music/album/") == HarvestSourceType.WEB_DIRECTORY
    assert classify_url("https://www.youtube.com/@Channel") == HarvestSourceType.YTDLP_URL
    assert classify_url("https://archive.org/details/somerecording") == HarvestSourceType.YTDLP_URL


def test_generate_item_key() -> None:
    assert (
        generate_item_key(HarvestSourceType.YTDLP_URL, "youtube:dQw4w9WgXcQ")
        == "ytdlp:youtube:dQw4w9WgXcQ"
    )
    assert (
        generate_item_key(
            HarvestSourceType.YTDLP_URL,
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ&feature=share",
        )
        == "ytdlp:dQw4w9WgXcQ"
    )
    assert (
        generate_item_key(HarvestSourceType.YTDLP_URL, "https://youtu.be/dQw4w9WgXcQ")
        == "ytdlp:dQw4w9WgXcQ"
    )

    key_web = generate_item_key(
        HarvestSourceType.WEB_DIRECTORY,
        "track01.mp3",
        "https://example.com/music/track01.mp3",
    )
    assert key_web.startswith("web:example.com-")
    assert len(key_web) == len("web:example.com-") + 10

    key_web_slashes = generate_item_key(
        HarvestSourceType.WEB_DIRECTORY,
        "track01.mp3",
        "https://www.example.com//music///track01.mp3",
    )
    assert key_web_slashes == key_web

    key_local1 = generate_item_key(HarvestSourceType.LOCAL_DISK, r"C:\Music\Track01.wav")
    key_local2 = generate_item_key(HarvestSourceType.LOCAL_DISK, "C:/Music/Track01.wav/")
    assert key_local1.startswith("local:")
    assert len(key_local1) == 6 + 16
    assert key_local1 == key_local2


def test_slugify_title() -> None:
    raw_title = "Lost & Found: 1990s Mystery Cassette [Remastered]???"
    slug = slugify_title(raw_title)
    assert slug == "Lost_Found_1990s_Mystery_Cassette_Remastered"
    assert ":" not in slug and "?" not in slug and "[" not in slug
    assert slugify_title("???!!!") == "archive"
