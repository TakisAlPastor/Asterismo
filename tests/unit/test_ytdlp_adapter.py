"""Unit tests for YtDlpAdapter options forwarding, error wrapping, and cancellation."""
from __future__ import annotations

import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src.core.config.constants import (
    REDACTED_SECRET_PLACEHOLDER,
    YTDLP_BEST_AUDIO_FORMAT,
)
from src.core.config.models import BrowserCookieSource, DownloadResilienceConfig
from src.core.harvester.ytdlp_adapter import (
    YtDlpAdapter,
    YtDlpCancelledError,
    YtDlpError,
)


def _capturing_ydl_factory(captured_opts: dict, extract_result: object = None):
    """Build a YoutubeDL replacement that records options passed to the constructor."""

    def _fake_init(opts: dict) -> MagicMock:
        captured_opts.update(opts)
        mock_ydl = MagicMock()
        mock_ydl.__enter__.return_value = mock_ydl
        mock_ydl.extract_info.return_value = extract_result
        return mock_ydl

    return _fake_init


def test_ytdlp_adapter_passes_configured_opts_to_youtubedl() -> None:
    """Verify cookies, impersonation, and extra options are forwarded through extract_info."""
    adapter = YtDlpAdapter(
        cookie_source=BrowserCookieSource.FIREFOX,
        impersonate_target="chrome",
        extra_opts={"test_flag": True},
    )
    captured_opts: dict = {}

    with patch(
        "yt_dlp.YoutubeDL",
        side_effect=_capturing_ydl_factory(captured_opts, {"id": "v1", "title": "Single"}),
    ):
        info = adapter.extract_info("https://example.com/audio.mp3")

    assert info["id"] == "v1"
    assert captured_opts["format"] == YTDLP_BEST_AUDIO_FORMAT
    assert captured_opts["windowsfilenames"] is True
    assert captured_opts["noplaylist"] is False
    assert captured_opts["extract_flat"] == "in_playlist"
    assert captured_opts["cookiesfrombrowser"] == ("firefox",)
    assert "impersonate" in captured_opts
    assert captured_opts["test_flag"] is True


def test_ytdlp_adapter_extract_info_wraps_invalid_payload_and_errors() -> None:
    adapter = YtDlpAdapter()

    with patch("yt_dlp.YoutubeDL") as mock_ydl_cls:
        mock_ydl = MagicMock()
        mock_ydl.__enter__.return_value = mock_ydl
        mock_ydl.extract_info.return_value = None
        mock_ydl_cls.return_value = mock_ydl

        with pytest.raises(YtDlpError, match="Expected dict info metadata"):
            adapter.extract_info("https://example.com/playlist")

        mock_ydl.extract_info.side_effect = RuntimeError("network reset")
        with pytest.raises(YtDlpError, match="Failed to extract info"):
            adapter.extract_info("https://example.com/playlist")


def test_ytdlp_adapter_download_missing_output_raises_error(tmp_path: Path) -> None:
    adapter = YtDlpAdapter()

    with patch("yt_dlp.YoutubeDL") as mock_ydl_cls:
        mock_ydl = MagicMock()
        mock_ydl.__enter__.return_value = mock_ydl
        mock_ydl.download.return_value = 0
        mock_ydl_cls.return_value = mock_ydl

        with pytest.raises(YtDlpError, match="File was not found"):
            adapter.download_track("https://example.com/track", tmp_path)


def test_ytdlp_adapter_download_reports_progress_and_returns_file(tmp_path: Path) -> None:
    adapter = YtDlpAdapter()
    downloaded = tmp_path / "Audio Track.mp3"
    downloaded.write_bytes(b"MP3")

    def _fake_download_init(opts: dict) -> MagicMock:
        mock_ydl = MagicMock()
        mock_ydl.__enter__.return_value = mock_ydl

        def _do_download(urls: list[str]) -> None:
            opts["progress_hooks"][0](
                {"status": "downloading", "downloaded_bytes": 50, "total_bytes": 100}
            )
            opts["progress_hooks"][0]({"status": "finished", "filename": str(downloaded)})

        mock_ydl.download.side_effect = _do_download
        return mock_ydl

    progress_updates: list[tuple[int, int]] = []
    with patch("yt_dlp.YoutubeDL", side_effect=_fake_download_init):
        result_path = adapter.download_track(
            "https://example.com/track",
            tmp_path,
            progress_callback=lambda dl, tot: progress_updates.append((dl, tot)),
        )

    assert result_path == downloaded
    assert progress_updates == [(50, 100)]


