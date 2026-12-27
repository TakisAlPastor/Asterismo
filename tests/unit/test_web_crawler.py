"""Unit tests for WebDirectoryCrawler parsing, pooling, BFS traversal, and downloads."""
from __future__ import annotations

import datetime
from email.utils import format_datetime
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest

from src.core.config.models import DownloadResilienceConfig
from src.core.harvester.web_crawler import (
    WebCrawlerCancelledError,
    WebCrawlerError,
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


def test_web_crawler_client_configures_granular_timeout_and_optional_ipv4() -> None:
    """Verify owned httpx.Client uses granular Timeout and optional IPv4 transport binding."""
    captured_kwargs: list[dict] = []
    real_client_cls = httpx.Client

    def _capture_client(*_args: object, **kwargs: object) -> MagicMock:
        captured_kwargs.append(dict(kwargs))
        client = MagicMock(spec=real_client_cls)
        client.is_closed = False
        resp = MagicMock()
        resp.text = _APACHE_HTML
        resp.url = "https://example.com/media/music/"
        resp.status_code = 200
        resp.raise_for_status.return_value = None
        client.get.return_value = resp
        return client

    with patch("src.core.harvester.web_crawler.httpx.Client", side_effect=_capture_client):
        ipv4_cfg = DownloadResilienceConfig(
            socket_timeout_seconds=45,
            max_retries=2,
            force_ipv4=True,
            request_delay_seconds=0.0,
        )
        WebDirectoryCrawler(resilience=ipv4_cfg).crawl(
            "https://example.com/media/music/", max_depth=0
        )

        ipv6_cfg = DownloadResilienceConfig(
            socket_timeout_seconds=10,
            max_retries=2,
            force_ipv4=False,
            request_delay_seconds=0.0,
        )
        WebDirectoryCrawler(resilience=ipv6_cfg).crawl(
            "https://example.com/media/music/", max_depth=0
        )

    assert len(captured_kwargs) == 2
    timeout_v4 = captured_kwargs[0]["timeout"]
    assert isinstance(timeout_v4, httpx.Timeout)
    assert timeout_v4.connect == 15.0
    assert timeout_v4.read == 45.0
    assert timeout_v4.write == 45.0
    assert timeout_v4.pool == 15.0
    assert isinstance(captured_kwargs[0]["transport"], httpx.HTTPTransport)

    timeout_v6 = captured_kwargs[1]["timeout"]
    assert isinstance(timeout_v6, httpx.Timeout)
    assert timeout_v6.connect == 10.0
    assert timeout_v6.read == 10.0
    assert "transport" not in captured_kwargs[1]


def test_web_crawler_cooperative_request_delay_aborts_on_cancel(tmp_path: Path) -> None:
    """Verify request_delay_seconds pacing waits cooperatively and interrupts on cancel_event."""
    cancel_event = threading.Event()
    transport = httpx.MockTransport(lambda _req: httpx.Response(200, content=b"DATA"))
    cfg = DownloadResilienceConfig(
        socket_timeout_seconds=10,
        max_retries=1,
        force_ipv4=True,
        request_delay_seconds=5.0,
    )
    timer = threading.Timer(0.05, cancel_event.set)
    timer.start()
    start = time.monotonic()
    try:
        with httpx.Client(transport=transport) as client:
            crawler = WebDirectoryCrawler(http_client=client, resilience=cfg)
            with pytest.raises(WebCrawlerCancelledError):
                crawler.download_file(
                    "https://example.com/track.mp3",
                    tmp_path / "track.mp3",
                    cancel_event=cancel_event,
                )
    finally:
        timer.cancel()
    elapsed = time.monotonic() - start
    assert elapsed < 1.0


def test_web_crawler_root_crawl_retries_and_raises_while_subfolder_errors_nonfatal() -> None:
    """Verify root URL retries transient errors and raises on exhaustion, while subfolders stay non-fatal."""
    # Case 1: Root fails once with ReadTimeout, then succeeds; subfolder 500 is non-fatal
    root_attempts = 0

    def _handler_recover(request: httpx.Request) -> httpx.Response:
        nonlocal root_attempts
        url = str(request.url)
        if url == "https://example.com/root/":
            root_attempts += 1
            if root_attempts == 1:
                raise httpx.ReadTimeout("root timeout")
            return httpx.Response(
                200,
                text=(
                    "<html><head><title>Index of /root/</title></head><body>"
                    '<a href="bad_sub/">bad_sub/</a><a href="ok.mp3">ok.mp3</a>'
                    "</body></html>"
                ),
            )
        return httpx.Response(500, text="subfolder error")

    cfg = DownloadResilienceConfig(
        socket_timeout_seconds=10,
        max_retries=1,
        request_delay_seconds=0.0,
    )
    with patch("src.core.harvester.web_crawler.time.sleep"):
        with httpx.Client(transport=httpx.MockTransport(_handler_recover)) as client:
            crawler = WebDirectoryCrawler(http_client=client, resilience=cfg)
            files = crawler.crawl("https://example.com/root/", max_depth=2)
    assert root_attempts == 2
    assert [u for u, _ in files] == ["https://example.com/root/ok.mp3"]

    # Case 2: Root exhausts retries -> raises WebCrawlerError
    fail_attempts = 0

    def _handler_always_timeout(_request: httpx.Request) -> httpx.Response:
        nonlocal fail_attempts
        fail_attempts += 1
        raise httpx.ReadTimeout("still timing out")

    with patch("src.core.harvester.web_crawler.time.sleep"):
        with httpx.Client(transport=httpx.MockTransport(_handler_always_timeout)) as client:
            crawler = WebDirectoryCrawler(http_client=client, resilience=cfg)
            with pytest.raises(WebCrawlerError):
                crawler.crawl("https://example.com/root/", max_depth=1)
    assert fail_attempts == 2


def test_web_crawler_download_206_range_resume_and_safe_content_length(
    tmp_path: Path,
) -> None:
    """Verify transient mid-stream failure resumes via Range 206 with cumulative progress and safe Content-Length."""
    full_payload = b"AAAAABBBBB"
    seen_ranges: list[str | None] = []

    class _InterruptingStream(httpx.SyncByteStream):
        def __iter__(self):
            yield b"AAAAA"
            raise httpx.ReadTimeout("mid-stream timeout")

    def _handler(request: httpx.Request) -> httpx.Response:
        rng = request.headers.get("range")
        seen_ranges.append(rng)
        if rng is None:
            return httpx.Response(
                200,
                headers={"Content-Length": str(len(full_payload))},
                stream=_InterruptingStream(),
            )
        # Second attempt: 206 Partial Content with remaining bytes and non-numeric Content-Length test
        return httpx.Response(
            206,
            headers={"Content-Length": "5"},
            content=b"BBBBB",
        )

    cfg = DownloadResilienceConfig(max_retries=2, request_delay_seconds=0.0)
    progress: list[tuple[int, int]] = []
    target = tmp_path / "resumed.mp3"

    with patch("src.core.harvester.web_crawler.time.sleep"):
        with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
            crawler = WebDirectoryCrawler(http_client=client, resilience=cfg)
            saved = crawler.download_file(
                "https://example.com/resumed.mp3",
                target,
                progress_callback=lambda dl, tot: progress.append((dl, tot)),
            )

    assert saved == target
    assert target.read_bytes() == full_payload
    assert not target.with_name(target.name + ".part").exists()
    assert seen_ranges == [None, "bytes=5-"]
    assert progress[-1] == (10, 10)

    # Non-numeric / missing Content-Length on 206 does not crash
    part_file = tmp_path / "nolength.mp3.part"
    part_file.write_bytes(b"1234")
    progress_no_cl: list[tuple[int, int]] = []
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(
                206, headers={"Content-Length": "not-a-number"}, content=b"5678"
            )
        )
    ) as client:
        crawler = WebDirectoryCrawler(http_client=client, resilience=cfg)
        saved2 = crawler.download_file(
            "https://example.com/nolength.mp3",
            tmp_path / "nolength.mp3",
            progress_callback=lambda dl, tot: progress_no_cl.append((dl, tot)),
        )
    assert saved2.read_bytes() == b"12345678"
    assert progress_no_cl[-1] == (8, 0)


