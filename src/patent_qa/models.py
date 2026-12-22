"""Core data models for patent-qa-toolkit."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum

_NAT_SPLIT_RE = re.compile(r"(\d+)")


def natural_location_key(location_id: str) -> tuple[tuple[int, int | str], ...]:
    """Return a natural-sort key for location IDs (e.g., '2' before '10', 'P-002' before 'P-010')."""
    parts: list[tuple[int, int | str]] = []
    for token in _NAT_SPLIT_RE.split(location_id):
        if not token:
            continue
        if token.isdigit():
            parts.append((0, int(token)))
        else:
            parts.append((1, token.casefold()))
    return tuple(parts)


_SEVERITY_RANK: dict[str, int] = {
    "CRITICAL_SCOPE": 1,
    "NUMERAL_MISMATCH": 2,
    "UNIT_OR_MATH": 3,
    "TERMINOLOGY": 4,
    "INFO": 5,
}


class Severity(StrEnum):
    """Canonical finding severity levels in report sort order."""

    CRITICAL_SCOPE = "CRITICAL_SCOPE"
    NUMERAL_MISMATCH = "NUMERAL_MISMATCH"
    UNIT_OR_MATH = "UNIT_OR_MATH"
    TERMINOLOGY = "TERMINOLOGY"
    INFO = "INFO"

    @property
    def rank(self) -> int:
        """Return integer sort rank (1 = highest severity)."""
        return _SEVERITY_RANK[self.value]


@dataclass(frozen=True, slots=True)
class Segment:
    """A bilingual translation segment extracted from a document."""

    segment_id: str
    source_text: str
    target_text: str = ""
    is_locked: bool = False
    confirmation_status: str | None = None


@dataclass(frozen=True, slots=True)
class Finding:
    """A single QA or parser finding with verbatim source and target quotes."""

    severity: Severity
    check_type: str
    location_id: str
    source_quote: str
    target_quote: str
    message: str

    @property
    def sort_key(self) -> tuple[int, tuple[tuple[int, int | str], ...], str]:
        """Sort findings by severity rank, then natural location_id, then check_type."""
        return (self.severity.rank, natural_location_key(self.location_id), self.check_type)


class ReportFormat(StrEnum):
    """Supported report output formats."""

    MD = "md"
    CSV = "csv"
    BOTH = "both"


class LanguageDirection(StrEnum):
    """Supported translation language directions for locale-sensitive QA checks."""

    AUTO = "auto"
    EN_ES = "en-es"
    ES_EN = "es-en"


@dataclass(frozen=True, slots=True)
class AuditReport:
    """Aggregated QA audit result ready for Markdown/CSV/JSON rendering."""

    input_description: str
    total_segments: int
    locked_segments_skipped: int = 0
    has_tracked_changes: bool = False
    findings: list[Finding] = field(default_factory=list)

    @property
    def counts_by_severity(self) -> dict[Severity, int]:
        """Return finding counts keyed by all canonical Severity levels in rank order."""
        counts: dict[Severity, int] = {sev: 0 for sev in Severity}
        for finding in self.findings:
            counts[finding.severity] += 1
        return counts


@dataclass(frozen=True, slots=True)
class DocxBlock:
    """A body paragraph or table cell extracted in document order from a .docx file."""

    location_id: str
    text: str
    is_table_cell: bool = False
    has_tracked_changes: bool = False


@dataclass(frozen=True, slots=True)
class SdlxliffParseResult:
    """Result returned by the read-only .sdlxliff parser."""

    segments: list[Segment] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    source_language: str | None = None
    target_language: str | None = None


@dataclass(frozen=True, slots=True)
class DocxParseResult:
    """Result returned by the read-only .docx parser."""

    blocks: list[DocxBlock] = field(default_factory=list)
    has_tracked_changes: bool = False
    findings: list[Finding] = field(default_factory=list)
