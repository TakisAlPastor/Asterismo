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
from src.core.matcher.local_matcher import LocalMatcherService
from src.core.process.binary_locator import BinaryLocator
from src.core.process.runner import SilentProcessRunner
from src.core.synthesizer import VariationSynthesizerService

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
            target_early_stop = False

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
                local_res = self._local_matcher.match_single_candidate(
                    candidate=target_cand,
                    target_databases=options.target_databases,
                    options=options,
                    cancel_event=cancel_token,
                    persist=False,
                )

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

                    _add_engine(engine_name)
                    try:
                        cloud_hits = await adapter.identify(
                            target_path,
                            cancel_token=cancel_token,
                        )
                    except RecognitionQuotaExhaustedError as exc:
                        logger.warning(
                            "Quota exhausted for %s: %s", engine_name, exc
                        )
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

        if should_run_long:
            has_local = (
                ENGINE_NAME_AUDFPRINT in options.enabled_engines
                and bool(options.target_databases)
            )
            has_cloud = any(
                e in options.enabled_engines
                for e in (ENGINE_NAME_SHAZAM, ENGINE_NAME_ACOUSTID, ENGINE_NAME_AUDIOTAG)
            )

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
    ) -> list[MultiEngineCandidateResult]:
        """Execute multi-engine identification across an entire batch of candidate tracks."""
        total = len(candidates)
        results: list[MultiEngineCandidateResult] = []

        for idx, candidate in enumerate(candidates):
            if cancel_token and cancel_token.is_set():
                raise RecognitionEngineCancelledError(
                    "Batch scan cancelled by user.")

            cand_result = await self.match_candidate(
                candidate=candidate,
                options=options,
                cancel_token=cancel_token,
            )
            results.append(cand_result)

            if progress_callback is not None:
                progress_callback(idx + 1, total, candidate, cand_result)

        return results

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
