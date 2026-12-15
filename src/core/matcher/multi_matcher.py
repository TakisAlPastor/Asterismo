"""Multi-engine identification orchestrator coordinating local and cloud recognition pipelines."""
from __future__ import annotations

from dataclasses import dataclass
import inspect
import json
import logging
from pathlib import Path
import threading
import time
from typing import Callable, Sequence

from src.core.config.constants import (
    ENGINE_NAME_ACOUSTID,
    ENGINE_NAME_AUDIOTAG,
    ENGINE_NAME_AUDFPRINT,
    ENGINE_NAME_SHAZAM,
    MATCH_METADATA_VARIATION_KEY,
    RAW_AUDIO_VARIATION_LABEL,
)
from src.core.config.models import (
    ConfigurationError,
    MatchOptions,
    ScanCandidateRecord,
    ScanMatchRecord,
    ScanMode,
)
from src.core.database.candidate_repository import CandidateRepository
from src.core.matcher.adapters.base import (
    CloudMatchResult,
    RecognitionEngine,
    RecognitionEngineCancelledError,
    RecognitionEngineError,
    RecognitionQuotaExhaustedError,
)
from src.core.matcher.local_matcher import (
    BatchQueryItem,
    LocalMatcherCancelledError,
    LocalMatcherService,
)
from src.core.process.binary_locator import BinaryLocator
from src.core.process.runner import SilentProcessRunner
from src.core.synthesizer import (
    VariationSynthesizerCancelledError,
    VariationSynthesizerService,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class MultiEngineCandidateResult:
    """Aggregated scan result across all executed local and cloud engines for a candidate."""

    candidate_path: Path
    candidate_id: int | None
    matches: tuple[ScanMatchRecord, ...]
    engines_queried: tuple[str, ...]
    elapsed_seconds: float
    early_stopped: bool = False

    def __post_init__(self) -> None:
        """Validate result parameters."""
        if not str(self.candidate_path).strip() or not self.candidate_path.name:
            raise ConfigurationError("candidate_path cannot be empty")
        if self.elapsed_seconds < 0:
            raise ConfigurationError(
                f"elapsed_seconds must be >= 0, got {self.elapsed_seconds}"
            )


class MultiEngineMatcherService:
    """Orchestrates identification scans across local and cloud recognition adapters in sequential cascade."""

    def __init__(
        self,
        candidate_repo: CandidateRepository,
        local_matcher: LocalMatcherService | None = None,
        cloud_adapters: Sequence[RecognitionEngine] = (),
        synthesizer: VariationSynthesizerService | None = None,
        runner: SilentProcessRunner | None = None,
        locator: BinaryLocator | None = None,
    ) -> None:
        self._repo = candidate_repo
        self._local_matcher = local_matcher
        self._cloud_adapters = tuple(cloud_adapters)
        if synthesizer is not None:
            self._synthesizer = synthesizer
        else:
            resolved_runner = runner
            if resolved_runner is None and local_matcher is not None:
                cand_runner = getattr(local_matcher, "runner", None)
                if isinstance(cand_runner, SilentProcessRunner):
                    resolved_runner = cand_runner

            resolved_locator = locator
            if resolved_locator is None and local_matcher is not None:
                cand_locator = getattr(local_matcher, "locator", None)
                if isinstance(cand_locator, BinaryLocator):
                    resolved_locator = cand_locator

            self._synthesizer = VariationSynthesizerService(
                runner=resolved_runner,
                locator=resolved_locator,
            )

    @property
    def local_matcher(self) -> LocalMatcherService | None:
        """Return the configured local audfprint matcher service, if any."""
        return self._local_matcher

    @property
    def cloud_adapters(self) -> tuple[RecognitionEngine, ...]:
        """Return sequence of registered cloud recognition adapters."""
        return self._cloud_adapters

    @property
    def synthesizer(self) -> VariationSynthesizerService:
        """Return the configured variation synthesizer service."""
        return self._synthesizer

    def _build_details_with_variation(
        self, details_json: str, variation_label: str
    ) -> str:
        """Merge variation provenance metadata into a match's JSON payload for non-raw scans."""
        details_dict: dict[str, object] = {}
        if details_json:
            try:
                parsed = json.loads(details_json)
                if isinstance(parsed, dict):
                    details_dict = parsed
                else:
                    details_dict = {"raw": parsed}
            except (ValueError, TypeError):
                details_dict = {"raw": details_json}

        if variation_label != RAW_AUDIO_VARIATION_LABEL:
            details_dict[MATCH_METADATA_VARIATION_KEY] = variation_label
        return json.dumps(details_dict)

    def _persist_target_hits(
        self,
        candidate: ScanCandidateRecord,
        hits: Sequence[ScanMatchRecord | CloudMatchResult],
        variation_label: str,
    ) -> list[ScanMatchRecord]:
        """Persist local or cloud hits uniformly under MultiEngineMatcherService ownership."""
        persisted_hits: list[ScanMatchRecord] = []
        for hit in hits:
            details_str = self._build_details_with_variation(
                hit.details_json, variation_label
            )
            if candidate.id is not None:
                saved_match = self._repo.add_match(
                    candidate_id=candidate.id,
                    matched_track=hit.matched_track,
                    matched_database=hit.matched_database,
                    engine=hit.engine,
                    aligned_hashes=hit.aligned_hashes,
                    raw_hashes=hit.raw_hashes,
                    offset_seconds=hit.offset_seconds,
                    confidence=hit.confidence,
                    details_json=details_str,
                )
                persisted_hits.append(saved_match)
            else:
                persisted_hits.append(
                    ScanMatchRecord(
                        candidate_id=1,
                        matched_track=hit.matched_track,
                        matched_database=hit.matched_database,
                        engine=hit.engine,
                        aligned_hashes=hit.aligned_hashes,
                        raw_hashes=hit.raw_hashes,
                        offset_seconds=hit.offset_seconds,
                        confidence=hit.confidence,
                        details_json=details_str,
                    )
                )
        return persisted_hits

    async def _run_cloud_cascade(
        self,
        candidate: ScanCandidateRecord,
        target_path: Path,
        variation_label: str,
        options: MatchOptions,
        adapter_map: dict[str, RecognitionEngine],
        cloud_order: tuple[str, ...],
        cancel_token: threading.Event | None,
        add_engine: Callable[[str], None],
        on_engine_finished: Callable[[str, Sequence[ScanMatchRecord]], None] | None,
        on_engine_error: Callable[[str, str], None] | None,
    ) -> tuple[list[ScanMatchRecord], bool]:
        """Run sequential cloud adapters for a single candidate target audio file."""
        target_matches: list[ScanMatchRecord] = []
        target_early_stop = False

        for engine_name in cloud_order:
            if target_early_stop:
                break

            if cancel_token and cancel_token.is_set():
                raise RecognitionEngineCancelledError(
                    f"Scan cancelled before querying {engine_name}."
                )

            if engine_name not in options.enabled_engines:
                continue

            adapter = adapter_map.get(engine_name)
            if adapter is None or not adapter.is_available:
                continue

            add_engine(engine_name)
            try:
                cloud_hits = await adapter.identify(
                    target_path,
                    cancel_token=cancel_token,
                )
            except RecognitionQuotaExhaustedError as exc:
                logger.warning("Quota exhausted for %s: %s", engine_name, exc)
                cloud_hits = ()
                if on_engine_error is not None:
                    on_engine_error(engine_name, str(exc))
            except RecognitionEngineError as exc:
                logger.warning(
                    "Recognition engine %s failed for %s: %s",
                    engine_name,
                    candidate.file_name,
                    exc,
                )
                cloud_hits = ()
                if on_engine_error is not None:
                    on_engine_error(engine_name, str(exc))

            engine_matches = self._persist_target_hits(
                candidate=candidate,
                hits=cloud_hits,
                variation_label=variation_label,
            )

            target_matches.extend(engine_matches)
            if on_engine_finished is not None and engine_matches:
                on_engine_finished(engine_name, engine_matches)

            if options.stop_on_first_match and engine_matches:
                if any(m.confidence >= 0.80 for m in engine_matches):
                    target_early_stop = True
                    break

        return target_matches, target_early_stop

    async def match_candidate(
        self,
        candidate: ScanCandidateRecord,
        options: MatchOptions,
        cancel_token: threading.Event | None = None,
        on_engine_finished: Callable[[
            str, Sequence[ScanMatchRecord]], None] | None = None,
        on_engine_error: Callable[[str, str], None] | None = None,
        on_variation_started: Callable[[str], None] | None = None,
    ) -> MultiEngineCandidateResult:
        """Execute tiered identification cascade (Quick, Long, Both) for a single candidate."""
        if cancel_token and cancel_token.is_set():
            raise RecognitionEngineCancelledError(
                "Scan cancelled before candidate processing."
            )

        t0 = time.monotonic()
        all_matches: list[ScanMatchRecord] = []
        queried_engines: list[str] = []
        early_stopped = False

        def _add_engine(eng: str) -> None:
            if eng not in queried_engines:
                queried_engines.append(eng)

        # Purge existing matches for candidate before fresh scan
        if candidate.id is not None:
            self._repo.clear_matches_for_candidate(candidate.id)

        adapter_map = {
            adapter.engine_name: adapter for adapter in self._cloud_adapters
        }
        cloud_order = (
            ENGINE_NAME_SHAZAM,
            ENGINE_NAME_ACOUSTID,
            ENGINE_NAME_AUDIOTAG,
        )

        async def _scan_target(
            target_path: Path,
            variation_label: str,
            allow_cloud: bool,
        ) -> tuple[list[ScanMatchRecord], bool]:
            target_matches: list[ScanMatchRecord] = []

            # 1. Local audfprint matching
            if (
                ENGINE_NAME_AUDFPRINT in options.enabled_engines
                and self._local_matcher is not None
                and options.target_databases
            ):
                if cancel_token and cancel_token.is_set():
                    raise RecognitionEngineCancelledError(
                        "Scan cancelled during local matching."
                    )

                _add_engine(ENGINE_NAME_AUDFPRINT)
                target_cand = ScanCandidateRecord(
                    file_path=target_path,
                    file_name=candidate.file_name,
                    relative_path=candidate.relative_path,
                    file_size_bytes=target_path.stat().st_size
                    if target_path.exists()
                    else candidate.file_size_bytes,
                    id=candidate.id,
                )
                try:
                    local_res = self._local_matcher.match_single_candidate(
                        candidate=target_cand,
                        target_databases=options.target_databases,
                        options=options,
                        cancel_event=cancel_token,
                        persist=False,
                    )
                except LocalMatcherCancelledError as exc:
                    raise RecognitionEngineCancelledError(str(exc)) from exc

                local_matches = self._persist_target_hits(
                    candidate=candidate,
                    hits=local_res.matches,
                    variation_label=variation_label,
                )
                target_matches.extend(local_matches)
                if on_engine_finished is not None and local_matches:
                    on_engine_finished(ENGINE_NAME_AUDFPRINT, local_matches)

                if options.stop_on_first_match and local_matches:
                    top_hit = max(
                        (m.aligned_hashes for m in local_matches), default=0
                    )
                    if top_hit >= options.early_stop_threshold:
                        return target_matches, True

            # 2. Sequential cloud cascade (if enabled and permitted for target)
            if allow_cloud:
                cloud_matches, cloud_early_stop = await self._run_cloud_cascade(
                    candidate=candidate,
                    target_path=target_path,
                    variation_label=variation_label,
                    options=options,
                    adapter_map=adapter_map,
                    cloud_order=cloud_order,
                    cancel_token=cancel_token,
                    add_engine=_add_engine,
                    on_engine_finished=on_engine_finished,
                    on_engine_error=on_engine_error,
                )
                target_matches.extend(cloud_matches)
                return target_matches, cloud_early_stop

            return target_matches, False

        # Execute according to scan mode
        scan_mode = options.scan_mode

        # Step A: Quick Scan (Raw audio)
        if scan_mode in (ScanMode.QUICK, ScanMode.BOTH):
            quick_hits, early_stopped = await _scan_target(
                candidate.file_path,
                variation_label=RAW_AUDIO_VARIATION_LABEL,
                allow_cloud=True,
            )
            all_matches.extend(quick_hits)
            if candidate.id is not None:
                self._repo.record_quick_scan(candidate.id)

        # Step B: Long Scan (Pitch/tempo permutations)
        should_run_long = scan_mode == ScanMode.LONG or (
            scan_mode == ScanMode.BOTH and not early_stopped
        )

        has_local = (
            ENGINE_NAME_AUDFPRINT in options.enabled_engines
            and self._local_matcher is not None
            and bool(options.target_databases)
        )
        has_cloud = any(
            e in options.enabled_engines
            for e in (ENGINE_NAME_SHAZAM, ENGINE_NAME_ACOUSTID, ENGINE_NAME_AUDIOTAG)
        )

        if should_run_long:
            if not has_local and (has_cloud and not options.allow_cloud_long_scan):
                if on_engine_error is not None:
                    on_engine_error(
                        "notice",
                        "Long Scan omitted: Cloud permutations permission is not enabled.",
                    )
                should_run_long = False
            elif has_local and (has_cloud and not options.allow_cloud_long_scan):
                if on_engine_error is not None:
                    on_engine_error(
                        "notice",
                        "Long Scan cloud queries omitted: Permission is not enabled.",
                    )

        if should_run_long:
            if has_local and self._local_matcher is not None:
                try:
                    pcm_variations = self._synthesizer.synthesize_variations_pcm_parallel(
                        input_path=candidate.file_path,
                        semitone_steps=options.semitone_steps,
                        speed_drift_steps=options.speed_drift_steps,
                        cancel_token=cancel_token,
                    )
                except VariationSynthesizerCancelledError as exc:
                    raise RecognitionEngineCancelledError(str(exc)) from exc

                var_query_items: list[BatchQueryItem] = []
                var_labels: list[str] = []
                for pcm_bytes, var_label in pcm_variations:
                    if cancel_token and cancel_token.is_set():
                        raise RecognitionEngineCancelledError(
                            "Scan cancelled during Long Scan."
                        )
                    if on_variation_started is not None:
                        on_variation_started(var_label)
                    var_hashes = self._local_matcher.extract_hashes_from_pcm(pcm_bytes)
                    var_query_items.append(
                        BatchQueryItem(
                            item_key=var_label,
                            candidate_key="single",
                            candidate_id=candidate.id,
                            query_hashes=var_hashes,
                        )
                    )
                    var_labels.append(var_label)

                if var_query_items:
                    _add_engine(ENGINE_NAME_AUDFPRINT)
                    try:
                        matches_by_var = self._local_matcher.match_batch_against_databases(
                            query_items=var_query_items,
                            target_databases=options.target_databases,
                            options=options,
                            cancel_event=cancel_token,
                        )
                    except LocalMatcherCancelledError as exc:
                        raise RecognitionEngineCancelledError(str(exc)) from exc

                    for var_label in var_labels:
                        raw_hits = matches_by_var.get(var_label, [])
                        if not raw_hits:
                            continue
                        persisted_hits = self._persist_target_hits(
                            candidate=candidate,
                            hits=raw_hits,
                            variation_label=var_label,
                        )
                        all_matches.extend(persisted_hits)
                        if on_engine_finished is not None:
                            on_engine_finished(ENGINE_NAME_AUDFPRINT, persisted_hits)
                        if options.stop_on_first_match:
                            top_hit = max(m.aligned_hashes for m in persisted_hits)
                            if top_hit >= options.early_stop_threshold:
                                early_stopped = True
                                break

                # Cloud Long Scan runs on 44.1 kHz WAVs only if permitted and not early-stopped locally
                if options.allow_cloud_long_scan and has_cloud and not early_stopped:
                    for var in self._synthesizer.iterate_ephemeral_variations(
                        input_path=candidate.file_path,
                        semitone_steps=options.semitone_steps,
                        speed_drift_steps=options.speed_drift_steps,
                        cancel_token=cancel_token,
                    ):
                        if cancel_token and cancel_token.is_set():
                            raise RecognitionEngineCancelledError(
                                "Scan cancelled during Long Scan."
                            )
                        cloud_hits, stop_now = await self._run_cloud_cascade(
                            candidate=candidate,
                            target_path=var.variation_path,
                            variation_label=var.label,
                            options=options,
                            adapter_map=adapter_map,
                            cloud_order=cloud_order,
                            cancel_token=cancel_token,
                            add_engine=_add_engine,
                            on_engine_finished=on_engine_finished,
                            on_engine_error=on_engine_error,
                        )
                        all_matches.extend(cloud_hits)
                        if stop_now and options.stop_on_first_match:
                            early_stopped = True
                            break
            else:
                for var in self._synthesizer.iterate_ephemeral_variations(
                    input_path=candidate.file_path,
                    semitone_steps=options.semitone_steps,
                    speed_drift_steps=options.speed_drift_steps,
                    cancel_token=cancel_token,
                ):
                    if cancel_token and cancel_token.is_set():
                        raise RecognitionEngineCancelledError(
                            "Scan cancelled during Long Scan."
                        )

                    if on_variation_started is not None:
                        on_variation_started(var.label)

                    var_hits, stop_now = await _scan_target(
                        target_path=var.variation_path,
                        variation_label=var.label,
                        allow_cloud=options.allow_cloud_long_scan,
                    )
                    all_matches.extend(var_hits)
                    if stop_now and options.stop_on_first_match:
                        early_stopped = True
                        break

            if candidate.id is not None:
                self._repo.record_long_scan(candidate.id)

        elapsed = round(time.monotonic() - t0, 3)
        return MultiEngineCandidateResult(
            candidate_path=candidate.file_path,
            candidate_id=candidate.id,
            matches=tuple(all_matches),
            engines_queried=tuple(queried_engines),
            elapsed_seconds=elapsed,
            early_stopped=early_stopped,
        )

    async def batch_match(
        self,
        candidates: Sequence[ScanCandidateRecord],
        options: MatchOptions,
        cancel_token: threading.Event | None = None,
        progress_callback: Callable[[
            int, int, ScanCandidateRecord, MultiEngineCandidateResult], None] | None = None,
        on_engine_finished: Callable[[
            ScanCandidateRecord, str, Sequence[ScanMatchRecord], str], None] | None = None,
        on_engine_error: Callable[[
            ScanCandidateRecord, str, str], None] | None = None,
        on_variation_started: Callable[[
            ScanCandidateRecord, str], None] | None = None,
        on_candidate_completed: Callable[[
            MultiEngineCandidateResult], None] | None = None,
    ) -> list[MultiEngineCandidateResult]:
        """Execute two-phase outer-DB O(D) multi-engine identification across a batch of candidates."""
        if cancel_token and cancel_token.is_set():
            raise RecognitionEngineCancelledError("Batch scan cancelled by user.")

        total = len(candidates)
        if total == 0:
            return []

        t0 = time.monotonic()
        adapter_map = {
            adapter.engine_name: adapter for adapter in self._cloud_adapters
        }
        cloud_order = (
            ENGINE_NAME_SHAZAM,
            ENGINE_NAME_ACOUSTID,
            ENGINE_NAME_AUDIOTAG,
        )
        has_local = (
            ENGINE_NAME_AUDFPRINT in options.enabled_engines
            and self._local_matcher is not None
            and bool(options.target_databases)
        )
        has_cloud = any(
            e in options.enabled_engines
            for e in (ENGINE_NAME_SHAZAM, ENGINE_NAME_ACOUSTID, ENGINE_NAME_AUDIOTAG)
        )

        matches_by_idx: dict[int, list[ScanMatchRecord]] = {i: [] for i in range(total)}
        engines_by_idx: dict[int, list[str]] = {i: [] for i in range(total)}
        early_stopped_indices: set[int] = set()
        cleared_indices: set[int] = set()
        completed_results: dict[int, MultiEngineCandidateResult] = {}
        completed_count = 0

        def _add_engine(idx: int, eng: str) -> None:
            if eng not in engines_by_idx[idx]:
                engines_by_idx[idx].append(eng)

        def _ensure_cleared(idx: int) -> None:
            if idx in cleared_indices:
                return
            cleared_indices.add(idx)
            cand = candidates[idx]
            if cand.id is not None:
                self._repo.clear_matches_for_candidate(cand.id)

        def _emit_completed(idx: int) -> None:
            nonlocal completed_count
            cand = candidates[idx]
            res = MultiEngineCandidateResult(
                candidate_path=cand.file_path,
                candidate_id=cand.id,
                matches=tuple(matches_by_idx[idx]),
                engines_queried=tuple(engines_by_idx[idx]),
                elapsed_seconds=round(time.monotonic() - t0, 3),
                early_stopped=idx in early_stopped_indices,
            )
            completed_results[idx] = res
            completed_count += 1
            if on_candidate_completed is not None:
                on_candidate_completed(res)
            if progress_callback is not None:
                progress_callback(completed_count, total, cand, res)

        scan_mode = options.scan_mode

        # Phase A: Quick Scan (Raw audio)
        if scan_mode in (ScanMode.QUICK, ScanMode.BOTH):
            if has_local and self._local_matcher is not None:
                try:
                    raw_hashes = self._local_matcher.extract_hashes_parallel(
                        [c.file_path for c in candidates],
                        cancel_event=cancel_token,
                    )
                    quick_items = [
                        BatchQueryItem(
                            item_key=str(idx),
                            candidate_key=str(idx),
                            candidate_id=cand.id,
                            query_hashes=raw_hashes[idx],
                        )
                        for idx, cand in enumerate(candidates)
                    ]
                    quick_local_hits = self._local_matcher.match_batch_against_databases(
                        query_items=quick_items,
                        target_databases=options.target_databases,
                        options=options,
                        cancel_event=cancel_token,
                    )
                except LocalMatcherCancelledError as exc:
                    raise RecognitionEngineCancelledError(str(exc)) from exc

                for idx, cand in enumerate(candidates):
                    _ensure_cleared(idx)
                    _add_engine(idx, ENGINE_NAME_AUDFPRINT)
                    raw_hits = quick_local_hits.get(str(idx), [])
                    if raw_hits:
                        persisted = self._persist_target_hits(
                            candidate=cand,
                            hits=raw_hits,
                            variation_label=RAW_AUDIO_VARIATION_LABEL,
                        )
                        matches_by_idx[idx].extend(persisted)
                        if on_engine_finished is not None:
                            on_engine_finished(
                                cand,
                                ENGINE_NAME_AUDFPRINT,
                                persisted,
                                RAW_AUDIO_VARIATION_LABEL,
                            )
                        if options.stop_on_first_match:
                            top_hit = max(m.aligned_hashes for m in persisted)
                            if top_hit >= options.early_stop_threshold:
                                early_stopped_indices.add(idx)

            if has_cloud:
                for idx, cand in enumerate(candidates):
                    if idx in early_stopped_indices:
                        continue
                    if cancel_token and cancel_token.is_set():
                        raise RecognitionEngineCancelledError(
                            "Batch scan cancelled during Quick Scan cloud cascade."
                        )
                    _ensure_cleared(idx)
                    cloud_hits, cloud_early = await self._run_cloud_cascade(
                        candidate=cand,
                        target_path=cand.file_path,
                        variation_label=RAW_AUDIO_VARIATION_LABEL,
                        options=options,
                        adapter_map=adapter_map,
                        cloud_order=cloud_order,
                        cancel_token=cancel_token,
                        add_engine=lambda eng, i=idx: _add_engine(i, eng),
                        on_engine_finished=(
                            (lambda eng, hits, c=cand: on_engine_finished(
                                c, eng, hits, RAW_AUDIO_VARIATION_LABEL
                            ))
                            if on_engine_finished is not None
                            else None
                        ),
                        on_engine_error=(
                            (lambda eng, msg, c=cand: on_engine_error(c, eng, msg))
                            if on_engine_error is not None
                            else None
                        ),
                    )
                    matches_by_idx[idx].extend(cloud_hits)
                    if cloud_early:
                        early_stopped_indices.add(idx)

            for idx, cand in enumerate(candidates):
                _ensure_cleared(idx)
                if cand.id is not None:
                    self._repo.record_quick_scan(cand.id)
                if scan_mode == ScanMode.QUICK or idx in early_stopped_indices:
                    _emit_completed(idx)

        # Phase B: Long Scan for remaining non-early-stopped candidates
        remaining_indices = [
            idx for idx in range(total) if idx not in completed_results
        ]
        should_run_long = bool(remaining_indices) and scan_mode in (
            ScanMode.LONG,
            ScanMode.BOTH,
        )

        if should_run_long:
            if not has_local and (has_cloud and not options.allow_cloud_long_scan):
                if on_engine_error is not None:
                    on_engine_error(
                        candidates[remaining_indices[0]],
                        "notice",
                        "Long Scan omitted: Cloud permutations permission is not enabled.",
                    )
                should_run_long = False
            elif has_local and (has_cloud and not options.allow_cloud_long_scan):
                if on_engine_error is not None:
                    on_engine_error(
                        candidates[remaining_indices[0]],
                        "notice",
                        "Long Scan cloud queries omitted: Permission is not enabled.",
                    )

        if should_run_long:
            if has_local and self._local_matcher is not None:
                long_query_items: list[BatchQueryItem] = []
                item_meta: list[tuple[str, int, str]] = []

                for idx in remaining_indices:
                    if cancel_token and cancel_token.is_set():
                        raise RecognitionEngineCancelledError(
                            "Batch scan cancelled during Long Scan synthesis."
                        )
                    cand = candidates[idx]
                    _ensure_cleared(idx)
                    try:
                        pcm_variations = self._synthesizer.synthesize_variations_pcm_parallel(
                            input_path=cand.file_path,
                            semitone_steps=options.semitone_steps,
                            speed_drift_steps=options.speed_drift_steps,
                            cancel_token=cancel_token,
                        )
                    except VariationSynthesizerCancelledError as exc:
                        raise RecognitionEngineCancelledError(str(exc)) from exc

                    for var_idx, (pcm_bytes, var_label) in enumerate(pcm_variations):
                        if cancel_token and cancel_token.is_set():
                            raise RecognitionEngineCancelledError(
                                "Batch scan cancelled during Long Scan extraction."
                            )
                        if on_variation_started is not None:
                            on_variation_started(cand, var_label)
                        var_hashes = self._local_matcher.extract_hashes_from_pcm(pcm_bytes)
                        item_key = f"{idx}:{var_idx}"
                        long_query_items.append(
                            BatchQueryItem(
                                item_key=item_key,
                                candidate_key=str(idx),
                                candidate_id=cand.id,
                                query_hashes=var_hashes,
                            )
                        )
                        item_meta.append((item_key, idx, var_label))

                if long_query_items:
                    for idx in remaining_indices:
                        _add_engine(idx, ENGINE_NAME_AUDFPRINT)
                    try:
                        long_local_hits = self._local_matcher.match_batch_against_databases(
                            query_items=long_query_items,
                            target_databases=options.target_databases,
                            options=options,
                            cancel_event=cancel_token,
                        )
                    except LocalMatcherCancelledError as exc:
                        raise RecognitionEngineCancelledError(str(exc)) from exc

                    for item_key, idx, var_label in item_meta:
                        raw_hits = long_local_hits.get(item_key, [])
                        if not raw_hits:
                            continue
                        cand = candidates[idx]
                        persisted = self._persist_target_hits(
                            candidate=cand,
                            hits=raw_hits,
                            variation_label=var_label,
                        )
                        matches_by_idx[idx].extend(persisted)
                        if on_engine_finished is not None:
                            on_engine_finished(
                                cand,
                                ENGINE_NAME_AUDFPRINT,
                                persisted,
                                var_label,
                            )
                        if options.stop_on_first_match:
                            top_hit = max(m.aligned_hashes for m in persisted)
                            if top_hit >= options.early_stop_threshold:
                                early_stopped_indices.add(idx)

            if options.allow_cloud_long_scan and has_cloud:
                for idx in remaining_indices:
                    if idx in early_stopped_indices:
                        continue
                    if cancel_token and cancel_token.is_set():
                        raise RecognitionEngineCancelledError(
                            "Batch scan cancelled during Long Scan cloud cascade."
                        )
                    cand = candidates[idx]
                    _ensure_cleared(idx)
                    for var in self._synthesizer.iterate_ephemeral_variations(
                        input_path=cand.file_path,
                        semitone_steps=options.semitone_steps,
                        speed_drift_steps=options.speed_drift_steps,
                        cancel_token=cancel_token,
                    ):
                        if cancel_token and cancel_token.is_set():
                            raise RecognitionEngineCancelledError(
                                "Batch scan cancelled during Long Scan."
                            )
                        if not has_local and on_variation_started is not None:
                            on_variation_started(cand, var.label)
                        cloud_hits, cloud_early = await self._run_cloud_cascade(
                            candidate=cand,
                            target_path=var.variation_path,
                            variation_label=var.label,
                            options=options,
                            adapter_map=adapter_map,
                            cloud_order=cloud_order,
                            cancel_token=cancel_token,
                            add_engine=lambda eng, i=idx: _add_engine(i, eng),
                            on_engine_finished=(
                                (lambda eng, hits, c=cand, lbl=var.label: on_engine_finished(
                                    c, eng, hits, lbl
                                ))
                                if on_engine_finished is not None
                                else None
                            ),
                            on_engine_error=(
                                (lambda eng, msg, c=cand: on_engine_error(c, eng, msg))
                                if on_engine_error is not None
                                else None
                            ),
                        )
                        matches_by_idx[idx].extend(cloud_hits)
                        if cloud_early and options.stop_on_first_match:
                            early_stopped_indices.add(idx)
                            break

            for idx in remaining_indices:
                _ensure_cleared(idx)
                cand = candidates[idx]
                if cand.id is not None:
                    self._repo.record_long_scan(cand.id)
                _emit_completed(idx)
        else:
            # Long Scan omitted (e.g. cloud-only without permission); still finalize remaining candidates
            for idx in remaining_indices:
                _ensure_cleared(idx)
                _emit_completed(idx)

        return [completed_results[idx] for idx in range(total)]

    async def aclose(self) -> None:
        """Close all registered cloud adapters and release network connection pools."""
        for adapter in self._cloud_adapters:
            if hasattr(adapter, "aclose"):
                try:
                    res = adapter.aclose()
                    if inspect.isawaitable(res):
                        await res
                except Exception as exc:
                    logger.warning(
                        "Error during teardown for engine adapter %s: %s",
                        getattr(adapter, "engine_name", adapter),
                        exc,
                    )
