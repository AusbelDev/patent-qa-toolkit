"""Validation tests for Trados Studio 2026 QA Checker regexes in trados/patent_qa_regex.md."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from patent_qa.parsers.sdlxliff import parse_sdlxliff

REPO_ROOT = Path(__file__).resolve().parent.parent
TRADOS_REGEX_MD = REPO_ROOT / "trados" / "patent_qa_regex.md"
SYNTHETIC_SDLXLIFF = Path(__file__).parent / "fixtures" / "synthetic_patent.sdlxliff"

_RULE_HEADER_RE = re.compile(r"^###\s+`([A-Z]+(?:-[A-Z]+)*-\d+)`\s+—\s+(.+)$")
_FIELD_RE = re.compile(r"^-\s+\*\*(.+?):\*\*\s+`(.*)`$")


@dataclass(frozen=True)
class TradosRegexRule:
    rule_id: str
    title: str
    condition: str
    severity: str
    ignore_case: bool
    regex_source: str | None
    regex_target: str | None


def _parse_trados_rules(md_path: Path) -> dict[str, TradosRegexRule]:
    """Parse every Trados QA Checker rule directly from trados/patent_qa_regex.md."""
    rules: dict[str, TradosRegexRule] = {}
    current_id: str | None = None
    current_title = ""
    fields: dict[str, str] = {}

    def _flush() -> None:
        nonlocal current_id, current_title, fields
        if current_id is None:
            return
        src = fields["RegEx Source"]
        tgt = fields["RegEx Target"]
        rules[current_id] = TradosRegexRule(
            rule_id=current_id,
            title=current_title,
            condition=fields["Condition"],
            severity=fields["Severity"],
            ignore_case=fields["Ignore Case"].strip().lower() == "yes",
            regex_source=None if src == "(none)" else src,
            regex_target=None if tgt == "(none)" else tgt,
        )
        current_id = None
        current_title = ""
        fields = {}

    for line in md_path.read_text(encoding="utf-8").splitlines():
        header_match = _RULE_HEADER_RE.match(line.strip())
        if header_match:
            _flush()
            current_id = header_match.group(1)
            current_title = header_match.group(2)
            continue
        if current_id is not None:
            field_match = _FIELD_RE.match(line.strip())
            if field_match:
                fields[field_match.group(1)] = field_match.group(2)

    _flush()
    return rules


def _substitute_backrefs(template: str, match: re.Match[str]) -> str:
    """Substitute Trados .NET grouped backreferences ($1, $2, ...) with escaped literal values."""
    result = template
    for idx in range(1, len(match.groups()) + 1):
        val = match.group(idx) or ""
        result = result.replace(f"${idx}", re.escape(val))
    return result


def _triggers_trados_rule(rule: TradosRegexRule, source: str, target: str) -> bool:
    """Simulate Trados Studio QA Checker regex evaluation for a source/target segment pair."""
    flags = re.IGNORECASE if rule.ignore_case else 0
    cond = rule.condition.lower()

    if "target check only" in cond:
        assert rule.regex_target is not None
        return re.search(rule.regex_target, target, flags) is not None

    if "both target and source match" in cond:
        assert rule.regex_source is not None and rule.regex_target is not None
        return (
            re.search(rule.regex_source, source, flags) is not None
            and re.search(rule.regex_target, target, flags) is not None
        )

    if "grouped search expression" in cond and "source matches but not target" in cond:
        assert rule.regex_source is not None and rule.regex_target is not None
        for src_match in re.finditer(rule.regex_source, source, flags):
            expected_tgt = _substitute_backrefs(rule.regex_target, src_match)
            if re.search(expected_tgt, target, flags) is None:
                return True
        return False

    if "grouped search expression" in cond and "target matches but not source" in cond:
        assert rule.regex_source is not None and rule.regex_target is not None
        for tgt_match in re.finditer(rule.regex_target, target, flags):
            expected_src = _substitute_backrefs(rule.regex_source, tgt_match)
            if re.search(expected_src, source, flags) is None:
                return True
        return False

    if "source matches but not target" in cond:
        assert rule.regex_source is not None and rule.regex_target is not None
        return (
            re.search(rule.regex_source, source, flags) is not None
            and re.search(rule.regex_target, target, flags) is None
        )

    raise AssertionError(f"Unhandled Trados condition: {rule.condition}")


def test_all_trados_regex_patterns_exist_and_compile() -> None:
    assert TRADOS_REGEX_MD.is_file()
    rules = _parse_trados_rules(TRADOS_REGEX_MD)

    expected_ids = {
        "NUM-01",
        "NUM-02",
        "NUM-03",
        "CLM-01",
        "CLM-02",
        "CLM-03",
        "UNIT-01",
        "UNIT-02",
        "UNIT-03",
        "MOD-01",
        "MOD-02",
        "MOD-03",
        "CLM-ESEN-01",
        "CLM-ESEN-02",
        "CLM-ESEN-03",
        "UNIT-ESEN-01",
        "MOD-ESEN-01",
        "MOD-ESEN-02",
        "MOD-ESEN-03",
    }
    assert expected_ids.issubset(rules.keys())

    for rule in rules.values():
        flags = re.IGNORECASE if rule.ignore_case else 0
        if rule.regex_source is not None:
            re.compile(rule.regex_source, flags)
        if rule.regex_target is not None:
            re.compile(rule.regex_target, flags)


def test_trados_rules_catch_planted_defects_in_synthetic_sdlxliff() -> None:
    rules = _parse_trados_rules(TRADOS_REGEX_MD)
    parsed = parse_sdlxliff(SYNTHETIC_SDLXLIFF)
    by_id = {seg.segment_id: seg for seg in parsed.segments}

    # Segment 1: 10a -> 10b
    seg1 = by_id["1"]
    assert _triggers_trados_rule(rules["NUM-01"], seg1.source_text, seg1.target_text) is True
    assert _triggers_trados_rule(rules["NUM-02"], seg1.source_text, seg1.target_text) is True

    # Segment 2: 25 MPa -> 25 psi, and valid ES locale 1.250,5 mm
    seg2 = by_id["2"]
    assert _triggers_trados_rule(rules["UNIT-01"], seg2.source_text, seg2.target_text) is True
    assert _triggers_trados_rule(rules["UNIT-02"], seg2.source_text, seg2.target_text) is False
    assert _triggers_trados_rule(rules["UNIT-03"], seg2.source_text, seg2.target_text) is False

    # Segment 4: Claim 2 self-references claim 2 instead of claim 1
    seg4 = by_id["4"]
    assert _triggers_trados_rule(rules["CLM-01"], seg4.source_text, seg4.target_text) is True
    assert _triggers_trados_rule(rules["CLM-03"], seg4.source_text, seg4.target_text) is True

    # Clean fallback segment triggers none of the numeral/claim/unit rules
    fb = by_id["tu-fallback"]
    for rid in ("NUM-01", "NUM-02", "NUM-03", "CLM-01", "CLM-03", "UNIT-01", "UNIT-02", "UNIT-03"):
        assert _triggers_trados_rule(rules[rid], fb.source_text, fb.target_text) is False


def test_trados_rules_cover_parenthetical_ranges_spacing_and_modals() -> None:
    rules = _parse_trados_rules(TRADOS_REGEX_MD)

    # NUM-03: Parenthetical numeral
    assert _triggers_trados_rule(rules["NUM-03"], "valve (10a)", "válvula (10b)") is True
    assert _triggers_trados_rule(rules["NUM-03"], "valve (10a)", "válvula (10a)") is False

    # CLM-02: Claim ranges
    assert (
        _triggers_trados_rule(
            rules["CLM-02"],
            "The valve according to claims 1 to 3.",
            "La válvula según las reivindicaciones 1 a 4.",
        )
        is True
    )
    assert (
        _triggers_trados_rule(
            rules["CLM-02"],
            "The valve according to claims 1 to 3.",
            "La válvula según las reivindicaciones 1 a 3.",
        )
        is False
    )

    # UNIT-02 & UNIT-03: Glued unit & untranslated EN number
    assert _triggers_trados_rule(rules["UNIT-02"], "25 MPa", "25MPa") is True
    assert _triggers_trados_rule(rules["UNIT-02"], "25 MPa", "25 MPa") is False
    assert _triggers_trados_rule(rules["UNIT-03"], "1,250.5 mm", "1,250.5 mm") is True
    assert _triggers_trados_rule(rules["UNIT-03"], "1,250.5 mm", "1.250,5 mm") is False

    # MOD-01: shall/must weakened to puede/podría
    assert (
        _triggers_trados_rule(
            rules["MOD-01"],
            "The valve shall close automatically.",
            "La válvula puede cerrarse automáticamente.",
        )
        is True
    )
    assert (
        _triggers_trados_rule(
            rules["MOD-01"],
            "The valve shall close automatically.",
            "La válvula deberá cerrarse automáticamente.",
        )
        is False
    )

    # MOD-02: may strengthened to debe/deberá
    assert (
        _triggers_trados_rule(
            rules["MOD-02"],
            "The housing may include an auxiliary spring.",
            "La carcasa deberá incluir un resorte auxiliar.",
        )
        is True
    )
    assert (
        _triggers_trados_rule(
            rules["MOD-02"],
            "The housing may include an auxiliary spring.",
            "La carcasa puede incluir un resorte auxiliar.",
        )
        is False
    )

    # MOD-03: should missing advisory Spanish equivalent
    assert (
        _triggers_trados_rule(
            rules["MOD-03"],
            "The seal should be inspected periodically.",
            "El sello se inspecciona periódicamente.",
        )
        is True
    )
    assert (
        _triggers_trados_rule(
            rules["MOD-03"],
            "The seal should be inspected periodically.",
            "El sello debería inspeccionarse periódicamente.",
        )
        is False
    )


def test_trados_mirrored_es_to_en_rules() -> None:
    rules = _parse_trados_rules(TRADOS_REGEX_MD)

    # CLM-ESEN-01 & CLM-ESEN-03: Singular ES -> EN dependency + English self-reference
    assert (
        _triggers_trados_rule(
            rules["CLM-ESEN-01"],
            "2. El conjunto según la reivindicación 1.",
            "2. The assembly according to claim 2.",
        )
        is True
    )
    assert (
        _triggers_trados_rule(
            rules["CLM-ESEN-01"],
            "2. El conjunto según la reivindicación 1.",
            "2. The assembly according to claim 1.",
        )
        is False
    )
    assert (
        _triggers_trados_rule(
            rules["CLM-ESEN-03"],
            "2. El conjunto según la reivindicación 1.",
            "2. The assembly according to claim 2.",
        )
        is True
    )

    # CLM-ESEN-02: Range ES -> EN
    assert (
        _triggers_trados_rule(
            rules["CLM-ESEN-02"],
            "El dispositivo según las reivindicaciones 1 a 3.",
            "The device according to claims 1 to 4.",
        )
        is True
    )
    assert (
        _triggers_trados_rule(
            rules["CLM-ESEN-02"],
            "El dispositivo según las reivindicaciones 1 a 3.",
            "The device according to claims 1 to 3.",
        )
        is False
    )

    # UNIT-ESEN-01: Untranslated ES thousands/decimal in EN target
    assert _triggers_trados_rule(rules["UNIT-ESEN-01"], "1.250,5 mm", "1.250,5 mm") is True
    assert _triggers_trados_rule(rules["UNIT-ESEN-01"], "1.250,5 mm", "1,250.5 mm") is False

    # MOD-ESEN-01..03: Spanish modals -> English modals
    assert (
        _triggers_trados_rule(
            rules["MOD-ESEN-01"],
            "La válvula deberá cerrarse automáticamente.",
            "The valve may close automatically.",
        )
        is True
    )
    assert (
        _triggers_trados_rule(
            rules["MOD-ESEN-01"],
            "La válvula deberá cerrarse automáticamente.",
            "The valve shall close automatically.",
        )
        is False
    )
    assert (
        _triggers_trados_rule(
            rules["MOD-ESEN-02"],
            "La carcasa puede incluir un resorte.",
            "The housing must include a spring.",
        )
        is True
    )
    assert (
        _triggers_trados_rule(
            rules["MOD-ESEN-02"],
            "La carcasa puede incluir un resorte.",
            "The housing may include a spring.",
        )
        is False
    )
    assert (
        _triggers_trados_rule(
            rules["MOD-ESEN-03"],
            "El sello debería inspeccionarse periódicamente.",
            "The seal is inspected periodically.",
        )
        is True
    )
    assert (
        _triggers_trados_rule(
            rules["MOD-ESEN-03"],
            "El sello debería inspeccionarse periódicamente.",
            "The seal should be inspected periodically.",
        )
        is False
    )
