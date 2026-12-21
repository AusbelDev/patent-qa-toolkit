"""Patent reference numeral extraction and segment/document frequency diff."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence

from patent_qa.checks.units import UNIT_QUANTITY_RE
from patent_qa.models import DocxBlock, Finding, Segment, Severity

_HYPHENATED_CODE_RE = re.compile(r"\b[A-Z]{2,}(?:-[A-Z0-9]+)+\b")
_FORMATTED_NUMBER_RE = re.compile(
    r"(?<![\w.,/-])-?(?:"
    r"\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d+)?|"
    r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|"
    r"\d{1,3}(?:\.\d{3})+(?:,\d+)?|"
    r"\d+[.,]\d+"
    r")(?![\w.,/-])"
)
_CLAIM_HEADER_RE = re.compile(
    r"(?:^\s*\d+\.(?=\s)|\b(?:claim|reivindicaci[oó]n)\s+\d+\b)",
    re.IGNORECASE,
)
_CLAIM_DEP_CLAUSE_RE = re.compile(
    r"\b(?:claims?|reivindicaci(?:[oó]n|ones))\s+\d+"
    r"(?:\s*(?:,|to|through|a|al|hasta|or|o|and|y|-|–)\s*\d+)*\b",
    re.IGNORECASE,
)
_FIGURE_REF_RE = re.compile(
    r"\b(?:figs?\.?|figuras?)\s*\d+[a-zA-Z]?\b",
    re.IGNORECASE,
)

# Patent reference numerals: 1-4 digits with optional single letter and/or prime(s) (e.g., 10, 10a, 102').
# Allow trailing sentence/clause punctuation (., ;) while rejecting decimal fragments like 12.5.
_REF_NUMERAL_RE = re.compile(
    r"(?<![\w/-])(?<!\d[.,])(\d{1,4}(?:[a-zA-Z]|'{1,2})?)(?![\w/-])(?![.,]\d)"
)


def _mask_pattern(text: str, pattern: re.Pattern[str]) -> str:
    return pattern.sub(lambda m: " " * len(m.group(0)), text)


def _is_standalone_year(token: str) -> bool:
    return token.isdigit() and len(token) == 4 and 1900 <= int(token) <= 2099


def extract_reference_numerals(text: str) -> list[str]:
    """Extract patent reference numerals while excluding quantities, claim numbers, figures, and years."""
    masked = text
    for pattern in (
        _HYPHENATED_CODE_RE,
        UNIT_QUANTITY_RE,
        _FORMATTED_NUMBER_RE,
        _CLAIM_DEP_CLAUSE_RE,
        _CLAIM_HEADER_RE,
        _FIGURE_REF_RE,
    ):
        masked = _mask_pattern(masked, pattern)

    numerals: list[str] = []
    for match in _REF_NUMERAL_RE.finditer(masked):
        token = match.group(1)
        if _is_standalone_year(token):
            continue
        numerals.append(token)
    return numerals


def check_numerals_segments(segments: Sequence[Segment]) -> list[Finding]:
    """Run segment-level comparison and document-wide frequency diff on .sdlxliff segments."""
    findings: list[Finding] = []
    doc_src_counts: Counter[str] = Counter()
    doc_tgt_counts: Counter[str] = Counter()
    src_first_seg: dict[str, Segment] = {}
    tgt_first_seg: dict[str, Segment] = {}

    for seg in segments:
        if seg.is_locked or not seg.source_text.strip() or not seg.target_text.strip():
            continue

        src_nums = extract_reference_numerals(seg.source_text)
        tgt_nums = extract_reference_numerals(seg.target_text)

        src_counter = Counter(src_nums)
        tgt_counter = Counter(tgt_nums)

        doc_src_counts.update(src_counter)
        doc_tgt_counts.update(tgt_counter)
        for num in src_counter:
            src_first_seg.setdefault(num, seg)
        for num in tgt_counter:
            tgt_first_seg.setdefault(num, seg)

        missing = src_counter - tgt_counter
        added = tgt_counter - src_counter
        if missing or added:
            parts: list[str] = []
            if missing:
                missing_list = ", ".join(
                    f"{k} (x{v})" if v > 1 else k for k, v in sorted(missing.items())
                )
                parts.append(f"missing in target: {missing_list}")
            if added:
                added_list = ", ".join(
                    f"{k} (x{v})" if v > 1 else k for k, v in sorted(added.items())
                )
                parts.append(f"unexpected in target: {added_list}")
            findings.append(
                Finding(
                    severity=Severity.NUMERAL_MISMATCH,
                    check_type="NUMERAL_MISMATCH",
                    location_id=seg.segment_id,
                    source_quote=seg.source_text,
                    target_quote=seg.target_text,
                    message=f"Reference numeral mismatch ({'; '.join(parts)}).",
                )
            )

    # Document-wide frequency diff across all active segments.
    for numeral in sorted(set(doc_src_counts) | set(doc_tgt_counts)):
        s_cnt = doc_src_counts[numeral]
        t_cnt = doc_tgt_counts[numeral]
        if s_cnt != t_cnt:
            src_quote = src_first_seg[numeral].source_text if numeral in src_first_seg else ""
            tgt_quote = tgt_first_seg[numeral].target_text if numeral in tgt_first_seg else ""
            findings.append(
                Finding(
                    severity=Severity.NUMERAL_MISMATCH,
                    check_type="NUMERAL_FREQUENCY_DIFF",
                    location_id="DOC",
                    source_quote=src_quote,
                    target_quote=tgt_quote,
                    message=(
                        f"Document-wide count mismatch for reference numeral '{numeral}': "
                        f"source={s_cnt}, target={t_cnt}."
                    ),
                )
            )

    return findings


def check_numerals_documents(
    source_blocks: Sequence[DocxBlock],
    target_blocks: Sequence[DocxBlock],
) -> list[Finding]:
    """Run document-wide reference numeral frequency diff between paired .docx documents."""
    src_counts: Counter[str] = Counter()
    tgt_counts: Counter[str] = Counter()
    src_first_block: dict[str, DocxBlock] = {}
    tgt_first_block: dict[str, DocxBlock] = {}

    for block in source_blocks:
        for num in extract_reference_numerals(block.text):
            src_counts[num] += 1
            src_first_block.setdefault(num, block)

    for block in target_blocks:
        for num in extract_reference_numerals(block.text):
            tgt_counts[num] += 1
            tgt_first_block.setdefault(num, block)

    findings: list[Finding] = []
    for numeral in sorted(set(src_counts) | set(tgt_counts)):
        s_cnt = src_counts[numeral]
        t_cnt = tgt_counts[numeral]
        if s_cnt != t_cnt:
            s_blk = src_first_block.get(numeral)
            t_blk = tgt_first_block.get(numeral)
            src_quote = f"[{s_blk.location_id}] {s_blk.text}" if s_blk else ""
            tgt_quote = f"[{t_blk.location_id}] {t_blk.text}" if t_blk else ""
            findings.append(
                Finding(
                    severity=Severity.NUMERAL_MISMATCH,
                    check_type="NUMERAL_FREQUENCY_DIFF",
                    location_id="DOC",
                    source_quote=src_quote,
                    target_quote=tgt_quote,
                    message=(
                        f"Document-wide count mismatch for reference numeral '{numeral}': "
                        f"source={s_cnt}, target={t_cnt}."
                    ),
                )
            )

    return findings
