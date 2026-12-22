"""Unit tests for patent reference numeral extraction and frequency diff."""

from __future__ import annotations

from pathlib import Path

from patent_qa.checks.numerals import (
    check_numerals_documents,
    check_numerals_segments,
    extract_attached_numerals,
    extract_reference_numerals,
)
from patent_qa.models import DocxBlock, Segment, Severity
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


def test_numeral_case_only_diff_downgraded_to_info() -> None:
    # Segment-level + doc-level: 8B vs 8b should emit INFO NUMERAL_CASE_DIFF, NOT NUMERAL_MISMATCH
    segments = [Segment("1", "View of plate 8B.", "Vista de la placa 8b.")]
    seg_findings = check_numerals_segments(segments)
    assert len(seg_findings) == 2
    assert all(f.severity == Severity.INFO for f in seg_findings)
    assert all(f.check_type == "NUMERAL_CASE_DIFF" for f in seg_findings)

    # Paired DOCX: 8B vs 8b downgraded to INFO with compact location lists
    src_blocks = [DocxBlock("P-069", "Plate 8B is shown."), DocxBlock("P-074", "Plate 8B seals.")]
    tgt_blocks = [DocxBlock("P-067", "Placa 8b se muestra."), DocxBlock("P-072", "Placa 8b sella.")]
    doc_findings = check_numerals_documents(src_blocks, tgt_blocks)
    assert len(doc_findings) == 1
    assert doc_findings[0].severity == Severity.INFO
    assert doc_findings[0].check_type == "NUMERAL_CASE_DIFF"
    assert doc_findings[0].source_quote == "Source: [P-069, P-074]"
    assert doc_findings[0].target_quote == "Target: [P-067, P-072]"


def test_attached_missing_space_numeral_detection() -> None:
    assert extract_attached_numerals("El colector de corriente1300 cumple ISO9001 y SHA256.") == [
        ("corriente1300", "corriente", "1300")
    ]

    src_blocks = [DocxBlock("P-010", "The current collector 1300 is welded.")]
    tgt_blocks = [DocxBlock("P-010", "El colector de corriente1300 está soldado.")]
    findings = check_numerals_documents(src_blocks, tgt_blocks)

    missing_space = [f for f in findings if f.check_type == "NUMERAL_MISSING_SPACE"]
    assert len(missing_space) == 1
    assert missing_space[0].severity == Severity.NUMERAL_MISMATCH
    assert missing_space[0].location_id == "P-010"
    assert "corriente1300" in missing_space[0].message
    assert "corriente 1300" in missing_space[0].message
