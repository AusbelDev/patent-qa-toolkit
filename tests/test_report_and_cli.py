"""Unit and integration tests for report generation and the Typer CLI `audit` command."""

from __future__ import annotations

import csv
import hashlib
import io
from pathlib import Path

from typer.testing import CliRunner

from patent_qa.checks import run_docx_pair_audit, run_sdlxliff_audit
from patent_qa.cli import app
from patent_qa.models import Severity
from patent_qa.report import render_csv, render_markdown

FIXTURES_DIR = Path(__file__).parent / "fixtures"
SYNTHETIC_SDLXLIFF = FIXTURES_DIR / "synthetic_patent.sdlxliff"
SYNTHETIC_EN_DOCX = FIXTURES_DIR / "synthetic_patent_en.docx"
SYNTHETIC_ES_DOCX = FIXTURES_DIR / "synthetic_patent_es.docx"
GLOSSARY_CSV = FIXTURES_DIR / "glossary.csv"

runner = CliRunner()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_sdlxliff_audit_report_sorting_and_rendering() -> None:
    report = run_sdlxliff_audit(SYNTHETIC_SDLXLIFF, glossary_path=GLOSSARY_CSV)

    # Findings must be strictly sorted by severity rank (CRITICAL_SCOPE first -> INFO last).
    ranks = [f.severity.rank for f in report.findings]
    assert ranks == sorted(ranks)
    assert report.findings[0].severity == Severity.CRITICAL_SCOPE
    assert report.findings[-1].severity == Severity.INFO

    # All 5 severity categories should be represented on the synthetic defect fixture.
    counts = report.counts_by_severity
    assert counts[Severity.CRITICAL_SCOPE] >= 3  # omission + invalid claim dep + mismatch claim dep
    assert counts[Severity.NUMERAL_MISMATCH] >= 4  # seg 1, seg 3 + doc freq diff 10a & 10b
    assert counts[Severity.UNIT_OR_MATH] == 1  # 25 MPa -> 25 psi (no locale false positive!)
    assert counts[Severity.TERMINOLOGY] == 6  # missing + forbidden terms
    assert counts[Severity.INFO] == 1  # locked segments skipped

    md = render_markdown(report)
    assert "# Patent QA Audit Report" in md
    assert "**Track Changes Detected:** No" in md
    assert "**Locked Segments Skipped:** 2" in md
    assert "housing 10a" in md
    assert "carcasa 10b" in md

    csv_text = render_csv(report)
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    assert len(rows) == len(report.findings)
    assert rows[0]["severity"] == "CRITICAL_SCOPE"


def test_docx_pair_audit_detects_track_changes_and_defects() -> None:
    report = run_docx_pair_audit(
        SYNTHETIC_EN_DOCX, SYNTHETIC_ES_DOCX, glossary_path=GLOSSARY_CSV
    )
    assert report.has_tracked_changes is True
    md = render_markdown(report)
    assert "**Track Changes Detected:** Yes" in md
    assert "TRACKED_CHANGES" in md
    assert report.counts_by_severity[Severity.UNIT_OR_MATH] == 1


def test_cli_audit_sdlxliff_writes_both_reports_and_preserves_inputs(tmp_path: Path) -> None:
    before_xliff = _sha256(SYNTHETIC_SDLXLIFF)
    before_glossary = _sha256(GLOSSARY_CSV)

    result = runner.invoke(
        app,
        [
            "audit",
            str(SYNTHETIC_SDLXLIFF),
            "--glossary",
            str(GLOSSARY_CSV),
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Audit complete:" in result.output

    md_file = tmp_path / "synthetic_patent_qa_report.md"
    csv_file = tmp_path / "synthetic_patent_qa_report.csv"
    assert md_file.is_file()
    assert csv_file.is_file()

    # Strictly read-only on inputs
    assert _sha256(SYNTHETIC_SDLXLIFF) == before_xliff
    assert _sha256(GLOSSARY_CSV) == before_glossary


def test_cli_audit_docx_pair_md_only(tmp_path: Path) -> None:
    before_en = _sha256(SYNTHETIC_EN_DOCX)
    before_es = _sha256(SYNTHETIC_ES_DOCX)

    result = runner.invoke(
        app,
        [
            "audit",
            "--source",
            str(SYNTHETIC_EN_DOCX),
            "--target",
            str(SYNTHETIC_ES_DOCX),
            "--glossary",
            str(GLOSSARY_CSV),
            "--format",
            "md",
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Track Changes detected: Yes" in result.output

    md_file = tmp_path / "synthetic_patent_en_vs_synthetic_patent_es_qa_report.md"
    csv_file = tmp_path / "synthetic_patent_en_vs_synthetic_patent_es_qa_report.csv"
    assert md_file.is_file()
    assert not csv_file.exists()

    assert _sha256(SYNTHETIC_EN_DOCX) == before_en
    assert _sha256(SYNTHETIC_ES_DOCX) == before_es


def test_cli_audit_rejects_invalid_argument_combinations(tmp_path: Path) -> None:
    # Missing inputs
    res_none = runner.invoke(app, ["audit"])
    assert res_none.exit_code != 0

    # Mixed sdlxliff + docx
    res_mix = runner.invoke(
        app,
        [
            "audit",
            str(SYNTHETIC_SDLXLIFF),
            "--source",
            str(SYNTHETIC_EN_DOCX),
            "--target",
            str(SYNTHETIC_ES_DOCX),
        ],
    )
    assert res_mix.exit_code != 0

    # Missing --target
    res_half = runner.invoke(app, ["audit", "--source", str(SYNTHETIC_EN_DOCX)])
    assert res_half.exit_code != 0
