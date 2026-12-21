"""Typer CLI entrypoint for patent-qa-toolkit."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from patent_qa.checks import run_docx_pair_audit, run_sdlxliff_audit
from patent_qa.models import ReportFormat, Severity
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
        report = run_sdlxliff_audit(sdlxliff, glossary_path=glossary)
        stem = sdlxliff.stem
    else:
        assert source is not None and target is not None
        _require_existing_file(source, "Source .docx")
        _require_existing_file(target, "Target .docx")
        report = run_docx_pair_audit(source, target, glossary_path=glossary)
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


if __name__ == "__main__":
    app()
