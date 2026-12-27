"""Unit tests for harvester URL normalization, classification, and key generation."""
from __future__ import annotations

from src.core.config.models import HarvestSourceType
from src.core.harvester.url_utils import (
    canonicalize_youtube_channel_videos_url,
    classify_url,
    clean_tracking_params,
    generate_item_key,
    normalize_url,
    slugify_title,
    youtube_channel_root_url,
)


def test_clean_tracking_params() -> None:
    url_with_tracking = (
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ&utm_source=twitter&utm_medium=social&si=12345&feature=share"
    )
    assert clean_tracking_params(url_with_tracking) == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

    url_without_tracking = "https://archive.org/details/test_item?key=value"
    assert clean_tracking_params(url_without_tracking) == url_without_tracking


def test_normalize_url_bare_youtube_channels_canonicalize_to_videos() -> None:
    assert normalize_url("@LostMediaChannel") == (
        "https://www.youtube.com/@lostmediachannel/videos"
    )
    assert normalize_url("https://www.youtube.com/@ArtistName") == (
        "https://www.youtube.com/@artistname/videos"
    )
    assert normalize_url("https://www.youtube.com/@ArtistName/") == (
        "https://www.youtube.com/@artistname/videos"
    )
    assert normalize_url("https://www.youtube.com/@ArtistName/videos") == (
        "https://www.youtube.com/@artistname/videos"
    )
    assert normalize_url("https://www.youtube.com/@ArtistName/videos/") == (
        "https://www.youtube.com/@artistname/videos"
    )
    assert normalize_url("https://m.youtube.com/@MobileChan") == (
        "https://m.youtube.com/@mobilechan/videos"
    )
    assert normalize_url("https://www.youtube.com/channel/UC1234567890_ab") == (
        "https://www.youtube.com/channel/UC1234567890_ab/videos"
    )
    assert normalize_url("https://www.youtube.com/c/CustomChan/") == (
        "https://www.youtube.com/c/CustomChan/videos"
    )
    assert normalize_url("https://www.youtube.com/user/LegacyUser") == (
        "https://www.youtube.com/user/LegacyUser/videos"
    )


def test_normalize_and_classify_explicit_youtube_tabs() -> None:
    for tab in ("shorts", "streams", "live", "playlists", "releases", "podcasts", "featured"):
        raw = f"https://www.youtube.com/@ExampleChan/{tab}/"
        expected = f"https://www.youtube.com/@examplechan/{tab}"
        assert normalize_url(raw) == expected
        assert classify_url(raw) == HarvestSourceType.YTDLP_URL
        assert classify_url(expected) == HarvestSourceType.YTDLP_URL


def test_normalize_and_classify_exact_youtube_hosts() -> None:
    # music.youtube.com is a YouTube domain for classification, but NOT rewritten to /videos
    music_url = "https://music.youtube.com/channel/UC1234567890"
    assert normalize_url(music_url) == music_url
    assert classify_url(f"{music_url}/") == HarvestSourceType.YTDLP_URL

    # Unrelated domains containing "youtube.com" as substring must not be rewritten
    non_yt = "https://notyoutube.com/@MixedCase"
    assert normalize_url(non_yt) == non_yt
    assert canonicalize_youtube_channel_videos_url(non_yt) == non_yt
    assert youtube_channel_root_url(f"{non_yt}/videos") is None


def test_youtube_channel_url_helpers() -> None:
    assert canonicalize_youtube_channel_videos_url(
        "https://www.youtube.com/@legacychan"
    ) == "https://www.youtube.com/@legacychan/videos"
    assert canonicalize_youtube_channel_videos_url(
        "https://www.youtube.com/channel/UC123456/"
    ) == "https://www.youtube.com/channel/UC123456/videos"
    assert canonicalize_youtube_channel_videos_url(
        "https://www.youtube.com/@legacychan/shorts"
    ) == "https://www.youtube.com/@legacychan/shorts"
    assert canonicalize_youtube_channel_videos_url(
        "https://music.youtube.com/channel/UC123456"
    ) == "https://music.youtube.com/channel/UC123456"

    assert youtube_channel_root_url(
        "https://www.youtube.com/@legacychan/videos"
    ) == "https://www.youtube.com/@legacychan"
    assert youtube_channel_root_url(
        "https://m.youtube.com/channel/UC123456/videos"
    ) == "https://m.youtube.com/channel/UC123456"
    assert youtube_channel_root_url(
        "https://www.youtube.com/@legacychan"
    ) == "https://www.youtube.com/@legacychan"
    assert youtube_channel_root_url(
        "https://www.youtube.com/@legacychan/shorts"
    ) is None
    assert youtube_channel_root_url(
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    ) is None
    assert youtube_channel_root_url(
        "https://music.youtube.com/channel/UC123456/videos"
    ) is None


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