def test_disambiguate_archive_org_entries() -> None:
    entries = [
        {
            "id": "item1",
            "webpage_url": "https://archive.org/details/my_album",
            "url": "https://archive.org/download/my_album/track01.mp3",
        },
        {
            "id": "item2",
            "webpage_url": "https://archive.org/details/my_album",
            "url": "https://archive.org/download/my_album/track02.mp3",
        },
        {
            "id": "item3",
            "webpage_url": "https://archive.org/details/distinct_single",
            "url": "https://archive.org/download/distinct_single/track.mp3",
        },
    ]

    disambiguated = YtDlpAdapter.disambiguate_archive_org_entries(entries)

    assert disambiguated[0]["webpage_url"] == "https://archive.org/download/my_album/track01.mp3"
    assert disambiguated[1]["webpage_url"] == "https://archive.org/download/my_album/track02.mp3"
    assert disambiguated[2]["webpage_url"] == "https://archive.org/details/distinct_single"


def test_ytdlp_adapter_extract_info_disambiguates_archive_org() -> None:
    adapter = YtDlpAdapter()
    dummy_info = {
        "id": "test_id",
        "title": "Test Playlist",
        "_type": "playlist",
        "entries": [
            {
                "id": "v1",
                "title": "Track 1",
                "webpage_url": "https://archive.org/details/album",
                "url": "https://archive.org/download/album/1.mp3",
            },
            {
                "id": "v2",
                "title": "Track 2",
                "webpage_url": "https://archive.org/details/album",
                "url": "https://archive.org/download/album/2.mp3",
            },
        ],
    }

    with patch("yt_dlp.YoutubeDL") as mock_ydl_cls:
        mock_instance = MagicMock()
        mock_instance.extract_info.return_value = dummy_info
        mock_ydl_cls.return_value.__enter__.return_value = mock_instance

        info = adapter.extract_info("https://archive.org/details/album")

    assert info["title"] == "Test Playlist"
    assert info["entries"][0]["webpage_url"] == "https://archive.org/download/album/1.mp3"
    assert info["entries"][1]["webpage_url"] == "https://archive.org/download/album/2.mp3"


def test_ytdlp_adapter_extract_cancellation() -> None:
    adapter = YtDlpAdapter()
    cancel_event = threading.Event()
    cancel_event.set()

    with pytest.raises(YtDlpCancelledError):
        adapter.extract_info("https://www.youtube.com/watch?v=123", cancel_event=cancel_event)


def test_ytdlp_adapter_download_cancellation(tmp_path: Path) -> None:
    adapter = YtDlpAdapter()
    cancel_event = threading.Event()
    captured_opts: dict = {}

    def _fake_download(urls: list[str]) -> None:
        cancel_event.set()
        captured_opts["progress_hooks"][0](
            {"status": "downloading", "downloaded_bytes": 100, "total_bytes": 1000}
        )

    def _fake_init(opts: dict) -> MagicMock:
        captured_opts.update(opts)
        mock_ydl = MagicMock()
        mock_ydl.__enter__.return_value = mock_ydl
        mock_ydl.download.side_effect = _fake_download
        return mock_ydl

    with patch("yt_dlp.YoutubeDL", side_effect=_fake_init):
        with pytest.raises(YtDlpCancelledError):
            adapter.download_track(
                "https://www.youtube.com/watch?v=test",
                tmp_path,
                cancel_event=cancel_event,
            )


