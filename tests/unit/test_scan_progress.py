"""Unit tests for core scan progress models and weighted monotonic tracker."""
from __future__ import annotations

import ast
from dataclasses import FrozenInstanceError
from pathlib import Path
import pytest

from src.core.config.models import (
    ConfigurationError,
    ScanMode,
    ScanPhase,
    ScanProgressUpdate,
)
from src.core.matcher.progress import (
    ScanProgressTracker,
    count_nonzero_variations,
)


class TestScanPhase:
    """Verify ScanPhase enum members and string behavior."""

    def test_scan_phase_members_and_values(self) -> None:
        assert ScanPhase.EXTRACTING == "extracting"
        assert ScanPhase.MATCHING_DB == "matching_db"
        assert ScanPhase.CLOUD_QUERY == "cloud_query"
        assert ScanPhase.SYNTHESIZING == "synthesizing"
        assert ScanPhase.LONG_MATCHING_DB == "long_matching_db"
        assert ScanPhase.LONG_CLOUD_QUERY == "long_cloud_query"
        assert len(ScanPhase) == 6


class TestScanProgressUpdate:
    """Verify ScanProgressUpdate immutability, defaults, validation, and percent clamping."""

    def test_defaults_and_immutability(self) -> None:
        update = ScanProgressUpdate(
            phase=ScanPhase.EXTRACTING,
            completed_steps=1,
            total_steps=4,
        )
        assert update.phase is ScanPhase.EXTRACTING
        assert update.completed_steps == 1
        assert update.total_steps == 4
        assert update.phase_current == 0
        assert update.phase_total == 0
        assert update.detail_label == ""
        assert update.candidate_name == ""
        assert update.percent == 25

        with pytest.raises(FrozenInstanceError):
            update.completed_steps = 2  # type: ignore[misc]

    def test_phase_coercion_and_invalid_phase_raises(self) -> None:
        coerced = ScanProgressUpdate(
            phase="matching_db",  # type: ignore[arg-type]
            completed_steps=2,
            total_steps=4,
        )
        assert coerced.phase is ScanPhase.MATCHING_DB

        with pytest.raises(ConfigurationError):
            ScanProgressUpdate(
                phase="nonexistent_phase",  # type: ignore[arg-type]
                completed_steps=0,
                total_steps=1,
            )

    @pytest.mark.parametrize(
        ("completed", "total", "expected_percent"),
        [
            (0, 10, 0),
            (1, 11, 9),
            (5, 10, 50),
            (199, 200, 99),
            (10, 10, 100),
            (15, 10, 100),
            (-3, 10, 0),
            (0, 0, 0),
            (5, 0, 0),
            (5, -4, 0),
        ],
    )
    def test_percent_clamping_and_zero_division_safety(
        self, completed: int, total: int, expected_percent: int
    ) -> None:
        update = ScanProgressUpdate(
            phase=ScanPhase.MATCHING_DB,
            completed_steps=completed,
            total_steps=total,
        )
        assert update.percent == expected_percent


class TestVariationCounting:
    """Verify non-zero variation counting tolerance."""

    def test_filters_zero_and_near_zero_steps(self) -> None:
        count = count_nonzero_variations(
            semitone_steps=(-2.0, -1.0, 0.0, 1e-7, -1e-7, 1.0, 2.0),
            speed_drift_steps=(-0.03, 0.0, 0.03),
        )
        assert count == 6

    def test_empty_or_all_zero_returns_zero(self) -> None:
        assert count_nonzero_variations((), ()) == 0
        assert count_nonzero_variations((0.0,), (-0.0, 1e-6)) == 0


