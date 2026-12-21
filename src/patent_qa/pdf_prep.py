"""CPU-only Docling PDF preprocessing wrapper with clean Markdown and DOCX export."""

from __future__ import annotations

import re
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from lxml import etree

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
XML_NS = "http://www.w3.org/XML/1998/namespace"

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_TABLE_SEP_RE = re.compile(r"^\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?$")
_NUMBERED_OR_BULLET_RE = re.compile(r"^(?:\d+[.)]\s+|[-*+]\s+)")

_CONTENT_TYPES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
</Types>
"""

_ROOT_RELS_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>
"""

_DOCUMENT_RELS_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>
"""

_STYLES_XML = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="{W_NS}">
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal">
    <w:name w:val="Normal"/>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading1">
    <w:name w:val="heading 1"/>
    <w:basedOn w:val="Normal"/>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading2">
    <w:name w:val="heading 2"/>
    <w:basedOn w:val="Normal"/>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading3">
    <w:name w:val="heading 3"/>
    <w:basedOn w:val="Normal"/>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading4">
    <w:name w:val="heading 4"/>
    <w:basedOn w:val="Normal"/>
  </w:style>
</w:styles>
"""


class PdfExportFormat(StrEnum):
    """Supported output formats for PDF preprocessing."""

    MD = "md"
    DOCX = "docx"
    BOTH = "both"


class PdfPrepDependencyError(ImportError):
    """Raised when the optional CPU-only Docling dependency is not installed."""


@dataclass(frozen=True, slots=True)
class PdfPrepResult:
    """Result returned by CPU-only PDF preprocessing."""

    input_pdf: Path
    markdown: str
    written_paths: list[Path] = field(default_factory=list)
    ocr_enabled: bool = False


def _build_docling_converter(ocr: bool = False) -> Any:
    """Construct a CPU-only Docling DocumentConverter with OCR disabled by default."""
    try:
        from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption
    except ImportError as exc:
        raise PdfPrepDependencyError(
            "Optional dependency 'docling' is not installed. "
            "Install the CPU-only PDF extra with: uv sync --extra pdf "
            "(or: pip install 'patent-qa-toolkit[pdf]')."
        ) from exc

    pipeline_options = PdfPipelineOptions(
        do_ocr=ocr,
        do_table_structure=True,
        accelerator_options=AcceleratorOptions(device=AcceleratorDevice.CPU),
    )
    return DocumentConverter(
        format_options={
            InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline_options),
        }
    )


def _append_paragraph(parent: etree._Element, text: str, style_id: str | None = None) -> None:
    p = etree.SubElement(parent, f"{{{W_NS}}}p")
    if style_id:
        p_pr = etree.SubElement(p, f"{{{W_NS}}}pPr")
        etree.SubElement(p_pr, f"{{{W_NS}}}pStyle", {f"{{{W_NS}}}val": style_id})
    r = etree.SubElement(p, f"{{{W_NS}}}r")
    t = etree.SubElement(r, f"{{{W_NS}}}t")
    if text.startswith(" ") or text.endswith(" "):
        t.set(f"{{{XML_NS}}}space", "preserve")
    t.text = text


def _split_md_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _is_table_line(line: str) -> bool:
    stripped = line.strip()
    return stripped.startswith("|") and stripped.endswith("|") and stripped.count("|") >= 2