def test_ytdlp_adapter_ffmpeg_location_configured_omitted_and_overridable() -> None:
    """Verify ffmpeg_location is forwarded through extract_info, omitted when None, and overridable."""
    bundled_dir = Path("/bundle/_internal/bin")
    override_path = "/custom/override/bin"
    payload = {"id": "v1", "title": "Track"}

    opts_with_ffmpeg: dict = {}
    with patch("yt_dlp.YoutubeDL", side_effect=_capturing_ydl_factory(opts_with_ffmpeg, payload)):
        YtDlpAdapter(ffmpeg_location=bundled_dir).extract_info("https://example.com/v1")
    assert opts_with_ffmpeg["ffmpeg_location"] == str(bundled_dir)

    opts_default: dict = {}
    with patch("yt_dlp.YoutubeDL", side_effect=_capturing_ydl_factory(opts_default, payload)):
        YtDlpAdapter().extract_info("https://example.com/v1")
    assert "ffmpeg_location" not in opts_default

    opts_override: dict = {}
    with patch("yt_dlp.YoutubeDL", side_effect=_capturing_ydl_factory(opts_override, payload)):
        YtDlpAdapter(
            ffmpeg_location=bundled_dir,
            extra_opts={"ffmpeg_location": override_path},
        ).extract_info("https://example.com/v1")
    assert opts_override["ffmpeg_location"] == override_path


def test_ytdlp_adapter_resilience_opts_default_and_ipv6_and_zero_retries() -> None:
    """Verify explicit socket_timeout, retry budgets, continuedl, and IPv4 source_address."""
    payload = {"id": "v1", "title": "Track"}

    # Default resilience config (force_ipv4=True, socket_timeout=30, max_retries=5)
    default_opts: dict = {}
    with patch("yt_dlp.YoutubeDL", side_effect=_capturing_ydl_factory(default_opts, payload)):
        YtDlpAdapter().extract_info("https://example.com/v1")

    assert default_opts["socket_timeout"] == 30
    assert default_opts["retries"] == 5
    assert default_opts["fragment_retries"] == 10
    assert default_opts["extractor_retries"] == 3
    assert default_opts["file_access_retries"] == 5
    assert default_opts["continuedl"] is True
    assert default_opts["source_address"] == "0.0.0.0"
    assert "sleep_interval_requests" not in default_opts
    assert set(default_opts["retry_sleep_functions"].keys()) == {
        "http",
        "fragment",
        "extractor",
        "file_access",
    }

    # force_ipv4=False omits source_address; max_retries=0 disables all retry counters
    ipv6_opts: dict = {}
    resilience = DownloadResilienceConfig(
        socket_timeout_seconds=45,
        max_retries=0,
        force_ipv4=False,
        request_delay_seconds=0.0,
    )
    with patch("yt_dlp.YoutubeDL", side_effect=_capturing_ydl_factory(ipv6_opts, payload)):
        YtDlpAdapter(resilience=resilience).extract_info("https://example.com/v1")

    assert ipv6_opts["socket_timeout"] == 45
    assert ipv6_opts["retries"] == 0
    assert ipv6_opts["fragment_retries"] == 0
    assert ipv6_opts["extractor_retries"] == 0
    assert ipv6_opts["file_access_retries"] == 0
    assert ipv6_opts["continuedl"] is True
    assert "source_address" not in ipv6_opts


def test_ytdlp_adapter_cooperative_retry_sleep_interrupts_on_cancel_event() -> None:
    """Verify retry_sleep_functions wait cooperatively and abort immediately on cancel_event."""
    cancel_event = threading.Event()
    captured_opts: dict = {}

    def _fake_init(opts: dict) -> MagicMock:
        captured_opts.update(opts)
        mock_ydl = MagicMock()
        mock_ydl.__enter__.return_value = mock_ydl

        def _trigger_retry_sleep(*_args: object, **_kwargs: object) -> dict:
            # Signal cancel on a short timer so cooperative wait aborts promptly
            timer = threading.Timer(0.03, cancel_event.set)
            timer.start()
            try:
                opts["retry_sleep_functions"]["http"](4)  # 2**4 = 16s without cancel
            finally:
                timer.cancel()
            return {"id": "v1"}

        mock_ydl.extract_info.side_effect = _trigger_retry_sleep
        return mock_ydl

    with patch("yt_dlp.YoutubeDL", side_effect=_fake_init):
        with pytest.raises(YtDlpCancelledError):
            YtDlpAdapter().extract_info(
                "https://example.com/v1", cancel_event=cancel_event
            )


