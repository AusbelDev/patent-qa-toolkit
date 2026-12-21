"""Unit tests for the read-only, Track Changes-aware .docx parser."""

from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path

import pytest

from patent_qa.models import Severity
from patent_qa.parsers.docx_parser import parse_docx

FIXTURES_DIR = Path(__file__).parent / "fixtures"
SYNTHETIC_EN_DOCX = FIXTURES_DIR / "synthetic_patent_en.docx"
SYNTHETIC_ES_DOCX = FIXTURES_DIR / "synthetic_patent_es.docx"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_parse_docx_is_strictly_read_only() -> None:
    en_before = _sha256(SYNTHETIC_EN_DOCX)
    es_before = _sha256(SYNTHETIC_ES_DOCX)

    parse_docx(SYNTHETIC_EN_DOCX)
    parse_docx(SYNTHETIC_ES_DOCX)

    assert _sha256(SYNTHETIC_EN_DOCX) == en_before
    assert _sha256(SYNTHETIC_ES_DOCX) == es_before


def test_parse_clean_en_docx_document_order_and_ids() -> None:
    result = parse_docx(SYNTHETIC_EN_DOCX)

    assert result.has_tracked_changes is False
    assert result.findings == []

    # Document order: P-001, then table T1 cells, then P-002 and P-003
    assert [b.location_id for b in result.blocks] == [
        "P-001",
        "T1-R1-C1",
        "T1-R1-C2",
        "T1-R2-C1",
        "T1-R2-C2",
        "T1-R3-C1",
        "T1-R3-C2",
        "P-002",
        "P-003",
    ]

    by_id = {b.location_id: b for b in result.blocks}
    assert by_id["P-001"].text == "The pressure valve includes a housing 10a and a movable piston 12."
    assert by_id["P-001"].is_table_cell is False
    assert by_id["T1-R2-C2"].text == "25 MPa"
    assert by_id["T1-R2-C2"].is_table_cell is True
    assert by_id["T1-R3-C2"].text == "1,250.5 mm"
    assert by_id["P-002"].text.startswith("1. A hydraulic valve assembly comprising")
    assert by_id["P-003"].text.startswith("2. The hydraulic valve assembly according to claim 1")


def test_parse_es_docx_handles_track_changes_ins_and_del() -> None:
    result = parse_docx(SYNTHETIC_ES_DOCX)

    assert result.has_tracked_changes is True
    assert len(result.findings) == 1
    finding = result.findings[0]
    assert finding.severity == Severity.INFO
    assert finding.check_type == "TRACKED_CHANGES"
    assert finding.location_id == "DOC"
    assert "P-001" in finding.message
    assert "T1-R2-C2" in finding.message

    by_id = {b.location_id: b for b in result.blocks}

    # P-001: w:del ("caja obsoleta 10a") excluded; w:ins ("carcasa 10b") included
    p1 = by_id["P-001"]
    assert p1.text == "La válvula de presión incluye una carcasa 10b y un pistón 12 móvil."
    assert "caja obsoleta" not in p1.text
    assert "10a" not in p1.text
    assert p1.has_tracked_changes is True

    # T1-R2-C2: w:del ("MPa") excluded; w:ins ("psi") included
    cell = by_id["T1-R2-C2"]
    assert cell.text == "25 psi"
    assert "MPa" not in cell.text
    assert cell.has_tracked_changes is True

    # Unchanged blocks report has_tracked_changes=False
    assert by_id["T1-R3-C2"].text == "1.250,5 mm"
    assert by_id["T1-R3-C2"].has_tracked_changes is False
    assert by_id["P-003"].has_tracked_changes is False


def test_parse_docx_raises_on_missing_document_xml(tmp_path: Path) -> None:
    bad_docx = tmp_path / "broken.docx"
    with zipfile.ZipFile(bad_docx, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")

    with pytest.raises(ValueError, match="missing word/document.xml"):
        parse_docx(bad_docx)


def test_parse_docx_multi_paragraph_cell_and_fully_deleted_paragraph(tmp_path: Path) -> None:
    doc_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>
    <w:p>
      <w:del w:id="1" w:author="Reviewer"><w:r><w:delText>Entirely removed paragraph</w:delText></w:r></w:del>
    </w:p>
    <w:tbl>
      <w:tr>
        <w:tc>
          <w:p><w:r><w:t>Line one</w:t></w:r></w:p>
          <w:p><w:r><w:t>Line two</w:t></w:r></w:p>
        </w:tc>
      </w:tr>
    </w:tbl>
  </w:body>
</w:document>
"""
    docx_path = tmp_path / "edge.docx"
    with zipfile.ZipFile(docx_path, "w") as zf:
        zf.writestr("word/document.xml", doc_xml)

    result = parse_docx(docx_path)
    assert result.has_tracked_changes is True
    assert len(result.findings) == 1
    assert [b.location_id for b in result.blocks] == ["T1-R1-C1-P1", "T1-R1-C1-P2"]
    assert [b.text for b in result.blocks] == ["Line one", "Line two"]
