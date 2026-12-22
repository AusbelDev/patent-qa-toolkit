"""Case-insensitive, word-boundary-aware CSV glossary enforcement check."""

from __future__ import annotations

import csv
import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from patent_qa.models import DocxBlock, Finding, Segment, Severity

_REQUIRED_COLUMNS: frozenset[str] = frozenset(
    {"source_term", "target_term", "forbidden_target", "notes"}
)

_SPANISH_CONNECTORS: frozenset[str] = frozenset(
    {"de", "del", "al", "el", "la", "los", "las", "un", "una", "en", "con", "por", "para", "y", "o"}
)


@dataclass(frozen=True, slots=True)
class GlossaryEntry:
    """Single client terminology rule loaded from a UTF-8 CSV glossary."""

    source_term: str
    target_term: str
    forbidden_targets: tuple[str, ...] = ()
    notes: str = ""


@dataclass(frozen=True, slots=True)
class _CompiledEntry:
    entry: GlossaryEntry
    source_re: re.Pattern[str]
    target_re: re.Pattern[str] | None
    forbidden_res: tuple[tuple[str, re.Pattern[str]], ...]


def _normalize_ws(text: str) -> str:
    return " ".join(text.split())


def _compile_exact_term(term: str) -> re.Pattern[str]:
    """Compile a case-insensitive, Unicode word-boundary, whitespace-flexible regex."""
    words = _normalize_ws(term).split(" ")
    pattern = r"\s+".join(re.escape(w) for w in words if w)
    return re.compile(rf"(?<!\w){pattern}(?!\w)", re.IGNORECASE)


def _inflect_spanish_word(word: str) -> str:
    """Return a lightweight regex matching common Spanish gender/number inflections of a word."""
    lower = word.lower()
    if len(word) < 4 or lower in _SPANISH_CONNECTORS or not word.isalpha():
        return re.escape(word)
    if len(word) >= 5 and lower.endswith(("ión", "ion")):
        return rf"{re.escape(word[:-3])}(?:i[oó]n|iones)"
    if len(word) >= 5 and lower.endswith(("os", "as")):
        return rf"{re.escape(word[:-2])}[oa]s?"
    if lower.endswith(("o", "a")):
        return rf"{re.escape(word[:-1])}[oa]s?"
    if len(word) >= 5 and lower.endswith("es"):
        return rf"{re.escape(word[:-2])}(?:e?s)?"
    if lower.endswith("e"):
        return rf"{re.escape(word[:-1])}es?"
    if lower[-1] in "lrndz":
        return rf"{re.escape(word)}(?:es)?"
    return re.escape(word)


def _compile_inflected_target_term(term: str) -> re.Pattern[str]:
    """Compile a target-term matcher allowing lightweight Spanish inflection and whitespace normalization."""
    words = _normalize_ws(term).split(" ")
    pattern = r"\s+".join(_inflect_spanish_word(w) for w in words if w)
    return re.compile(rf"(?<!\w){pattern}(?!\w)", re.IGNORECASE)


def _compile_entries(entries: Sequence[GlossaryEntry]) -> list[_CompiledEntry]:
    compiled: list[_CompiledEntry] = []
    for entry in entries:
        src = _normalize_ws(entry.source_term)
        tgt = _normalize_ws(entry.target_term)
        forbs = tuple(_normalize_ws(f) for f in entry.forbidden_targets if _normalize_ws(f))
        # Skip rows without source_term or where both target_term and forbidden_target are blank.
        if not src or (not tgt and not forbs):
            continue
        cleaned_entry = GlossaryEntry(
            source_term=src,
            target_term=tgt,
            forbidden_targets=forbs,
            notes=entry.notes.strip(),
        )
        src_re = _compile_exact_term(src)
        tgt_re = _compile_inflected_target_term(tgt) if tgt else None
        forb_res = tuple((f, _compile_exact_term(f)) for f in forbs)
        compiled.append(
            _CompiledEntry(
                entry=cleaned_entry,
                source_re=src_re,
                target_re=tgt_re,
                forbidden_res=forb_res,
            )
        )
    return compiled


def _detect_cross_forbidden_conflicts(
    compiled: Sequence[_CompiledEntry],
) -> tuple[set[str], list[Finding]]:
    """Detect forbidden_target terms that equal another row's valid target_term (case-insensitive)."""
    target_owners: dict[str, list[str]] = defaultdict(list)
    for item in compiled:
        if item.entry.target_term:
            target_owners[item.entry.target_term.casefold()].append(item.entry.source_term)

    conflicting_keys: set[str] = set()
    conflict_details: dict[str, tuple[str, list[str], list[str]]] = {}

    for item in compiled:
        src_key = item.entry.source_term.casefold()
        for forbidden_str, _ in item.forbidden_res:
            f_key = forbidden_str.casefold()
            other_owners = [
                owner for owner in target_owners.get(f_key, ()) if owner.casefold() != src_key
            ]
            if other_owners:
                conflicting_keys.add(f_key)
                if f_key not in conflict_details:
                    conflict_details[f_key] = (forbidden_str, [item.entry.source_term], other_owners)
                else:
                    disp, forb_srcs, valid_srcs = conflict_details[f_key]
                    if item.entry.source_term not in forb_srcs:
                        forb_srcs.append(item.entry.source_term)
                    for owner in other_owners:
                        if owner not in valid_srcs:
                            valid_srcs.append(owner)

    findings: list[Finding] = []
    for f_key in sorted(conflict_details):
        disp, forb_srcs, valid_srcs = conflict_details[f_key]
        findings.append(
            Finding(
                severity=Severity.INFO,
                check_type="GLOSSARY_CONFLICT",
                location_id="DOC",
                source_quote="",
                target_quote="",
                message=(
                    f"Glossary conflict: forbidden_target '{disp}' (for {', '.join(repr(s) for s in forb_srcs)}) "
                    f"is also a valid target_term (for {', '.join(repr(s) for s in valid_srcs)}). "
                    f"Skipping global unaligned forbidden check for '{disp}' to prevent false positives."
                ),
            )
        )

    return conflicting_keys, findings


