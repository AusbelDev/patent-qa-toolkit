"""Core data models for patent-qa-toolkit."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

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
    def sort_key(self) -> tuple[int, str, str]:
        """Sort findings by severity rank, then location_id, then check_type."""
        return (self.severity.rank, self.location_id, self.check_type)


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


@dataclass(frozen=True, slots=True)
class DocxParseResult:
    """Result returned by the read-only .docx parser."""

    blocks: list[DocxBlock] = field(default_factory=list)
    has_tracked_changes: bool = False
    findings: list[Finding] = field(default_factory=list)
