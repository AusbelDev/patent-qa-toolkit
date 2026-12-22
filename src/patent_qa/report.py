"""Severity-sorted Markdown and CSV report writers for patent QA audits."""

from __future__ import annotations

import csv
import io
import re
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

_SNIPPET_MAX_LEN = 140
_QUOTED_TERM_RE = re.compile(r"'([^']{1,80})'")
_NUMERAL_LIST_RE = re.compile(r"(?:missing in target|unexpected in target):\s*([^;)]+)")
_NUMERAL_ITEM_RE = re.compile(r"\b(\d{1,4}(?:[a-zA-Z]|'{1,2})?)\b")
_LOC_PREFIX_RE = re.compile(r"^(\[[A-Za-z0-9_-]+\]\s+)")
_DOC_LOC_SUMMARY_RE = re.compile(r"^(?:Source|Target|EN|ES):\s*\[.*\]$")


def sort_findings(findings: Sequence[Finding]) -> list[Finding]:
    """Return findings sorted by severity rank (CRITICAL_SCOPE first), then natural location_id."""
    return sorted(findings, key=lambda f: f.sort_key)


def _extract_highlight_terms(finding: Finding) -> list[str]:
    """Extract candidate terms/numerals from a finding message for snippet centering & bolding."""
    terms: list[str] = []
    for match in _QUOTED_TERM_RE.finditer(finding.message):
        candidate = match.group(1).strip()
        if candidate:
            terms.append(candidate)

    for list_match in _NUMERAL_LIST_RE.finditer(finding.message):
        for num_match in _NUMERAL_ITEM_RE.finditer(list_match.group(1)):
            terms.append(num_match.group(1))

    # Deduplicate while sorting longest-first so multi-word phrases highlight as one span.
    seen: set[str] = set()
    unique: list[str] = []
    for term in sorted(terms, key=lambda t: (-len(t), t.casefold())):
        key = term.casefold()
        if key not in seen:
            seen.add(key)
            unique.append(term)
    return unique


def _build_term_regex(terms: Sequence[str]) -> re.Pattern[str] | None:
    if not terms:
        return None
    parts: list[str] = []
    for term in terms:
        words = term.split()
        escaped = r"\s+".join(re.escape(w) for w in words if w)
        if not escaped:
            continue
        left = r"(?<!\w)" if term[0].isalnum() else ""
        right = r"(?!\w)" if term[-1].isalnum() else ""
        parts.append(f"{left}{escaped}{right}")
    if not parts:
        return None
    return re.compile("|".join(parts), re.IGNORECASE)


def _slice_centered_window(text: str, start: int, end: int, max_len: int) -> str:
    """Return a ~max_len snippet centered around [start, end), snapped to word boundaries."""
    if len(text) <= max_len:
        return text

    center = (start + end) // 2
    half = max_len // 2
    win_start = max(0, center - half)
    win_end = min(len(text), win_start + max_len)
    if win_end == len(text):
        win_start = max(0, len(text) - max_len)

    # Snap window edges to word boundaries when possible without cutting the matched span.
    if win_start > 0:
        space_pos = text.find(" ", win_start, start)
        if space_pos != -1 and (space_pos + 1) <= start:
            win_start = space_pos + 1

    if win_end < len(text):
        space_pos = text.rfind(" ", end, win_end)
        if space_pos != -1 and space_pos >= end:
            win_end = space_pos

    snippet = text[win_start:win_end].strip()
    if win_start > 0:
        snippet = f"…{snippet}"
    if win_end < len(text):
        snippet = f"{snippet}…"
    return snippet


def format_compact_snippet(
    text: str,
    highlight_terms: Sequence[str] = (),
    *,
    max_len: int = _SNIPPET_MAX_LEN,
    bold: bool = True,
) -> str:
    """Truncate long quotes to a compact ~140-char centered snippet and optionally bold hits."""
    if not text:
        return ""

    normalized = " ".join(text.split())
    if _DOC_LOC_SUMMARY_RE.match(normalized):
        return normalized

    prefix = ""
    body = normalized
    prefix_match = _LOC_PREFIX_RE.match(normalized)
    if prefix_match:
        prefix = prefix_match.group(1)
        body = normalized[len(prefix) :]

    pattern = _build_term_regex(highlight_terms)
    first_match = pattern.search(body) if pattern is not None else None

    if len(body) > max_len:
        if first_match is not None:
            body = _slice_centered_window(body, first_match.start(), first_match.end(), max_len)
        else:
            cut = body.rfind(" ", 0, max_len)
            cut = cut if cut > max_len // 2 else max_len
            body = f"{body[:cut].rstrip()}…"

    if bold and pattern is not None:
        body = pattern.sub(lambda m: f"**{m.group(0)}**", body)

    return f"{prefix}{body}"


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
        terms = _extract_highlight_terms(finding)
        src_snippet = format_compact_snippet(finding.source_quote, terms, bold=True)
        tgt_snippet = format_compact_snippet(finding.target_quote, terms, bold=True)
        lines.append(
            f"| `{finding.severity.value}` "
            f"| `{finding.check_type}` "
            f"| `{finding.location_id}` "
            f"| {_escape_md_cell(finding.message)} "
            f"| {_escape_md_cell(src_snippet)} "
            f"| {_escape_md_cell(tgt_snippet)} |"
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
        terms = _extract_highlight_terms(finding)
        writer.writerow(
            {
                "severity": finding.severity.value,
                "check_type": finding.check_type,
                "location_id": finding.location_id,
                "message": finding.message,
                "source_quote": format_compact_snippet(finding.source_quote, terms, bold=False),
                "target_quote": format_compact_snippet(finding.target_quote, terms, bold=False),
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
