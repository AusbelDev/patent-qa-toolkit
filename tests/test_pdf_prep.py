"""Offline unit tests for CPU-only PDF preprocessing and CLI `prep-pdf`."""

from __future__ import annotations

import hashlib
import sys
import types
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from patent_qa import pdf_prep
from patent_qa.cli import app
from patent_qa.parsers.docx_parser import parse_docx
from patent_qa.pdf_prep import (
    PdfExportFormat,
    PdfPrepDependencyError,
    _build_docling_converter,
    markdown_to_docx,
    prep_pdf,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"
runner = CliRunner()

SYNTHETIC_PDF_MARKDOWN = """# Hydraulic Pressure Control Valve Assembly

## Technical Description

The pressure valve includes a housing 10a and a movable piston 12.

| Parameter | Value |
| --- | --- |
| Operating pressure | 25 MPa |
| Stroke length | 1,250.5 mm |

## Claims

1. A hydraulic valve assembly comprising a housing 10a and a sealing member 14.
2. The hydraulic valve assembly according to claim 1, wherein the piston 12 engages the sealing member 14.
"""


class _FakeDocument:
    def __init__(self, markdown: str) -> None:
        self._markdown = markdown

    def export_to_markdown(self) -> str:
        return self._markdown


class _FakeConversionResult:
    def __init__(self, markdown: str) -> None:
        self.document = _FakeDocument(markdown)


class _FakeConverter:
    def __init__(self, ocr: bool, markdown: str = SYNTHETIC_PDF_MARKDOWN) -> None:
        self.ocr = ocr
        self.markdown = markdown
        self.converted_paths: list[str] = []

    def convert(self, source: str) -> _FakeConversionResult:
        self.converted_paths.append(source)
        return _FakeConversionResult(self.markdown)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_build_docling_converter_configures_cpu_and_ocr_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    class _AcceleratorDevice:
        CPU = "cpu"

    class _AcceleratorOptions:
        def __init__(self, *, device: str) -> None:
            self.device = device
            captured["device"] = device

    class _InputFormat:
        PDF = "pdf"

    class _PdfPipelineOptions:
        def __init__(
            self,
            *,
            do_ocr: bool,
            do_table_structure: bool,
            accelerator_options: Any,
        ) -> None:
            self.do_ocr = do_ocr
            self.do_table_structure = do_table_structure
            self.accelerator_options = accelerator_options
            captured["do_ocr"] = do_ocr
            captured["do_table_structure"] = do_table_structure

    class _PdfFormatOption:
        def __init__(self, *, pipeline_options: Any) -> None:
            self.pipeline_options = pipeline_options

    class _DocumentConverter:
        def __init__(self, *, format_options: dict[Any, Any]) -> None:
            self.format_options = format_options
            captured["format_options"] = format_options

    fake_docling = types.ModuleType("docling")
    fake_datamodel = types.ModuleType("docling.datamodel")
    fake_accel = types.ModuleType("docling.datamodel.accelerator_options")
    fake_base = types.ModuleType("docling.datamodel.base_models")
    fake_pipe = types.ModuleType("docling.datamodel.pipeline_options")
    fake_conv = types.ModuleType("docling.document_converter")

    fake_accel.AcceleratorDevice = _AcceleratorDevice  # type: ignore[attr-defined]
    fake_accel.AcceleratorOptions = _AcceleratorOptions  # type: ignore[attr-defined]
    fake_base.InputFormat = _InputFormat  # type: ignore[attr-defined]
    fake_pipe.PdfPipelineOptions = _PdfPipelineOptions  # type: ignore[attr-defined]
    fake_conv.DocumentConverter = _DocumentConverter  # type: ignore[attr-defined]
    fake_conv.PdfFormatOption = _PdfFormatOption  # type: ignore[attr-defined]

    for mod_name, mod in {
        "docling": fake_docling,
        "docling.datamodel": fake_datamodel,
        "docling.datamodel.accelerator_options": fake_accel,
        "docling.datamodel.base_models": fake_base,
        "docling.datamodel.pipeline_options": fake_pipe,
        "docling.document_converter": fake_conv,
    }.items():
        monkeypatch.setitem(sys.modules, mod_name, mod)

    # Default: CPU-only, OCR disabled
    _build_docling_converter()
    assert captured["device"] == "cpu"
    assert captured["do_ocr"] is False
    assert captured["do_table_structure"] is True

    # Opt-in OCR: still strictly CPU-only
    _build_docling_converter(ocr=True)
    assert captured["device"] == "cpu"
    assert captured["do_ocr"] is True


def test_build_docling_converter_raises_graceful_error_when_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "docling", None)  # type: ignore[arg-type]
    monkeypatch.setitem(sys.modules, "docling.datamodel.accelerator_options", None)  # type: ignore[arg-type]

    with pytest.raises(PdfPrepDependencyError, match="uv sync --extra pdf"):
        _build_docling_converter()