def test_web_crawler_download_200_and_416_clean_restart(tmp_path: Path) -> None:
    """Verify server returning 200 OK or 416 restarts cleanly from byte 0 without duplicating bytes."""
    cfg = DownloadResilienceConfig(max_retries=2, request_delay_seconds=0.0)

    # 200 OK ignoring Range header overwrites stale .part
    target_200 = tmp_path / "ignore_range.mp3"
    target_200.with_name(target_200.name + ".part").write_bytes(b"STALE")
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(
                200, headers={"Content-Length": "7"}, content=b"FRESH!!"
            )
        )
    ) as client:
        crawler = WebDirectoryCrawler(http_client=client, resilience=cfg)
        crawler.download_file("https://example.com/ignore_range.mp3", target_200)
    assert target_200.read_bytes() == b"FRESH!!"

    # 416 Range Not Satisfiable unlinks .part and retries once without Range
    target_416 = tmp_path / "bad_range.mp3"
    target_416.with_name(target_416.name + ".part").write_bytes(b"OVERFLOW_BYTES")
    seen_ranges: list[str | None] = []

    def _handler_416(request: httpx.Request) -> httpx.Response:
        rng = request.headers.get("range")
        seen_ranges.append(rng)
        if rng is not None:
            return httpx.Response(416)
        return httpx.Response(200, headers={"Content-Length": "4"}, content=b"GOOD")

    with httpx.Client(transport=httpx.MockTransport(_handler_416)) as client:
        crawler = WebDirectoryCrawler(http_client=client, resilience=cfg)
        crawler.download_file("https://example.com/bad_range.mp3", target_416)
    assert seen_ranges == ["bytes=14-", None]
    assert target_416.read_bytes() == b"GOOD"