def load_glossary(path: str | Path) -> list[GlossaryEntry]:
    """Load a UTF-8 CSV glossary strictly read-only.

    Expected columns: source_term,target_term,forbidden_target,notes
    """
    file_path = Path(path)
    entries: list[GlossaryEntry] = []

    with file_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        fieldnames = set(reader.fieldnames or ())
        missing_cols = _REQUIRED_COLUMNS - fieldnames
        if missing_cols:
            cols_str = ", ".join(sorted(missing_cols))
            raise ValueError(f"Glossary CSV missing required column(s): {cols_str}")

        for row in reader:
            source_term = _normalize_ws(row.get("source_term") or "")
            if not source_term:
                continue
            target_term = _normalize_ws(row.get("target_term") or "")
            raw_forbidden = (row.get("forbidden_target") or "").strip()
            forbidden_targets = tuple(
                _normalize_ws(part) for part in raw_forbidden.split("|") if _normalize_ws(part)
            )
            notes = (row.get("notes") or "").strip()
            entries.append(
                GlossaryEntry(
                    source_term=source_term,
                    target_term=target_term,
                    forbidden_targets=forbidden_targets,
                    notes=notes,
                )
            )

    return entries


def check_glossary_segments(
    segments: Sequence[Segment],
    entries: Sequence[GlossaryEntry],
) -> list[Finding]:
    """Check glossary compliance on each unlocked, translated .sdlxliff segment."""
    compiled = _compile_entries(entries)
    if not compiled:
        return []

    findings: list[Finding] = []
    for seg in segments:
        if seg.is_locked or not seg.source_text.strip() or not seg.target_text.strip():
            continue

        for item in compiled:
            if not item.source_re.search(seg.source_text):
                continue

            note_suffix = f" ({item.entry.notes})" if item.entry.notes else ""
            if item.target_re is not None and not item.target_re.search(seg.target_text):
                findings.append(
                    Finding(
                        severity=Severity.TERMINOLOGY,
                        check_type="GLOSSARY_MISSING_TERM",
                        location_id=seg.segment_id,
                        source_quote=seg.source_text,
                        target_quote=seg.target_text,
                        message=(
                            f"Glossary violation: source contains '{item.entry.source_term}', "
                            f"but required target term '{item.entry.target_term}' is absent"
                            f"{note_suffix}."
                        ),
                    )
                )

            for forbidden_str, forbidden_re in item.forbidden_res:
                if forbidden_re.search(seg.target_text):
                    findings.append(
                        Finding(
                            severity=Severity.TERMINOLOGY,
                            check_type="GLOSSARY_FORBIDDEN_TERM",
                            location_id=seg.segment_id,
                            source_quote=seg.source_text,
                            target_quote=seg.target_text,
                            message=(
                                f"Forbidden term '{forbidden_str}' found in target for "
                                f"source term '{item.entry.source_term}' "
                                f"(preferred: '{item.entry.target_term}'){note_suffix}."
                            ),
                        )
                    )

    return findings


def check_glossary_documents(
    source_blocks: Sequence[DocxBlock],
    target_blocks: Sequence[DocxBlock],
    entries: Sequence[GlossaryEntry],
) -> list[Finding]:
    """Check glossary compliance across paired (unaligned) .docx documents."""
    compiled = _compile_entries(entries)
    if not compiled:
        return []

    conflicting_forbidden, conflict_findings = _detect_cross_forbidden_conflicts(compiled)
    findings: list[Finding] = list(conflict_findings)

    for item in compiled:
        matching_src_blocks = [b for b in source_blocks if item.source_re.search(b.text)]
        if not matching_src_blocks:
            continue

        first_src = matching_src_blocks[0]
        note_suffix = f" ({item.entry.notes})" if item.entry.notes else ""

        if item.target_re is not None:
            has_required_target = any(item.target_re.search(b.text) for b in target_blocks)
            if not has_required_target:
                findings.append(
                    Finding(
                        severity=Severity.TERMINOLOGY,
                        check_type="GLOSSARY_MISSING_TERM",
                        location_id=first_src.location_id,
                        source_quote=f"[{first_src.location_id}] {first_src.text}",
                        target_quote="",
                        message=(
                            f"Glossary violation: source contains '{item.entry.source_term}', "
                            f"but required target term '{item.entry.target_term}' was not found "
                            f"in target document{note_suffix}."
                        ),
                    )
                )

        for forbidden_str, forbidden_re in item.forbidden_res:
            if forbidden_str.casefold() in conflicting_forbidden:
                continue
            for tgt_blk in target_blocks:
                if forbidden_re.search(tgt_blk.text):
                    findings.append(
                        Finding(
                            severity=Severity.TERMINOLOGY,
                            check_type="GLOSSARY_FORBIDDEN_TERM",
                            location_id=tgt_blk.location_id,
                            source_quote="",
                            target_quote=f"[{tgt_blk.location_id}] {tgt_blk.text}",
                            message=(
                                f"Forbidden term '{forbidden_str}' found in target for "
                                f"source term '{item.entry.source_term}' "
                                f"(preferred: '{item.entry.target_term}'){note_suffix}."
                            ),
                        )
                    )

    return findings
