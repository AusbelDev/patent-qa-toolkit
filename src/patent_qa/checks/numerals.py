"""Patent reference numeral extraction and segment/document frequency diff."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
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

# Attached missing-space numerals: 3+ letter word (containing >=1 lowercase letter to skip codes like ISO9001)
# glued directly to a 2-4 digit reference numeral (e.g., "corriente1300", "carcasa10a").
_ATTACHED_NUMERAL_RE = re.compile(
    r"(?<![\w-])([A-Za-zÁÉÍÓÚÜÑáéíóúüñ]{3,})(\d{2,4}(?:[a-zA-Z]|'{1,2})?)(?![\w/-])(?![.,]\d)"
)

_MAX_DOC_LOCATIONS = 8


def _mask_non_numerals(text: str) -> str:
    masked = text
    for pattern in (
        _HYPHENATED_CODE_RE,
        UNIT_QUANTITY_RE,
        _FORMATTED_NUMBER_RE,
        _CLAIM_DEP_CLAUSE_RE,
        _CLAIM_HEADER_RE,
        _FIGURE_REF_RE,
    ):
        masked = pattern.sub(lambda m: " " * len(m.group(0)), masked)
    return masked


def _is_standalone_year(token: str) -> bool:
    return token.isdigit() and len(token) == 4 and 1900 <= int(token) <= 2099


def extract_reference_numerals(text: str) -> list[str]:
    """Extract patent reference numerals while excluding quantities, claim numbers, figures, and years."""
    masked = _mask_non_numerals(text)
    numerals: list[str] = []
    for match in _REF_NUMERAL_RE.finditer(masked):
        token = match.group(1)
        if _is_standalone_year(token):
            continue
        numerals.append(token)
    return numerals


def extract_attached_numerals(text: str) -> list[tuple[str, str, str]]:
    """Detect patent reference numerals glued directly to a preceding word (e.g., 'corriente1300').

    Returns list of (full_token, word_part, numeral_part).
    """
    masked = _mask_non_numerals(text)
    hits: list[tuple[str, str, str]] = []
    for match in _ATTACHED_NUMERAL_RE.finditer(masked):
        word = match.group(1)
        num = match.group(2)
        # Skip all-uppercase standards/identifiers (e.g., ISO9001, SHA256, ASTM1234)
        if not any(ch.islower() for ch in word):
            continue
        if _is_standalone_year(num):
            continue
        hits.append((match.group(0), word, num))
    return hits


def _format_loc_list(prefix: str, locs: Sequence[str], max_items: int = _MAX_DOC_LOCATIONS) -> str:
    if not locs:
        return ""
    if len(locs) <= max_items:
        return f"{prefix}: [{', '.join(locs)}]"
    shown = ", ".join(locs[:max_items])
    extra = len(locs) - max_items
    return f"{prefix}: [{shown}, ... (+{extra} more)]"


def _format_case_variants(variants: Counter[str]) -> str:
    return ", ".join(f"'{k}' (x{v})" for k, v in sorted(variants.items()))


def _preferred_label(src_variants: Counter[str], tgt_variants: Counter[str], fallback: str) -> str:
    if src_variants:
        return sorted(src_variants.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
    if tgt_variants:
        return sorted(tgt_variants.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
    return fallback


def check_numerals_segments(segments: Sequence[Segment]) -> list[Finding]:
    """Run segment-level comparison, missing-space checks, and document-wide frequency diff."""
    findings: list[Finding] = []
    doc_src_canon: Counter[str] = Counter()
    doc_tgt_canon: Counter[str] = Counter()
    doc_src_variants: dict[str, Counter[str]] = defaultdict(Counter)
    doc_tgt_variants: dict[str, Counter[str]] = defaultdict(Counter)
    doc_src_locs: dict[str, list[str]] = defaultdict(list)
    doc_tgt_locs: dict[str, list[str]] = defaultdict(list)

    for seg in segments:
        if seg.is_locked or not seg.source_text.strip() or not seg.target_text.strip():
            continue

        # Flag attached missing-space numerals in target (e.g., 'corriente1300')
        for full_tok, word, num in extract_attached_numerals(seg.target_text):
            findings.append(
                Finding(
                    severity=Severity.NUMERAL_MISMATCH,
                    check_type="NUMERAL_MISSING_SPACE",
                    location_id=seg.segment_id,
                    source_quote=seg.source_text,
                    target_quote=seg.target_text,
                    message=(
                        f"Missing space before reference numeral: '{full_tok}' "
                        f"(expected '{word} {num}')."
                    ),
                )
            )

        src_nums = extract_reference_numerals(seg.source_text)
        tgt_nums = extract_reference_numerals(seg.target_text)

        src_exact = Counter(src_nums)
        tgt_exact = Counter(tgt_nums)

        src_canon = Counter(n.lower() for n in src_nums)
        tgt_canon = Counter(n.lower() for n in tgt_nums)
        seg_src_variants: dict[str, Counter[str]] = defaultdict(Counter)
        seg_tgt_variants: dict[str, Counter[str]] = defaultdict(Counter)

        for n in src_nums:
            c = n.lower()
            doc_src_canon[c] += 1
            doc_src_variants[c][n] += 1
            seg_src_variants[c][n] += 1
            if not doc_src_locs[c] or doc_src_locs[c][-1] != seg.segment_id:
                doc_src_locs[c].append(seg.segment_id)

        for n in tgt_nums:
            c = n.lower()
            doc_tgt_canon[c] += 1
            doc_tgt_variants[c][n] += 1
            seg_tgt_variants[c][n] += 1
            if not doc_tgt_locs[c] or doc_tgt_locs[c][-1] != seg.segment_id:
                doc_tgt_locs[c].append(seg.segment_id)

        missing = src_canon - tgt_canon
        added = tgt_canon - src_canon
        if missing or added:
            parts: list[str] = []
            if missing:
                missing_list = ", ".join(
                    f"{_preferred_label(seg_src_variants[k], Counter(), k)} (x{v})"
                    if v > 1
                    else _preferred_label(seg_src_variants[k], Counter(), k)
                    for k, v in sorted(missing.items())
                )
                parts.append(f"missing in target: {missing_list}")
            if added:
                added_list = ", ".join(
                    f"{_preferred_label(Counter(), seg_tgt_variants[k], k)} (x{v})"
                    if v > 1
                    else _preferred_label(Counter(), seg_tgt_variants[k], k)
                    for k, v in sorted(added.items())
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
        elif src_exact != tgt_exact:
            # Case-only differences (e.g., 8B vs 8b) are downgraded to INFO.
            case_diffs = [
                f"{_format_case_variants(seg_src_variants[c])} vs {_format_case_variants(seg_tgt_variants[c])}"
                for c in sorted(src_canon)
                if seg_src_variants[c] != seg_tgt_variants[c]
            ]
            findings.append(
                Finding(
                    severity=Severity.INFO,
                    check_type="NUMERAL_CASE_DIFF",
                    location_id=seg.segment_id,
                    source_quote=seg.source_text,
                    target_quote=seg.target_text,
                    message=f"Reference numeral case difference only ({'; '.join(case_diffs)}).",
                )
            )

    # Document-wide case-insensitive frequency diff across all active segments.
    for canon in sorted(set(doc_src_canon) | set(doc_tgt_canon)):
        s_cnt = doc_src_canon[canon]
        t_cnt = doc_tgt_canon[canon]
        src_quote = _format_loc_list("Source", doc_src_locs.get(canon, ()))
        tgt_quote = _format_loc_list("Target", doc_tgt_locs.get(canon, ()))
        label = _preferred_label(doc_src_variants[canon], doc_tgt_variants[canon], canon)

        if s_cnt != t_cnt:
            findings.append(
                Finding(
                    severity=Severity.NUMERAL_MISMATCH,
                    check_type="NUMERAL_FREQUENCY_DIFF",
                    location_id="DOC",
                    source_quote=src_quote,
                    target_quote=tgt_quote,
                    message=(
                        f"Document-wide count mismatch for reference numeral '{label}': "
                        f"source={s_cnt}, target={t_cnt}."
                    ),
                )
            )
        elif doc_src_variants[canon] != doc_tgt_variants[canon]:
            findings.append(
                Finding(
                    severity=Severity.INFO,
                    check_type="NUMERAL_CASE_DIFF",
                    location_id="DOC",
                    source_quote=src_quote,
                    target_quote=tgt_quote,
                    message=(
                        f"Document-wide case difference for reference numeral '{label}': "
                        f"source={_format_case_variants(doc_src_variants[canon])}, "
                        f"target={_format_case_variants(doc_tgt_variants[canon])}."
                    ),
                )
            )

    return findings


def check_numerals_documents(
    source_blocks: Sequence[DocxBlock],
    target_blocks: Sequence[DocxBlock],
) -> list[Finding]:
    """Run document-wide case-insensitive frequency diff and missing-space check on paired .docx."""
    findings: list[Finding] = []
    src_canon: Counter[str] = Counter()
    tgt_canon: Counter[str] = Counter()
    src_variants: dict[str, Counter[str]] = defaultdict(Counter)
    tgt_variants: dict[str, Counter[str]] = defaultdict(Counter)
    src_locs: dict[str, list[str]] = defaultdict(list)
    tgt_locs: dict[str, list[str]] = defaultdict(list)

    for block in source_blocks:
        for num in extract_reference_numerals(block.text):
            c = num.lower()
            src_canon[c] += 1
            src_variants[c][num] += 1
            if not src_locs[c] or src_locs[c][-1] != block.location_id:
                src_locs[c].append(block.location_id)

    for block in target_blocks:
        for full_tok, word, num in extract_attached_numerals(block.text):
            findings.append(
                Finding(
                    severity=Severity.NUMERAL_MISMATCH,
                    check_type="NUMERAL_MISSING_SPACE",
                    location_id=block.location_id,
                    source_quote="",
                    target_quote=f"[{block.location_id}] {block.text}",
                    message=(
                        f"Missing space before reference numeral: '{full_tok}' "
                        f"(expected '{word} {num}')."
                    ),
                )
            )

        for num in extract_reference_numerals(block.text):
            c = num.lower()
            tgt_canon[c] += 1
            tgt_variants[c][num] += 1
            if not tgt_locs[c] or tgt_locs[c][-1] != block.location_id:
                tgt_locs[c].append(block.location_id)

    for canon in sorted(set(src_canon) | set(tgt_canon)):
        s_cnt = src_canon[canon]
        t_cnt = tgt_canon[canon]
        src_quote = _format_loc_list("Source", src_locs.get(canon, ()))
        tgt_quote = _format_loc_list("Target", tgt_locs.get(canon, ()))
        label = _preferred_label(src_variants[canon], tgt_variants[canon], canon)

        if s_cnt != t_cnt:
            findings.append(
                Finding(
                    severity=Severity.NUMERAL_MISMATCH,
                    check_type="NUMERAL_FREQUENCY_DIFF",
                    location_id="DOC",
                    source_quote=src_quote,
                    target_quote=tgt_quote,
                    message=(
                        f"Document-wide count mismatch for reference numeral '{label}': "
                        f"source={s_cnt}, target={t_cnt}."
                    ),
                )
            )
        elif src_variants[canon] != tgt_variants[canon]:
            findings.append(
                Finding(
                    severity=Severity.INFO,
                    check_type="NUMERAL_CASE_DIFF",
                    location_id="DOC",
                    source_quote=src_quote,
                    target_quote=tgt_quote,
                    message=(
                        f"Document-wide case difference for reference numeral '{label}': "
                        f"source={_format_case_variants(src_variants[canon])}, "
                        f"target={_format_case_variants(tgt_variants[canon])}."
                    ),
                )
            )

    return findings
