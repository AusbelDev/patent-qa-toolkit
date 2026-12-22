"""Unit and CLI tests for 100% local, CPU-only glossary extraction."""

from __future__ import annotations

import csv
import hashlib
import io
from pathlib import Path

from typer.testing import CliRunner

from patent_qa.checks.glossary import load_glossary
from patent_qa.cli import app
from patent_qa.glossary_extract import (
    extract_glossary_from_docx_pair,
    extract_glossary_from_sdlxliff,
    extract_numeral_anchored_phrases,
    write_glossary_csv,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"
SYNTHETIC_SDLXLIFF = FIXTURES_DIR / "synthetic_patent.sdlxliff"
SYNTHETIC_EN_DOCX = FIXTURES_DIR / "synthetic_patent_en.docx"
SYNTHETIC_ES_DOCX = FIXTURES_DIR / "synthetic_patent_es.docx"

runner = CliRunner()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_extract_numeral_anchored_phrases_bare_and_parenthetical() -> None:
    en_text = (
        "In FIG. 1 (2026), the hydraulic valve operates at 25 MPa over 1,250.5 mm "
        "and includes a housing 10a, a sealing member (102), and an auxiliary spring 16."
    )
    assert extract_numeral_anchored_phrases(en_text) == [
        ("10a", "housing"),
        ("102", "sealing member"),
        ("16", "auxiliary spring"),
    ]

    es_text = (
        "En la Figura 1, la válvula hidráulica opera a 25 MPa "
        "e incluye una carcasa 10a, un elemento de sellado (102) y un resorte auxiliar 16."
    )
    assert extract_numeral_anchored_phrases(es_text) == [
        ("10a", "carcasa"),
        ("102", "elemento de sellado"),
        ("16", "resorte auxiliar"),
    ]


def test_extract_glossary_detects_inconsistent_variants_and_sorts_first(tmp_path: Path) -> None:
    xml_content = """<?xml version="1.0" encoding="utf-8"?>
<xliff xmlns="urn:oasis:names:tc:xliff:document:1.2" version="1.2">
  <file original="inconsistent_terms.docx" source-language="en-US" target-language="es-ES" datatype="x">
    <body>
      <trans-unit id="1">
        <source>1. A hydraulic valve assembly comprising a housing (10) and a sealing member 14.</source>
        <target>1. Un conjunto de válvula hidráulica que comprende una carcasa (10) y un elemento de sellado 14.</target>
      </trans-unit>
      <trans-unit id="2">
        <source>2. The hydraulic valve assembly according to claim 1, wherein the piston 12 engages the sealing member 14.</source>
        <target>2. El conjunto de válvula hidráulica según la reivindicación 1, en donde el pistón 12 acopla el elemento de sellado 14.</target>
      </trans-unit>
      <trans-unit id="3">
        <source>The housing (10) supports the sealing member 14 and the piston 12.</source>
        <target>La carcasa (10) soporta el miembro de cierre 14 y el pistón 12.</target>
      </trans-unit>
    </body>
  </file>
</xliff>
"""
    xliff_path = tmp_path / "inconsistent.sdlxliff"
    xliff_path.write_text(xml_content, encoding="utf-8")

    result = extract_glossary_from_sdlxliff(xliff_path, min_freq=2)
    assert result.term_count == len(result.entries)
    assert result.inconsistency_count == 1

    # First row MUST be the numeral anchor with INCONSISTENT_VARIANT
    first = result.entries[0]
    assert first.source_term == "sealing member"
    assert first.target_term == "elemento de sellado"
    assert first.has_inconsistency is True
    assert "INCONSISTENT_VARIANT" in first.notes
    assert "miembro de cierre" in first.notes

    by_src = {e.source_term: e for e in result.entries}
    assert by_src["housing"].target_term == "carcasa"
    assert by_src["housing"].has_inconsistency is False
    assert by_src["piston"].target_term == "pistón"

    # Strategy 2 recurring claim phrase paired via co-occurrence
    assert "hydraulic valve assembly" in by_src
    assert by_src["hydraulic valve assembly"].strategy == "claim_ngram"
    assert "válvula hidráulica" in by_src["hydraulic valve assembly"].target_term

    # Output CSV must match exact audit glossary schema and round-trip via load_glossary()
    rows = list(csv.DictReader(io.StringIO(result.csv_content)))
    assert list(rows[0].keys()) == ["source_term", "target_term", "forbidden_target", "notes"]
    out_csv = write_glossary_csv(result, tmp_path / "draft_glossary.csv")
    loaded = load_glossary(out_csv)
    assert len(loaded) == result.term_count
    assert loaded[0].source_term == "sealing member"


def test_extract_glossary_from_synthetic_sdlxliff_and_docx_is_read_only() -> None:
    before_xliff = _sha256(SYNTHETIC_SDLXLIFF)
    before_en = _sha256(SYNTHETIC_EN_DOCX)
    before_es = _sha256(SYNTHETIC_ES_DOCX)

    xliff_res = extract_glossary_from_sdlxliff(SYNTHETIC_SDLXLIFF, min_freq=2)
    assert xliff_res.term_count > 0
    xliff_by_src = {e.source_term: e for e in xliff_res.entries}
    assert xliff_by_src["sealing member"].target_term == "miembro de cierre"
    assert xliff_by_src["auxiliary spring"].target_term == "resorte auxiliar"

    docx_res = extract_glossary_from_docx_pair(SYNTHETIC_EN_DOCX, SYNTHETIC_ES_DOCX, min_freq=2)
    assert docx_res.term_count > 0
    docx_by_src = {e.source_term: e for e in docx_res.entries}
    # Numeral-anchored term paired across Track Changes-aware DOCX
    assert docx_by_src["sealing member"].target_term == "miembro de cierre"
    # Unaligned DOCX Strategy 2 recurring n-gram leaves target_term blank for manual fill
    ngram_entries = [e for e in docx_res.entries if e.strategy == "claim_ngram"]
    assert len(ngram_entries) >= 1
    assert all(e.target_term == "" for e in ngram_entries)

    assert _sha256(SYNTHETIC_SDLXLIFF) == before_xliff
    assert _sha256(SYNTHETIC_EN_DOCX) == before_en
    assert _sha256(SYNTHETIC_ES_DOCX) == before_es


def test_cli_extract_glossary_sdlxliff_and_docx(tmp_path: Path) -> None:
    out_xliff_csv = tmp_path / "from_xliff.csv"
    res1 = runner.invoke(
        app,
        [
            "extract-glossary",
            str(SYNTHETIC_SDLXLIFF),
            "--output",
            str(out_xliff_csv),
            "--min-freq",
            "2",
        ],
    )
    assert res1.exit_code == 0, res1.output
    assert out_xliff_csv.is_file()
    assert len(load_glossary(out_xliff_csv)) > 0

    out_docx_csv = tmp_path / "from_docx.csv"
    res2 = runner.invoke(
        app,
        [
            "extract-glossary",
            "--source",
            str(SYNTHETIC_EN_DOCX),
            "--target",
            str(SYNTHETIC_ES_DOCX),
            "--output",
            str(out_docx_csv),
        ],
    )
    assert res2.exit_code == 0, res2.output
    assert out_docx_csv.is_file()
    assert len(load_glossary(out_docx_csv)) > 0


def test_extract_glossary_strips_stop_verbs_and_filters_suffix_wrapper_variants(
    tmp_path: Path,
) -> None:
    xml_content = """<?xml version="1.0" encoding="utf-8"?>
<xliff xmlns="urn:oasis:names:tc:xliff:document:1.2" version="1.2">
  <file original="battery_patent.docx" source-language="en-US" target-language="es-ES" datatype="x">
    <body>
      <trans-unit id="1">
        <source>The cell is housed inside the housing 100 and coupled to the cover plate 200.</source>
        <target>La celda se aloja en la carcasa 100 y puede acoplarse a la placa de cubierta 200.</target>
      </trans-unit>
      <trans-unit id="2">
        <source>A recess can form in the housing 100 while the cover plate 200 seals the opening.</source>
        <target>Un hueco puede formarse en el interior de la carcasa 100 mientras la placa de tapa 200 sella la abertura.</target>
      </trans-unit>
      <trans-unit id="3">
        <source>The housing 100 supports the current collector 1310.</source>
        <target>La carcasa 100 soporta el colector de corriente 1310.</target>
      </trans-unit>
      <trans-unit id="4">
        <source>The current collector 1310 connects to the terminal.</source>
        <target>El colector de corriente 1310 se conecta al terminal.</target>
      </trans-unit>
      <trans-unit id="5">
        <source>The current collector 1310 extends outward.</source>
        <target>El saliente colector de corriente 1310 se extiende hacia afuera.</target>
      </trans-unit>
    </body>
  </file>
</xliff>
"""
    xliff_path = tmp_path / "variants.sdlxliff"
    xliff_path.write_text(xml_content, encoding="utf-8")

    result = extract_glossary_from_sdlxliff(xliff_path, min_freq=2)
    by_src = {e.source_term: e for e in result.entries}

    # Anchor 100: 'interior de la carcasa' is a prepositional suffix wrapper of 'carcasa' -> NOT inconsistent!
    assert by_src["housing"].target_term == "carcasa"
    assert by_src["housing"].has_inconsistency is False
    assert "INCONSISTENT_VARIANT" not in by_src["housing"].notes

    # Anchor 200: 'placa de cubierta' vs 'placa de tapa' -> genuine variant -> FLAGGED!
    assert by_src["cover plate"].has_inconsistency is True
    assert "INCONSISTENT_VARIANT" in by_src["cover plate"].notes
    assert "placa de tapa" in by_src["cover plate"].notes

    # Anchor 1310: 'colector de corriente' vs 'saliente colector de corriente' -> different head noun -> FLAGGED!
    assert by_src["current collector"].target_term == "colector de corriente"
    assert by_src["current collector"].has_inconsistency is True
    assert "saliente colector de corriente" in by_src["current collector"].notes
