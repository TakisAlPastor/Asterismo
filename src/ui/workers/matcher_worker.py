"""Background worker executing identification scans across local and cloud recognition engines."""
from __future__ import annotations

import asyncio
from dataclasses import replace
import inspect
import logging
from pathlib import Path
import threading
from typing import Sequence
from PySide6.QtCore import QObject, Signal, Slot

from src.core.config.constants import (
    ENGINE_NAME_AUDFPRINT,
    RAW_AUDIO_VARIATION_LABEL,
)
from src.core.config.models import (
    MatchOptions,
    ScanCandidateRecord,
    ScanMatchRecord,
    ScanPhase,
    ScanProgressUpdate,
)
from src.core.matcher.adapters.base import (
    RecognitionEngineCancelledError,
    RecognitionEngineError,
)
from src.core.matcher.local_matcher import (
    LocalMatcherCancelledError,
    LocalMatcherError,
    LocalMatcherService,
)
from src.core.matcher.multi_matcher import (
    MultiEngineCandidateResult,
    MultiEngineMatcherService,
)
from src.core.notifications import DiscordWebhookService, redact_webhook_url
from src.core.process.env_utils import extract_crossplatform_filename
from src.ui import strings as ui_strings

logger = logging.getLogger(__name__)

_PATH_LIKE_DETAIL_PHASES = frozenset(
    {
        ScanPhase.EXTRACTING,
        ScanPhase.MATCHING_DB,
        ScanPhase.LONG_MATCHING_DB,
    }
)


def format_scan_progress_status(update: ScanProgressUpdate) -> tuple[str, str]:
    """Format a structured ScanProgressUpdate into localized (status_text, metric_text)."""
    raw_detail = update.detail_label.strip()
    if raw_detail and update.phase in _PATH_LIKE_DETAIL_PHASES:
        detail = extract_crossplatform_filename(raw_detail)
    else:
        detail = raw_detail

    raw_candidate = update.candidate_name.strip()
    candidate = extract_crossplatform_filename(raw_candidate) if raw_candidate else ""

    if update.phase == ScanPhase.EXTRACTING:
        status_text = (
            ui_strings.SCANNER_PHASE_EXTRACTING_FMT.format(detail=detail)
            if detail
            else ui_strings.SCANNER_PHASE_EXTRACTING
        )
    elif update.phase == ScanPhase.MATCHING_DB:
        status_text = (
            ui_strings.SCANNER_PHASE_MATCHING_DB_FMT.format(detail=detail)
            if detail
            else ui_strings.SCANNER_PHASE_MATCHING_DB
        )
    elif update.phase == ScanPhase.CLOUD_QUERY:
        if detail and candidate:
            status_text = ui_strings.SCANNER_PHASE_CLOUD_QUERY_CANDIDATE_FMT.format(
                detail=detail, candidate=candidate
            )
        elif detail:
            status_text = ui_strings.SCANNER_PHASE_CLOUD_QUERY_FMT.format(detail=detail)
        else:
            status_text = ui_strings.SCANNER_PHASE_CLOUD_QUERY
    elif update.phase == ScanPhase.SYNTHESIZING:
        if candidate and detail:
            status_text = ui_strings.SCANNER_PHASE_SYNTHESIZING_CANDIDATE_FMT.format(
                candidate=candidate, detail=detail
            )
        elif detail:
            status_text = ui_strings.SCANNER_PHASE_SYNTHESIZING_FMT.format(detail=detail)
        else:
            status_text = ui_strings.SCANNER_PHASE_SYNTHESIZING
    elif update.phase == ScanPhase.LONG_MATCHING_DB:
        status_text = (
            ui_strings.SCANNER_PHASE_LONG_MATCHING_DB_FMT.format(detail=detail)
            if detail
            else ui_strings.SCANNER_PHASE_LONG_MATCHING_DB
        )
    else:
        if detail and candidate:
            status_text = ui_strings.SCANNER_PHASE_LONG_CLOUD_QUERY_CANDIDATE_FMT.format(
                detail=detail, candidate=candidate
            )
        elif detail:
            status_text = ui_strings.SCANNER_PHASE_LONG_CLOUD_QUERY_FMT.format(
                detail=detail
            )
        else:
            status_text = ui_strings.SCANNER_PHASE_LONG_CLOUD_QUERY

    pct = update.percent
    if update.phase_total > 0:
        if update.phase in (ScanPhase.MATCHING_DB, ScanPhase.LONG_MATCHING_DB):
            metric_text = ui_strings.SCANNER_PROGRESS_DB_METRIC_FMT.format(
                current=update.phase_current,
                total=update.phase_total,
                percent=pct,
            )
        elif update.phase == ScanPhase.SYNTHESIZING:
            metric_text = ui_strings.SCANNER_PROGRESS_VAR_METRIC_FMT.format(
                current=update.phase_current,
                total=update.phase_total,
                percent=pct,
            )
        else:
            metric_text = ui_strings.SCANNER_PROGRESS_COUNTER_METRIC_FMT.format(
                current=update.phase_current,
                total=update.phase_total,
                percent=pct,
            )
    else:
        metric_text = ui_strings.SCANNER_PROGRESS_PCT_FMT.format(percent=pct)

    return status_text, metric_text


