"""Numbers, locale decimal/thousands normalization, and physical units check."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Literal

from patent_qa.models import DocxBlock, Finding, Segment, Severity

LocaleHint = Literal["en", "es", "auto"]

# Multi-character / symbolic units allow optional whitespace (e.g., "25 MPa", "50%", "100°C").
_MULTI_CHAR_UNITS: tuple[str, ...] = (
    "GPa",
    "MPa",
    "kPa",
    "Pa",
    "bar",
    "psi",
    "degC",
    "degF",
    "°C",
    "°F",
    "mm",
    "cm",
    "km",
    "µm",
    "μm",
    "nm",
    "GHz",
    "MHz",
    "kHz",
    "Hz",
    "kV",
    "mV",
    "mA",
    "kW",
    "mW",
    "kg",
    "mg",
    "mmol",
    "mol",
    "mL",
    "kN",
    "rpm",
    "%",
)

# Single-letter units require whitespace after the number so patent numerals like "10A" aren't misread.
_SINGLE_CHAR_UNITS: tuple[str, ...] = ("m", "V", "A", "W", "g", "L", "N", "K")

# Number token supporting EN/ES thousands and decimal separators (e.g., 1,250.5 / 1.250,5 / 1 250,5).
NUMBER_TOKEN_PATTERN = (
    r"-?(?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d+)?|"
    r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|"
    r"\d{1,3}(?:\.\d{3})+(?:,\d+)?|"
    r"\d+(?:[.,]\d+)?)"
)

_MULTI_ALT = "|".join(re.escape(u) for u in _MULTI_CHAR_UNITS)
_SINGLE_ALT = "|".join(re.escape(u) for u in _SINGLE_CHAR_UNITS)

UNIT_QUANTITY_RE = re.compile(
    rf"(?<![\w/-])(?<!\d[.,])(?P<num>{NUMBER_TOKEN_PATTERN})"
    rf"(?:[ \u00a0\u202f]*(?P<munit>{_MULTI_ALT})|[ \u00a0\u202f]+(?P<sunit>{_SINGLE_ALT}))"
    rf"(?![\wµμ°%])"
)

# Standalone formatted decimals/thousands (without an explicit unit) to catch numeric drift.
_STANDALONE_FORMATTED_NUM_RE = re.compile(
    r"(?<![\w/-])(?<!\d[.,])(?P<num>-?(?:"
    r"\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d+)?|"
    r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|"
    r"\d{1,3}(?:\.\d{3})+(?:,\d+)?|"
    r"\d+[.,]\d+"
    r"))(?![\w/-])(?![.,]\d)"
)

_HYPHENATED_CODE_RE = re.compile(r"\b[A-Z]{2,}(?:-[A-Z0-9]+)+\b")


@dataclass(frozen=True, slots=True)
class Quantity:
    """Normalized numeric value with optional canonical physical unit."""

    value: Decimal
    unit: str | None
    raw: str

    @property
    def key(self) -> tuple[Decimal, str | None]:
        return (self.value, self.unit)


def normalize_unit(unit: str) -> str:
    """Normalize equivalent Unicode unit variants (e.g., Greek μm -> µm)."""
    return unit.replace("\u03bc", "\u00b5")


def format_decimal(value: Decimal) -> str:
    """Format a Decimal without scientific notation or redundant trailing fractional zeros."""
    normalized = value.normalize()
    text = format(normalized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def normalize_number(raw: str, locale_hint: LocaleHint = "auto") -> Decimal:
    """Normalize EN/ES locale-formatted numeric strings into exact Decimal values.

    Examples:
        "1,250.5" (en/auto) -> Decimal("1250.5")
        "1.250,5" (es/auto) -> Decimal("1250.5")
        "1 250,5" (es/auto) -> Decimal("1250.5")
    """
    cleaned = raw.strip().replace("\u2212", "-").replace("\u00a0", " ").replace("\u202f", " ")
    if not cleaned:
        raise ValueError("Empty numeric string")

    # Space-grouped thousands (e.g., "1 250,5" or "1 250.5" or "1 250 000")
    if " " in cleaned:
        cleaned = cleaned.replace(" ", "")
        if "," in cleaned and "." not in cleaned:
            cleaned = cleaned.replace(",", ".")
    elif "," in cleaned and "." in cleaned:
        # Whichever separator appears last is the decimal separator.
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        if cleaned.count(",") > 1:
            cleaned = cleaned.replace(",", "")
        else:
            left, right = cleaned.split(",", 1)
            left_digits = left.lstrip("-")
            is_thousands = (
                len(right) == 3
                and 1 <= len(left_digits) <= 3
                and left_digits != "0"
                and locale_hint in ("en", "auto")
            )
            cleaned = cleaned.replace(",", "") if is_thousands else cleaned.replace(",", ".")
    elif "." in cleaned:
        if cleaned.count(".") > 1:
            cleaned = cleaned.replace(".", "")
        else:
            left, right = cleaned.split(".", 1)
            left_digits = left.lstrip("-")
            is_thousands = (
                len(right) == 3
                and 1 <= len(left_digits) <= 3
                and left_digits != "0"
                and locale_hint == "es"
            )
            if is_thousands:
                cleaned = cleaned.replace(".", "")

    try:
        return Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(f"Could not parse number '{raw}' (normalized '{cleaned}')") from exc


def extract_quantities(text: str, locale_hint: LocaleHint = "auto") -> list[Quantity]:
    """Extract numeric quantities with physical units plus standalone formatted numbers."""
    masked = _HYPHENATED_CODE_RE.sub(lambda m: " " * len(m.group(0)), text)
    quantities: list[Quantity] = []
    occupied: list[tuple[int, int]] = []

    for match in UNIT_QUANTITY_RE.finditer(masked):
        raw_num = match.group("num")
        raw_unit = match.group("munit") or match.group("sunit")
        if raw_unit is None:
            continue
        try:
            val = normalize_number(raw_num, locale_hint=locale_hint)
        except ValueError:
            continue
        quantities.append(
            Quantity(value=val, unit=normalize_unit(raw_unit), raw=match.group(0).strip())
        )
        occupied.append(match.span())

    for match in _STANDALONE_FORMATTED_NUM_RE.finditer(masked):
        start, end = match.span()
        if any(s <= start and end <= e for s, e in occupied):
            continue
        raw_num = match.group("num")
        try:
            val = normalize_number(raw_num, locale_hint=locale_hint)
        except ValueError:
            continue
        quantities.append(Quantity(value=val, unit=None, raw=raw_num))

    return quantities


def _diff_quantities(
    src_quantities: Sequence[Quantity],
    tgt_quantities: Sequence[Quantity],
    location_id: str,
    source_quote: str,
    target_quote: str,
) -> list[Finding]:
    """Compare source and target quantity multisets, separating unit mismatches from number diffs."""
    src_counts = Counter(q.key for q in src_quantities)
    tgt_counts = Counter(q.key for q in tgt_quantities)

    remaining_src = src_counts - tgt_counts
    remaining_tgt = tgt_counts - src_counts

    if not remaining_src and not remaining_tgt:
        return []

    findings: list[Finding] = []

    # Pair unmatched items that share the same numeric value but have different physical units.
    src_by_val: dict[Decimal, list[str]] = {}
    for (val, unit), count in list(remaining_src.items()):
        if unit is not None:
            src_by_val.setdefault(val, []).extend([unit] * count)

    tgt_by_val: dict[Decimal, list[str]] = {}
    for (val, unit), count in list(remaining_tgt.items()):
        if unit is not None:
            tgt_by_val.setdefault(val, []).extend([unit] * count)

    for val in sorted(set(src_by_val) & set(tgt_by_val)):
        s_units = src_by_val[val]
        t_units = tgt_by_val[val]
        pairs = min(len(s_units), len(t_units))
        for idx in range(pairs):
            s_unit = s_units[idx]
            t_unit = t_units[idx]
            remaining_src[(val, s_unit)] -= 1
            if remaining_src[(val, s_unit)] <= 0:
                del remaining_src[(val, s_unit)]
            remaining_tgt[(val, t_unit)] -= 1
            if remaining_tgt[(val, t_unit)] <= 0:
                del remaining_tgt[(val, t_unit)]

            val_str = format_decimal(val)
            findings.append(
                Finding(
                    severity=Severity.UNIT_OR_MATH,
                    check_type="UNIT_MISMATCH",
                    location_id=location_id,
                    source_quote=source_quote,
                    target_quote=target_quote,
                    message=(
                        f"Physical unit mismatch for value {val_str}: "
                        f"source has '{val_str} {s_unit}', target has '{val_str} {t_unit}'."
                    ),
                )
            )

    def _fmt_qty(val: Decimal, unit: str | None) -> str:
        val_str = format_decimal(val)
        return f"{val_str} {unit}" if unit else val_str

    if remaining_src or remaining_tgt:
        missing_parts = [
            f"{_fmt_qty(val, unit)} (x{cnt})" if cnt > 1 else _fmt_qty(val, unit)
            for (val, unit), cnt in sorted(
                remaining_src.items(), key=lambda item: (item[0][0], item[0][1] or "")
            )
        ]
        added_parts = [
            f"{_fmt_qty(val, unit)} (x{cnt})" if cnt > 1 else _fmt_qty(val, unit)
            for (val, unit), cnt in sorted(
                remaining_tgt.items(), key=lambda item: (item[0][0], item[0][1] or "")
            )
        ]
        details: list[str] = []
        if missing_parts:
            details.append(f"missing/altered from source: {', '.join(missing_parts)}")
        if added_parts:
            details.append(f"unexpected in target: {', '.join(added_parts)}")
        findings.append(
            Finding(
                severity=Severity.UNIT_OR_MATH,
                check_type="NUMBER_MISMATCH",
                location_id=location_id,
                source_quote=source_quote,
                target_quote=target_quote,
                message=f"Numeric value/quantity mismatch ({'; '.join(details)}).",
            )
        )

    return findings


def check_units_segments(
    segments: Sequence[Segment],
    source_locale: LocaleHint = "en",
    target_locale: LocaleHint = "es",
) -> list[Finding]:
    """Check numeric values and physical units across unlocked, translated segments."""
    findings: list[Finding] = []
    for seg in segments:
        if seg.is_locked or not seg.source_text.strip() or not seg.target_text.strip():
            continue
        src_q = extract_quantities(seg.source_text, locale_hint=source_locale)
        tgt_q = extract_quantities(seg.target_text, locale_hint=target_locale)
        findings.extend(
            _diff_quantities(
                src_q,
                tgt_q,
                location_id=seg.segment_id,
                source_quote=seg.source_text,
                target_quote=seg.target_text,
            )
        )
    return findings


def check_units_documents(
    source_blocks: Sequence[DocxBlock],
    target_blocks: Sequence[DocxBlock],
    source_locale: LocaleHint = "en",
    target_locale: LocaleHint = "es",
) -> list[Finding]:
    """Check document-wide numeric values and physical units between paired .docx documents."""
    src_all: list[tuple[Quantity, DocxBlock]] = []
    tgt_all: list[tuple[Quantity, DocxBlock]] = []

    for block in source_blocks:
        for qty in extract_quantities(block.text, locale_hint=source_locale):
            src_all.append((qty, block))
    for block in target_blocks:
        for qty in extract_quantities(block.text, locale_hint=target_locale):
            tgt_all.append((qty, block))

    src_counts = Counter(q.key for q, _ in src_all)
    tgt_counts = Counter(q.key for q, _ in tgt_all)

    remaining_src = src_counts - tgt_counts
    remaining_tgt = tgt_counts - src_counts
    if not remaining_src and not remaining_tgt:
        return []

    src_sample: dict[tuple[Decimal, str | None], DocxBlock] = {}
    for qty, block in src_all:
        src_sample.setdefault(qty.key, block)

    tgt_sample: dict[tuple[Decimal, str | None], DocxBlock] = {}
    for qty, block in tgt_all:
        tgt_sample.setdefault(qty.key, block)

    # First identify unit mismatches sharing the same numeric value.
    findings: list[Finding] = []
    src_by_val: dict[Decimal, list[str]] = {}
    for (val, unit), count in list(remaining_src.items()):
        if unit is not None:
            src_by_val.setdefault(val, []).extend([unit] * count)

    tgt_by_val: dict[Decimal, list[str]] = {}
    for (val, unit), count in list(remaining_tgt.items()):
        if unit is not None:
            tgt_by_val.setdefault(val, []).extend([unit] * count)

    for val in sorted(set(src_by_val) & set(tgt_by_val)):
        s_units = src_by_val[val]
        t_units = tgt_by_val[val]
        for idx in range(min(len(s_units), len(t_units))):
            s_unit = s_units[idx]
            t_unit = t_units[idx]
            remaining_src[(val, s_unit)] -= 1
            if remaining_src[(val, s_unit)] <= 0:
                del remaining_src[(val, s_unit)]
            remaining_tgt[(val, t_unit)] -= 1
            if remaining_tgt[(val, t_unit)] <= 0:
                del remaining_tgt[(val, t_unit)]

            s_blk = src_sample[(val, s_unit)]
            t_blk = tgt_sample[(val, t_unit)]
            val_str = format_decimal(val)
            findings.append(
                Finding(
                    severity=Severity.UNIT_OR_MATH,
                    check_type="UNIT_MISMATCH",
                    location_id=t_blk.location_id,
                    source_quote=f"[{s_blk.location_id}] {s_blk.text}",
                    target_quote=f"[{t_blk.location_id}] {t_blk.text}",
                    message=(
                        f"Physical unit mismatch for value {val_str}: "
                        f"source has '{val_str} {s_unit}', target has '{val_str} {t_unit}'."
                    ),
                )
            )

    for (val, unit), cnt in sorted(
        remaining_src.items(), key=lambda item: (item[0][0], item[0][1] or "")
    ):
        s_blk = src_sample[(val, unit)]
        label = f"{format_decimal(val)} {unit}" if unit else format_decimal(val)
        findings.append(
            Finding(
                severity=Severity.UNIT_OR_MATH,
                check_type="NUMBER_MISMATCH",
                location_id=s_blk.location_id,
                source_quote=f"[{s_blk.location_id}] {s_blk.text}",
                target_quote="",
                message=f"Source quantity '{label}' missing {cnt} occurrence(s) in target.",
            )
        )

    for (val, unit), cnt in sorted(
        remaining_tgt.items(), key=lambda item: (item[0][0], item[0][1] or "")
    ):
        t_blk = tgt_sample[(val, unit)]
        label = f"{format_decimal(val)} {unit}" if unit else format_decimal(val)
        findings.append(
            Finding(
                severity=Severity.UNIT_OR_MATH,
                check_type="NUMBER_MISMATCH",
                location_id=t_blk.location_id,
                source_quote="",
                target_quote=f"[{t_blk.location_id}] {t_blk.text}",
                message=f"Target contains {cnt} unexpected occurrence(s) of quantity '{label}'.",
            )
        )

    return findings
