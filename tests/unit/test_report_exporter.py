"""Unit tests for ReportExporterService."""
from __future__ import annotations

import csv
import json
from pathlib import Path
import pytest

from src.core.config.models import (
    ConfigurationError,
    ScanCandidateRecord,
    ScanCandidateStatus,
    ScanMatchRecord,
)
from src.core.notifications.report_exporter import ReportExporterService


@pytest.fixture
def sample_records(tmp_path: Path) -> list[tuple[ScanCandidateRecord, ScanMatchRecord]]:
    """Create sample candidate and match record pairs for export testing."""
    cand1 = ScanCandidateRecord(
        file_path=tmp_path / "song1.mp3",
        file_name="song1.mp3",
        relative_path="lostwave/song1.mp3",
        file_size_bytes=4096000,
        duration_seconds=184.2,
        status=ScanCandidateStatus.SCANNED,
        quick_scanned_at="2026-11-01 10:00:00",
        long_scanned_at="2026-11-01 10:05:00",
        id=1,
    )
    match1 = ScanMatchRecord(
        candidate_id=1,
        matched_track="Found Track 1",
        matched_database="radio_archive.pklz",
        engine="audfprint",
        aligned_hashes=18,
        raw_hashes=45,
        offset_seconds=22.4,
        confidence=0.85,
        details_json=json.dumps({"bpm": 120}),
        matched_at="2026-11-01 10:05:01",
        id=101,
    )

    cand2 = ScanCandidateRecord(
        file_path=tmp_path / "song2.wav",
        file_name="song2.wav",
        relative_path="lostwave/song2.wav",
        file_size_bytes=10485760,
        duration_seconds=65.0,
        status=ScanCandidateStatus.SCANNED,
        id=2,
    )
    match2 = ScanMatchRecord(
        candidate_id=2,
        matched_track="Artist - Title 2",
        matched_database="Shazam Catalog",
        engine="shazam",
        aligned_hashes=0,
        raw_hashes=0,
        offset_seconds=0.0,
        confidence=1.0,
        matched_at="2026-11-01 10:06:00",
        id=102,
    )

    return [(cand1, match1), (cand2, match2)]


def test_export_csv(sample_records: list[tuple[ScanCandidateRecord, ScanMatchRecord]], tmp_path: Path) -> None:
    """Verify CSV export formatting and columns."""
    out_csv = tmp_path / "test_report.csv"
    res = ReportExporterService.export_csv(sample_records, out_csv)

    assert res == out_csv.resolve()
    assert out_csv.exists()

    with out_csv.open("r", encoding="utf-8") as f:
        reader = list(csv.DictReader(f))
        assert len(reader) == 2
        assert reader[0]["candidate_filename"] == "song1.mp3"
        assert reader[0]["matched_track"] == "Found Track 1"
        assert reader[0]["engine"] == "audfprint"
        assert reader[0]["aligned_hashes"] == "18"
        assert reader[1]["candidate_filename"] == "song2.wav"
        assert reader[1]["engine"] == "shazam"


def test_export_json(sample_records: list[tuple[ScanCandidateRecord, ScanMatchRecord]], tmp_path: Path) -> None:
    """Verify JSON export nested structure and schema validity."""
    out_json = tmp_path / "test_report.json"
    res = ReportExporterService.export_json(sample_records, out_json)

    assert res == out_json.resolve()
    assert out_json.exists()

    data = json.loads(out_json.read_text(encoding="utf-8"))
    assert len(data) == 2
    assert data[0]["candidate"]["file_name"] == "song1.mp3"
    assert data[0]["match"]["matched_track"] == "Found Track 1"
    assert data[0]["match"]["details"]["bpm"] == 120
    assert data[1]["candidate"]["file_name"] == "song2.wav"
    assert data[1]["match"]["engine"] == "shazam"


def test_export_markdown(sample_records: list[tuple[ScanCandidateRecord, ScanMatchRecord]], tmp_path: Path) -> None:
    """Verify Markdown export table format."""
    out_md = tmp_path / "test_report.md"
    res = ReportExporterService.export_markdown(sample_records, out_md)

    assert res == out_md.resolve()
    assert out_md.exists()

    content = out_md.read_text(encoding="utf-8")
    assert "# Asterismo Identification Scan Audit Report" in content
    assert "| `song1.mp3` | **Found Track 1** | `audfprint` |" in content
    assert "| `song2.wav` | **Artist - Title 2** | `shazam` |" in content


def test_export_report_dispatcher(
    sample_records: list[tuple[ScanCandidateRecord, ScanMatchRecord]], tmp_path: Path
) -> None:
    """Verify central report dispatcher format handling and error guards."""
    # CSV dispatch
    csv_file = ReportExporterService.export_report(
        sample_records, tmp_path, format_type="csv", filename_stem="my_csv")
    assert csv_file.suffix == ".csv"
    assert csv_file.exists()

    # JSON dispatch
    json_file = ReportExporterService.export_report(
        sample_records, tmp_path, format_type="json", filename_stem="my_json")
    assert json_file.suffix == ".json"
    assert json_file.exists()

    # Markdown dispatch
    md_file = ReportExporterService.export_report(
        sample_records, tmp_path, format_type="md", filename_stem="my_md")
    assert md_file.suffix == ".md"
    assert md_file.exists()

    # Unsupported format error
    with pytest.raises(ConfigurationError, match="Unsupported report format"):
        ReportExporterService.export_report(
            sample_records, tmp_path, format_type="xml")


def test_export_report_with_explicit_target_path_preserves_exact_filename(
    sample_records: list[tuple[ScanCandidateRecord, ScanMatchRecord]], tmp_path: Path
) -> None:
    """Verify export_report(..., target_path=...) writes directly to exact paths including dot-containing names."""
    csv_target = tmp_path / "nested" / "scan.v1.2.final.csv"
    json_target = tmp_path / "nested" / "audit.2026.12.16.json"
    md_target = tmp_path / "nested" / "summary.draft.v3.markdown"

    out_csv = ReportExporterService.export_report(
        sample_records,
        output_dir=tmp_path,
        format_type="csv",
        target_path=csv_target,
    )
    out_json = ReportExporterService.export_report(
        sample_records,
        output_dir=tmp_path,
        format_type="json",
        target_path=json_target,
    )
    out_md = ReportExporterService.export_report(
        sample_records,
        output_dir=tmp_path,
        format_type="md",
        target_path=md_target,
    )

    assert out_csv == csv_target.resolve()
    assert out_json == json_target.resolve()
    assert out_md == md_target.resolve()

    with out_csv.open("r", encoding="utf-8") as fh:
        assert len(list(csv.DictReader(fh))) == 2
    assert len(json.loads(out_json.read_text(encoding="utf-8"))) == 2
    assert "# Asterismo Identification Scan Audit Report" in out_md.read_text(encoding="utf-8")
