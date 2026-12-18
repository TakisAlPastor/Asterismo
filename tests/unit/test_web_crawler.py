"""Unit tests for WebDirectoryCrawler parsing, pooling, BFS traversal, and downloads."""
from __future__ import annotations

import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest

from src.core.harvester.web_crawler import (
    WebCrawlerCancelledError,
    WebDirectoryCrawler,
    parse_listing_date,
)

_APACHE_HTML = """
<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 3.2 Final//EN">
<html>
 <head>
  <title>Index of /media/music</title>
 </head>
 <body>
<h1>Index of /media/music</h1>
<table>
  <tr><th><a href="?C=N;O=D">Name</a></th><th><a href="?C=M;O=A">Last modified</a></th><th><a href="?C=S;O=A">Size</a></th></tr>
  <tr><th colspan="5"><hr></th></tr>
  <tr><td><a href="/media/">Parent Directory</a></td><td>&nbsp;</td><td align="right">  - </td></tr>
  <tr><td><a href="ambient/">ambient/</a></td><td align="right">2024-03-01 10:00  </td><td align="right">  - </td></tr>
  <tr><td><a href="track01.mp3">track01.mp3</a></td><td align="right">2024-03-01 10:05  </td><td align="right">4.5M</td></tr>
  <tr><td><a href="notes.txt">notes.txt</a></td><td align="right">2024-03-01 10:06  </td><td align="right">1.2K</td></tr>
  <tr><td><a href="track02.wav">track02.wav</a></td><td align="right">2024-03-01 10:10  </td><td align="right">25M</td></tr>
</table>
</body></html>
"""

_IIS_HTML = """
<html><head><title>example.com - /downloads/</title></head>
<body><H1>example.com - /downloads/</H1><hr>

<pre><A HREF="/">[To Parent Directory]</A><br><br>
 5/12/2023  2:14 PM        &lt;dir&gt; <A HREF="/downloads/episodes/">episodes</A><br>
10-May-2023 11:30        15024000 <A HREF="/downloads/song.flac">song.flac</A><br>
 1-Jan-2023 09:00            1200 <A HREF="/downloads/image.jpg">image.jpg</A><br>
</pre><hr></body></html>
"""


def test_parse_listing_date() -> None:
    assert parse_listing_date("2024-03-01 10:05") == "20240301"
    assert parse_listing_date("10-May-2023 11:30") == "20230510"
    assert parse_listing_date("invalid date string") is None


def test_parse_directory_page_apache() -> None:
    crawler = WebDirectoryCrawler()
    result = crawler.parse_directory_page(_APACHE_HTML, "https://example.com/media/music/")

    assert result is not None
    assert result.folders == ("https://example.com/media/music/ambient/",)
    assert result.files == (
        ("https://example.com/media/music/track01.mp3", "20240301"),
        ("https://example.com/media/music/track02.wav", "20240301"),
    )
    assert result.signature != ""


def test_parse_directory_page_iis() -> None:
    crawler = WebDirectoryCrawler()
    result = crawler.parse_directory_page(_IIS_HTML, "https://example.com/downloads/")

    assert result is not None
    assert result.folders == ("https://example.com/downloads/episodes/",)
    assert result.files == (("https://example.com/downloads/song.flac", "20230510"),)


def test_parse_directory_page_rejects_non_index() -> None:
    crawler = WebDirectoryCrawler()
    regular_html = (
        "<html><head><title>Welcome to My Blog</title></head>"
        "<body><h1>Hello World</h1></body></html>"
    )
    assert crawler.parse_directory_page(regular_html, "https://example.com/blog/") is None


def test_web_crawler_download_file(tmp_path: Path) -> None:
    fake_audio_content = b"ID3\x03\x00\x00\x00\x00\x00\x00FAKE_AUDIO_DATA_FOR_TESTING"
    mock_transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            headers={"Content-Length": str(len(fake_audio_content))},
            content=fake_audio_content,
        )
    )
    client = httpx.Client(transport=mock_transport)
    crawler = WebDirectoryCrawler(http_client=client)

    target_file = tmp_path / "audio" / "track.mp3"
    progress_recorded: list[tuple[int, int]] = []

    saved_path = crawler.download_file(
        "https://example.com/track.mp3",
        target_file,
        progress_callback=lambda dl, tot: progress_recorded.append((dl, tot)),
    )

    assert saved_path.exists()
    assert saved_path.read_bytes() == fake_audio_content
    assert progress_recorded[-1] == (len(fake_audio_content), len(fake_audio_content))