class TestScanProgressTrackerWeighting:
    """Verify upfront integer phase weighting across modes and engine combinations."""

    def test_quick_single_candidate_local_only(self) -> None:
        tracker = ScanProgressTracker(
            candidate_count=1,
            database_count=10,
            cloud_engine_count=0,
            scan_mode=ScanMode.QUICK,
            local_enabled=True,
        )
        assert tracker.db_weight == 1
        assert tracker.quick_extract_units == 1
        assert tracker.quick_db_units == 10
        assert tracker.quick_cloud_units == 0
        assert tracker.long_synth_units == 0
        assert tracker.long_db_units == 0
        assert tracker.long_cloud_units == 0
        assert tracker.total_steps == 11

        u1 = tracker.advance(
            1, phase=ScanPhase.EXTRACTING, phase_current=1, phase_total=1
        )
        assert u1.percent == 9

    def test_quick_large_batch_local_only_balances_db_weight(self) -> None:
        tracker = ScanProgressTracker(
            candidate_count=100,
            database_count=2,
            cloud_engine_count=0,
            scan_mode=ScanMode.QUICK,
            local_enabled=True,
        )
        assert tracker.db_weight == 100
        assert tracker.quick_extract_units == 100
        assert tracker.quick_db_units == 200
        assert tracker.total_steps == 300

        # Finishing all 100 extractions lands at 33%, not ~98%.
        u_extract = tracker.advance(
            100, phase=ScanPhase.EXTRACTING, phase_current=100, phase_total=100
        )
        assert u_extract.percent == 33

    def test_quick_cloud_only(self) -> None:
        tracker = ScanProgressTracker(
            candidate_count=5,
            database_count=10,
            cloud_engine_count=2,
            scan_mode=ScanMode.QUICK,
            local_enabled=False,
        )
        assert tracker.quick_extract_units == 0
        assert tracker.quick_db_units == 0
        assert tracker.quick_cloud_units == 10
        assert tracker.total_steps == 10

    def test_quick_mixed_local_and_cloud(self) -> None:
        tracker = ScanProgressTracker(
            candidate_count=4,
            database_count=3,
            cloud_engine_count=2,
            scan_mode=ScanMode.QUICK,
            local_enabled=True,
        )
        assert tracker.quick_extract_units == 4
        assert tracker.quick_db_units == 12
        assert tracker.quick_cloud_units == 8
        assert tracker.total_steps == 24

    def test_long_mode_local_only_and_cloud_permission_toggle(self) -> None:
        tracker_no_cloud_long = ScanProgressTracker(
            candidate_count=2,
            database_count=3,
            cloud_engine_count=2,
            scan_mode=ScanMode.LONG,
            local_enabled=True,
            variation_count=4,
            allow_cloud_long_scan=False,
        )
        assert tracker_no_cloud_long.quick_extract_units == 0
        assert tracker_no_cloud_long.quick_db_units == 0
        assert tracker_no_cloud_long.quick_cloud_units == 0
        assert tracker_no_cloud_long.long_synth_units == 8
        assert tracker_no_cloud_long.long_db_units == 6
        assert tracker_no_cloud_long.long_cloud_units == 0
        assert tracker_no_cloud_long.total_steps == 14

        tracker_with_cloud_long = ScanProgressTracker(
            candidate_count=2,
            database_count=3,
            cloud_engine_count=2,
            scan_mode=ScanMode.LONG,
            local_enabled=True,
            variation_count=4,
            allow_cloud_long_scan=True,
        )
        assert tracker_with_cloud_long.long_synth_units == 8
        assert tracker_with_cloud_long.long_db_units == 6
        assert tracker_with_cloud_long.long_cloud_units == 16
        assert tracker_with_cloud_long.total_steps == 30

    def test_both_mode_mixed_local_and_cloud(self) -> None:
        tracker = ScanProgressTracker(
            candidate_count=2,
            database_count=3,
            cloud_engine_count=1,
            scan_mode=ScanMode.BOTH,
            local_enabled=True,
            variation_count=4,
            allow_cloud_long_scan=True,
        )
        assert tracker.quick_extract_units == 2
        assert tracker.quick_db_units == 6
        assert tracker.quick_cloud_units == 2
        assert tracker.long_synth_units == 8
        assert tracker.long_db_units == 6
        assert tracker.long_cloud_units == 8
        assert tracker.total_steps == 32


