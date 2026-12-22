"""Unit tests for the CSV glossary terminology enforcement check."""

from __future__ import annotations

from pathlib import Path

import pytest

from patent_qa.checks.glossary import (
    GlossaryEntry,
    check_glossary_documents,
    check_glossary_segments,
    load_glossary,
)
from patent_qa.models import DocxBlock, Segment, Severity
from patent_qa.parsers.docx_parser import parse_docx
from patent_qa.parsers.sdlxliff import parse_sdlxliff

FIXTURES_DIR = Path(__file__).parent / "fixtures"
GLOSSARY_CSV = FIXTURES_DIR / "glossary.csv"


def test_load_glossary_parses_pipe_delimited_forbidden_terms() -> None:
    entries = load_glossary(GLOSSARY_CSV)
    assert len(entries) == 3
    assert entries[0].source_term == "comprising"
    assert entries[0].target_term == "comprende"
    assert entries[0].forbidden_targets == ("consiste en", "compuesto únicamente por")


def test_check_glossary_on_synthetic_sdlxliff() -> None:
    entries = load_glossary(GLOSSARY_CSV)
    parsed = parse_sdlxliff(FIXTURES_DIR / "synthetic_patent.sdlxliff")
    findings = check_glossary_segments(parsed.segments, entries)

    # Seg 3: comprising -> missing 'comprende' + forbidden 'consiste en';
    #        sealing member -> missing 'elemento de sellado' + forbidden 'miembro de cierre'
    # Seg 4: sealing member -> missing 'elemento de sellado' + forbidden 'miembro de cierre'
    assert all(f.severity == Severity.TERMINOLOGY for f in findings)
    seg3 = [f for f in findings if f.location_id == "3"]
    seg4 = [f for f in findings if f.location_id == "4"]
    assert {f.check_type for f in seg3} == {"GLOSSARY_MISSING_TERM", "GLOSSARY_FORBIDDEN_TERM"}
    assert len(seg3) == 4
    assert len(seg4) == 2


def test_check_glossary_on_paired_docx() -> None:
    entries = load_glossary(GLOSSARY_CSV)
    en_doc = parse_docx(FIXTURES_DIR / "synthetic_patent_en.docx")
    es_doc = parse_docx(FIXTURES_DIR / "synthetic_patent_es.docx")

    findings = check_glossary_documents(en_doc.blocks, es_doc.blocks, entries)
    assert all(f.severity == Severity.TERMINOLOGY for f in findings)
    types = {f.check_type for f in findings}
    assert types == {"GLOSSARY_MISSING_TERM", "GLOSSARY_FORBIDDEN_TERM"}
    # 'housing' -> 'carcasa' is translated correctly in ES docx (after Track Changes accepted!)
    assert not any("'housing'" in f.message for f in findings)


def test_glossary_respects_word_boundaries_and_utf8_bom(tmp_path: Path) -> None:
    bom_csv = tmp_path / "bom_glossary.csv"
    bom_csv.write_bytes(
        "\ufeffsource_term,target_term,forbidden_target,notes\n"
        "seal,sello,cierre,Exact word boundary\n".encode("utf-8")
    )
    entries = load_glossary(bom_csv)
    assert len(entries) == 1

    # "sealing" must NOT match "seal"
    segments = [
        Segment("1", "The sealing surface is smooth.", "La superficie de sellado es lisa."),
        Segment("2", "A SEAL prevents leakage.", "Un sello evita fugas."),
    ]
    assert check_glossary_segments(segments, entries) == []


def test_load_glossary_rejects_missing_columns(tmp_path: Path) -> None:
    bad_csv = tmp_path / "bad.csv"
    bad_csv.write_text("source_term,target_term\nvalve,válvula\n", encoding="utf-8")
    with pytest.raises(ValueError, match="missing required column"):
        load_glossary(bad_csv)


def test_check_glossary_empty_entries_returns_no_findings() -> None:
    segments = [Segment("1", "Valve housing.", "Carcasa de válvula.")]
    assert check_glossary_segments(segments, [GlossaryEntry("", "", (), "")]) == []
    # Row with source_term only (both target_term and forbidden_target blank) is also skipped
    assert check_glossary_segments(segments, [GlossaryEntry("valve", "", (), "draft")]) == []