def test_prep_pdf_exports_md_and_docx_read_only_on_input(tmp_path: Path) -> None:
    fake_pdf = tmp_path / "synthetic_patent.pdf"
    fake_pdf.write_bytes(b"%PDF-1.4\n% synthetic placeholder bytes\n%%EOF\n")
    before_hash = _sha256(fake_pdf)

    created_converters: list[_FakeConverter] = []

    def _factory(ocr: bool) -> _FakeConverter:
        conv = _FakeConverter(ocr=ocr)
        created_converters.append(conv)
        return conv

    out_dir = tmp_path / "out"
    result = prep_pdf(
        fake_pdf,
        out_dir,
        ocr=False,
        fmt=PdfExportFormat.BOTH,
        converter_factory=_factory,
    )

    assert _sha256(fake_pdf) == before_hash
    assert result.ocr_enabled is False
    assert len(created_converters) == 1
    assert created_converters[0].ocr is False

    md_path = out_dir / "synthetic_patent.md"
    docx_path = out_dir / "synthetic_patent.docx"
    assert result.written_paths == [md_path, docx_path]
    assert md_path.read_text(encoding="utf-8") == SYNTHETIC_PDF_MARKDOWN

    # Verify exported .docx round-trips cleanly through our own read-only parser
    parsed_docx = parse_docx(docx_path)
    assert parsed_docx.has_tracked_changes is False
    by_id = {b.location_id: b.text for b in parsed_docx.blocks}
    assert by_id["P-001"] == "Hydraulic Pressure Control Valve Assembly"
    assert by_id["T1-R2-C1"] == "Operating pressure"
    assert by_id["T1-R2-C2"] == "25 MPa"
    assert by_id["T1-R3-C2"] == "1,250.5 mm"
    assert any(text.startswith("1. A hydraulic valve assembly") for text in by_id.values())
    assert any(text.startswith("2. The hydraulic valve assembly") for text in by_id.values())


def test_prep_pdf_validates_input_path(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        prep_pdf(tmp_path / "missing.pdf", tmp_path / "out")

    not_a_pdf = tmp_path / "notes.txt"
    not_a_pdf.write_text("hello", encoding="utf-8")
    with pytest.raises(ValueError, match=r"Expected a \.pdf"):
        prep_pdf(not_a_pdf, tmp_path / "out")


def test_markdown_to_docx_creates_valid_archive(tmp_path: Path) -> None:
    dest = tmp_path / "nested" / "sample.docx"
    written = markdown_to_docx("# Title\n\nParagraph text.\n", dest)
    assert written == dest
    parsed = parse_docx(dest)
    assert [b.text for b in parsed.blocks] == ["Title", "Paragraph text."]


def test_cli_prep_pdf_success_and_missing_docling_graceful_handling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_pdf = tmp_path / "patent.pdf"
    fake_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    out_dir = tmp_path / "converted"

    # Mock Docling converter builder for CLI happy path
    monkeypatch.setattr(pdf_prep, "_build_docling_converter", lambda ocr: _FakeConverter(ocr=ocr))
    res_ok = runner.invoke(
        app,
        ["prep-pdf", str(fake_pdf), "--ocr", "--format", "both", "--output-dir", str(out_dir)],
    )
    assert res_ok.exit_code == 0, res_ok.output
    assert "OCR=on" in res_ok.output
    assert (out_dir / "patent.md").is_file()
    assert (out_dir / "patent.docx").is_file()

    # Missing Docling produces a clean exit code 1 with install instructions
    def _raise_missing(ocr: bool) -> Any:
        raise PdfPrepDependencyError("Install with: uv sync --extra pdf")

    monkeypatch.setattr(pdf_prep, "_build_docling_converter", _raise_missing)
    res_missing = runner.invoke(app, ["prep-pdf", str(fake_pdf), "--output-dir", str(out_dir)])
    assert res_missing.exit_code == 1
    assert "uv sync --extra pdf" in res_missing.output

    # Meanwhile, `audit` continues working completely unaffected when docling is absent
    audit_out = tmp_path / "audit_out"
    res_audit = runner.invoke(
        app,
        [
            "audit",
            str(FIXTURES_DIR / "synthetic_patent.sdlxliff"),
            "--output-dir",
            str(audit_out),
        ],
    )
    assert res_audit.exit_code == 0, res_audit.output