class TestScanProgressTrackerBehavior:
    """Verify monotonicity, early-stop crediting, skipped-item crediting, and zero-work edge cases."""

    def test_monotonic_progression_and_callback_delivery(self) -> None:
        received: list[ScanProgressUpdate] = []
        tracker = ScanProgressTracker(
            candidate_count=2,
            database_count=2,
            cloud_engine_count=1,
            scan_mode=ScanMode.QUICK,
            local_enabled=True,
            on_progress=received.append,
        )
        # total_steps = 2 (extract) + 4 (db) + 2 (cloud) = 8
        tracker.report(
            ScanPhase.EXTRACTING,
            phase_current=0,
            phase_total=2,
            candidate_name="a.wav",
        )
        tracker.advance(
            1, phase=ScanPhase.EXTRACTING, phase_current=1, phase_total=2
        )
        tracker.advance(
            1, phase=ScanPhase.EXTRACTING, phase_current=2, phase_total=2
        )
        # Negative unit guard must not move progress backward.
        tracker.advance(-5, phase=ScanPhase.MATCHING_DB, phase_current=1, phase_total=2)
        tracker.advance(
            tracker.db_weight,
            phase=ScanPhase.MATCHING_DB,
            phase_current=1,
            phase_total=2,
            detail_label="db1.pklz",
        )
        tracker.advance(
            tracker.db_weight,
            phase=ScanPhase.MATCHING_DB,
            phase_current=2,
            phase_total=2,
            detail_label="db2.pklz",
        )
        tracker.advance(
            1,
            phase=ScanPhase.CLOUD_QUERY,
            phase_current=1,
            phase_total=2,
            detail_label="Shazam",
        )
        tracker.advance(
            1,
            phase=ScanPhase.CLOUD_QUERY,
            phase_current=2,
            phase_total=2,
            detail_label="Shazam",
        )

        assert len(received) == 8
        steps = [u.completed_steps for u in received]
        percents = [u.percent for u in received]
        assert steps == sorted(steps)
        assert percents == sorted(percents)
        assert received[0].completed_steps == 0
        assert received[-1].completed_steps == tracker.total_steps
        assert received[-1].percent == 100
        assert tracker.last_update == received[-1]

    def test_early_stop_crediting_reaches_100_monotonically(self) -> None:
        received: list[ScanProgressUpdate] = []
        tracker = ScanProgressTracker(
            candidate_count=1,
            database_count=5,
            cloud_engine_count=2,
            scan_mode=ScanMode.BOTH,
            local_enabled=True,
            variation_count=3,
            allow_cloud_long_scan=True,
            on_progress=received.append,
        )
        # Extract 1 + DB 1 -> conclusive early stop skips remaining 4 DBs, 2 cloud, and entire Long phase.
        tracker.advance(1, phase=ScanPhase.EXTRACTING, phase_current=1, phase_total=1)
        tracker.advance(
            tracker.db_weight,
            phase=ScanPhase.MATCHING_DB,
            phase_current=1,
            phase_total=5,
            detail_label="db1.pklz",
        )
        remaining = tracker.total_steps - tracker.completed_steps
        final = tracker.credit_skipped(
            remaining,
            phase=ScanPhase.MATCHING_DB,
            phase_current=5,
            phase_total=5,
            detail_label="db1.pklz",
        )
        assert final is not None
        assert final.completed_steps == tracker.total_steps
        assert final.percent == 100
        assert [u.percent for u in received] == sorted(u.percent for u in received)

    def test_skipped_items_and_over_credit_clamp_safely(self) -> None:
        received: list[ScanProgressUpdate] = []
        tracker = ScanProgressTracker(
            candidate_count=2,
            database_count=2,
            cloud_engine_count=1,
            scan_mode=ScanMode.QUICK,
            local_enabled=True,
            on_progress=received.append,
        )
        # Missing DB skipped via credit_skipped(emit=False) then cloud error credited via emit=True
        silent = tracker.credit_skipped(tracker.db_weight, emit=False)
        assert silent is None
        assert tracker.completed_steps == 2
        assert len(received) == 0

        # Over-crediting beyond total_steps clamps cleanly to total_steps / 100%
        clamped = tracker.credit_skipped(999, phase=ScanPhase.CLOUD_QUERY)
        assert clamped is not None
        assert clamped.completed_steps == tracker.total_steps
        assert clamped.percent == 100
        # Negative skip credit does not decrease completed_steps
        unchanged = tracker.credit_skipped(-10, phase=ScanPhase.CLOUD_QUERY)
        assert unchanged is not None
        assert unchanged.completed_steps == tracker.total_steps

    @pytest.mark.parametrize(
        "kwargs",
        [
            {
                "candidate_count": 0,
                "database_count": 5,
                "cloud_engine_count": 2,
                "scan_mode": ScanMode.BOTH,
                "local_enabled": True,
                "variation_count": 4,
                "allow_cloud_long_scan": True,
            },
            {
                "candidate_count": 3,
                "database_count": 0,
                "cloud_engine_count": 0,
                "scan_mode": ScanMode.QUICK,
                "local_enabled": True,
            },
            {
                "candidate_count": 2,
                "database_count": 4,
                "cloud_engine_count": 0,
                "scan_mode": ScanMode.LONG,
                "local_enabled": True,
                "variation_count": 0,
            },
            {
                "candidate_count": 2,
                "database_count": 0,
                "cloud_engine_count": 2,
                "scan_mode": ScanMode.LONG,
                "local_enabled": False,
                "variation_count": 4,
                "allow_cloud_long_scan": False,
            },
        ],
    )
    def test_zero_work_edge_cases_complete_cleanly_at_100(
        self, kwargs: dict[str, object]
    ) -> None:
        received: list[ScanProgressUpdate] = []
        tracker = ScanProgressTracker(**kwargs, on_progress=received.append)  # type: ignore[arg-type]
        assert tracker.total_steps == 1
        assert tracker.completed_steps == 0
        assert tracker.percent == 0

        done = tracker.complete()
        assert done.completed_steps == 1
        assert done.total_steps == 1
        assert done.percent == 100
        assert len(received) == 1


class TestPurePythonDecoupling:
    """Ensure progress tracker module has zero PySide6 imports."""

    def test_progress_module_has_no_pyside6_imports(self) -> None:
        module_path = (
            Path(__file__).resolve().parents[2]
            / "src"
            / "core"
            / "matcher"
            / "progress.py"
        )
        tree = ast.parse(module_path.read_text(encoding="utf-8"))
        imported_roots: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported_roots.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_roots.add(node.module.split(".")[0])
        assert "PySide6" not in imported_roots
