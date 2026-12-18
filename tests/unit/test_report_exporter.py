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


def _assert_exported_content(out_path: Path, format_type: str) -> None:
    if format_type == "csv":
        with out_path.open("r", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        assert len(rows) == 2
        assert rows[0]["matched_track"] == "Found Track 1"
    elif format_type == "json":
        data = json.loads(out_path.read_text(encoding="utf-8"))
        assert len(data) == 2
        assert data[0]["match"]["matched_track"] == "Found Track 1"
    else:
        content = out_path.read_text(encoding="utf-8")
        assert "Found Track 1" in content
        assert "Artist - Title 2" in content


def test_export_csv(
    sample_records: list[tuple[ScanCandidateRecord, ScanMatchRecord]], tmp_path: Path
) -> None:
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


def test_export_json(
    sample_records: list[tuple[ScanCandidateRecord, ScanMatchRecord]], tmp_path: Path
) -> None:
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


def test_export_markdown(
    sample_records: list[tuple[ScanCandidateRecord, ScanMatchRecord]], tmp_path: Path
) -> None:
    """Verify Markdown export contains report heading, table structure, and match details."""
    out_md = tmp_path / "test_report.md"
    res = ReportExporterService.export_markdown(sample_records, out_md)

    assert res == out_md.resolve()
    assert out_md.exists()

    lines = out_md.read_text(encoding="utf-8").splitlines()
    assert any(line.startswith("# ") for line in lines)

    table_lines = [line for line in lines if line.startswith("|")]
    assert len(table_lines) == 4  # header + separator + 2 data rows
    assert all(line.endswith("|") for line in table_lines)
    assert "song1.mp3" in table_lines[2]
    assert "Found Track 1" in table_lines[2]
    assert "audfprint" in table_lines[2]
    assert "radio_archive.pklz" in table_lines[2]
    assert "song2.wav" in table_lines[3]
    assert "Artist - Title 2" in table_lines[3]
    assert "shazam" in table_lines[3]
    assert "Shazam Catalog" in table_lines[3]


@pytest.mark.parametrize(
    ("format_type", "stem"),
    [
        ("csv", "my_csv"),
        ("json", "my_json"),
        ("md", "my_md"),
    ],
)
def test_export_report_dispatcher(
    sample_records: list[tuple[ScanCandidateRecord, ScanMatchRecord]],
    tmp_path: Path,
    format_type: str,
    stem: str,
) -> None:
    """Verify central report dispatcher writes valid content per supported format."""
    out_file = ReportExporterService.export_report(
        sample_records, tmp_path, format_type=format_type, filename_stem=stem
    )
    assert out_file.suffix == f".{format_type}"
    assert out_file.exists()
    _assert_exported_content(out_file, format_type)


def test_export_report_dispatcher_unsupported_format(
    sample_records: list[tuple[ScanCandidateRecord, ScanMatchRecord]], tmp_path: Path
) -> None:
    """Verify unsupported format raises ConfigurationError."""
    with pytest.raises(ConfigurationError, match="Unsupported report format"):
        ReportExporterService.export_report(
            sample_records, tmp_path, format_type="xml"
        )


@pytest.mark.parametrize(
    ("format_type", "relative_target"),
    [
        ("csv", "nested/scan.v1.2.final.csv"),
        ("json", "nested/audit.2026.12.16.json"),
        ("md", "nested/summary.draft.v3.markdown"),
    ],
)
def test_export_report_with_explicit_target_path_preserves_exact_filename(
    sample_records: list[tuple[ScanCandidateRecord, ScanMatchRecord]],
    tmp_path: Path,
    format_type: str,
    relative_target: str,
) -> None:
    """Verify export_report(..., target_path=...) preserves dot-containing filenames verbatim."""
    target = tmp_path / relative_target
    out_file = ReportExporterService.export_report(
        sample_records,
        output_dir=tmp_path,
        format_type=format_type,
        target_path=target,
    )
    assert out_file == target.resolve()
    _assert_exported_content(out_file, format_type)