def test_ytdlp_adapter_extract_info_reraises_cancelled_error_unwrapped() -> None:
    """Verify extract_info re-raises YtDlpCancelledError directly instead of wrapping as YtDlpError."""
    adapter = YtDlpAdapter()

    with patch("yt_dlp.YoutubeDL") as mock_ydl_cls:
        mock_ydl = MagicMock()
        mock_ydl.__enter__.return_value = mock_ydl
        mock_ydl.extract_info.side_effect = YtDlpCancelledError("stop requested")
        mock_ydl_cls.return_value = mock_ydl

        with pytest.raises(YtDlpCancelledError, match="stop requested"):
            adapter.extract_info("https://example.com/playlist")


def test_ytdlp_adapter_retry_logger_forwards_and_redacts_secrets() -> None:
    """Verify custom yt-dlp logger forwards debug retries, warnings, and errors with redaction."""
    logged: list[str] = []
    captured_opts: dict = {}

    with patch(
        "yt_dlp.YoutubeDL",
        side_effect=_capturing_ydl_factory(captured_opts, {"id": "v1"}),
    ):
        YtDlpAdapter(on_log=logged.append).extract_info("https://example.com/v1")

    ydl_logger = captured_opts["logger"]
    # Routine non-retry debug noise is ignored
    ydl_logger.debug("[youtube] Extracting URL: https://example.com/v1")
    assert logged == []

    # Retry debug notice with embedded credentials and sensitive query tokens is forwarded and redacted
    ydl_logger.debug(
        "[download] Got error: timed out. Retrying (1/5) https://alice:s3cr3t@cdn.example.com/a.m4a?token=abc123&sig=xyz&v=1"
    )
    ydl_logger.warning(
        "WARNING: proxy https://bob:hunter2@proxy.local/get?api_key=k999&password=pw1 failed"
    )
    ydl_logger.error(
        "ERROR: auth failure at https://cdn.example.com/dl?auth=tok99&cookie=c1&secret=shh"
    )

    assert len(logged) == 3
    joined = "\n".join(logged)
    for secret in ("alice:s3cr3t", "abc123", "xyz", "bob:hunter2", "k999", "pw1", "tok99", "c1", "shh"):
        assert secret not in joined
    assert REDACTED_SECRET_PLACEHOLDER in logged[0]
    assert REDACTED_SECRET_PLACEHOLDER in logged[1]
    assert REDACTED_SECRET_PLACEHOLDER in logged[2]
    assert "v=1" in logged[0]


def test_ytdlp_adapter_wires_explicit_js_runtimes_and_never_sets_remote_components() -> None:
    """Explicit js_runtimes dict is forwarded cleanly and remote_components is never set."""
    captured_opts: dict = {}
    js_runtimes = {"node": {"path": "/usr/bin/node"}}

    with patch(
        "yt_dlp.YoutubeDL",
        side_effect=_capturing_ydl_factory(captured_opts, {"id": "yt1", "title": "Song"}),
    ):
        YtDlpAdapter(js_runtimes=js_runtimes).extract_info(
            "https://www.youtube.com/watch?v=yt1"
        )

    assert captured_opts["js_runtimes"] == {"node": {"path": "/usr/bin/node"}}
    assert "remote_components" not in captured_opts


def test_ytdlp_adapter_omits_js_runtimes_when_empty_or_none() -> None:
    """Empty or None js_runtimes omits the key from yt-dlp options."""
    for value in (None, {}):
        captured_opts: dict = {}
        with patch(
            "yt_dlp.YoutubeDL",
            side_effect=_capturing_ydl_factory(captured_opts, {"id": "yt1"}),
        ):
            YtDlpAdapter(js_runtimes=value).extract_info(
                "https://www.youtube.com/watch?v=yt1"
            )
        assert "js_runtimes" not in captured_opts
        assert "remote_components" not in captured_opts
