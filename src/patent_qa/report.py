"""Severity-sorted Markdown and CSV report writers for patent QA audits."""

from __future__ import annotations

import csv
import io
from collections.abc import Sequence
from pathlib import Path

from patent_qa.models import AuditReport, Finding, ReportFormat, Severity

_CSV_COLUMNS: tuple[str, ...] = (
    "severity",
    "check_type",
    "location_id",
    "message",
    "source_quote",
    "target_quote",
)


def sort_findings(findings: Sequence[Finding]) -> list[Finding]:
    """Return findings sorted by severity rank (CRITICAL_SCOPE first), then natural location_id."""
    return sorted(findings, key=lambda f: f.sort_key)


def _escape_md_cell(text: str) -> str:
    """Escape pipe characters and normalize line breaks for Markdown table cells."""
    if not text:
        return "—"
    return text.replace("|", r"\|").replace("\r\n", "<br>").replace("\n", "<br>")


def render_markdown(report: AuditReport) -> str:
    """Render an AuditReport as a severity-sorted Markdown document with summary header."""
    ordered = sort_findings(report.findings)
    counts = report.counts_by_severity

    lines: list[str] = [
        "# Patent QA Audit Report",
        "",
        "## Summary",
        "",
        f"- **Input:** `{report.input_description}`",
        f"- **Total Segments / Blocks Checked:** {report.total_segments}",
        f"- **Locked Segments Skipped:** {report.locked_segments_skipped}",
        f"- **Track Changes Detected:** {'Yes' if report.has_tracked_changes else 'No'}",
        f"- **Total Findings:** {len(ordered)}",
        "",
        "| Severity | Count |",
        "| --- | ---: |",
    ]
    for sev in Severity:
        lines.append(f"| `{sev.value}` | {counts[sev]} |")

    lines.extend(["", "## Findings", ""])

    if not ordered:
        lines.append("No issues detected.")
        lines.append("")
        return "\n".join(lines)

    lines.extend(
        [
            "| Severity | Check | Location | Message | Source Quote | Target Quote |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
    )
    for finding in ordered:
        lines.append(
            f"| `{finding.severity.value}` "
            f"| `{finding.check_type}` "
            f"| `{finding.location_id}` "
            f"| {_escape_md_cell(finding.message)} "
            f"| {_escape_md_cell(finding.source_quote)} "
            f"| {_escape_md_cell(finding.target_quote)} |"
        )
    lines.append("")
    return "\n".join(lines)


def render_csv(report: AuditReport) -> str:
    """Render an AuditReport as UTF-8 RFC 4180 CSV sorted by severity and location_id."""
    ordered = sort_findings(report.findings)
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=_CSV_COLUMNS, lineterminator="\n")
    writer.writeheader()
    for finding in ordered:
        writer.writerow(
            {
                "severity": finding.severity.value,
                "check_type": finding.check_type,
                "location_id": finding.location_id,
                "message": finding.message,
                "source_quote": finding.source_quote,
                "target_quote": finding.target_quote,
            }
        )
    return buffer.getvalue()


def write_reports(
    report: AuditReport,
    output_dir: str | Path,
    stem: str,
    fmt: ReportFormat = ReportFormat.BOTH,
) -> list[Path]:
    """Write Markdown and/or CSV QA reports to output_dir without touching input files."""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    if fmt in (ReportFormat.MD, ReportFormat.BOTH):
        md_path = out_dir / f"{stem}_qa_report.md"
        md_path.write_text(render_markdown(report), encoding="utf-8")
        written.append(md_path)

    if fmt in (ReportFormat.CSV, ReportFormat.BOTH):
        csv_path = out_dir / f"{stem}_qa_report.csv"
        csv_path.write_text(render_csv(report), encoding="utf-8")
        written.append(csv_path)

    return written
