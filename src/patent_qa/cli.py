"""Typer CLI entrypoint for patent-qa-toolkit."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from patent_qa.checks import run_docx_pair_audit, run_sdlxliff_audit
from patent_qa.glossary_extract import (
    extract_glossary_from_docx_pair,
    extract_glossary_from_sdlxliff,
    write_glossary_csv,
)
from patent_qa.models import LanguageDirection, ReportFormat, Severity
from patent_qa.pdf_prep import PdfExportFormat, PdfPrepDependencyError, prep_pdf
from patent_qa.report import write_reports

app = typer.Typer(
    name="patent-qa",
    help="CPU-only, local-first patent translation QA toolkit alongside Trados Studio 2026.",
    no_args_is_help=True,
)


@app.callback()
def main() -> None:
    """Patent translation QA CLI (read-only on all input files)."""


def _require_existing_file(path: Path, label: str) -> None:
    if not path.is_file():
        raise typer.BadParameter(f"{label} file not found: {path}")


@app.command("audit")
def audit_command(
    sdlxliff: Annotated[
        Path | None,
        typer.Argument(
            help="Path to a Trados .sdlxliff file (strictly read-only).",
        ),
    ] = None,
    source: Annotated[
        Path | None,
        typer.Option(
            "--source",
            "-s",
            help="Source .docx file for paired document audit (use with --target).",
        ),
    ] = None,
    target: Annotated[
        Path | None,
        typer.Option(
            "--target",
            "-t",
            help="Target .docx file for paired document audit (use with --source).",
        ),
    ] = None,
    glossary: Annotated[
        Path | None,
        typer.Option(
            "--glossary",
            "-g",
            help="Optional UTF-8 CSV client glossary (source_term,target_term,forbidden_target,notes).",
        ),
    ] = None,
    fmt: Annotated[
        ReportFormat,
        typer.Option(
            "--format",
            "-f",
            help="Report output format: md, csv, or both.",
        ),
    ] = ReportFormat.BOTH,
    direction: Annotated[
        LanguageDirection,
        typer.Option(
            "--direction",
            "-d",
            help="Language direction for locale number checks: auto (detects .sdlxliff), en-es, or es-en.",
        ),
    ] = LanguageDirection.AUTO,
    output_dir: Annotated[
        Path,
        typer.Option(
            "--output-dir",
            "-o",
            help="Directory where generated QA report(s) are written.",
        ),
    ] = Path("qa_reports"),
) -> None:
    """Run deterministic patent QA checks on an .sdlxliff file or paired source/target .docx files."""
    using_sdlxliff = sdlxliff is not None
    using_docx_pair = source is not None or target is not None

    if using_sdlxliff and using_docx_pair:
        raise typer.BadParameter(
            "Provide either an .sdlxliff path OR --source/--target .docx files, not both."
        )
    if not using_sdlxliff and not using_docx_pair:
        raise typer.BadParameter(
            "Provide an .sdlxliff file path or both --source and --target .docx files."
        )
    if using_docx_pair and (source is None or target is None):
        raise typer.BadParameter("Both --source and --target must be provided for .docx audits.")

    if glossary is not None:
        _require_existing_file(glossary, "Glossary")

    if sdlxliff is not None:
        _require_existing_file(sdlxliff, "Input .sdlxliff")
        report = run_sdlxliff_audit(sdlxliff, glossary_path=glossary, direction=direction)
        stem = sdlxliff.stem
    else:
        assert source is not None and target is not None
        _require_existing_file(source, "Source .docx")
        _require_existing_file(target, "Target .docx")
        report = run_docx_pair_audit(
            source, target, glossary_path=glossary, direction=direction
        )
        stem = f"{source.stem}_vs_{target.stem}"

    written_paths = write_reports(report, output_dir=output_dir, stem=stem, fmt=fmt)

    counts = report.counts_by_severity
    typer.echo(f"Audit complete: {report.input_description}")
    typer.echo(f"  Segments/Blocks checked: {report.total_segments}")
    typer.echo(
        "  Findings: "
        + ", ".join(f"{sev.value}={counts[sev]}" for sev in Severity)
    )
    if report.has_tracked_changes:
        typer.echo("  Track Changes detected: Yes (w:ins included, w:del excluded)")
    for path in written_paths:
        typer.echo(f"  Wrote report: {path}")


@app.command("extract-glossary")
def extract_glossary_command(
    sdlxliff: Annotated[
        Path | None,
        typer.Argument(
            help="Path to a Trados .sdlxliff file (strictly read-only).",
        ),
    ] = None,
    source: Annotated[
        Path | None,
        typer.Option(
            "--source",
            "-s",
            help="Source .docx file for paired extraction (use with --target).",
        ),
    ] = None,
    target: Annotated[
        Path | None,
        typer.Option(
            "--target",
            "-t",
            help="Target .docx file for paired extraction (use with --source).",
        ),
    ] = None,
    output: Annotated[
        Path,
        typer.Option(
            "--output",
            "-o",
            help="Output path for the extracted UTF-8 draft glossary CSV.",
        ),
    ] = Path("draft_glossary.csv"),
    min_freq: Annotated[
        int,
        typer.Option(
            "--min-freq",
            min=1,
            help="Minimum frequency for recurring multi-word n-gram candidates.",
        ),
    ] = 2,
) -> None:
    """Extract a draft bilingual CSV glossary using numeral anchoring and n-gram frequency."""
    using_sdlxliff = sdlxliff is not None
    using_docx_pair = source is not None or target is not None

    if using_sdlxliff and using_docx_pair:
        raise typer.BadParameter(
            "Provide either an .sdlxliff path OR --source/--target .docx files, not both."
        )
    if not using_sdlxliff and not using_docx_pair:
        raise typer.BadParameter(
            "Provide an .sdlxliff file path or both --source and --target .docx files."
        )
    if using_docx_pair and (source is None or target is None):
        raise typer.BadParameter("Both --source and --target must be provided for .docx extraction.")

    if sdlxliff is not None:
        _require_existing_file(sdlxliff, "Input .sdlxliff")
        result = extract_glossary_from_sdlxliff(sdlxliff, min_freq=min_freq)
    else:
        assert source is not None and target is not None
        _require_existing_file(source, "Source .docx")
        _require_existing_file(target, "Target .docx")
        result = extract_glossary_from_docx_pair(source, target, min_freq=min_freq)

    out_path = write_glossary_csv(result, output)
    typer.echo(f"Glossary extraction complete: {result.input_description}")
    typer.echo(f"  Terms extracted: {result.term_count}")
    typer.echo(f"  Numeral inconsistencies flagged: {result.inconsistency_count}")
    typer.echo(f"  Wrote draft glossary: {out_path}")


@app.command("prep-pdf")
def prep_pdf_command(
    pdf_file: Annotated[
        Path,
        typer.Argument(
            help="Path to a patent .pdf file (strictly read-only).",
        ),
    ],
    ocr: Annotated[
        bool,
        typer.Option(
            "--ocr/--no-ocr",
            help="Enable CPU OCR for scanned PDFs (disabled by default for digital PDFs).",
        ),
    ] = False,
    fmt: Annotated[
        PdfExportFormat,
        typer.Option(
            "--format",
            "-f",
            help="Export format: md, docx, or both.",
        ),
    ] = PdfExportFormat.MD,
    output_dir: Annotated[
        Path,
        typer.Option(
            "--output-dir",
            "-o",
            help="Directory where converted output file(s) are written.",
        ),
    ] = Path("prep_output"),
) -> None:
    """Preprocess a patent PDF on CPU into clean Markdown and/or DOCX using Docling."""
    _require_existing_file(pdf_file, "Input .pdf")
    if pdf_file.suffix.lower() != ".pdf":
        raise typer.BadParameter(f"Expected a .pdf file, got: {pdf_file.name}")

    try:
        result = prep_pdf(pdf_file, output_dir=output_dir, ocr=ocr, fmt=fmt)
    except PdfPrepDependencyError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(f"PDF preprocessing complete: {result.input_pdf.name} (OCR={'on' if ocr else 'off'})")
    for path in result.written_paths:
        typer.echo(f"  Wrote output: {path}")


@app.command("serve")
def serve_command(
    host: Annotated[
        str,
        typer.Option("--host", help="Host address to bind."),
    ] = "0.0.0.0",
    port: Annotated[
        int,
        typer.Option("--port", help="Port number to listen on."),
    ] = 8000,
    reload: Annotated[
        bool,
        typer.Option("--reload", help="Enable auto-reload (development only)."),
    ] = False,
) -> None:
    """Start the local-first FastAPI microservice (for Docker / Coolify / n8n)."""
    import uvicorn

    uvicorn.run("patent_qa.server:app", host=host, port=port, reload=reload)


if __name__ == "__main__":
    app()
