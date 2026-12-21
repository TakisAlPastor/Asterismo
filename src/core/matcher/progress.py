"""Pure-Python weighted monotonic progress tracker for acoustic identification scans."""
from __future__ import annotations

import math
from typing import Callable, Sequence

from src.core.config.models import (
    ConfigurationError,
    ScanMode,
    ScanPhase,
    ScanProgressUpdate,
)

VARIATION_ZERO_TOLERANCE: float = 1e-5
MIN_TOTAL_STEPS: int = 1
MIN_DB_WEIGHT: int = 1
DEFAULT_FALLBACK_PHASE: ScanPhase = ScanPhase.MATCHING_DB


def count_nonzero_variations(
    semitone_steps: Sequence[float] = (),
    speed_drift_steps: Sequence[float] = (),
) -> int:
    """Count non-zero Long Scan variations using the synthesizer's zero tolerance."""
    semitone_count = sum(
        1
        for step in semitone_steps
        if not math.isclose(float(step), 0.0, abs_tol=VARIATION_ZERO_TOLERANCE)
    )
    drift_count = sum(
        1
        for step in speed_drift_steps
        if not math.isclose(float(step), 0.0, abs_tol=VARIATION_ZERO_TOLERANCE)
    )
    return semitone_count + drift_count


class ScanProgressTracker:
    """Computes upfront integer-weighted scan budgets and enforces monotonic progress."""

    def __init__(
        self,
        *,
        candidate_count: int,
        database_count: int = 0,
        cloud_engine_count: int = 0,
        scan_mode: ScanMode = ScanMode.QUICK,
        local_enabled: bool = True,
        variation_count: int = 0,
        allow_cloud_long_scan: bool = False,
        on_progress: Callable[[ScanProgressUpdate], None] | None = None,
    ) -> None:
        if not isinstance(scan_mode, ScanMode):
            try:
                scan_mode = ScanMode(str(scan_mode).lower())
            except ValueError as err:
                raise ConfigurationError(
                    f"Invalid scan_mode for ScanProgressTracker: {scan_mode}"
                ) from err

        self._candidate_count = max(0, int(candidate_count))
        self._database_count = max(0, int(database_count)) if local_enabled else 0
        self._cloud_engine_count = max(0, int(cloud_engine_count))
        self._variation_count = max(0, int(variation_count))
        self._scan_mode = scan_mode
        self._local_enabled = bool(local_enabled)
        self._allow_cloud_long_scan = bool(allow_cloud_long_scan)
        self._on_progress = on_progress

        # Weight each outer-DB pass by candidate count so large batches stay proportional.
        self._db_weight = max(MIN_DB_WEIGHT, self._candidate_count)

        run_quick = self._scan_mode in (ScanMode.QUICK, ScanMode.BOTH)
        run_long = self._scan_mode in (ScanMode.LONG, ScanMode.BOTH)
        has_candidates = self._candidate_count > 0
        has_local_dbs = self._local_enabled and self._database_count > 0
        has_variations = self._variation_count > 0

        self._quick_extract_units = (
            self._candidate_count if (run_quick and has_candidates and has_local_dbs) else 0
        )
        self._quick_db_units = (
            self._database_count * self._db_weight
            if (run_quick and has_candidates and has_local_dbs)
            else 0
        )
        self._quick_cloud_units = (
            self._candidate_count * self._cloud_engine_count
            if (run_quick and has_candidates and self._cloud_engine_count > 0)
            else 0
        )
        self._long_synth_units = (
            self._candidate_count * self._variation_count
            if (run_long and has_candidates and has_local_dbs and has_variations)
            else 0
        )
        self._long_db_units = (
            self._database_count * self._db_weight
            if (run_long and has_candidates and has_local_dbs and has_variations)
            else 0
        )
        self._long_cloud_units = (
            self._candidate_count * self._variation_count * self._cloud_engine_count
            if (
                run_long
                and has_candidates
                and self._allow_cloud_long_scan
                and self._cloud_engine_count > 0
                and has_variations
            )
            else 0
        )

        budget_sum = (
            self._quick_extract_units
            + self._quick_db_units
            + self._quick_cloud_units
            + self._long_synth_units
            + self._long_db_units
            + self._long_cloud_units
        )
        self._total_steps = max(MIN_TOTAL_STEPS, budget_sum)
        self._completed_steps = 0
        self._last_update: ScanProgressUpdate | None = None

    @property
    def total_steps(self) -> int:
        """Total budgeted work units (always >= 1 to avoid division by zero)."""
        return self._total_steps

    @property
    def completed_steps(self) -> int:
        """Current monotonically non-decreasing completed work units."""
        return self._completed_steps

    @property
    def percent(self) -> int:
        """Current integer completion percentage clamped to 0..100."""
        phase = (
            self._last_update.phase
            if self._last_update is not None
            else DEFAULT_FALLBACK_PHASE
        )
        return ScanProgressUpdate(
            phase=phase,
            completed_steps=self._completed_steps,
            total_steps=self._total_steps,
        ).percent

    @property
    def db_weight(self) -> int:
        """Weighted work units assigned to each outer-database pass."""
        return self._db_weight

    @property
    def last_update(self) -> ScanProgressUpdate | None:
        """Most recently emitted progress snapshot, if any."""
        return self._last_update

    @property
    def quick_extract_units(self) -> int:
        """Budgeted units for Quick Scan local fingerprint extraction."""
        return self._quick_extract_units

    @property
    def quick_db_units(self) -> int:
        """Budgeted units for Quick Scan outer-database matching."""
        return self._quick_db_units

    @property
    def quick_cloud_units(self) -> int:
        """Budgeted units for Quick Scan cloud engine queries."""
        return self._quick_cloud_units

    @property
    def long_synth_units(self) -> int:
        """Budgeted units for Long Scan variation synthesis and PCM extraction."""
        return self._long_synth_units

    @property
    def long_db_units(self) -> int:
        """Budgeted units for Long Scan outer-database matching."""
        return self._long_db_units

    @property
    def long_cloud_units(self) -> int:
        """Budgeted units for permitted Long Scan cloud variation queries."""
        return self._long_cloud_units

    def _emit(
        self,
        *,
        phase: ScanPhase,
        phase_current: int = 0,
        phase_total: int = 0,
        detail_label: str = "",
        candidate_name: str = "",
    ) -> ScanProgressUpdate:
        update = ScanProgressUpdate(
            phase=phase,
            completed_steps=self._completed_steps,
            total_steps=self._total_steps,
            phase_current=max(0, int(phase_current)),
            phase_total=max(0, int(phase_total)),
            detail_label=detail_label,
            candidate_name=candidate_name,
        )
        self._last_update = update
        if self._on_progress is not None:
            self._on_progress(update)
        return update

    def report(
        self,
        phase: ScanPhase,
        *,
        phase_current: int = 0,
        phase_total: int = 0,
        detail_label: str = "",
        candidate_name: str = "",
    ) -> ScanProgressUpdate:
        """Emit a phase status update without changing completed work units."""
        return self._emit(
            phase=phase,
            phase_current=phase_current,
            phase_total=phase_total,
            detail_label=detail_label,
            candidate_name=candidate_name,
        )

    def advance(
        self,
        units: int = 1,
        *,
        phase: ScanPhase,
        phase_current: int = 0,
        phase_total: int = 0,
        detail_label: str = "",
        candidate_name: str = "",
    ) -> ScanProgressUpdate:
        """Advance completed units monotonically and emit a progress update."""
        delta = max(0, int(units))
        self._completed_steps = min(self._total_steps, self._completed_steps + delta)
        return self._emit(
            phase=phase,
            phase_current=phase_current,
            phase_total=phase_total,
            detail_label=detail_label,
            candidate_name=candidate_name,
        )

    def credit_skipped(
        self,
        units: int,
        *,
        phase: ScanPhase | None = None,
        phase_current: int = 0,
        phase_total: int = 0,
        detail_label: str = "",
        candidate_name: str = "",
        emit: bool = True,
    ) -> ScanProgressUpdate | None:
        """Credit bypassed work units (early-stop, corrupt DBs, cloud errors) monotonically."""
        delta = max(0, int(units))
        self._completed_steps = min(self._total_steps, self._completed_steps + delta)
        if not emit:
            return None
        resolved_phase = (
            phase
            if phase is not None
            else (
                self._last_update.phase
                if self._last_update is not None
                else DEFAULT_FALLBACK_PHASE
            )
        )
        return self._emit(
            phase=resolved_phase,
            phase_current=phase_current,
            phase_total=phase_total,
            detail_label=detail_label,
            candidate_name=candidate_name,
        )

    def complete(
        self,
        *,
        phase: ScanPhase | None = None,
        phase_current: int = 0,
        phase_total: int = 0,
        detail_label: str = "",
        candidate_name: str = "",
    ) -> ScanProgressUpdate:
        """Advance progress cleanly to 100% and emit the final update."""
        self._completed_steps = self._total_steps
        resolved_phase = (
            phase
            if phase is not None
            else (
                self._last_update.phase
                if self._last_update is not None
                else DEFAULT_FALLBACK_PHASE
            )
        )
        return self._emit(
            phase=resolved_phase,
            phase_current=phase_current,
            phase_total=phase_total,
            detail_label=detail_label,
            candidate_name=candidate_name,
        )