def test_web_crawler_download_honors_retry_after_delta_and_http_date_capped(
    tmp_path: Path,
) -> None:
    """Verify Retry-After delta-seconds and HTTP-date headers are honored and capped at 120s."""
    cfg = DownloadResilienceConfig(max_retries=3, request_delay_seconds=0.0)
    future_http_date = format_datetime(
        datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=300),
        usegmt=True,
    )
    attempts = 0

    def _handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "15"})
        if attempts == 2:
            return httpx.Response(503, headers={"Retry-After": future_http_date})
        return httpx.Response(200, headers={"Content-Length": "2"}, content=b"OK")

    waited: list[float] = []
    with patch(
        "src.core.harvester.web_crawler.time.sleep",
        side_effect=lambda secs: waited.append(secs),
    ):
        with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
            crawler = WebDirectoryCrawler(http_client=client, resilience=cfg)
            target = tmp_path / "retry_after.mp3"
            crawler.download_file("https://example.com/retry_after.mp3", target)

    assert target.read_bytes() == b"OK"
    assert len(waited) == 2
    assert waited[0] == 15.0
    assert waited[1] == 120.0


def test_web_crawler_mid_stream_cancellation_preserves_part_file_closed(
    tmp_path: Path,
) -> None:
    """Verify mid-stream cancellation closes the file handle and preserves .part bytes on disk."""
    cancel_event = threading.Event()

    class _TwoChunkStream(httpx.SyncByteStream):
        def __iter__(self):
            yield b"FIRST_CHUNK"
            cancel_event.set()
            yield b"SECOND_CHUNK"

    cfg = DownloadResilienceConfig(max_retries=2, request_delay_seconds=0.0)
    target = tmp_path / "mid_cancel.mp3"
    part_path = target.with_name(target.name + ".part")

    with httpx.Client(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(200, stream=_TwoChunkStream())
        )
    ) as client:
        crawler = WebDirectoryCrawler(http_client=client, resilience=cfg)
        with pytest.raises(WebCrawlerCancelledError):
            crawler.download_file(
                "https://example.com/mid_cancel.mp3",
                target,
                cancel_event=cancel_event,
            )

    assert not target.exists()
    assert part_path.exists()
    assert part_path.read_bytes() == b"FIRST_CHUNK"
    # Verify handle is closed by renaming cleanly
    renamed = tmp_path / "renamed_part.tmp"
    part_path.replace(renamed)
    assert renamed.read_bytes() == b"FIRST_CHUNK"
