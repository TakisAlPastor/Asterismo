"""Harvester orchestration service managing the URL queue, crawling, downloading, and fingerprinting."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from enum import StrEnum
import hashlib
import logging
import os
from pathlib import Path
import re
import shutil
import threading
import time
from typing import Any, Callable, Sequence

import httpx

from src.core.config.constants import (
    BACKOFF_INITIAL_SECONDS,
    BACKOFF_MULTIPLIER,
    BIN_NAME_FFMPEG,
    COMMENT_LINE_PREFIX,
    DEFAULT_BATCH_SIZE,
    MAX_QUEUE_LINKS,
    SUPPORTED_AUDIO_EXTENSIONS,
    UTF8_ENCODING,
)
from src.core.config.models import (
    BrowserCookieSource,
    DownloadResilienceConfig,
    HarvestItemStatus,
    HarvestSourceType,
    HarvestTask,
    HarvestTaskStatus,
    PklzCatalogEntry,
)
from src.core.database.catalog_repository import CatalogRepository
from src.core.database.harvest_repository import (
    DuplicateHarvestTaskError,
    HarvestItemUpsertSpec,
    HarvestRepository,
)
from src.core.database.settings_repository import SettingsRepository
from src.core.fingerprinter.builder import (
    FingerprintBatchResult,
    FingerprintBuilderCancelledError,
    FingerprintBuilderService,
)
from src.core.harvester.audio_splitter import (
    AudioSplitterCancelledError,
    AudioSplitterService,
)
from src.core.harvester.url_utils import (
    canonicalize_youtube_channel_videos_url,
    classify_url,
    generate_item_key,
    is_youtube_url,
    normalize_url,
    slugify_title,
    youtube_channel_root_url,
)
from src.core.harvester.web_crawler import (
    WebCrawlerCancelledError,
    WebDirectoryCrawler,
    _parse_retry_after,
)
from src.core.harvester.ytdlp_adapter import (
    YtDlpAdapter,
    YtDlpCancelledError,
    YtDlpError,
)
from src.core.process.binary_locator import BinaryLocator
from src.core.process.js_runtime import (
    build_ytdlp_js_runtimes_opt,
    detect_js_runtime,
)

logger = logging.getLogger(__name__)

_RATE_LIMIT_MAX_CYCLES: int = 3
_RATE_LIMIT_MAX_BACKOFF_SECONDS: float = 120.0
_FORBIDDEN_MAX_ATTEMPTS: int = 2
_FORBIDDEN_RETRY_DELAY_SECONDS: float = 2.0
_DISCOVERY_BACKOFF_CAP_SECONDS: float = 20.0
_DEFERRED_TIMEOUT_CAP_SECONDS: int = 120
_DEFERRED_TIMEOUT_MULTIPLIER: int = 2
_ITEM_HASH_PREFIX_LEN: int = 16
_PAUSE_POLL_INTERVAL_SECONDS: float = 0.2
_ERROR_MESSAGE_MAX_CHARS: int = 300
_STAGING_TASK_PREFIX: str = ".staging_task_"
_FLATTEN_DEFAULT_MAX_DEPTH: int = 5
_CONTAINER_ENTRY_TYPES: frozenset[str] = frozenset({"playlist", "multi_video"})
_STUB_ENTRY_TYPES: frozenset[str] = frozenset({"url", "url_transparent"})
_YOUTUBE_TAB_IE_KEY: str = "YoutubeTab"
_MISSING_VIDEOS_TAB_REGEX: re.Pattern[str] = re.compile(
    r"does not have a videos tab",
    re.IGNORECASE,
)

_EMBEDDED_URL_REGEX: re.Pattern[str] = re.compile(r"https?://\S+", re.IGNORECASE)
_RATE_LIMIT_REGEX: re.Pattern[str] = re.compile(
    r"\bhttp(?: error)?\s*429\b"
    r"|\b(?:too many requests|rate[- ]limited|cloudflare|confirm you(?:'re| are) not a bot)\b",
    re.IGNORECASE,
)
_FORBIDDEN_REGEX: re.Pattern[str] = re.compile(
    r"\bhttp(?: error)?\s*403\b|\b403\s+forbidden\b",
    re.IGNORECASE,
)
_TRANSIENT_NETWORK_REGEX: re.Pattern[str] = re.compile(
    r"\bhttp(?: error)?\s*50[0234]\b"
    r"|\b(?:timed out|read timeout|connect timeout|connection reset|incomplete read"
    r"|unexpected eof|remoteprotocolerror|temporary failure in name resolution"
    r"|connection aborted|broken pipe)\b",
    re.IGNORECASE,
)
_PERMANENT_ERROR_REGEX: re.Pattern[str] = re.compile(
    r"\bhttp(?: error)?\s*(?:404|410)\b"
    r"|\b(?:private video|video unavailable|has been removed|unsupported url"
    r"|members-only|account associated with this video has been terminated)\b",
    re.IGNORECASE,
)
_UNSUPPORTED_URL_REGEX: re.Pattern[str] = re.compile(
    r"\bunsupported url\b",
    re.IGNORECASE,
)


class DownloadErrorCategory(StrEnum):
    """Classification of download and extraction errors for retry orchestration."""

    TRANSIENT_NETWORK = "transient_network"
    RATE_LIMIT = "rate_limit"
    FORBIDDEN = "forbidden"
    PERMANENT = "permanent"


def _strip_embedded_urls(message: str) -> str:
    """Remove embedded HTTP(S) URLs so path/query tokens cannot trigger false error matches."""
    return _EMBEDDED_URL_REGEX.sub("", message)


def classify_download_error(exc: BaseException | str) -> DownloadErrorCategory:
    """Classify a download/extraction failure using typed checks and anchored regexes."""
    if isinstance(
        exc,
        (
            TimeoutError,
            ConnectionError,
            httpx.TimeoutException,
            httpx.NetworkError,
            httpx.RemoteProtocolError,
        ),
    ):
        return DownloadErrorCategory.TRANSIENT_NETWORK

    if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None:
        status = exc.response.status_code
        if status == 429:
            return DownloadErrorCategory.RATE_LIMIT
        if status == 403:
            return DownloadErrorCategory.FORBIDDEN
        if status in (404, 410):
            return DownloadErrorCategory.PERMANENT
        if status in (500, 502, 503, 504):
            return DownloadErrorCategory.TRANSIENT_NETWORK

    sanitized = _strip_embedded_urls(str(exc))
    if _RATE_LIMIT_REGEX.search(sanitized):
        return DownloadErrorCategory.RATE_LIMIT
    if _FORBIDDEN_REGEX.search(sanitized):
        return DownloadErrorCategory.FORBIDDEN
    if _TRANSIENT_NETWORK_REGEX.search(sanitized):
        return DownloadErrorCategory.TRANSIENT_NETWORK
    if _PERMANENT_ERROR_REGEX.search(sanitized):
        return DownloadErrorCategory.PERMANENT
    return DownloadErrorCategory.PERMANENT


def is_unsupported_url_error(exc: BaseException | str) -> bool:
    """Return True when an extractor error specifically indicates an unsupported URL."""
    return bool(_UNSUPPORTED_URL_REGEX.search(_strip_embedded_urls(str(exc))))


@dataclass(frozen=True, slots=True)
class HarvesterCallbacks:
    """Callback bundle for streaming harvester pipeline events to the UI."""

    on_log: Callable[[str], None] | None = None
    on_status: Callable[[str], None] | None = None
    on_progress: Callable[[int, int, str], None] | None = None
    on_task_updated: Callable[[int], None] | None = None
    on_backoff: Callable[[float, str], None] | None = None
    on_catalog_entry_added: Callable[[PklzCatalogEntry], None] | None = None
    on_retry_banner: Callable[[str, bool], None] | None = None
    on_phase_changed: Callable[[int, str, str, int, int], None] | None = None
    on_task_progress: Callable[[int, int, int, int], None] | None = None


@dataclass(frozen=True, slots=True)
class HarvestRunSummary:
    """Summary of a completed or stopped harvester queue run."""

    tasks_completed: int
    tasks_skipped: int
    tasks_failed: int
    pklz_files_created: tuple[Path, ...]
    was_stopped: bool
    tasks_partial: int = 0


@dataclass(slots=True)
class _DownloadPassResult:
    """Outcome of primary + deferred download passes for a harvest task."""

    completed: bool
    backoff_delay: float
    downloaded_item_dirs: dict[Path, str]
    downloaded_paths_to_key: dict[Path, str]
    failed_items: dict[str, str]


class HarvesterService:
    """Domain orchestrator executing queue harvesting and local audio .pklz compilation."""

    def __init__(
        self,
        harvest_repo: HarvestRepository,
        catalog_repo: CatalogRepository,
        settings_repo: SettingsRepository,
        splitter: AudioSplitterService,
        builder: FingerprintBuilderService,
        crawler: WebDirectoryCrawler | None = None,
        ytdlp_factory: Callable[
            [BrowserCookieSource, DownloadResilienceConfig, Callable[[str], None] | None],
            YtDlpAdapter,
        ]
        | None = None,
        crawler_factory: Callable[[DownloadResilienceConfig], WebDirectoryCrawler]
        | None = None,
    ) -> None:
        self._harvest_repo = harvest_repo
        self._catalog_repo = catalog_repo
        self._settings_repo = settings_repo
        self._splitter = splitter
        self._builder = builder
        self._injected_crawler = crawler
        self._crawler_factory = crawler_factory or (
            lambda resilience: WebDirectoryCrawler(resilience=resilience)
        )
        self._ytdlp_factory = ytdlp_factory or self._default_ytdlp_factory

        self._pause_gate = threading.Event()
        self._pause_gate.set()  # set() = running, clear() = paused
        self._stop_event = threading.Event()
        self._skip_event = threading.Event()
        self._active_task_cancel_event: threading.Event | None = None
        self._active_js_runtimes: dict[str, dict[str, str]] | None = None
        self._is_running = False
        self._lock = threading.Lock()
        self._backoff_lock = threading.Lock()
        self._backoff_until = 0.0

    @staticmethod
    def _make_catalog_entry_forwarder(
        on_catalog_entry_added: Callable[[PklzCatalogEntry], None],
    ) -> Callable[[FingerprintBatchResult], None]:
        """Bridge FingerprintBatchResult callbacks to on_catalog_entry_added when a catalog entry exists."""

        def _forward(batch_result: FingerprintBatchResult) -> None:
            if batch_result.catalog_entry is not None:
                on_catalog_entry_added(batch_result.catalog_entry)

        return _forward

    def _resolve_binary_locator(self, settings: Any | None = None) -> BinaryLocator:
        """Return the splitter's BinaryLocator when available, or a settings-backed fallback."""
        locator = getattr(self._splitter, "locator", None) or getattr(
            self._splitter, "_locator", None
        )
        if isinstance(locator, BinaryLocator) or (
            locator is not None and hasattr(locator, "locate_all")
        ):
            return locator
        bin_dir = settings.paths.bin_dir if settings is not None else None
        return BinaryLocator(bin_dir=bin_dir)

    def _default_ytdlp_factory(
        self,
        cookies: BrowserCookieSource,
        resilience: DownloadResilienceConfig,
        on_log: Callable[[str], None] | None = None,
    ) -> YtDlpAdapter:
        """Create a YtDlpAdapter wired with resilience settings, FFmpeg dir, and active JS runtime."""
        locator = getattr(self._splitter, "locator", None) or getattr(
            self._splitter, "_locator", None
        )
        ffmpeg_path = locator.locate(BIN_NAME_FFMPEG) if locator is not None else None
        return YtDlpAdapter(
            cookie_source=cookies,
            resilience=resilience,
            on_log=on_log,
            ffmpeg_location=ffmpeg_path.parent if ffmpeg_path is not None else None,
            js_runtimes=self._active_js_runtimes,
        )

    @staticmethod
    def _staging_dir_for_task(archive_dir: Path, task_id: int) -> Path:
        """Return deterministic task-scoped staging root independent of prefix label changes."""
        return archive_dir / f"{_STAGING_TASK_PREFIX}{task_id}"

    @staticmethod
    def _item_staging_dir(staging_dir: Path, item_key: str) -> Path:
        """Return isolated per-item staging directory keyed by a SHA-1 prefix of item_key."""
        item_hash = hashlib.sha1(item_key.encode(UTF8_ENCODING)).hexdigest()[
            :_ITEM_HASH_PREFIX_LEN
        ]
        return staging_dir / item_hash

    @staticmethod
    def _list_intact_audio_files(item_dir: Path) -> list[Path]:
        """Return sorted non-.part audio files already present inside an item's staging directory."""
        if not item_dir.is_dir():
            return []
        return sorted(
            p
            for p in item_dir.iterdir()
            if p.is_file() and p.suffix.lower() in SUPPORTED_AUDIO_EXTENSIONS
        )

    @staticmethod
    def _cooperative_sleep(
        seconds: float,
        cancel_event: threading.Event | None,
    ) -> bool:
        """Sleep cooperatively up to seconds; return True if cancelled early."""
        if cancel_event is not None and cancel_event.is_set():
            return True
        if seconds <= 0.0:
            return False
        if cancel_event is not None:
            return cancel_event.wait(seconds)
        time.sleep(seconds)
        return False

    # --------------------------------------------------------------------------
    # Lifecycle State Machine Controls
    # --------------------------------------------------------------------------

    def pause(self) -> None:
        """Pause active queue processing between items or operations."""
        self._pause_gate.clear()

    def resume(self) -> None:
        """Resume active queue processing."""
        self._pause_gate.set()

    @property
    def is_paused(self) -> bool:
        """True if the harvester is currently suspended."""
        return not self._pause_gate.is_set()

    @property
    def is_running(self) -> bool:
        """True if a queue or disk harvest job is currently active."""
        return self._is_running

    def skip_current(self) -> None:
        """Signal the currently running task to abort and advance to the next link."""
        self._skip_event.set()
        with self._lock:
            active_evt = self._active_task_cancel_event
        if active_evt is not None:
            active_evt.set()

    def stop(self) -> None:
        """Signal immediate cooperative termination of the entire run."""
        self._stop_event.set()
        with self._lock:
            active_evt = self._active_task_cancel_event
        if active_evt is not None:
            active_evt.set()
        self.resume()  # Unblock any paused worker so it can exit

    def wait_if_paused(self, cancel_event: threading.Event | None = None) -> None:
        """Block while the pause gate is cleared, unless stopped or cancelled."""
        while not self._pause_gate.is_set():
            if self._stop_event.is_set():
                break
            if cancel_event is not None and cancel_event.is_set():
                break
            time.sleep(_PAUSE_POLL_INTERVAL_SECONDS)

    # --------------------------------------------------------------------------
    # Queue Management CRUD
    # --------------------------------------------------------------------------

    def list_queue(self) -> list[HarvestTask]:
        """Fetch all tasks in the queue ordered chronologically."""
        return self._harvest_repo.list_tasks()

    @staticmethod
    def _parse_link_tokens(raw_inputs: Sequence[str]) -> list[str]:
        """Extract candidate URL tokens while discarding full-line and trailing inline comments."""
        tokens: list[str] = []
        for raw_entry in raw_inputs:
            for raw_line in raw_entry.splitlines():
                stripped = raw_line.strip()
                if not stripped or stripped.startswith(COMMENT_LINE_PREFIX):
                    continue
                for token in stripped.split():
                    if token.startswith(COMMENT_LINE_PREFIX):
                        break
                    tokens.append(token)
        return tokens

    def add_links(self, raw_inputs: Sequence[str]) -> list[HarvestTask]:
        """Normalize, deduplicate, and enqueue links into the harvest queue."""
        added_tasks: list[HarvestTask] = []
        current_queue = self._harvest_repo.list_tasks()
        existing_normalized = {task.normalized_url for task in current_queue}
        existing_canonical = {
            canonicalize_youtube_channel_videos_url(task.normalized_url)
            for task in current_queue
        }
        remaining_capacity = max(0, MAX_QUEUE_LINKS - len(current_queue))
        tokens = self._parse_link_tokens(raw_inputs)

        for raw_url in tokens[:remaining_capacity]:
            norm_url = normalize_url(raw_url)
            if not norm_url:
                continue

            legacy_root = youtube_channel_root_url(norm_url)
            if (
                norm_url in existing_normalized
                or norm_url in existing_canonical
                or (legacy_root is not None and legacy_root in existing_normalized)
            ):
                logger.debug("Skipped duplicate URL: %s", norm_url)
                continue

            source_type = classify_url(norm_url)
            prefix = self._derive_initial_prefix(norm_url)

            try:
                task = self._harvest_repo.enqueue_task(
                    raw_url=raw_url,
                    normalized_url=norm_url,
                    source_type=source_type,
                    prefix_label=prefix,
                    title=prefix,
                )
                added_tasks.append(task)
                existing_normalized.add(norm_url)
                existing_canonical.add(norm_url)
            except DuplicateHarvestTaskError:
                logger.debug("Skipped duplicate URL: %s", norm_url)
                continue

        return added_tasks

    def import_links_from_file(self, file_path: Path) -> list[HarvestTask]:
        """Read URLs from a text file (one per line) and add them to the queue."""
        if not file_path.is_file():
            return []
        try:
            lines = file_path.read_text(encoding=UTF8_ENCODING).splitlines()
            return self.add_links(lines)
        except Exception as exc:
            logger.error("Failed importing links from %s: %s", file_path, exc)
            return []

    def export_links_to_file(self, file_path: Path) -> int:
        """Export all raw URLs from the harvest queue to a text file."""
        tasks = self._harvest_repo.list_tasks()
        file_path.parent.mkdir(parents=True, exist_ok=True)
        content = "\n".join(task.raw_url for task in tasks)
        file_path.write_text(content, encoding=UTF8_ENCODING)
        return len(tasks)

    def remove_task(self, task_id: int) -> bool:
        """Remove a task from the queue and delete any preserved staging directory."""
        deleted = self._harvest_repo.delete_task(task_id)
        try:
            settings = self._settings_repo.load()
            staging_dir = self._staging_dir_for_task(
                settings.paths.archive_dir, task_id
            )
            if staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)
        except Exception as exc:
            logger.debug("Error cleaning staging dir for task %s: %s", task_id, exc)
        return deleted

    def clear_completed_tasks(self) -> int:
        """Remove all completed or skipped tasks from the queue (retaining PARTIAL tasks)."""
        tasks = self._harvest_repo.list_tasks()
        removed = 0
        for task in tasks:
            if task.status in (HarvestTaskStatus.COMPLETED, HarvestTaskStatus.SKIPPED):
                if task.id is not None and self._harvest_repo.delete_task(task.id):
                    removed += 1
        return removed

    def reset_task_to_pending(self, task_id: int) -> None:
        """Reset a task to PENDING, clearing failed counts/errors and resetting FAILED items."""
        self._harvest_repo.reset_task_to_pending(task_id)

    # --------------------------------------------------------------------------
    # Main Queue Execution Pipeline
    # --------------------------------------------------------------------------

    def run_queue(
        self,
        callbacks: HarvesterCallbacks | None = None,
        task_ids: Sequence[int] | None = None,
        retry_failed_only: bool = False,
    ) -> HarvestRunSummary:
        """Execute queued tasks through discovery, download, split, and .pklz build."""
        with self._lock:
            self._is_running = True
            self._stop_event.clear()
            self._skip_event.clear()
            self._active_task_cancel_event = None
            self._pause_gate.set()
        with self._backoff_lock:
            self._backoff_until = 0.0

        cb = callbacks or HarvesterCallbacks()
        settings = self._settings_repo.load()
        resilience = settings.download_resilience
        run_crawler = (
            self._injected_crawler
            if self._injected_crawler is not None
            else self._crawler_factory(resilience)
        )

        eligible_statuses = (
            (HarvestTaskStatus.FAILED, HarvestTaskStatus.PARTIAL)
            if retry_failed_only
            else (
                HarvestTaskStatus.PENDING,
                HarvestTaskStatus.PAUSED,
                HarvestTaskStatus.STOPPED,
                HarvestTaskStatus.FAILED,
                HarvestTaskStatus.PARTIAL,
                HarvestTaskStatus.RUNNING,
            )
        )
        target_id_set = set(task_ids) if task_ids is not None else None
        tasks_to_process = [
            t
            for t in self._harvest_repo.list_tasks()
            if t.status in eligible_statuses
            and (target_id_set is None or t.id in target_id_set)
        ]

        completed_count = 0
        partial_count = 0
        skipped_count = 0
        failed_count = 0
        created_pklz_list: list[Path] = []
        backoff_delay = BACKOFF_INITIAL_SECONDS

        if cb.on_log:
            cb.on_log(
                f"Starting harvester queue run: {len(tasks_to_process)} task(s) queued."
            )

        try:
            warned_missing_js_runtime = False
            if tasks_to_process:
                js_probe = detect_js_runtime(self._resolve_binary_locator(settings))
                self._active_js_runtimes = (
                    build_ytdlp_js_runtimes_opt(js_probe.detected) or None
                )

            for task_idx, task in enumerate(tasks_to_process, start=1):
                assert task.id is not None
                self.wait_if_paused()
                if self._stop_event.is_set():
                    break

                self._skip_event.clear()
                task_cancel_event = threading.Event()
                if self._stop_event.is_set():
                    task_cancel_event.set()
                with self._lock:
                    self._active_task_cancel_event = task_cancel_event

                prior_status = task.status
                self._harvest_repo.update_task_status(
                    task.id, HarvestTaskStatus.RUNNING
                )
                if cb.on_task_updated:
                    cb.on_task_updated(task.id)
                if cb.on_status:
                    cb.on_status(
                        f"Processing task {task_idx}/{len(tasks_to_process)}: {task.prefix_label}"
                    )

                staging_dir = self._staging_dir_for_task(
                    settings.paths.archive_dir, task.id
                )
                staging_dir.mkdir(parents=True, exist_ok=True)
                preserve_staging = False
                already_fingerprinted: set[str] = set()
                failed_items_map: dict[str, str] = {}

                try:
                    if (
                        not warned_missing_js_runtime
                        and not self._active_js_runtimes
                        and is_youtube_url(task.normalized_url)
                    ):
                        warned_missing_js_runtime = True
                        if cb.on_log:
                            cb.on_log(
                                "[!] No compatible JavaScript runtime (Deno >= 2.3, Node >= 22, "
                                "Bun, or QuickJS) detected. YouTube extraction may be degraded. "
                                "Open Dependency Doctor to install Deno."
                            )

                    # 1. Discovery Phase
                    if cb.on_phase_changed:
                        cb.on_phase_changed(
                            task.id,
                            "discovering",
                            task.prefix_label,
                            task_idx,
                            len(tasks_to_process),
                        )
                    if cb.on_log:
                        cb.on_log(
                            f"[*] Discovering items for: {task.normalized_url}"
                        )
                    discovered_items, effective_prefix = self._discover_items(
                        task=task,
                        settings=settings,
                        resilience=resilience,
                        crawler=run_crawler,
                        cancel_event=task_cancel_event,
                        cb=cb,
                    )

                    if self._skip_event.is_set():
                        self._handle_skipped_task(task, staging_dir, cb)
                        skipped_count += 1
                        continue
                    if self._stop_event.is_set():
                        preserve_staging = True
                        self._handle_stopped_task(
                            task.id,
                            completed_items=len(already_fingerprinted),
                            failed_items=len(failed_items_map),
                            cb=cb,
                        )
                        break

                    if not discovered_items:
                        if cb.on_log:
                            cb.on_log(
                                f"[!] No audio tracks found for {task.normalized_url}."
                            )
                        self._harvest_repo.update_task_status(
                            task.id, HarvestTaskStatus.COMPLETED
                        )
                        if cb.on_task_updated:
                            cb.on_task_updated(task.id)
                        completed_count += 1
                        continue

                    self._harvest_repo.update_task_metadata(
                        task.id,
                        title=effective_prefix,
                        prefix_label=effective_prefix,
                        total_items=len(discovered_items),
                    )
                    if cb.on_task_updated:
                        cb.on_task_updated(task.id)

                    candidate_keys = [item["item_key"] for item in discovered_items]
                    force_skip_fp = (
                        retry_failed_only
                        or prior_status == HarvestTaskStatus.PARTIAL
                        or settings.skip_already_fingerprinted
                    )
                    if force_skip_fp:
                        already_fingerprinted = (
                            self._harvest_repo.get_fingerprinted_item_keys(
                                candidate_keys
                            )
                        )
                    items_to_download = [
                        item
                        for item in discovered_items
                        if item["item_key"] not in already_fingerprinted
                    ]

                    if cb.on_log:
                        cb.on_log(
                            f"[+] {len(discovered_items)} track(s) discovered, "
                            f"{len(already_fingerprinted)} already done, "
                            f"{len(items_to_download)} to download."
                        )

                    # 2. Download Phase (Primary + Automatic Deferred Retry Pass)
                    downloaded_item_dirs: dict[Path, str] = {}
                    downloaded_paths_to_key: dict[Path, str] = {}
                    if items_to_download:
                        if cb.on_phase_changed:
                            cb.on_phase_changed(
                                task.id,
                                "downloading",
                                effective_prefix,
                                task_idx,
                                len(tasks_to_process),
                            )
                        dl_result = self._download_task_items(
                            task=task,
                            items=items_to_download,
                            staging_dir=staging_dir,
                            settings=settings,
                            resilience=resilience,
                            crawler=run_crawler,
                            backoff_delay=backoff_delay,
                            cancel_event=task_cancel_event,
                            callbacks=cb,
                            already_fingerprinted_count=len(already_fingerprinted),
                        )
                        backoff_delay = dl_result.backoff_delay
                        downloaded_item_dirs = dl_result.downloaded_item_dirs
                        downloaded_paths_to_key = dl_result.downloaded_paths_to_key
                        failed_items_map.update(dl_result.failed_items)

                        if not dl_result.completed:
                            if self._skip_event.is_set():
                                self._handle_skipped_task(task, staging_dir, cb)
                                skipped_count += 1
                                continue
                            if self._stop_event.is_set():
                                preserve_staging = True
                                self._handle_stopped_task(
                                    task.id,
                                    completed_items=len(already_fingerprinted),
                                    failed_items=len(failed_items_map),
                                    cb=cb,
                                )
                                break

                    backoff_delay = BACKOFF_INITIAL_SECONDS

                    # 3. Audio Retention Phase (Pre-Split)
                    if settings.keep_downloaded_audio and staging_dir.exists():
                        self._retain_downloaded_audio(
                            staging_dir,
                            settings.paths.archive_dir / effective_prefix,
                            cb,
                        )

                    # 4. Audio Splitting Phase
                    self.wait_if_paused(task_cancel_event)
                    if self._skip_event.is_set():
                        self._handle_skipped_task(task, staging_dir, cb)
                        skipped_count += 1
                        continue
                    if self._stop_event.is_set():
                        preserve_staging = True
                        self._handle_stopped_task(
                            task.id,
                            completed_items=len(already_fingerprinted),
                            failed_items=len(failed_items_map),
                            cb=cb,
                        )
                        break

                    if cb.on_phase_changed:
                        cb.on_phase_changed(
                            task.id,
                            "splitting",
                            effective_prefix,
                            task_idx,
                            len(tasks_to_process),
                        )
                    if cb.on_status:
                        cb.on_status(
                            "Checking audio durations and splitting long tracks..."
                        )
                    split_summary = self._splitter.process_directory(
                        folder=staging_dir,
                        recursive=True,
                        split_enabled=settings.split_long_audio,
                        threshold_seconds=settings.split_threshold_seconds,
                        segment_seconds=settings.split_segment_seconds,
                        cancel_event=task_cancel_event,
                        progress_callback=lambda fname, done, tot: cb.on_progress(
                            done, tot, f"Splitting: {fname}"
                        )
                        if cb.on_progress
                        else None,
                        worker_count=settings.fp_worker_count,
                    )

                    # Build piece_path -> item_key attribution map
                    piece_to_item_key = self._build_piece_attribution_map(
                        split_summary.source_map,
                        split_summary.resulting_files,
                        downloaded_item_dirs,
                        downloaded_paths_to_key,
                    )

                    # 5. .pklz Database Building & Catalog Registration Phase
                    self.wait_if_paused(task_cancel_event)
                    if self._skip_event.is_set():
                        self._handle_skipped_task(task, staging_dir, cb)
                        skipped_count += 1
                        continue
                    if self._stop_event.is_set():
                        preserve_staging = True
                        self._handle_stopped_task(
                            task.id,
                            completed_items=len(already_fingerprinted),
                            failed_items=len(failed_items_map),
                            cb=cb,
                        )
                        break

                    newly_fingerprinted: set[str] = set()
                    if split_summary.resulting_files:
                        if cb.on_phase_changed:
                            cb.on_phase_changed(
                                task.id,
                                "building",
                                effective_prefix,
                                task_idx,
                                len(tasks_to_process),
                            )
                        if cb.on_status:
                            cb.on_status(
                                f"Compiling .pklz fingerprint database for {effective_prefix}..."
                            )
                        on_batch_built = (
                            self._make_catalog_entry_forwarder(
                                cb.on_catalog_entry_added
                            )
                            if cb.on_catalog_entry_added is not None
                            else None
                        )
                        batch_results = self._builder.build_batches(
                            audio_files=split_summary.resulting_files,
                            output_dir=settings.paths.db_dir,
                            archive_prefix=effective_prefix,
                            batch_size=DEFAULT_BATCH_SIZE,
                            worker_count=settings.fp_worker_count,
                            cancel_event=task_cancel_event,
                            progress_callback=lambda done, tot, fname: cb.on_progress(
                                done, tot, f"Landmarks: {fname}"
                            )
                            if cb.on_progress
                            else None,
                            on_batch_built=on_batch_built,
                            overwrite=False,
                        )

                        unreadable_keys: set[str] = set()
                        for b_res in batch_results:
                            for unreadable_path in b_res.unreadable_files:
                                u_key = self._resolve_item_key_for_path(
                                    unreadable_path,
                                    piece_to_item_key,
                                    downloaded_item_dirs,
                                )
                                if u_key is not None:
                                    unreadable_keys.add(u_key)
                                    failed_items_map[u_key] = (
                                        f"Unreadable audio file: {unreadable_path.name}"
                                    )

                        for b_res in batch_results:
                            created_pklz_list.append(b_res.pklz_path)
                            compiled_keys_for_batch: list[str] = []
                            seen_batch_keys: set[str] = set()
                            for compiled_path in b_res.compiled_files:
                                c_key = self._resolve_item_key_for_path(
                                    compiled_path,
                                    piece_to_item_key,
                                    downloaded_item_dirs,
                                )
                                if (
                                    c_key is not None
                                    and c_key not in unreadable_keys
                                    and c_key not in seen_batch_keys
                                ):
                                    seen_batch_keys.add(c_key)
                                    compiled_keys_for_batch.append(c_key)
                                    newly_fingerprinted.add(c_key)

                            if compiled_keys_for_batch:
                                self._harvest_repo.mark_items_fingerprinted(
                                    compiled_keys_for_batch,
                                    pklz_filename=b_res.pklz_path.name,
                                )
                            if cb.on_log:
                                cb.on_log(
                                    f"[+] Created {b_res.pklz_path.name} "
                                    f"({b_res.stats.track_count} tracks, "
                                    f"{b_res.stats.total_hashes} hashes)."
                                )

                    if failed_items_map:
                        self._harvest_repo.mark_items_failed(failed_items_map)

                    # Cumulative status calculation
                    total_fingerprinted = len(
                        already_fingerprinted | newly_fingerprinted
                    )
                    remaining_failed = len(failed_items_map)

                    if remaining_failed == 0:
                        final_status = HarvestTaskStatus.COMPLETED
                        error_summary = ""
                        completed_count += 1
                    elif total_fingerprinted >= 1:
                        final_status = HarvestTaskStatus.PARTIAL
                        error_summary = (
                            f"{remaining_failed} track(s) failed to download or compile."
                        )
                        partial_count += 1
                    else:
                        final_status = HarvestTaskStatus.FAILED
                        first_err = next(iter(failed_items_map.values()), "All tracks failed.")
                        error_summary = first_err[:_ERROR_MESSAGE_MAX_CHARS]
                        failed_count += 1

                    self._harvest_repo.update_task_status(
                        task.id,
                        final_status,
                        error_message=error_summary,
                    )
                    self._harvest_repo.update_task_progress(
                        task.id,
                        completed_items=total_fingerprinted,
                        skipped_items=0,
                        failed_items=remaining_failed,
                    )
                    if cb.on_task_updated:
                        cb.on_task_updated(task.id)

                except (
                    YtDlpCancelledError,
                    WebCrawlerCancelledError,
                    AudioSplitterCancelledError,
                    FingerprintBuilderCancelledError,
                ):
                    if self._skip_event.is_set():
                        self._handle_skipped_task(task, staging_dir, cb)
                        skipped_count += 1
                    else:
                        preserve_staging = True
                        self._handle_stopped_task(
                            task.id,
                            completed_items=len(already_fingerprinted),
                            failed_items=len(failed_items_map),
                            cb=cb,
                        )
                        break
                except Exception as exc:
                    logger.error(
                        "Error processing harvest task %s: %s",
                        task.id,
                        exc,
                        exc_info=True,
                    )
                    if self._skip_event.is_set():
                        self._handle_skipped_task(task, staging_dir, cb)
                        skipped_count += 1
                    elif self._stop_event.is_set():
                        preserve_staging = True
                        self._handle_stopped_task(
                            task.id,
                            completed_items=len(already_fingerprinted),
                            failed_items=len(failed_items_map),
                            cb=cb,
                        )
                        break
                    else:
                        self._harvest_repo.update_task_status(
                            task.id,
                            HarvestTaskStatus.FAILED,
                            error_message=str(exc)[:_ERROR_MESSAGE_MAX_CHARS],
                        )
                        if cb.on_task_updated:
                            cb.on_task_updated(task.id)
                        if cb.on_log:
                            cb.on_log(f"[X] Task {task.id} failed: {exc}")
                        failed_count += 1
                finally:
                    with self._lock:
                        self._active_task_cancel_event = None
                    if not preserve_staging:
                        shutil.rmtree(staging_dir, ignore_errors=True)

            was_stopped = self._stop_event.is_set()
            if was_stopped and cb.on_log:
                cb.on_log("[!] Harvester queue processing stopped by user.")
            elif cb.on_log:
                cb.on_log(
                    f"[+] Queue processing finished: {completed_count} completed, "
                    f"{partial_count} partial, {skipped_count} skipped, {failed_count} failed."
                )

            return HarvestRunSummary(
                tasks_completed=completed_count,
                tasks_skipped=skipped_count,
                tasks_failed=failed_count,
                pklz_files_created=tuple(created_pklz_list),
                was_stopped=was_stopped,
                tasks_partial=partial_count,
            )

        finally:
            if cb.on_phase_changed:
                cb.on_phase_changed(0, "idle", "", 0, len(tasks_to_process))
            self._active_js_runtimes = None
            try:
                run_crawler.close()
            except Exception as exc:
                logger.debug("Error closing web crawler client: %s", exc)
            with self._lock:
                self._active_task_cancel_event = None
                self._is_running = False

    # --------------------------------------------------------------------------
    # Standalone Local Disk Folder ("Audio on Disk" US-2.2)
    # --------------------------------------------------------------------------

    def run_local_disk_folder(
        self,
        source_folder: Path,
        prefix_label: str = "",
        split_override: bool | None = None,
        callbacks: HarvesterCallbacks | None = None,
    ) -> list[FingerprintBatchResult]:
        """Split and build .pklz databases from local audio already on disk."""
        with self._lock:
            self._is_running = True
            self._stop_event.clear()
            self._pause_gate.set()

        cb = callbacks or HarvesterCallbacks()
        settings = self._settings_repo.load()

        effective_prefix = slugify_title(
            prefix_label.strip() or source_folder.name or "local_archive"
        )
        split_enabled = (
            settings.split_long_audio if split_override is None else split_override
        )

        if cb.on_log:
            cb.on_log(
                f"[*] Starting local audio build from: {source_folder} (prefix: {effective_prefix})"
            )

        try:
            # 1. In-Place Splitting
            if cb.on_phase_changed:
                cb.on_phase_changed(0, "splitting", effective_prefix, 1, 1)
            if cb.on_status:
                cb.on_status("Checking audio durations and splitting long files...")
            split_summary = self._splitter.process_directory(
                folder=source_folder,
                recursive=True,
                split_enabled=split_enabled,
                threshold_seconds=settings.split_threshold_seconds,
                segment_seconds=settings.split_segment_seconds,
                cancel_event=self._stop_event,
                progress_callback=lambda fname, done, tot: cb.on_progress(
                    done, tot, f"Splitting: {fname}"
                )
                if cb.on_progress
                else None,
                worker_count=settings.fp_worker_count,
            )

            if not split_summary.resulting_files:
                if cb.on_log:
                    cb.on_log("[!] No valid audio files found in folder.")
                return []

            # 2. .pklz Building
            if cb.on_phase_changed:
                cb.on_phase_changed(0, "building", effective_prefix, 1, 1)
            if cb.on_status:
                cb.on_status(
                    f"Compiling .pklz fingerprint database for {effective_prefix}..."
                )

            on_batch_built = (
                self._make_catalog_entry_forwarder(cb.on_catalog_entry_added)
                if cb.on_catalog_entry_added is not None
                else None
            )
            batch_results = self._builder.build_batches(
                audio_files=split_summary.resulting_files,
                output_dir=settings.paths.db_dir,
                archive_prefix=effective_prefix,
                batch_size=DEFAULT_BATCH_SIZE,
                worker_count=settings.fp_worker_count,
                cancel_event=self._stop_event,
                progress_callback=lambda done, tot, fname: cb.on_progress(
                    done, tot, f"Landmarks: {fname}"
                )
                if cb.on_progress
                else None,
                on_batch_built=on_batch_built,
            )

            if cb.on_log:
                for b_res in batch_results:
                    unreadable_suffix = (
                        f", {len(b_res.unreadable_files)} unreadable"
                        if b_res.unreadable_files
                        else ""
                    )
                    cb.on_log(
                        f"[+] Created {b_res.pklz_path.name} "
                        f"({b_res.stats.track_count} tracks, "
                        f"{b_res.stats.total_hashes} hashes{unreadable_suffix})."
                    )
                cb.on_log(
                    f"[+] Successfully compiled {len(batch_results)} .pklz database(s)."
                )
            return batch_results

        finally:
            if cb.on_phase_changed:
                cb.on_phase_changed(0, "idle", "", 0, 1)
            if self._injected_crawler is not None:
                try:
                    self._injected_crawler.close()
                except Exception as exc:
                    logger.debug("Error closing web crawler client: %s", exc)
            with self._lock:
                self._is_running = False

    # --------------------------------------------------------------------------
    # Discovery & Download Helper Methods
    # --------------------------------------------------------------------------

    def _discover_items(
        self,
        task: HarvestTask,
        settings: Any,
        resilience: DownloadResilienceConfig,
        crawler: WebDirectoryCrawler,
        cancel_event: threading.Event,
        cb: HarvesterCallbacks,
    ) -> tuple[list[dict[str, Any]], str]:
        """Extract item listings from a task URL via yt-dlp or web directory crawler."""
        assert task.id is not None
        items: list[dict[str, Any]] = []
        prefix = task.prefix_label

        if task.source_type == HarvestSourceType.WEB_DIRECTORY:
            ext = os.path.splitext(task.normalized_url.lower())[1]
            if ext in SUPPORTED_AUDIO_EXTENSIONS:
                key = generate_item_key(
                    HarvestSourceType.WEB_DIRECTORY, task.normalized_url
                )
                name = os.path.basename(task.normalized_url)
                items.append(
                    {
                        "id": key,
                        "item_key": key,
                        "title": name,
                        "url": task.normalized_url,
                        "duration": None,
                    }
                )
                self._harvest_repo.upsert_items_batch(
                    [
                        HarvestItemUpsertSpec(
                            task_id=task.id,
                            item_key=key,
                            title=name,
                            source_url=task.normalized_url,
                        )
                    ]
                )
                return items, prefix

            crawl_results = crawler.crawl(
                start_url=task.normalized_url,
                cancel_event=cancel_event,
                progress_callback=lambda curr_url, folders, files: cb.on_progress(
                    files, files, f"Crawling: {folders} folders"
                )
                if cb.on_progress
                else None,
            )
            upsert_specs: list[HarvestItemUpsertSpec] = []
            for file_url, _date_str in crawl_results:
                key = generate_item_key(HarvestSourceType.WEB_DIRECTORY, file_url)
                title = os.path.basename(file_url)
                items.append(
                    {
                        "id": key,
                        "item_key": key,
                        "title": title,
                        "url": file_url,
                        "duration": None,
                    }
                )
                upsert_specs.append(
                    HarvestItemUpsertSpec(
                        task_id=task.id,
                        item_key=key,
                        title=title,
                        source_url=file_url,
                    )
                )
            self._harvest_repo.upsert_items_batch(upsert_specs)
            return items, prefix

        # YtDlp Discovery with legacy /videos resolution, missing-videos-tab fallback,
        # transient-timeout retries, and unsupported-URL fallback
        ytdlp = self._ytdlp_factory(settings.cookies_browser, resilience, cb.on_log)
        max_attempts = resilience.max_retries + 1
        info: dict[str, Any] | None = None
        discovery_url = canonicalize_youtube_channel_videos_url(task.normalized_url)
        did_tab_fallback = False
        attempt = 0

        while attempt < max_attempts:
            try:
                info = ytdlp.extract_info(
                    discovery_url, cancel_event=cancel_event
                )
                break
            except YtDlpCancelledError:
                raise
            except YtDlpError as exc:
                if not did_tab_fallback and _MISSING_VIDEOS_TAB_REGEX.search(str(exc)):
                    root_url = youtube_channel_root_url(discovery_url)
                    if root_url and root_url != discovery_url:
                        did_tab_fallback = True
                        discovery_url = root_url
                        if cb.on_log:
                            cb.on_log(
                                f"[*] Channel has no /videos tab; retrying root URL: {root_url}"
                            )
                        continue

                if is_unsupported_url_error(exc):
                    logger.debug(
                        "yt-dlp unsupported URL on %s, trying web crawler fallback",
                        discovery_url,
                    )
                    crawl_results = crawler.crawl(
                        start_url=discovery_url, cancel_event=cancel_event
                    )
                    if crawl_results:
                        fallback_specs: list[HarvestItemUpsertSpec] = []
                        for file_url, _date_str in crawl_results:
                            key = generate_item_key(
                                HarvestSourceType.WEB_DIRECTORY, file_url
                            )
                            title = os.path.basename(file_url)
                            items.append(
                                {
                                    "id": key,
                                    "item_key": key,
                                    "title": title,
                                    "url": file_url,
                                    "duration": None,
                                }
                            )
                            fallback_specs.append(
                                HarvestItemUpsertSpec(
                                    task_id=task.id,
                                    item_key=key,
                                    title=title,
                                    source_url=file_url,
                                )
                            )
                        self._harvest_repo.upsert_items_batch(fallback_specs)
                        return items, prefix
                    raise exc

                category = classify_download_error(exc)
                if (
                    category == DownloadErrorCategory.TRANSIENT_NETWORK
                    and attempt + 1 < max_attempts
                ):
                    delay = min(_DISCOVERY_BACKOFF_CAP_SECONDS, float(2**attempt))
                    if cb.on_log:
                        cb.on_log(
                            f"[!] Discovery timed out ({attempt + 1}/{resilience.max_retries}), "
                            f"retrying in {delay:.1f}s..."
                        )
                    if self._cooperative_sleep(delay, cancel_event):
                        raise YtDlpCancelledError("Discovery retry cancelled.")
                    attempt += 1
                    continue
                raise

        assert info is not None
        raw_title = (
            info.get("title") or info.get("uploader") or info.get("channel") or ""
        )
        if raw_title:
            prefix = slugify_title(raw_title)

        entries = self._flatten_ytdlp_entries(info)
        ytdlp_specs: list[HarvestItemUpsertSpec] = []

        for entry in entries:
            entry_id = str(entry.get("id") or "")
            if not entry_id:
                continue

            item_key = generate_item_key(HarvestSourceType.YTDLP_URL, entry_id)
            title = str(entry.get("title") or entry_id)
            url = str(
                entry.get("webpage_url")
                or entry.get("url")
                or f"https://www.youtube.com/watch?v={entry_id}"
            )
            dur = entry.get("duration")
            duration_sec = float(dur) if dur is not None else None

            items.append(
                {
                    "id": entry_id,
                    "item_key": item_key,
                    "title": title,
                    "url": url,
                    "duration": duration_sec,
                }
            )
            ytdlp_specs.append(
                HarvestItemUpsertSpec(
                    task_id=task.id,
                    item_key=item_key,
                    title=title,
                    source_url=url,
                    duration_seconds=duration_sec,
                )
            )

        self._harvest_repo.upsert_items_batch(ytdlp_specs)
        return items, prefix

    @staticmethod
    def _flatten_ytdlp_entries(
        info: dict[str, Any],
        *,
        max_depth: int = _FLATTEN_DEFAULT_MAX_DEPTH,
    ) -> list[dict[str, Any]]:
        """Recursively flatten nested yt-dlp playlists into deduplicated leaf entries.

        Guards against cyclic playlist references and excessive nesting depth,
        skips unresolved YouTube channel-tab stubs, and preserves discovery order.
        """
        leaf_entries: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        visited_urls: set[str] = set()

        def _visit_url(entry: dict[str, Any]) -> str | None:
            raw = entry.get("webpage_url") or entry.get("original_url") or entry.get("url")
            if isinstance(raw, str):
                cleaned = raw.strip()
                if cleaned:
                    return cleaned
            return None

        def _walk(node: dict[str, Any], depth: int) -> None:
            node_type = str(node.get("_type") or "").lower()
            nested_entries = node.get("entries")
            is_container = (
                node_type in _CONTAINER_ENTRY_TYPES
                or isinstance(nested_entries, (list, tuple))
            )

            if is_container:
                if depth >= max_depth:
                    return
                container_url = _visit_url(node)
                if container_url:
                    if container_url in visited_urls:
                        return
                    visited_urls.add(container_url)
                if isinstance(nested_entries, (list, tuple)):
                    for child in nested_entries:
                        if isinstance(child, dict):
                            _walk(child, depth + 1)
                return

            ie_key = str(node.get("ie_key") or "")
            if node_type in _STUB_ENTRY_TYPES and ie_key == _YOUTUBE_TAB_IE_KEY:
                return

            entry_id = str(node.get("id") or "").strip()
            if not entry_id:
                return

            item_key = generate_item_key(HarvestSourceType.YTDLP_URL, entry_id)
            if item_key in seen_keys:
                return
            seen_keys.add(item_key)
            leaf_entries.append(node)

        _walk(info, 0)
        return leaf_entries

    def _download_task_items(
        self,
        task: HarvestTask,
        items: list[dict[str, Any]],
        staging_dir: Path,
        settings: Any,
        resilience: DownloadResilienceConfig,
        crawler: WebDirectoryCrawler,
        backoff_delay: float,
        cancel_event: threading.Event,
        callbacks: HarvesterCallbacks,
        already_fingerprinted_count: int = 0,
    ) -> _DownloadPassResult:
        """Download pending tracks via primary pass and automatic sequential deferred retry pass."""
        ytdlp = self._ytdlp_factory(
            settings.cookies_browser, resilience, callbacks.on_log
        )
        total_items = len(items)
        task_total_items = already_fingerprinted_count + total_items
        max_workers = max(1, getattr(settings, "max_concurrent_downloads", 1))

        state_lock = threading.Lock()
        succeeded_count = [0]
        current_backoff = [min(_RATE_LIMIT_MAX_BACKOFF_SECONDS, backoff_delay)]
        downloaded_item_dirs: dict[Path, str] = {}
        downloaded_paths_to_key: dict[Path, str] = {}
        failed_items: dict[str, str] = {}
        deferred_items: list[dict[str, Any]] = []

        def _commit_progress_locked() -> tuple[int, int, int]:
            """Persist cumulative task progress while holding state_lock."""
            cumulative_completed = already_fingerprinted_count + succeeded_count[0]
            current_failed = len(failed_items)
            processed = succeeded_count[0] + current_failed
            if task.id is not None:
                self._harvest_repo.update_task_progress(
                    task.id,
                    completed_items=cumulative_completed,
                    skipped_items=0,
                    failed_items=current_failed,
                )
            return processed, cumulative_completed, current_failed

        def _download_single_item(
            idx: int,
            item: dict[str, Any],
            active_ytdlp: YtDlpAdapter,
            active_crawler: WebDirectoryCrawler,
            active_resilience: DownloadResilienceConfig,
            allow_defer: bool,
        ) -> bool:
            item_key = str(item["item_key"])
            item_title = str(item.get("title") or f"Track {idx}")
            item_url = str(item.get("url") or "")
            item_dir = self._item_staging_dir(staging_dir, item_key)
            item_dir.mkdir(parents=True, exist_ok=True)

            # Reuse intact staged or already-split audio files on resume after STOPPED
            existing_audio = self._list_intact_audio_files(item_dir)
            if existing_audio:
                with state_lock:
                    downloaded_item_dirs[item_dir.resolve()] = item_key
                    for audio_p in existing_audio:
                        downloaded_paths_to_key[audio_p.resolve()] = item_key
                    succeeded_count[0] += 1
                    done, cum_done, curr_failed = _commit_progress_locked()
                if callbacks.on_progress:
                    callbacks.on_progress(done, total_items, f"Resumed: {item_title}")
                if callbacks.on_task_progress and task.id is not None:
                    callbacks.on_task_progress(
                        task.id, cum_done, task_total_items, curr_failed
                    )
                return True

            rate_limit_cycles = 0
            forbidden_attempts = 0

            while not cancel_event.is_set():
                self.wait_if_paused(cancel_event)
                if cancel_event.is_set():
                    return False

                # Wait on global backoff cooldown if another worker triggered 429 backoff
                with self._backoff_lock:
                    target_time = self._backoff_until
                now = time.monotonic()
                if now < target_time:
                    if self._cooperative_sleep(target_time - now, cancel_event):
                        return False

                is_direct_web = (
                    task.source_type == HarvestSourceType.WEB_DIRECTORY
                    or item_url.lower().endswith(SUPPORTED_AUDIO_EXTENSIONS)
                )
                if not is_direct_web and active_resilience.request_delay_seconds > 0.0:
                    if self._cooperative_sleep(
                        active_resilience.request_delay_seconds, cancel_event
                    ):
                        return False

                try:
                    if is_direct_web:
                        target_file = item_dir / (
                            os.path.basename(item_url) or f"track_{idx}.mp3"
                        )
                        saved_path = active_crawler.download_file(
                            url=item_url,
                            target_path=target_file,
                            cancel_event=cancel_event,
                        )
                    else:
                        saved_path = active_ytdlp.download_track(
                            url=item_url,
                            output_dir=item_dir,
                            cancel_event=cancel_event,
                        )

                    self._harvest_repo.mark_items_downloaded(
                        {item_key: str(saved_path)}
                    )
                    with state_lock:
                        downloaded_item_dirs[item_dir.resolve()] = item_key
                        downloaded_paths_to_key[saved_path.resolve()] = item_key
                        succeeded_count[0] += 1
                        done, cum_done, curr_failed = _commit_progress_locked()
                    if callbacks.on_progress:
                        callbacks.on_progress(
                            done, total_items, f"Downloaded: {item_title}"
                        )
                    if callbacks.on_task_progress and task.id is not None:
                        callbacks.on_task_progress(
                            task.id, cum_done, task_total_items, curr_failed
                        )
                    return True

                except (YtDlpCancelledError, WebCrawlerCancelledError):
                    return False
                except Exception as exc:
                    if cancel_event.is_set():
                        return False

                    category = classify_download_error(exc)
                    err_text = str(exc)[:_ERROR_MESSAGE_MAX_CHARS]

                    if category == DownloadErrorCategory.RATE_LIMIT:
                        if rate_limit_cycles >= _RATE_LIMIT_MAX_CYCLES:
                            with state_lock:
                                failed_items[item_key] = err_text
                                _done, cum_done, curr_failed = _commit_progress_locked()
                            if callbacks.on_task_progress and task.id is not None:
                                callbacks.on_task_progress(
                                    task.id, cum_done, task_total_items, curr_failed
                                )
                            if callbacks.on_log:
                                callbacks.on_log(
                                    f"  ! Rate-limit retries exhausted for '{item_title}': {exc}"
                                )
                            return False

                        rate_limit_cycles += 1
                        retry_after_secs: float | None = None
                        if (
                            isinstance(exc, httpx.HTTPStatusError)
                            and exc.response is not None
                        ):
                            retry_after_secs = _parse_retry_after(
                                exc.response.headers.get("retry-after")
                            )

                        with self._backoff_lock:
                            delay = (
                                retry_after_secs
                                if retry_after_secs is not None
                                else min(
                                    _RATE_LIMIT_MAX_BACKOFF_SECONDS, current_backoff[0]
                                )
                            )
                            now_mono = time.monotonic()
                            self._backoff_until = max(
                                self._backoff_until, now_mono + delay
                            )
                            current_backoff[0] = min(
                                _RATE_LIMIT_MAX_BACKOFF_SECONDS,
                                delay * BACKOFF_MULTIPLIER,
                            )

                        if callbacks.on_backoff:
                            callbacks.on_backoff(delay, f"Rate limited: {exc}")
                        if callbacks.on_retry_banner:
                            callbacks.on_retry_banner(
                                f"Rate limit detected — pausing {delay:.0f}s...", True
                            )
                        if callbacks.on_log:
                            callbacks.on_log(
                                f"[!] Rate limit detected ({exc}). Backing off for {delay:.1f}s "
                                f"(cycle {rate_limit_cycles}/{_RATE_LIMIT_MAX_CYCLES})..."
                            )

                        cancelled = self._cooperative_sleep(delay, cancel_event)
                        if callbacks.on_retry_banner:
                            callbacks.on_retry_banner("", False)
                        if cancelled:
                            return False
                        continue

                    if category == DownloadErrorCategory.FORBIDDEN:
                        forbidden_attempts += 1
                        if forbidden_attempts < _FORBIDDEN_MAX_ATTEMPTS:
                            if callbacks.on_log:
                                callbacks.on_log(
                                    f"  ! HTTP 403 on '{item_title}', retrying track "
                                    f"({forbidden_attempts}/{_FORBIDDEN_MAX_ATTEMPTS})..."
                                )
                            if self._cooperative_sleep(
                                _FORBIDDEN_RETRY_DELAY_SECONDS, cancel_event
                            ):
                                return False
                            continue
                        with state_lock:
                            failed_items[item_key] = err_text
                            _done, cum_done, curr_failed = _commit_progress_locked()
                        if callbacks.on_task_progress and task.id is not None:
                            callbacks.on_task_progress(
                                task.id, cum_done, task_total_items, curr_failed
                            )
                        if callbacks.on_log:
                            callbacks.on_log(
                                f"  ! Failed downloading '{item_title}' (403): {exc}"
                            )
                        return False

                    if category == DownloadErrorCategory.TRANSIENT_NETWORK and allow_defer:
                        with state_lock:
                            deferred_items.append(item)
                        if callbacks.on_log:
                            callbacks.on_log(
                                f"  ! Transient network error on '{item_title}'; deferring for retry pass: {exc}"
                            )
                        return False

                    logger.warning("Download error on track %s: %s", item_title, exc)
                    if callbacks.on_log:
                        callbacks.on_log(
                            f"  ! Failed downloading '{item_title}': {exc}"
                        )
                    with state_lock:
                        failed_items[item_key] = err_text
                        _done, cum_done, curr_failed = _commit_progress_locked()
                    if callbacks.on_task_progress and task.id is not None:
                        callbacks.on_task_progress(
                            task.id, cum_done, task_total_items, curr_failed
                        )
                    return False

            return False

        # Primary download pass
        if max_workers <= 1 or total_items <= 1:
            for idx, item in enumerate(items, start=1):
                self.wait_if_paused(cancel_event)
                if cancel_event.is_set():
                    return _DownloadPassResult(
                        completed=False,
                        backoff_delay=current_backoff[0],
                        downloaded_item_dirs=downloaded_item_dirs,
                        downloaded_paths_to_key=downloaded_paths_to_key,
                        failed_items=failed_items,
                    )
                _download_single_item(idx, item, ytdlp, crawler, resilience, True)
        else:
            pool = ThreadPoolExecutor(max_workers=max_workers)
            cancelled_pool = False
            try:
                futures = {
                    pool.submit(
                        _download_single_item,
                        idx,
                        item,
                        ytdlp,
                        crawler,
                        resilience,
                        True,
                    ): item
                    for idx, item in enumerate(items, start=1)
                }
                for fut in as_completed(futures):
                    if cancel_event.is_set():
                        cancelled_pool = True
                        break
                    try:
                        fut.result()
                    except Exception as err:
                        logger.warning(
                            "Worker thread exception during download: %s", err
                        )
            finally:
                if cancelled_pool or cancel_event.is_set():
                    pool.shutdown(wait=False, cancel_futures=True)
                else:
                    pool.shutdown(wait=True)

        if cancel_event.is_set():
            return _DownloadPassResult(
                completed=False,
                backoff_delay=current_backoff[0],
                downloaded_item_dirs=downloaded_item_dirs,
                downloaded_paths_to_key=downloaded_paths_to_key,
                failed_items=failed_items,
            )

        # Automatic sequential deferred retry pass for transient network failures
        if deferred_items and not cancel_event.is_set():
            expanded_timeout = min(
                _DEFERRED_TIMEOUT_CAP_SECONDS,
                resilience.socket_timeout_seconds * _DEFERRED_TIMEOUT_MULTIPLIER,
            )
            deferred_resilience = DownloadResilienceConfig(
                socket_timeout_seconds=expanded_timeout,
                max_retries=resilience.max_retries,
                force_ipv4=resilience.force_ipv4,
                request_delay_seconds=resilience.request_delay_seconds,
            )
            deferred_ytdlp = self._ytdlp_factory(
                settings.cookies_browser, deferred_resilience, callbacks.on_log
            )
            deferred_crawler = (
                self._injected_crawler
                if self._injected_crawler is not None
                else self._crawler_factory(deferred_resilience)
            )
            banner_msg = (
                f"Retrying {len(deferred_items)} timed-out track(s) "
                f"(timeout {expanded_timeout}s)..."
            )
            if callbacks.on_retry_banner:
                callbacks.on_retry_banner(banner_msg, True)
            if callbacks.on_log:
                callbacks.on_log(f"[*] {banner_msg}")

            try:
                for idx, item in enumerate(deferred_items, start=1):
                    self.wait_if_paused(cancel_event)
                    if cancel_event.is_set():
                        return _DownloadPassResult(
                            completed=False,
                            backoff_delay=current_backoff[0],
                            downloaded_item_dirs=downloaded_item_dirs,
                            downloaded_paths_to_key=downloaded_paths_to_key,
                            failed_items=failed_items,
                        )
                    _download_single_item(
                        idx,
                        item,
                        deferred_ytdlp,
                        deferred_crawler,
                        deferred_resilience,
                        False,
                    )
            finally:
                if callbacks.on_retry_banner:
                    callbacks.on_retry_banner("", False)
                if self._injected_crawler is None:
                    try:
                        deferred_crawler.close()
                    except Exception as exc:
                        logger.debug("Error closing deferred crawler: %s", exc)

        return _DownloadPassResult(
            completed=not cancel_event.is_set(),
            backoff_delay=current_backoff[0],
            downloaded_item_dirs=downloaded_item_dirs,
            downloaded_paths_to_key=downloaded_paths_to_key,
            failed_items=failed_items,
        )

    @staticmethod
    def _build_piece_attribution_map(
        source_map: dict[Path, tuple[Path, ...]],
        resulting_files: Sequence[Path],
        downloaded_item_dirs: dict[Path, str],
        downloaded_paths_to_key: dict[Path, str],
    ) -> dict[Path, str]:
        """Map every resulting audio file (original or split piece) back to its item_key."""
        piece_to_key: dict[Path, str] = {}
        for orig_path, pieces in source_map.items():
            resolved_orig = orig_path.resolve()
            item_key = downloaded_paths_to_key.get(
                resolved_orig
            ) or downloaded_item_dirs.get(resolved_orig.parent)
            if item_key is not None:
                for piece in pieces:
                    piece_to_key[piece.resolve()] = item_key

        for res_path in resulting_files:
            resolved = res_path.resolve()
            if resolved not in piece_to_key:
                item_key = downloaded_paths_to_key.get(
                    resolved
                ) or downloaded_item_dirs.get(resolved.parent)
                if item_key is not None:
                    piece_to_key[resolved] = item_key

        return piece_to_key

    @staticmethod
    def _resolve_item_key_for_path(
        file_path: Path,
        piece_to_item_key: dict[Path, str],
        downloaded_item_dirs: dict[Path, str],
    ) -> str | None:
        """Resolve an audio file path to its owning harvest item_key."""
        resolved = file_path.resolve()
        return piece_to_item_key.get(resolved) or downloaded_item_dirs.get(
            resolved.parent
        )

    def _handle_skipped_task(
        self,
        task: HarvestTask,
        staging_dir: Path,
        cb: HarvesterCallbacks,
    ) -> None:
        """Mark task skipped, clean up its staging files, and notify listeners."""
        assert task.id is not None
        shutil.rmtree(staging_dir, ignore_errors=True)
        self._harvest_repo.update_task_status(task.id, HarvestTaskStatus.SKIPPED)
        if cb.on_task_updated:
            cb.on_task_updated(task.id)
        if cb.on_log:
            cb.on_log(f"[*] Skipped link {task.prefix_label}.")

    def _handle_stopped_task(
        self,
        task_id: int,
        completed_items: int,
        failed_items: int,
        cb: HarvesterCallbacks,
    ) -> None:
        """Persist STOPPED status and current counts while preserving staging for resume."""
        self._harvest_repo.update_task_status(task_id, HarvestTaskStatus.STOPPED)
        self._harvest_repo.update_task_progress(
            task_id,
            completed_items=completed_items,
            skipped_items=0,
            failed_items=failed_items,
        )
        if cb.on_task_updated:
            cb.on_task_updated(task_id)

    @staticmethod
    def _derive_initial_prefix(url: str) -> str:
        """Derive clean, alphanumeric archive prefix from URL or channel handle."""
        from urllib.parse import urlsplit

        if "/@" in url:
            handle = url.split("/@")[1].split("/")[0].split("?")[0]
            return f"@{slugify_title(handle)}"

        parts = urlsplit(url)
        host = parts.netloc.replace("www.", "")
        path_slug = slugify_title(parts.path.strip("/").replace("/", "_"))
        combined = f"{host}_{path_slug}".strip("_")
        return slugify_title(combined, max_length=40)

    @staticmethod
    def _retain_downloaded_audio(
        staging_dir: Path,
        dest_dir: Path,
        cb: HarvesterCallbacks,
    ) -> None:
        """Preserve downloaded audio files via zero-copy hardlinks before splitting."""
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.warning("Could not create retention folder %s: %s", dest_dir, exc)
            return

        retained = 0
        for root_str, _dirnames, filenames in os.walk(staging_dir, followlinks=False):
            root_path = Path(root_str)
            for fname in filenames:
                f = root_path / fname
                if not f.is_file() or f.suffix.lower() not in SUPPORTED_AUDIO_EXTENSIONS:
                    continue

                target_file = dest_dir / f.name
                if (
                    target_file.exists()
                    and target_file.stat().st_size == f.stat().st_size
                ):
                    continue

                try:
                    os.link(f, target_file)
                    retained += 1
                except OSError:
                    try:
                        shutil.copy2(f, target_file)
                        retained += 1
                    except Exception as copy_err:
                        logger.warning(
                            "Failed retaining audio file %s: %s", f.name, copy_err
                        )

        if retained > 0 and cb.on_log:
            cb.on_log(
                f"[*] Retained {retained} whole audio track(s) in: {dest_dir}"
            )
