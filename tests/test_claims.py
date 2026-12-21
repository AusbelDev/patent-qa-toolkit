"""Unit tests for claim numbering continuity and dependency-chain checks."""

from __future__ import annotations

from pathlib import Path

from patent_qa.checks.claims import (
    check_claims_documents,
    check_claims_segments,
    extract_claim_dependencies,
    extract_claim_number,
)
from patent_qa.models import Segment, Severity
from patent_qa.parsers.docx_parser import parse_docx
from patent_qa.parsers.sdlxliff import parse_sdlxliff

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def test_extract_claim_header_and_dependencies_en_es() -> None:
    assert extract_claim_number("1. A hydraulic valve assembly.") == 1
    assert extract_claim_number("Claim 12: A method.") == 12
    assert extract_claim_number("Reivindicación 3. Un dispositivo.") == 3
    assert extract_claim_number("The valve operates at 25 MPa.") is None

    assert extract_claim_dependencies("The assembly according to claims 1 to 3.") == (1, 2, 3)
    assert extract_claim_dependencies("The device of claim 1 or 4.") == (1, 4)
    assert (
        extract_claim_dependencies("El conjunto según las reivindicaciones 1 a 3.") == (1, 2, 3)
    )
    assert extract_claim_dependencies("El dispositivo de la reivindicación 2.") == (2,)


def test_check_claims_detects_broken_dependency_on_synthetic_sdlxliff() -> None:
    parsed = parse_sdlxliff(FIXTURES_DIR / "synthetic_patent.sdlxliff")
    findings = check_claims_segments(parsed.segments)

    check_types = {f.check_type for f in findings}
    assert "CLAIM_DEPENDENCY_INVALID" in check_types
    assert "CLAIM_DEPENDENCY_MISMATCH" in check_types
    assert all(f.severity == Severity.CRITICAL_SCOPE for f in findings)
    assert all(f.location_id == "4" for f in findings)


def test_check_claims_detects_broken_dependency_on_paired_docx() -> None:
    en_doc = parse_docx(FIXTURES_DIR / "synthetic_patent_en.docx")
    es_doc = parse_docx(FIXTURES_DIR / "synthetic_patent_es.docx")

    findings = check_claims_documents(en_doc.blocks, es_doc.blocks)
    check_types = {f.check_type for f in findings}
    assert "CLAIM_DEPENDENCY_INVALID" in check_types
    assert "CLAIM_DEPENDENCY_MISMATCH" in check_types
    assert all(f.location_id == "P-003" for f in findings)


def test_check_claims_flags_gaps_duplicates_and_nonexistent_ref() -> None:
    segments = [
        Segment("1", "1. A valve.", "1. Una válvula."),
        Segment("2", "2. The valve of claim 1.", "3. La válvula según la reivindicación 2."),
        Segment("3", "3. The valve of claim 1.", "3. La válvula de la reivindicación 1."),
    ]
    findings = check_claims_segments(segments)
    types = [f.check_type for f in findings]

    assert "CLAIM_NUMBERING" in types  # gap (expected 2, found 3) and duplicate 3
    assert "CLAIM_DEPENDENCY_MISSING" in types  # claim 3 cites non-existent claim 2
    assert all(f.severity == Severity.CRITICAL_SCOPE for f in findings)


def test_check_claims_passes_valid_range_dependencies() -> None:
    segments = [
        Segment("1", "1. A valve.", "1. Una válvula."),
        Segment("2", "2. The valve of claim 1.", "2. La válvula de la reivindicación 1."),
        Segment(
            "3",
            "3. The valve according to claims 1 or 2.",
            "3. La válvula según las reivindicaciones 1 o 2.",
        ),
    ]
    assert check_claims_segments(segments) == []