class MatcherWorker(QObject):
    """Thread-safe background worker orchestrating batch multi-engine identification scans."""

    progress_updated = Signal(int, int, str)  # current, total, candidate_name
    step_progress = Signal(object)  # ScanProgressUpdate
    variation_progress = Signal(str, str)  # candidate_name, variation_label
    # MultiEngineCandidateResult or LocalMatchResult
    candidate_completed = Signal(object)
    match_detected = Signal(object)  # ScanMatchRecord
    scan_completed = Signal(list)  # list[MultiEngineCandidateResult]
    status_changed = Signal(str)
    log_emitted = Signal(str)
    error_occurred = Signal(str)
    finished = Signal()

    def __init__(
        self,
        matcher_service: MultiEngineMatcherService | LocalMatcherService,
        candidates: Sequence[ScanCandidateRecord],
        target_databases: Sequence[Path] = (),
        options: MatchOptions | None = None,
        webhook_service: DiscordWebhookService | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = matcher_service
        self._candidates = tuple(candidates)
        self._target_databases = tuple(target_databases)
        self._webhook_service = webhook_service

        # Merge target databases if provided
        if options is not None:
            if self._target_databases and not options.target_databases:
                self._options = replace(
                    options, target_databases=self._target_databases)
            else:
                self._options = options
        else:
            self._options = MatchOptions(
                target_databases=self._target_databases)

        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        """Signal worker to abort scan execution gracefully."""
        self._cancel_event.set()

    @Slot()
    def run(self) -> None:
        """Execute identification matching on dedicated background thread."""
        total = len(self._candidates)
        engines_str = ", ".join(self._options.enabled_engines)
        self.status_changed.emit(
            ui_strings.SCANNER_STATUS_STARTING_FMT.format(total=total)
        )
        self.log_emitted.emit(
            f"Beginning multi-engine scan for {total} tracks with engines: [{engines_str}]."
        )

        all_results: list[object] = []

        try:
            if isinstance(self._service, MultiEngineMatcherService):
                asyncio.run(self._run_multi_engine_scan(all_results, total))
            else:
                self._run_legacy_local_scan(all_results, total)

            self.status_changed.emit(ui_strings.SCANNER_STATUS_COMPLETED)
            self.scan_completed.emit(all_results)
            self.log_emitted.emit(
                f"[OK] Scan completed. Processed {total} candidates."
            )
        except (RecognitionEngineCancelledError, LocalMatcherCancelledError):
            self.status_changed.emit(ui_strings.SCANNER_STATUS_CANCELLED)
            self.log_emitted.emit("[!] Identification scan cancelled by user.")
        except (RecognitionEngineError, LocalMatcherError, Exception) as exc:
            logger.exception("MatcherWorker error: %s", exc)
            self.error_occurred.emit(str(exc))
            self.log_emitted.emit(f"[X] Scan Error: {exc}")
        finally:
            self.finished.emit()

    async def _dispatch_scan_summary(
        self,
        candidate_name: str,
        matches: Sequence[ScanMatchRecord],
        engines_queried: Sequence[str] = (),
        elapsed_seconds: float | None = None,
    ) -> bool:
        """Dispatch a consolidated per-candidate scan summary to Discord and log status."""
        if not matches or not self._webhook_service or not self._webhook_service.is_configured:
            return False

        display_name = extract_crossplatform_filename(candidate_name)
        try:
            sent = await self._webhook_service.send_scan_summary(
                candidate_name=candidate_name,
                matches=matches,
                engines_queried=engines_queried,
                elapsed_seconds=elapsed_seconds,
            )
            if sent:
                self.log_emitted.emit(
                    f"[+] Discord summary dispatched: '{display_name}' ({len(matches)} matches)."
                )
            else:
                self.log_emitted.emit(
                    f"[!] Discord summary failed to deliver for '{display_name}'."
                )
            return bool(sent)
        except Exception as exc:
            safe_error = redact_webhook_url(
                str(exc),
                getattr(self._webhook_service, "webhook_url", ""),
            )
            logger.warning(
                "Unexpected error dispatching Discord summary: %s", safe_error
            )
            self.log_emitted.emit(
                f"[!] Discord summary error for '{display_name}': {safe_error}"
            )
            return False

    def _emit_step_progress(self, update: ScanProgressUpdate) -> None:
        """Forward a structured core ScanProgressUpdate onto Qt signals."""
        status_text, _metric_text = format_scan_progress_status(update)
        raw_label = update.candidate_name or update.detail_label
        label = extract_crossplatform_filename(raw_label) if raw_label else ""
        self.step_progress.emit(update)
        self.progress_updated.emit(update.completed_steps, update.total_steps, label)
        self.status_changed.emit(status_text)

    async def _run_multi_engine_scan(self, all_results: list[object], total: int) -> None:
        """Execute asynchronous multi-engine identification scan."""
        # Retain task references so asyncio.run() teardown does not cancel in-flight webhook posts.
        webhook_tasks: list[asyncio.Task[bool]] = []
        try:
            if total == 0:
                return

            if self._cancel_event.is_set():
                raise RecognitionEngineCancelledError("Scan cancelled by user.")

            def _emit_engine_matches(
                candidate_name: str,
                engine_name: str,
                hits: Sequence[ScanMatchRecord],
                variation_label: str,
            ) -> None:
                for m in hits:
                    self.match_detected.emit(m)
                    track_display = extract_crossplatform_filename(m.matched_track)
                    if m.engine == "audfprint":
                        info_text = f"{m.aligned_hashes} hashes in {m.matched_database}"
                    else:
                        conf_pct = int(round(m.confidence * 100))
                        info_text = f"{conf_pct}% confidence via {m.matched_database}"
                    self.log_emitted.emit(
                        f"[MATCH - {engine_name.upper()}] '{candidate_name}' -> '{track_display}' ({info_text}) [{variation_label}]"
                    )

            def _emit_engine_error(
                candidate_name: str, engine_name: str, error_msg: str
            ) -> None:
                if engine_name.lower() == "notice":
                    self.log_emitted.emit(f"[!] {error_msg}")
                else:
                    self.log_emitted.emit(
                        f"[ERROR - {engine_name.upper()}] '{candidate_name}': {error_msg}"
                    )

            if total == 1:
                candidate = self._candidates[0]
                self.status_changed.emit(
                    ui_strings.SCANNER_STATUS_SCANNING_SINGLE_FMT.format(
                        candidate=candidate.file_name
                    )
                )
                self.progress_updated.emit(0, 1, candidate.file_name)

                current_variation = RAW_AUDIO_VARIATION_LABEL
                saw_step_progress = False

                def _on_single_step_progress(update: ScanProgressUpdate) -> None:
                    nonlocal saw_step_progress
                    saw_step_progress = True
                    self._emit_step_progress(update)

                def _on_single_variation_started(var_label: str) -> None:
                    nonlocal current_variation
                    current_variation = var_label
                    self.variation_progress.emit(candidate.file_name, var_label)
                    self.status_changed.emit(
                        ui_strings.SCANNER_STATUS_VARIATION_FMT.format(
                            candidate=candidate.file_name,
                            variation=var_label,
                        )
                    )
                    self.log_emitted.emit(
                        f"[{candidate.file_name}] Synthesizing variation: {var_label}"
                    )

                res = await self._service.match_candidate(
                    candidate=candidate,
                    options=self._options,
                    cancel_token=self._cancel_event,
                    on_engine_finished=lambda eng, hits: _emit_engine_matches(
                        candidate.file_name, eng, hits, current_variation
                    ),
                    on_engine_error=lambda eng, msg: _emit_engine_error(
                        candidate.file_name, eng, msg
                    ),
                    on_variation_started=_on_single_variation_started,
                    on_step_progress=_on_single_step_progress,
                )
                all_results.append(res)
                if not saw_step_progress:
                    self.progress_updated.emit(1, 1, candidate.file_name)
                self.candidate_completed.emit(res)
                if (
                    res.matches
                    and self._webhook_service
                    and self._webhook_service.is_configured
                    and not self._cancel_event.is_set()
                ):
                    webhook_tasks.append(
                        asyncio.create_task(
                            self._dispatch_scan_summary(
                                candidate_name=candidate.file_name,
                                matches=res.matches,
                                engines_queried=res.engines_queried,
                                elapsed_seconds=res.elapsed_seconds,
                            )
                        )
                    )
                return

            # Multi-candidate batch path: route through outer-DB O(D) batch_match()
            completed_count = 0
            saw_batch_step_progress = False
            self.status_changed.emit(
                ui_strings.SCANNER_STATUS_SCANNING_BATCH_FMT.format(total=total)
            )
            self.progress_updated.emit(0, total, self._candidates[0].file_name)

            def _on_batch_step_progress(update: ScanProgressUpdate) -> None:
                nonlocal saw_batch_step_progress
                saw_batch_step_progress = True
                self._emit_step_progress(update)

            def _on_batch_variation_started(
                cand: ScanCandidateRecord, var_label: str
            ) -> None:
                self.variation_progress.emit(cand.file_name, var_label)
                self.status_changed.emit(
                    ui_strings.SCANNER_STATUS_VARIATION_FMT.format(
                        candidate=cand.file_name,
                        variation=var_label,
                    )
                )
                self.log_emitted.emit(
                    f"[{cand.file_name}] Synthesizing variation: {var_label}"
                )

            def _on_batch_engine_finished(
                cand: ScanCandidateRecord,
                engine_name: str,
                hits: Sequence[ScanMatchRecord],
                variation_label: str,
            ) -> None:
                _emit_engine_matches(cand.file_name, engine_name, hits, variation_label)

            def _on_batch_engine_error(
                cand: ScanCandidateRecord, engine_name: str, error_msg: str
            ) -> None:
                _emit_engine_error(cand.file_name, engine_name, error_msg)

            def _on_batch_candidate_completed(res: MultiEngineCandidateResult) -> None:
                nonlocal completed_count
                completed_count += 1
                if not saw_batch_step_progress:
                    self.progress_updated.emit(
                        completed_count, total, res.candidate_path.name
                    )
                self.candidate_completed.emit(res)
                if (
                    res.matches
                    and self._webhook_service
                    and self._webhook_service.is_configured
                    and not self._cancel_event.is_set()
                ):
                    webhook_tasks.append(
                        asyncio.create_task(
                            self._dispatch_scan_summary(
                                candidate_name=str(res.candidate_path),
                                matches=res.matches,
                                engines_queried=res.engines_queried,
                                elapsed_seconds=res.elapsed_seconds,
                            )
                        )
                    )

            batch_results = await self._service.batch_match(
                candidates=self._candidates,
                options=self._options,
                cancel_token=self._cancel_event,
                on_engine_finished=_on_batch_engine_finished,
                on_engine_error=_on_batch_engine_error,
                on_variation_started=_on_batch_variation_started,
                on_candidate_completed=_on_batch_candidate_completed,
                on_step_progress=_on_batch_step_progress,
            )
            all_results.extend(batch_results)
        finally:
            if webhook_tasks:
                await asyncio.gather(*webhook_tasks, return_exceptions=True)

            if hasattr(self._service, "aclose"):
                try:
                    close_res = self._service.aclose()
                    if inspect.isawaitable(close_res):
                        await close_res
                except Exception as exc:
                    logger.warning("Error during service teardown: %s", exc)

    def _run_legacy_local_scan(self, all_results: list[object], total: int) -> None:
        """Fallback for purely synchronous LocalMatcherService execution."""
        if total == 0:
            return

        if self._cancel_event.is_set():
            raise LocalMatcherCancelledError("Scan cancelled by user.")

        saw_local_step_progress = False

        def _on_local_step_progress(update: ScanProgressUpdate) -> None:
            nonlocal saw_local_step_progress
            saw_local_step_progress = True
            self._emit_step_progress(update)

        def _emit_local_result(
            current: int,
            candidate: ScanCandidateRecord,
            result: object,
        ) -> None:
            if not saw_local_step_progress:
                self.progress_updated.emit(current, total, candidate.file_name)
            self.candidate_completed.emit(result)
            matches = getattr(result, "matches", ())
            for m in matches:
                self.match_detected.emit(m)
                track_display = extract_crossplatform_filename(m.matched_track)
                self.log_emitted.emit(
                    f"[MATCH] '{candidate.file_name}' -> '{track_display}' "
                    f"({m.aligned_hashes} hashes in {m.matched_database})"
                )
            if (
                matches
                and self._webhook_service
                and self._webhook_service.is_configured
                and not self._cancel_event.is_set()
            ):
                asyncio.run(
                    self._dispatch_scan_summary(
                        candidate_name=candidate.file_name,
                        matches=matches,
                        engines_queried=(ENGINE_NAME_AUDFPRINT,),
                        elapsed_seconds=getattr(result, "elapsed_seconds", None),
                    )
                )

        if total == 1:
            candidate = self._candidates[0]
            self.status_changed.emit(
                ui_strings.SCANNER_STATUS_SCANNING_SINGLE_FMT.format(
                    candidate=candidate.file_name
                )
            )
            self.progress_updated.emit(0, 1, candidate.file_name)

            result = self._service.match_single_candidate(
                candidate=candidate,
                target_databases=self._target_databases,
                options=self._options,
                cancel_event=self._cancel_event,
                on_progress=_on_local_step_progress,
            )
            all_results.append(result)
            _emit_local_result(1, candidate, result)
            return

        # Multi-candidate legacy local path: route through outer-DB O(D) batch_match()
        self.status_changed.emit(
            ui_strings.SCANNER_STATUS_SCANNING_BATCH_FMT.format(total=total)
        )
        self.progress_updated.emit(0, total, self._candidates[0].file_name)

        batch_results = self._service.batch_match(
            candidates=self._candidates,
            target_databases=self._target_databases,
            options=self._options,
            cancel_event=self._cancel_event,
            progress_callback=lambda cur, _tot, cand, res: _emit_local_result(
                cur, cand, res
            ),
            on_step_progress=_on_local_step_progress,
        )
        all_results.extend(batch_results)


# Alias for backward compatibility
LocalMatcherWorker = MatcherWorker