def test_cross_forbidden_conflict_emits_single_info_and_skips_unaligned_docx_spam() -> None:
    entries = [
        GlossaryEntry("cover plate", "placa de cubierta", ("tapa",), "Cover term"),
        GlossaryEntry("lid", "tapa", (), "Valid term for lid"),
        GlossaryEntry("sealing member", "elemento de sellado", ("miembro de cierre",), ""),
    ]
    src_blocks = [
        DocxBlock("P-001", "The cover plate closes the lid."),
        DocxBlock("P-002", "A sealing member is installed."),
    ]
    tgt_blocks = [
        DocxBlock("P-001", "La placa de cubierta cierra la tapa."),
        DocxBlock("P-002", "La tapa tiene un miembro de cierre."),
    ]

    findings = check_glossary_documents(src_blocks, tgt_blocks, entries)
    conflicts = [f for f in findings if f.check_type == "GLOSSARY_CONFLICT"]
    forbidden = [f for f in findings if f.check_type == "GLOSSARY_FORBIDDEN_TERM"]

    assert len(conflicts) == 1
    assert conflicts[0].severity == Severity.INFO
    assert "'tapa'" in conflicts[0].message

    # 'tapa' MUST NOT spam GLOSSARY_FORBIDDEN_TERM, while genuine 'miembro de cierre' IS flagged
    assert len(forbidden) == 1
    assert "'miembro de cierre'" in forbidden[0].message
    # Unaligned DOCX forbidden hit leaves source_quote empty (renders as — in Markdown)
    assert forbidden[0].source_quote == ""


def test_spanish_inflection_and_whitespace_matching_for_missing_term() -> None:
    entries = [
        GlossaryEntry("sealing member", "elemento  de  sellado", (), ""),
        GlossaryEntry("current collector", "colector de corriente", (), ""),
        GlossaryEntry("connection", "conexión", (), ""),
    ]
    segments = [
        Segment("1", "The sealing member works.", "Los elementos de sellados funcionan."),
        Segment("2", "The current collector connects.", "Los colectores de corriente conectan."),
        Segment("3", "The connection is tight.", "Las conexiones son herméticas."),
    ]
    assert check_glossary_segments(segments, entries) == []


def test_pipe_delimited_target_term_or_logic_and_duplicate_row_merging(tmp_path: Path) -> None:
    entry = GlossaryEntry(
        source_term="integrally formed",
        target_term="formado integralmente | formarse de forma integral | ",
        forbidden_targets=(),
        notes="Either phrasing is acceptable",
    )
    assert entry.target_terms == ("formado integralmente", "formarse de forma integral")

    # Passes when ONLY the second variant is present (segment & paired DOCX)
    seg_pass = [
        Segment(
            "1",
            "The tab is integrally formed with the plate.",
            "La pestaña puede formarse de forma integral con la placa.",
        )
    ]
    assert check_glossary_segments(seg_pass, [entry]) == []
    assert (
        check_glossary_documents(
            [DocxBlock("P-001", "The tab is integrally formed with the plate.")],
            [DocxBlock("P-001", "La pestaña puede formarse de forma integral con la placa.")],
            [entry],
        )
        == []
    )

    # Fails when NEITHER variant is present
    seg_fail = [
        Segment(
            "1",
            "The tab is integrally formed with the plate.",
            "La pestaña está unida por separado con la placa.",
        )
    ]
    fail_findings = check_glossary_segments(seg_fail, [entry])
    assert len(fail_findings) == 1
    assert fail_findings[0].check_type == "GLOSSARY_MISSING_TERM"
    assert "'formado integralmente'" in fail_findings[0].message
    assert "'formarse de forma integral'" in fail_findings[0].message

    # Duplicate source_term rows in glossary.csv merge target_term & forbidden_target lists
    dup_csv = tmp_path / "merged_glossary.csv"
    dup_csv.write_text(
        "source_term,target_term,forbidden_target,notes\n"
        "integrally formed,formado integralmente,unido por separado,Row 1\n"
        "Integrally Formed,formarse de forma integral,pegado aparte,Row 2\n"
        "housing,carcasa|bastidor,caja,Body\n"
        "case,estuche,bastidor|envoltura,Case\n",
        encoding="utf-8",
    )
    loaded = load_glossary(dup_csv)
    assert len(loaded) == 3
    merged_if = loaded[0]
    assert merged_if.target_terms == ("formado integralmente", "formarse de forma integral")
    assert merged_if.forbidden_targets == ("unido por separado", "pegado aparte")
    assert check_glossary_segments(seg_pass, loaded) == []

    # Cross-forbidden conflict guard checks individual pipe-delimited variants ('bastidor')
    doc_findings = check_glossary_documents(
        [DocxBlock("P-001", "The housing holds the case.")],
        [DocxBlock("P-001", "El bastidor aloja el estuche.")],
        loaded,
    )
    conflicts = [f for f in doc_findings if f.check_type == "GLOSSARY_CONFLICT"]
    forbidden = [f for f in doc_findings if f.check_type == "GLOSSARY_FORBIDDEN_TERM"]
    assert len(conflicts) == 1
    assert "'bastidor'" in conflicts[0].message
    assert forbidden == []
