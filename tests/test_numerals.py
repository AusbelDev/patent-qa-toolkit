"""Unit tests for patent reference numeral extraction and frequency diff."""

from __future__ import annotations

from pathlib import Path

from patent_qa.checks.numerals import (
    check_numerals_documents,
    check_numerals_segments,
    extract_reference_numerals,
)
from patent_qa.models import Segment, Severity
from patent_qa.parsers.docx_parser import parse_docx
from patent_qa.parsers.sdlxliff import parse_sdlxliff

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def test_extract_reference_numerals_filters_non_numerals() -> None:
    text = (
        "1. In FIG. 2 (SYN-VALVE-2026), published in 2024, the valve housing (10a), "
        "seal 14, and piston 12' operate at 25 MPa over 1,250.5 mm according to claims 1 to 3 "
        "with spring 16."
    )
    assert extract_reference_numerals(text) == ["10a", "14", "12'", "16"]


def test_check_numerals_on_synthetic_sdlxliff() -> None:
    parsed = parse_sdlxliff(FIXTURES_DIR / "synthetic_patent.sdlxliff")
    findings = check_numerals_segments(parsed.segments)

    seg_findings = [f for f in findings if f.check_type == "NUMERAL_MISMATCH"]
    freq_findings = [f for f in findings if f.check_type == "NUMERAL_FREQUENCY_DIFF"]

    # Segments 1 and 3 have 10a -> 10b mismatch; segments 2, 4, and tu-fallback match cleanly
    assert [f.location_id for f in seg_findings] == ["1", "3"]
    for f in seg_findings:
        assert f.severity == Severity.NUMERAL_MISMATCH
        assert "10a" in f.message
        assert "10b" in f.message

    # Document-wide frequency diff flags 10a (source=2, target=0) and 10b (source=0, target=2)
    assert len(freq_findings) == 2
    messages = {f.message for f in freq_findings}
    assert any("'10a': source=2, target=0" in m for m in messages)
    assert any("'10b': source=0, target=2" in m for m in messages)


def test_check_numerals_on_paired_docx() -> None:
    en_doc = parse_docx(FIXTURES_DIR / "synthetic_patent_en.docx")
    es_doc = parse_docx(FIXTURES_DIR / "synthetic_patent_es.docx")

    findings = check_numerals_documents(en_doc.blocks, es_doc.blocks)
    assert len(findings) == 2
    assert all(f.severity == Severity.NUMERAL_MISMATCH for f in findings)
    messages = "\n".join(f.message for f in findings)
    assert "'10a': source=2, target=0" in messages
    assert "'10b': source=0, target=2" in messages


def test_check_numerals_ignores_locked_and_empty_target_segments() -> None:
    segments = [
        Segment("1", "Housing 10a", "Carcasa 10a"),
        Segment("2", "Piston 99", "Pistón 88", is_locked=True),
        Segment("3", "Seal 77", ""),
    ]
    assert check_numerals_segments(segments) == []
