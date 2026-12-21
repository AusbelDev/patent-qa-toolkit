"""Read-only, Track Changes-aware lxml parser for .docx archives."""

from __future__ import annotations

import zipfile
from pathlib import Path

from lxml import etree

from patent_qa.models import DocxBlock, DocxParseResult, Finding, Severity

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

# Nodes representing tracked deletions whose text must be excluded from current accepted text.
_DELETION_TAGS: frozenset[str] = frozenset({"del", "delText", "moveFrom"})

# Nodes representing tracked insertions whose text must be included in current accepted text.
_INSERTION_TAGS: frozenset[str] = frozenset({"ins", "moveTo"})

# Non-prose property/field-instruction subtrees to skip when extracting paragraph text.
_SKIP_TAGS: frozenset[str] = frozenset(
    {
        "pPr",
        "rPr",
        "tblPr",
        "tblGrid",
        "trPr",
        "tcPr",
        "instrText",
        "fldChar",
        "bookmarkStart",
        "bookmarkEnd",
        "proofErr",
        "commentRangeStart",
        "commentRangeEnd",
        "commentReference",
    }
)


def _local_name(tag: object) -> str:
    """Return the local XML tag name without namespace prefix, or empty string for non-elements."""
    if not isinstance(tag, str):
        return ""
    if tag.startswith("{"):
        return tag.rsplit("}", 1)[1]
    return tag


def _extract_paragraph_text(p_elem: etree._Element) -> tuple[str, bool]:
    """Extract accepted text from a <w:p> element while honoring Track Changes.

    - Includes text inside w:ins (and flags has_tracked_changes=True).
    - Excludes text inside w:del / w:delText (and flags has_tracked_changes=True).
    """
    parts: list[str] = []
    has_tracked_changes = False

    def _walk(node: etree._Element) -> None:
        nonlocal has_tracked_changes
        for child in node:
            local = _local_name(child.tag)
            if not local or local in _SKIP_TAGS:
                continue
            if local in _DELETION_TAGS:
                has_tracked_changes = True
                continue
            if local in _INSERTION_TAGS:
                has_tracked_changes = True
                _walk(child)
                continue
            if local == "t":
                if child.text:
                    parts.append(child.text)
                continue
            if local == "tab":
                parts.append("\t")
                continue
            if local in {"br", "cr"}:
                parts.append("\n")
                continue
            _walk(child)

    _walk(p_elem)
    text = "".join(parts).strip()
    return text, has_tracked_changes


def parse_docx(path: str | Path) -> DocxParseResult:
    """Parse a .docx file strictly read-only directly from word/document.xml.

    Extracts body paragraphs (w:body/w:p) and table cells (w:tbl//w:tc/w:p)
    in document order with deterministic location IDs (P-001, T1-R2-C1).

    Args:
        path: Path to the input .docx file (opened read-only, never modified).

    Returns:
        DocxParseResult with ordered DocxBlocks, Track Changes flag, and INFO finding if present.
    """
    file_path = Path(path)
    with zipfile.ZipFile(file_path, mode="r") as archive:
        if "word/document.xml" not in archive.namelist():
            raise ValueError(f"Invalid .docx archive (missing word/document.xml): {file_path}")
        xml_bytes = archive.read("word/document.xml")

    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    root = etree.fromstring(xml_bytes, parser=parser)

    body = root.find(f"{{{W_NS}}}body")
    if body is None:
        return DocxParseResult()

    blocks: list[DocxBlock] = []
    tracked_locations: list[str] = []
    any_tracked_changes = False
    para_counter = 0
    table_counter = 0

    def _process_table(tbl_elem: etree._Element) -> None:
        nonlocal table_counter, any_tracked_changes
        table_counter += 1
        t_idx = table_counter

        rows = tbl_elem.findall(f"{{{W_NS}}}tr")
        for r_idx, row in enumerate(rows, start=1):
            cells = row.findall(f"{{{W_NS}}}tc")
            for c_idx, cell in enumerate(cells, start=1):
                extracted_cell_paras: list[tuple[str, bool]] = []
                cell_had_tc = False
                for cell_p in cell.findall(f"{{{W_NS}}}p"):
                    text, has_tc = _extract_paragraph_text(cell_p)
                    if has_tc:
                        any_tracked_changes = True
                        cell_had_tc = True
                    if text:
                        extracted_cell_paras.append((text, has_tc))

                if not extracted_cell_paras:
                    if cell_had_tc:
                        tracked_locations.append(f"T{t_idx}-R{r_idx}-C{c_idx}")
                    continue

                multi_para = len(extracted_cell_paras) > 1
                for p_idx, (text, has_tc) in enumerate(extracted_cell_paras, start=1):
                    loc_id = (
                        f"T{t_idx}-R{r_idx}-C{c_idx}-P{p_idx}"
                        if multi_para
                        else f"T{t_idx}-R{r_idx}-C{c_idx}"
                    )
                    blocks.append(
                        DocxBlock(
                            location_id=loc_id,
                            text=text,
                            is_table_cell=True,
                            has_tracked_changes=has_tc,
                        )
                    )
                    if has_tc:
                        tracked_locations.append(loc_id)

    def _process_container(container: etree._Element) -> None:
        nonlocal para_counter, any_tracked_changes
        for child in container:
            local = _local_name(child.tag)
            if local == "p":
                text, has_tc = _extract_paragraph_text(child)
                if has_tc:
                    any_tracked_changes = True
                if text:
                    para_counter += 1
                    loc_id = f"P-{para_counter:03d}"
                    blocks.append(
                        DocxBlock(
                            location_id=loc_id,
                            text=text,
                            is_table_cell=False,
                            has_tracked_changes=has_tc,
                        )
                    )
                    if has_tc:
                        tracked_locations.append(loc_id)
                elif has_tc:
                    tracked_locations.append(f"P-deleted-after-{para_counter:03d}")
            elif local == "tbl":
                _process_table(child)
            elif local == "sdt":
                sdt_content = child.find(f"{{{W_NS}}}sdtContent")
                if sdt_content is not None:
                    _process_container(sdt_content)

    _process_container(body)

    findings: list[Finding] = []
    if any_tracked_changes:
        loc_summary = ", ".join(tracked_locations) if tracked_locations else "document body"
        findings.append(
            Finding(
                severity=Severity.INFO,
                check_type="TRACKED_CHANGES",
                location_id="DOC",
                source_quote="",
                target_quote="",
                message=(
                    f"Word Track Changes (w:ins/w:del) detected at: {loc_summary}. "
                    "Inserted text was included and deleted text was excluded."
                ),
            )
        )

    return DocxParseResult(
        blocks=blocks,
        has_tracked_changes=any_tracked_changes,
        findings=findings,
    )