def markdown_to_docx(markdown: str, output_path: str | Path) -> Path:
    """Write structured Markdown (headings, claims, paragraphs, pipe tables) to a clean .docx file."""
    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)

    doc_el = etree.Element(f"{{{W_NS}}}document", nsmap={"w": W_NS})
    body = etree.SubElement(doc_el, f"{{{W_NS}}}body")

    lines = markdown.splitlines()
    para_buf: list[str] = []

    def _flush_para() -> None:
        if para_buf:
            _append_paragraph(body, " ".join(para_buf).strip())
            para_buf.clear()

    idx = 0
    total = len(lines)
    while idx < total:
        raw_line = lines[idx]
        stripped = raw_line.strip()

        if not stripped:
            _flush_para()
            idx += 1
            continue

        heading_match = _HEADING_RE.match(stripped)
        if heading_match:
            _flush_para()
            level = min(len(heading_match.group(1)), 4)
            _append_paragraph(body, heading_match.group(2).strip(), style_id=f"Heading{level}")
            idx += 1
            continue

        if _is_table_line(stripped):
            _flush_para()
            table_rows: list[list[str]] = []
            while idx < total and _is_table_line(lines[idx]):
                row_line = lines[idx].strip()
                if not _TABLE_SEP_RE.match(row_line):
                    table_rows.append(_split_md_table_row(row_line))
                idx += 1

            if table_rows:
                tbl = etree.SubElement(body, f"{{{W_NS}}}tbl")
                for row_cells in table_rows:
                    tr = etree.SubElement(tbl, f"{{{W_NS}}}tr")
                    for cell_text in row_cells:
                        tc = etree.SubElement(tr, f"{{{W_NS}}}tc")
                        _append_paragraph(tc, cell_text)
            continue

        # Keep numbered claims and bullet lines as distinct paragraphs to preserve structure.
        if _NUMBERED_OR_BULLET_RE.match(stripped):
            _flush_para()
            _append_paragraph(body, stripped)
            idx += 1
            continue

        para_buf.append(stripped)
        idx += 1

    _flush_para()

    document_xml = etree.tostring(
        doc_el,
        xml_declaration=True,
        encoding="UTF-8",
        standalone=True,
    )

    with zipfile.ZipFile(dest, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", _CONTENT_TYPES_XML)
        archive.writestr("_rels/.rels", _ROOT_RELS_XML)
        archive.writestr("word/_rels/document.xml.rels", _DOCUMENT_RELS_XML)
        archive.writestr("word/styles.xml", _STYLES_XML)
        archive.writestr("word/document.xml", document_xml)

    return dest


def prep_pdf(
    pdf_path: str | Path,
    output_dir: str | Path,
    *,
    ocr: bool = False,
    fmt: PdfExportFormat = PdfExportFormat.MD,
    converter_factory: Callable[[bool], Any] | None = None,
) -> PdfPrepResult:
    """Convert a patent PDF into clean Markdown and/or DOCX using CPU-only Docling.

    Strictly read-only on the input PDF; all outputs are written to output_dir.

    Args:
        pdf_path: Path to the source PDF file (never modified).
        output_dir: Destination directory for converted output file(s).
        ocr: Enable Docling OCR (default False for fast digital PDF conversion).
        fmt: Output format (md, docx, or both).
        converter_factory: Optional factory(ocr) -> converter for dependency injection/testing.

    Returns:
        PdfPrepResult containing extracted Markdown and written output path(s).
    """
    source_pdf = Path(pdf_path)
    if not source_pdf.is_file():
        raise FileNotFoundError(f"Input PDF file not found: {source_pdf}")
    if source_pdf.suffix.lower() != ".pdf":
        raise ValueError(f"Expected a .pdf input file, got: {source_pdf.name}")

    factory = converter_factory or _build_docling_converter
    converter = factory(ocr)
    conversion = converter.convert(str(source_pdf))
    markdown = str(conversion.document.export_to_markdown())

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    if fmt in (PdfExportFormat.MD, PdfExportFormat.BOTH):
        md_path = out_dir / f"{source_pdf.stem}.md"
        md_path.write_text(markdown, encoding="utf-8")
        written.append(md_path)

    if fmt in (PdfExportFormat.DOCX, PdfExportFormat.BOTH):
        docx_path = out_dir / f"{source_pdf.stem}.docx"
        markdown_to_docx(markdown, docx_path)
        written.append(docx_path)

    return PdfPrepResult(
        input_pdf=source_pdf,
        markdown=markdown,
        written_paths=written,
        ocr_enabled=ocr,
    )
