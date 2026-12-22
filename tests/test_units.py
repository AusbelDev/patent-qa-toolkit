"""Unit tests for numeric normalization and physical unit preservation."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from patent_qa.checks.units import (
    check_units_documents,
    check_units_segments,
    normalize_number,
)
from patent_qa.models import Segment, Severity
from patent_qa.parsers.docx_parser import parse_docx
from patent_qa.parsers.sdlxliff import parse_sdlxliff

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def test_normalize_number_locale_variants() -> None:
    assert normalize_number("1,250.5", "en") == Decimal("1250.5")
    assert normalize_number("1.250,5", "es") == Decimal("1250.5")
    assert normalize_number("1 250,5", "es") == Decimal("1250.5")
    assert normalize_number("1\u00a0250,5", "es") == Decimal("1250.5")
    assert normalize_number("1,250,000", "en") == Decimal("1250000")
    assert normalize_number("1.250.000", "es") == Decimal("1250000")
    assert normalize_number("0.25", "en") == Decimal("0.25")
    assert normalize_number("0,25", "es") == Decimal("0.25")


def test_check_units_on_synthetic_sdlxliff_flags_unit_change_without_locale_false_positive() -> None:
    parsed = parse_sdlxliff(FIXTURES_DIR / "synthetic_patent.sdlxliff")
    findings = check_units_segments(parsed.segments)

    # Only 25 MPa -> 25 psi should be flagged; 1,250.5 mm -> 1.250,5 mm MUST NOT trigger a finding.
    assert len(findings) == 1
    finding = findings[0]
    assert finding.severity == Severity.UNIT_OR_MATH
    assert finding.check_type == "UNIT_MISMATCH"
    assert finding.location_id == "2"
    assert "25 MPa" in finding.message
    assert "25 psi" in finding.message


def test_check_units_on_paired_docx() -> None:
    en_doc = parse_docx(FIXTURES_DIR / "synthetic_patent_en.docx")
    es_doc = parse_docx(FIXTURES_DIR / "synthetic_patent_es.docx")

    findings = check_units_documents(en_doc.blocks, es_doc.blocks)
    assert len(findings) == 1
    assert findings[0].severity == Severity.UNIT_OR_MATH
    assert findings[0].check_type == "UNIT_MISMATCH"
    assert findings[0].location_id == "T1-R2-C2"
    assert "25 MPa" in findings[0].message
    assert "25 psi" in findings[0].message


def test_check_units_handles_unicode_micro_percent_temp_and_number_change() -> None:
    valid_segments = [
        Segment("1", "Tolerance is 15 µm at 80 °C and 99.5%.", "Tolerancia de 15 μm a 80 °C y 99,5 %."),
        Segment("2", "Stroke is 1,250.5 mm at 12 V.", "La carrera es 1 250,5 mm a 12 V."),
        Segment("3", "Compression ratio is 3.14.", "La relación de compresión es 3,14."),
    ]
    assert check_units_segments(valid_segments) == []

    altered = [
        Segment("4", "Pressure reaches 150 kPa at 45.5 °C.", "La presión alcanza 150 kPa a 45,8 °C."),
        Segment("5", "Compression ratio is 3.14.", "La relación de compresión es 3,19."),
    ]
    findings = check_units_segments(altered)
    assert len(findings) == 2
    assert all(f.severity == Severity.UNIT_OR_MATH for f in findings)
    assert all(f.check_type == "NUMBER_MISMATCH" for f in findings)


def test_check_units_es_to_en_ambiguous_three_digit_separators() -> None:
    # Spanish source -> English target:
    # "1.250 mm" (1250) -> "1250 mm" and "1,250 mm" (1.25) -> "1.25 mm" MUST NOT false-positive.
    es_to_en_segments = [
        Segment("1", "La longitud es de 1.250 mm.", "The length is 1250 mm."),
        Segment("2", "El espesor es de 1,250 mm.", "The thickness is 1.25 mm."),
        Segment("3", "La carrera es de 1.250,5 mm a 25 MPa.", "The stroke is 1,250.5 mm at 25 MPa."),
    ]
    assert check_units_segments(es_to_en_segments, source_locale="es", target_locale="en") == []