def test_web_crawler_download_cancellation(tmp_path: Path) -> None:
    fake_chunk = b"X" * 1024
    cancel_event = threading.Event()
    cancel_event.set()

    mock_transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            headers={"Content-Length": "10240"},
            content=fake_chunk * 10,
        )
    )
    client = httpx.Client(transport=mock_transport)
    crawler = WebDirectoryCrawler(http_client=client)

    target_file = tmp_path / "cancelled_track.mp3"
    with pytest.raises(WebCrawlerCancelledError):
        crawler.download_file(
            "https://example.com/track.mp3",
            target_file,
            cancel_event=cancel_event,
        )

    assert not target_file.exists()
    assert not target_file.with_name(target_file.name + ".part").exists()


def test_web_crawler_reuses_owned_client_recreates_after_close_and_keeps_external_open() -> None:
    """Verify WebDirectoryCrawler pools its owned httpx.Client, recreates after close, and never closes external clients."""
    created_clients: list[MagicMock] = []
    real_client_cls = httpx.Client

    def _make_mock_client(*args: object, **kwargs: object) -> MagicMock:
        client = MagicMock(spec=real_client_cls)
        client.is_closed = False

        def _close() -> None:
            client.is_closed = True

        client.close.side_effect = _close
        response = MagicMock()
        response.text = _APACHE_HTML
        response.url = "https://example.com/media/music/"
        response.raise_for_status.return_value = None
        client.get.return_value = response
        created_clients.append(client)
        return client

    with patch("src.core.harvester.web_crawler.httpx.Client", side_effect=_make_mock_client):
        crawler = WebDirectoryCrawler()
        crawler.crawl("https://example.com/media/music/", max_depth=0)
        crawler.crawl("https://example.com/media/music/", max_depth=0)

        assert len(created_clients) == 1
        created_clients[0].close.assert_not_called()

        crawler.close()
        created_clients[0].close.assert_called_once()

        crawler.crawl("https://example.com/media/music/", max_depth=0)
        assert len(created_clients) == 2
        crawler.close()
        created_clients[1].close.assert_called_once()

        with WebDirectoryCrawler() as ctx_crawler:
            ctx_crawler.crawl("https://example.com/media/music/", max_depth=0)
        assert len(created_clients) == 3
        created_clients[2].close.assert_called_once()

    external_client = MagicMock(spec=httpx.Client)
    external_client.is_closed = False
    ext_crawler = WebDirectoryCrawler(http_client=external_client)
    ext_crawler.close()
    external_client.close.assert_not_called()


def test_web_crawler_traverses_directories_breadth_first() -> None:
    """Verify WebDirectoryCrawler.crawl() visits directories in breadth-first order."""
    pages = {
        "https://example.com/root/": (
            "<html><head><title>Index of /root/</title></head><body>"
            '<a href="dir_a/">dir_a/</a><a href="dir_b/">dir_b/</a>'
            "</body></html>"
        ),
        "https://example.com/root/dir_a/": (
            "<html><head><title>Index of /root/dir_a/</title></head><body>"
            '<a href="sub_a1/">sub_a1/</a><a href="a.mp3">a.mp3</a>'
            "</body></html>"
        ),
        "https://example.com/root/dir_b/": (
            "<html><head><title>Index of /root/dir_b/</title></head><body>"
            '<a href="b.mp3">b.mp3</a>'
            "</body></html>"
        ),
        "https://example.com/root/dir_a/sub_a1/": (
            "<html><head><title>Index of /root/dir_a/sub_a1/</title></head><body>"
            '<a href="sub.mp3">sub.mp3</a>'
            "</body></html>"
        ),
    }

    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, text=pages[str(request.url)])
    )
    visited_order: list[str] = []

    with httpx.Client(transport=transport) as client:
        crawler = WebDirectoryCrawler(http_client=client)
        discovered = crawler.crawl(
            "https://example.com/root/",
            max_depth=3,
            progress_callback=lambda url, _f, _c: visited_order.append(url),
        )

    assert visited_order == [
        "https://example.com/root/",
        "https://example.com/root/dir_a/",
        "https://example.com/root/dir_b/",
        "https://example.com/root/dir_a/sub_a1/",
    ]
    assert [u for u, _ in discovered] == [
        "https://example.com/root/dir_a/a.mp3",
        "https://example.com/root/dir_b/b.mp3",
        "https://example.com/root/dir_a/sub_a1/sub.mp3",
    ]
