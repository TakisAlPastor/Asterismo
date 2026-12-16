"""Audit report exporter generating CSV, JSON, and Markdown match logs."""
from __future__ import annotations

import csv
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Sequence

from src.core.config.constants import (
    REPORT_FILENAME_PREFIX,
    REPORT_FORMAT_CSV,
    REPORT_FORMAT_JSON,
    REPORT_FORMAT_MD,
    SUPPORTED_REPORT_FORMATS,
)
from src.core.config.models import (
    ConfigurationError,
    ScanCandidateRecord,
    ScanMatchRecord,
)


class ReportExporterService:
    """Exports candidate scan results and match audit records into CSV, JSON, or Markdown formats."""

    @classmethod
    def export_csv(
        cls,
        records: Sequence[tuple[ScanCandidateRecord, ScanMatchRecord]],
        output_path: Path,
    ) -> Path:
        """Serialize matched records into flat CSV format."""
        resolved = output_path.resolve()
        resolved.parent.mkdir(parents=True, exist_ok=True)

        fieldnames = [
            "candidate_id",
            "candidate_filename",
            "candidate_relative_path",
            "candidate_duration_seconds",
            "match_id",
            "engine",
            "matched_track",
            "matched_database",
            "aligned_hashes",
            "raw_hashes",
            "offset_seconds",
            "confidence",
            "matched_at",
            "details_json",
        ]

        with resolved.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            for cand, match in records:
                writer.writerow(
                    {
                        "candidate_id": cand.id or "",
                        "candidate_filename": cand.file_name,
                        "candidate_relative_path": cand.relative_path,
                        "candidate_duration_seconds": cand.duration_seconds or "",
                        "match_id": match.id or "",
                        "engine": match.engine,
                        "matched_track": match.matched_track,
                        "matched_database": match.matched_database,
                        "aligned_hashes": match.aligned_hashes,
                        "raw_hashes": match.raw_hashes,
                        "offset_seconds": match.offset_seconds,
                        "confidence": round(match.confidence, 4),
                        "matched_at": match.matched_at,
                        "details_json": match.details_json,
                    }
                )

        return resolved

    @classmethod
    def export_json(
        cls,
        records: Sequence[tuple[ScanCandidateRecord, ScanMatchRecord]],
        output_path: Path,
    ) -> Path:
        """Serialize matched records into nested structured JSON format."""
        resolved = output_path.resolve()
        resolved.parent.mkdir(parents=True, exist_ok=True)

        payload: list[dict[str, Any]] = []
        for cand, match in records:
            details: dict[str, Any] = {}
            if match.details_json:
                try:
                    details = json.loads(match.details_json)
                except (ValueError, TypeError):
                    details = {"raw": match.details_json}

            payload.append(
                {
                    "candidate": {
                        "id": cand.id,
                        "file_name": cand.file_name,
                        "relative_path": cand.relative_path,
                        "duration_seconds": cand.duration_seconds,
                        "quick_scanned_at": cand.quick_scanned_at,
                        "long_scanned_at": cand.long_scanned_at,
                    },
                    "match": {
                        "id": match.id,
                        "engine": match.engine,
                        "matched_track": match.matched_track,
                        "matched_database": match.matched_database,
                        "aligned_hashes": match.aligned_hashes,
                        "raw_hashes": match.raw_hashes,
                        "offset_seconds": match.offset_seconds,
                        "confidence": match.confidence,
                        "matched_at": match.matched_at,
                        "details": details,
                    },
                }
            )

        with resolved.open("w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)

        return resolved

    @classmethod
    def export_markdown(
        cls,
        records: Sequence[tuple[ScanCandidateRecord, ScanMatchRecord]],
        output_path: Path,
    ) -> Path:
        """Serialize matched records into a clean Markdown summary table."""
        resolved = output_path.resolve()
        resolved.parent.mkdir(parents=True, exist_ok=True)

        now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        lines = [
            "# Asterismo Identification Scan Audit Report",
            "",
            f"- **Generated At:** {now_str}",
            f"- **Total Identified Hits:** {len(records)}",
            "",
            "| Candidate Audio Track | Matched Title / Artist | Engine | Database / Source | Offset | Confidence / Hashes |",
            "| :--- | :--- | :--- | :--- | :--- | :--- |",
        ]

        for cand, match in records:
            conf_str = (
                f"{int(round(match.confidence * 100))}% ({match.aligned_hashes} hashes)"
                if match.aligned_hashes > 0
                else f"{int(round(match.confidence * 100))}%"
            )
            m, s = divmod(int(round(match.offset_seconds)), 60)
            offset_str = f"{m:02d}:{s:02d}" if match.offset_seconds > 0 else "--:--"

            cand_clean = cand.file_name.replace("|", "/")
            match_clean = match.matched_track.replace("|", "/")
            db_clean = match.matched_database.replace("|", "/")

            lines.append(
                f"| `{cand_clean}` | **{match_clean}** | `{match.engine}` | {db_clean} | {offset_str} | {conf_str} |"
            )

        lines.append("")
        with resolved.open("w", encoding="utf-8") as f:
            f.write("\n".join(lines))

        return resolved

    @classmethod
    def export_report(
        cls,
        records: Sequence[tuple[ScanCandidateRecord, ScanMatchRecord]],
        output_dir: Path | None = None,
        format_type: str = REPORT_FORMAT_JSON,
        filename_stem: str | None = None,
        target_path: Path | None = None,
    ) -> Path:
        """Dispatch report export to the appropriate formatter, writing directly to target_path when provided."""
        fmt = format_type.strip().lower()
        if fmt not in SUPPORTED_REPORT_FORMATS:
            raise ConfigurationError(
                f"Unsupported report format: '{format_type}'. Supported: {SUPPORTED_REPORT_FORMATS}"
            )

        if target_path is not None:
            out_file = target_path
        elif output_dir is not None:
            stem = (
                filename_stem
                or f"{REPORT_FILENAME_PREFIX}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
            )
            out_file = output_dir.resolve() / f"{stem}.{fmt}"
        else:
            raise ConfigurationError(
                "Either output_dir or target_path must be provided for report export."
            )

        if fmt == REPORT_FORMAT_CSV:
            return cls.export_csv(records, out_file)
        if fmt == REPORT_FORMAT_JSON:
            return cls.export_json(records, out_file)
        return cls.export_markdown(records, out_file)
