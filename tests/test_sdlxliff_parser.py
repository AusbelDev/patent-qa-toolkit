"""Unit tests for the read-only .sdlxliff parser."""

from __future__ import annotations

import hashlib
from pathlib import Path

from patent_qa.models import Severity
from patent_qa.parsers.sdlxliff import parse_sdlxliff

FIXTURES_DIR = Path(__file__).parent / "fixtures"
SYNTHETIC_SDLXLIFF = FIXTURES_DIR / "synthetic_patent.sdlxliff"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_parse_sdlxliff_is_strictly_read_only() -> None:
    before = _sha256(SYNTHETIC_SDLXLIFF)
    parse_sdlxliff(SYNTHETIC_SDLXLIFF)
    after = _sha256(SYNTHETIC_SDLXLIFF)
    assert before == after


def test_parse_sdlxliff_extracts_segments_and_metadata() -> None:
    result = parse_sdlxliff(SYNTHETIC_SDLXLIFF)
    assert result.source_language == "en-US"
    assert result.target_language == "es-ES"
    by_id = {seg.segment_id: seg for seg in result.segments}

    assert [seg.segment_id for seg in result.segments] == [
        "1",
        "2",
        "3",
        "4",
        "5",
        "6",
        "7",
        "tu-fallback",
    ]

    # Segment 1: inline <g>, <x/>, <ph> flattened without losing whitespace or leaking native codes
    seg1 = by_id["1"]
    assert seg1.source_text == "The pressure valve includes a housing 10a and a movable piston 12."
    assert seg1.target_text == "La válvula de presión incluye una carcasa 10b y un pistón 12 móvil."
    assert "{fmt}" not in seg1.source_text
    assert "{fmt}" not in seg1.target_text
    assert seg1.is_locked is False
    assert seg1.confirmation_status == "Translated"

    # Segment 2: unit mismatch + valid locale formatting present verbatim
    seg2 = by_id["2"]
    assert "25 MPa" in seg2.source_text
    assert "1,250.5 mm" in seg2.source_text
    assert "25 psi" in seg2.target_text
    assert "1.250,5 mm" in seg2.target_text

    # Segment 3 & 4: glossary violation and broken claim dependency present verbatim
    assert "comprising" in by_id["3"].source_text
    assert "consiste en" in by_id["3"].target_text
    assert "according to claim 1" in by_id["4"].source_text
    assert "según la reivindicación 2" in by_id["4"].target_text

    # Locked segments metadata
    assert by_id["6"].is_locked is True
    assert by_id["6"].confirmation_status == "ApprovedSignOff"
    assert by_id["7"].is_locked is True
    assert by_id["7"].target_text == ""


def test_parse_sdlxliff_fallback_without_seg_source_and_bpt_ept() -> None:
    result = parse_sdlxliff(SYNTHETIC_SDLXLIFF)
    by_id = {seg.segment_id: seg for seg in result.segments}

    fallback = by_id["tu-fallback"]
    assert fallback.source_text == "The auxiliary spring 16 biases the piston 12."
    assert fallback.target_text == "El resorte auxiliar 16 empuja el pistón 12."
    assert "<b>" not in fallback.source_text
    assert "</b>" not in fallback.target_text
    assert fallback.is_locked is False
    assert fallback.confirmation_status is None


def test_parse_sdlxliff_flags_critical_omission_only_on_unlocked_empty_target() -> None:
    result = parse_sdlxliff(SYNTHETIC_SDLXLIFF)

    # Segment 5 is unlocked with empty target -> MUST emit CRITICAL_OMISSION.
    # Segment 7 is locked with empty target -> MUST NOT emit CRITICAL_OMISSION.
    assert len(result.findings) == 1
    finding = result.findings[0]
    assert finding.severity == Severity.CRITICAL_SCOPE
    assert finding.check_type == "CRITICAL_OMISSION"
    assert finding.location_id == "5"
    assert finding.source_quote == "FIG. 1 illustrates a cross-sectional view of the valve assembly."
    assert finding.target_quote == ""


def test_parse_sdlxliff_nested_mrk_inside_g_and_translate_no(tmp_path: Path) -> None:
    xml_content = """<?xml version="1.0" encoding="utf-8"?>
<xliff xmlns="urn:oasis:names:tc:xliff:document:1.2"
       xmlns:sdl="http://sdl.com/FileTypes/SdlXliff/1.0"
       version="1.2">
  <file original="nested.docx" source-language="en-US" target-language="es-ES" datatype="x">
    <body>
      <trans-unit id="tu-nested">
        <seg-source><g id="1"><mrk mtype="seg" mid="10">Valve <g id="2">10a</g> body.</mrk></g></seg-source>
        <target><g id="1"><mrk mtype="seg" mid="10">Cuerpo de válvula <g id="2">10a</g>.</mrk></g></target>
      </trans-unit>
      <trans-unit id="tu-nolock" translate="no">
        <source>DO-NOT-TOUCH</source>
        <target></target>
      </trans-unit>
    </body>
  </file>
</xliff>
"""
    sample = tmp_path / "nested.sdlxliff"
    sample.write_text(xml_content, encoding="utf-8")

    result = parse_sdlxliff(sample)
    assert len(result.segments) == 2
    assert result.segments[0].segment_id == "10"
    assert result.segments[0].source_text == "Valve 10a body."
    assert result.segments[0].target_text == "Cuerpo de válvula 10a."
    assert result.segments[1].segment_id == "tu-nolock"
    assert result.segments[1].is_locked is True
    assert result.findings == []


def test_sdlxliff_audit_auto_detects_es_to_en_language_direction(tmp_path: Path) -> None:
    from patent_qa.checks import run_sdlxliff_audit

    es_en_xml = """<?xml version="1.0" encoding="utf-8"?>
<xliff xmlns="urn:oasis:names:tc:xliff:document:1.2" version="1.2">
  <file original="patente_es.docx" source-language="es-ES" target-language="en-US" datatype="x">
    <body>
      <trans-unit id="1">
        <source>La carrera de la válvula 10a es de 1.250 mm con tolerancia de 1,250 mm.</source>
        <target>The stroke of valve 10a is 1250 mm with a tolerance of 1.25 mm.</target>
      </trans-unit>
    </body>
  </file>
</xliff>
"""
    xliff_path = tmp_path / "es_to_en.sdlxliff"
    xliff_path.write_text(es_en_xml, encoding="utf-8")

    report = run_sdlxliff_audit(xliff_path)
    assert report.findings == []
