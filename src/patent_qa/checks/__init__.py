"""Deterministic patent QA checks and high-level audit orchestrators."""

from __future__ import annotations

from pathlib import Path

from patent_qa.checks.claims import check_claims_documents, check_claims_segments
from patent_qa.checks.glossary import (
    GlossaryEntry,
    check_glossary_documents,
    check_glossary_segments,
    load_glossary,
)
from patent_qa.checks.numerals import (
    check_numerals_documents,
    check_numerals_segments,
    extract_reference_numerals,
)
from patent_qa.checks.units import (
    LocaleHint,
    check_units_documents,
    check_units_segments,
    extract_quantities,
    normalize_number,
)
from patent_qa.models import AuditReport, Finding, LanguageDirection, Severity
from patent_qa.parsers.docx_parser import parse_docx
from patent_qa.parsers.sdlxliff import parse_sdlxliff


def _locale_from_lang_code(lang_code: str | None, fallback: LocaleHint) -> LocaleHint:
    if not lang_code:
        return fallback
    prefix = lang_code.strip().lower().split("-", 1)[0].split("_", 1)[0]
    if prefix == "es":
        return "es"
    if prefix == "en":
        return "en"
    return fallback


def _resolve_locales(
    direction: LanguageDirection,
    source_lang: str | None = None,
    target_lang: str | None = None,
) -> tuple[LocaleHint, LocaleHint]:
    if direction == LanguageDirection.EN_ES:
        return ("en", "es")
    if direction == LanguageDirection.ES_EN:
        return ("es", "en")
    return (
        _locale_from_lang_code(source_lang, "en"),
        _locale_from_lang_code(target_lang, "es"),
    )


def run_sdlxliff_audit(
    sdlxliff_path: str | Path,
    glossary_path: str | Path | None = None,
    *,
    direction: LanguageDirection = LanguageDirection.AUTO,
) -> AuditReport:
    """Run all patent QA checks on a Trados .sdlxliff file (strictly read-only)."""
    path = Path(sdlxliff_path)
    parsed = parse_sdlxliff(path)
    segments = parsed.segments
    locked_count = sum(1 for seg in segments if seg.is_locked)
    source_locale, target_locale = _resolve_locales(
        direction,
        source_lang=parsed.source_language,
        target_lang=parsed.target_language,
    )

    findings: list[Finding] = list(parsed.findings)
    if locked_count > 0:
        findings.append(
            Finding(
                severity=Severity.INFO,
                check_type="LOCKED_SEGMENTS_SKIPPED",
                location_id="DOC",
                source_quote="",
                target_quote="",
                message=f"Skipped {locked_count} locked segment(s) during content QA checks.",
            )
        )

    findings.extend(check_claims_segments(segments))
    findings.extend(check_numerals_segments(segments))
    findings.extend(
        check_units_segments(
            segments,
            source_locale=source_locale,
            target_locale=target_locale,
        )
    )

    if glossary_path is not None:
        entries = load_glossary(glossary_path)
        findings.extend(check_glossary_segments(segments, entries))

    findings.sort(key=lambda f: f.sort_key)

    return AuditReport(
        input_description=path.name,
        total_segments=len(segments),
        locked_segments_skipped=locked_count,
        has_tracked_changes=False,
        findings=findings,
    )


def run_docx_pair_audit(
    source_path: str | Path,
    target_path: str | Path,
    glossary_path: str | Path | None = None,
    *,
    direction: LanguageDirection = LanguageDirection.EN_ES,
) -> AuditReport:
    """Run all patent QA checks on paired source and target .docx files (strictly read-only)."""
    src_path = Path(source_path)
    tgt_path = Path(target_path)
    source_locale, target_locale = _resolve_locales(direction)

    src_parsed = parse_docx(src_path)
    tgt_parsed = parse_docx(tgt_path)

    findings: list[Finding] = []
    for finding in src_parsed.findings:
        findings.append(
            Finding(
                severity=finding.severity,
                check_type=finding.check_type,
                location_id=finding.location_id,
                source_quote=finding.source_quote,
                target_quote=finding.target_quote,
                message=f"[Source: {src_path.name}] {finding.message}",
            )
        )
    for finding in tgt_parsed.findings:
        findings.append(
            Finding(
                severity=finding.severity,
                check_type=finding.check_type,
                location_id=finding.location_id,
                source_quote=finding.source_quote,
                target_quote=finding.target_quote,
                message=f"[Target: {tgt_path.name}] {finding.message}",
            )
        )

    findings.extend(check_claims_documents(src_parsed.blocks, tgt_parsed.blocks))
    findings.extend(check_numerals_documents(src_parsed.blocks, tgt_parsed.blocks))
    findings.extend(
        check_units_documents(
            src_parsed.blocks,
            tgt_parsed.blocks,
            source_locale=source_locale,
            target_locale=target_locale,
        )
    )

    if glossary_path is not None:
        entries = load_glossary(glossary_path)
        findings.extend(check_glossary_documents(src_parsed.blocks, tgt_parsed.blocks, entries))

    findings.sort(key=lambda f: f.sort_key)

    return AuditReport(
        input_description=f"{src_path.name} -> {tgt_path.name}",
        total_segments=len(src_parsed.blocks) + len(tgt_parsed.blocks),
        locked_segments_skipped=0,
        has_tracked_changes=src_parsed.has_tracked_changes or tgt_parsed.has_tracked_changes,
        findings=findings,
    )


__all__ = [
    "GlossaryEntry",
    "check_claims_documents",
    "check_claims_segments",
    "check_glossary_documents",
    "check_glossary_segments",
    "check_numerals_documents",
    "check_numerals_segments",
    "check_units_documents",
    "check_units_segments",
    "extract_quantities",
    "extract_reference_numerals",
    "load_glossary",
    "normalize_number",
    "run_docx_pair_audit",
    "run_sdlxliff_audit",
]
