"""Claim numbering continuity and antecedent dependency-chain validator."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from patent_qa.models import DocxBlock, Finding, Segment, Severity

_CLAIM_HEADER_RE = re.compile(
    r"^\s*(?:(?:claim|reivindicaci[oó]n)\s+(\d+)\b|(\d+)\.\s+\S)",
    re.IGNORECASE,
)

_EN_DEP_RE = re.compile(
    r"\b(?:according\s+to|of|as\s+(?:claimed|defined|recited)\s+in)\s+"
    r"(?:any\s+(?:one\s+)?of\s+)?claims?\s+"
    r"(\d+(?:\s*(?:,|to|through|or|and|-|–)\s*\d+)*)",
    re.IGNORECASE,
)

_ES_DEP_RE = re.compile(
    r"\b(?:seg[uú]n|de\s+acuerdo\s+con|conforme\s+a|de)\s+"
    r"(?:cualquiera\s+de\s+)?(?:la|las)\s+reivindicaci(?:[oó]n|ones)\s+"
    r"(\d+(?:\s*(?:,|a|al|hasta|o|y|-|–)\s*\d+)*)",
    re.IGNORECASE,
)

_RANGE_RE = re.compile(r"(\d+)\s*(?:to|through|a|al|hasta|-|–)\s*(\d+)", re.IGNORECASE)
_INT_RE = re.compile(r"\d+")

_MAX_RANGE_EXPANSION = 200


@dataclass(frozen=True, slots=True)
class ParsedClaim:
    """Extracted patent claim header, text, location, and dependency targets."""

    number: int
    location_id: str
    text: str
    dependencies: tuple[int, ...]


def extract_claim_number(text: str) -> int | None:
    """Detect a leading claim header ('1. ...', 'Claim 1', 'Reivindicación 1')."""
    match = _CLAIM_HEADER_RE.match(text)
    if not match:
        return None
    raw_num = match.group(1) or match.group(2)
    return int(raw_num) if raw_num is not None else None


def _expand_ref_expression(expr: str) -> list[int]:
    """Expand a claim reference list/range expression (e.g., '1 to 3', '1, 2 or 4')."""
    nums: set[int] = set()

    def _consume_range(match: re.Match[str]) -> str:
        start = int(match.group(1))
        end = int(match.group(2))
        if start <= end and (end - start) <= _MAX_RANGE_EXPANSION:
            nums.update(range(start, end + 1))
        else:
            nums.add(start)
            nums.add(end)
        return " "

    remainder = _RANGE_RE.sub(_consume_range, expr)
    for num_str in _INT_RE.findall(remainder):
        nums.add(int(num_str))
    return sorted(nums)


def extract_claim_dependencies(text: str) -> tuple[int, ...]:
    """Extract sorted unique claim numbers referenced in EN or ES dependency clauses."""
    deps: set[int] = set()
    for pattern in (_EN_DEP_RE, _ES_DEP_RE):
        for match in pattern.finditer(text):
            deps.update(_expand_ref_expression(match.group(1)))
    return tuple(sorted(deps))


def _validate_claims(
    source_claims: Sequence[ParsedClaim],
    target_claims: Sequence[ParsedClaim],
) -> list[Finding]:
    """Validate target claim numbering continuity, dependency legality, and source alignment."""
    findings: list[Finding] = []
    if not source_claims and not target_claims:
        return findings

    source_by_num: dict[int, ParsedClaim] = {}
    for claim in source_claims:
        source_by_num.setdefault(claim.number, claim)

    target_numbers = [c.number for c in target_claims]
    target_counts = Counter(target_numbers)
    valid_target_nums = set(target_numbers)

    # 1. Duplicate target claim numbers
    seen_dupes: set[int] = set()
    for claim in target_claims:
        if target_counts[claim.number] > 1 and claim.number not in seen_dupes:
            seen_dupes.add(claim.number)
            src_claim = source_by_num.get(claim.number)
            findings.append(
                Finding(
                    severity=Severity.CRITICAL_SCOPE,
                    check_type="CLAIM_NUMBERING",
                    location_id=claim.location_id,
                    source_quote=src_claim.text if src_claim else "",
                    target_quote=claim.text,
                    message=(
                        f"Duplicate claim number {claim.number} detected "
                        f"({target_counts[claim.number]} occurrences in target)."
                    ),
                )
            )

    # 2. Sequential continuity (gaps or non-sequential ordering)
    if target_claims:
        expected = 1
        for claim in target_claims:
            if claim.number != expected:
                src_claim = source_by_num.get(claim.number)
                findings.append(
                    Finding(
                        severity=Severity.CRITICAL_SCOPE,
                        check_type="CLAIM_NUMBERING",
                        location_id=claim.location_id,
                        source_quote=src_claim.text if src_claim else "",
                        target_quote=claim.text,
                        message=(
                            f"Claim numbering discontinuity: expected claim {expected}, "
                            f"found claim {claim.number}."
                        ),
                    )
                )
                expected = claim.number + 1
            else:
                expected += 1

    # 3. Dependency-chain validation & source-target alignment
    for claim in target_claims:
        src_claim = source_by_num.get(claim.number)
        src_quote = src_claim.text if src_claim else ""

        for dep in claim.dependencies:
            if dep >= claim.number:
                findings.append(
                    Finding(
                        severity=Severity.CRITICAL_SCOPE,
                        check_type="CLAIM_DEPENDENCY_INVALID",
                        location_id=claim.location_id,
                        source_quote=src_quote,
                        target_quote=claim.text,
                        message=(
                            f"Claim {claim.number} has an invalid self/forward dependency "
                            f"on claim {dep} (must reference a claim < {claim.number})."
                        ),
                    )
                )
            elif dep not in valid_target_nums:
                findings.append(
                    Finding(
                        severity=Severity.CRITICAL_SCOPE,
                        check_type="CLAIM_DEPENDENCY_MISSING",
                        location_id=claim.location_id,
                        source_quote=src_quote,
                        target_quote=claim.text,
                        message=(
                            f"Claim {claim.number} references non-existent claim {dep}."
                        ),
                    )
                )

        if src_claim is not None and set(claim.dependencies) != set(src_claim.dependencies):
            src_deps_str = (
                ", ".join(str(d) for d in src_claim.dependencies) or "none"
            )
            tgt_deps_str = (
                ", ".join(str(d) for d in claim.dependencies) or "none"
            )
            findings.append(
                Finding(
                    severity=Severity.CRITICAL_SCOPE,
                    check_type="CLAIM_DEPENDENCY_MISMATCH",
                    location_id=claim.location_id,
                    source_quote=src_claim.text,
                    target_quote=claim.text,
                    message=(
                        f"Claim {claim.number} dependency mismatch: "
                        f"source cites claim(s) [{src_deps_str}], "
                        f"target cites claim(s) [{tgt_deps_str}]."
                    ),
                )
            )

    return findings


def check_claims_segments(segments: Sequence[Segment]) -> list[Finding]:
    """Validate claim numbering and dependency chains across .sdlxliff segments."""
    source_claims: list[ParsedClaim] = []
    target_claims: list[ParsedClaim] = []

    for seg in segments:
        if seg.is_locked or not seg.source_text.strip() or not seg.target_text.strip():
            continue

        src_num = extract_claim_number(seg.source_text)
        if src_num is not None:
            source_claims.append(
                ParsedClaim(
                    number=src_num,
                    location_id=seg.segment_id,
                    text=seg.source_text,
                    dependencies=extract_claim_dependencies(seg.source_text),
                )
            )

        tgt_num = extract_claim_number(seg.target_text)
        if tgt_num is not None:
            target_claims.append(
                ParsedClaim(
                    number=tgt_num,
                    location_id=seg.segment_id,
                    text=seg.target_text,
                    dependencies=extract_claim_dependencies(seg.target_text),
                )
            )

    return _validate_claims(source_claims, target_claims)


def check_claims_documents(
    source_blocks: Sequence[DocxBlock],
    target_blocks: Sequence[DocxBlock],
) -> list[Finding]:
    """Validate claim numbering and dependency chains between paired .docx documents."""
    source_claims: list[ParsedClaim] = []
    target_claims: list[ParsedClaim] = []

    for block in source_blocks:
        num = extract_claim_number(block.text)
        if num is not None:
            source_claims.append(
                ParsedClaim(
                    number=num,
                    location_id=block.location_id,
                    text=block.text,
                    dependencies=extract_claim_dependencies(block.text),
                )
            )

    for block in target_blocks:
        num = extract_claim_number(block.text)
        if num is not None:
            target_claims.append(
                ParsedClaim(
                    number=num,
                    location_id=block.location_id,
                    text=block.text,
                    dependencies=extract_claim_dependencies(block.text),
                )
            )

    return _validate_claims(source_claims, target_claims)
