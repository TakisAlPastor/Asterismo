"""Local and cloud acoustic identification matcher module."""
from __future__ import annotations

from src.core.matcher.candidate_reconciler import (
    CandidateIngestionResult,
    CandidateReconciler,
    CandidateReconcilerCancelledError,
    CandidateReconcilerError,
    CandidateReconciliationResult,
    CandidateVerificationResult,
)
from src.core.matcher.drop_classifier import (
    ClassifiedDrop,
    classify_dropped_paths,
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
from src.core.matcher.progress import (
    ScanProgressTracker,
    count_nonzero_variations,
)

__all__ = [
    "CandidateIngestionResult",
    "CandidateReconciler",
    "CandidateReconcilerCancelledError",
    "CandidateReconcilerError",
    "CandidateReconciliationResult",
    "CandidateVerificationResult",
    "ClassifiedDrop",
    "LocalMatcherCancelledError",
    "LocalMatcherError",
    "LocalMatcherService",
    "MultiEngineCandidateResult",
    "MultiEngineMatcherService",
    "ScanProgressTracker",
    "classify_dropped_paths",
    "count_nonzero_variations",
]
