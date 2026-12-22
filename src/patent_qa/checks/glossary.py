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


def _normalize_ws(text: str) -> str:
    return " ".join(text.split())


def _split_pipe_variants(raw: str) -> tuple[str, ...]:
    seen: set[str] = set()
    variants: list[str] = []
    for part in raw.split("|"):
        cleaned = _normalize_ws(part)
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key not in seen:
            seen.add(key)
            variants.append(cleaned)
    return tuple(variants)


@dataclass(frozen=True, slots=True)
class GlossaryEntry:
    """Single client terminology rule loaded from a UTF-8 CSV glossary."""

    source_term: str
    target_term: str
    forbidden_targets: tuple[str, ...] = ()
    notes: str = ""

    @property
    def target_terms(self) -> tuple[str, ...]:
        """Return pipe-delimited approved target variants with whitespace normalized."""
        return _split_pipe_variants(self.target_term)


@dataclass(frozen=True, slots=True)
class _CompiledEntry:
    entry: GlossaryEntry
    source_re: re.Pattern[str]
    target_res: tuple[tuple[str, re.Pattern[str]], ...]
    forbidden_res: tuple[tuple[str, re.Pattern[str]], ...]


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


def _merge_entries(entries: Sequence[GlossaryEntry]) -> list[GlossaryEntry]:
    """Merge duplicate source_term rows (case-insensitive) and drop completely blank rules."""
    order: list[str] = []
    display_src: dict[str, str] = {}
    targets_by_src: dict[str, list[str]] = defaultdict(list)
    targets_seen: dict[str, set[str]] = defaultdict(set)
    forbs_by_src: dict[str, list[str]] = defaultdict(list)
    forbs_seen: dict[str, set[str]] = defaultdict(set)
    notes_by_src: dict[str, list[str]] = defaultdict(list)
    notes_seen: dict[str, set[str]] = defaultdict(set)

    for entry in entries:
        src = _normalize_ws(entry.source_term)
        if not src:
            continue
        src_key = src.casefold()
        if src_key not in display_src:
            display_src[src_key] = src
            order.append(src_key)

        for tgt in _split_pipe_variants(entry.target_term):
            t_key = tgt.casefold()
            if t_key not in targets_seen[src_key]:
                targets_seen[src_key].add(t_key)
                targets_by_src[src_key].append(tgt)

        for raw_forb in entry.forbidden_targets:
            for forb in _split_pipe_variants(raw_forb):
                f_key = forb.casefold()
                if f_key not in forbs_seen[src_key]:
                    forbs_seen[src_key].add(f_key)
                    forbs_by_src[src_key].append(forb)

        note = entry.notes.strip()
        if note and note.casefold() not in notes_seen[src_key]:
            notes_seen[src_key].add(note.casefold())
            notes_by_src[src_key].append(note)

    merged: list[GlossaryEntry] = []
    for src_key in order:
        tgts = targets_by_src[src_key]
        forbs = tuple(forbs_by_src[src_key])
        if not tgts and not forbs:
            continue
        merged.append(
            GlossaryEntry(
                source_term=display_src[src_key],
                target_term="|".join(tgts),
                forbidden_targets=forbs,
                notes="; ".join(notes_by_src[src_key]),
            )
        )
    return merged


def _compile_entries(entries: Sequence[GlossaryEntry]) -> list[_CompiledEntry]:
    compiled: list[_CompiledEntry] = []
    for entry in _merge_entries(entries):
        src_re = _compile_exact_term(entry.source_term)
        tgt_res = tuple((t, _compile_inflected_target_term(t)) for t in entry.target_terms)
        forb_res = tuple((f, _compile_exact_term(f)) for f in entry.forbidden_targets)
        compiled.append(
            _CompiledEntry(
                entry=entry,
                source_re=src_re,
                target_res=tgt_res,
                forbidden_res=forb_res,
            )
        )
    return compiled


def _format_target_variants(variants: Sequence[str]) -> str:
    if len(variants) == 1:
        return f"'{variants[0]}'"
    return " or ".join(f"'{v}'" for v in variants)


def _detect_cross_forbidden_conflicts(
    compiled: Sequence[_CompiledEntry],
) -> tuple[set[str], list[Finding]]:
    """Detect any forbidden_target variant matching any valid target_term variant (case-insensitive)."""
    target_owners: dict[str, list[str]] = defaultdict(list)
    for item in compiled:
        for tgt_variant in item.entry.target_terms:
            t_key = tgt_variant.casefold()
            if item.entry.source_term not in target_owners[t_key]:
                target_owners[t_key].append(item.entry.source_term)

    conflicting_keys: set[str] = set()
    conflict_details: dict[str, tuple[str, list[str], list[str]]] = {}

    for item in compiled:
        for forbidden_str, _ in item.forbidden_res:
            f_key = forbidden_str.casefold()
            owners = target_owners.get(f_key, ())
            if owners:
                conflicting_keys.add(f_key)
                if f_key not in conflict_details:
                    conflict_details[f_key] = (
                        forbidden_str,
                        [item.entry.source_term],
                        list(owners),
                    )
                else:
                    disp, forb_srcs, valid_srcs = conflict_details[f_key]
                    if item.entry.source_term not in forb_srcs:
                        forb_srcs.append(item.entry.source_term)
                    for owner in owners:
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
    """Load a UTF-8 CSV glossary strictly read-only, merging duplicate source_term rows.

    Expected columns: source_term,target_term,forbidden_target,notes
    """
    file_path = Path(path)
    raw_entries: list[GlossaryEntry] = []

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
            target_variants = _split_pipe_variants(row.get("target_term") or "")
            forbidden_targets = _split_pipe_variants(row.get("forbidden_target") or "")
            notes = (row.get("notes") or "").strip()
            raw_entries.append(
                GlossaryEntry(
                    source_term=source_term,
                    target_term="|".join(target_variants),
                    forbidden_targets=forbidden_targets,
                    notes=notes,
                )
            )

    # Preserve entries with blank target+forbidden if loaded directly (e.g., draft CSV round-trip),
    # while merging any duplicate source_term rows cleanly.
    order: list[str] = []
    display_src: dict[str, str] = {}
    targets_by_src: dict[str, list[str]] = defaultdict(list)
    targets_seen: dict[str, set[str]] = defaultdict(set)
    forbs_by_src: dict[str, list[str]] = defaultdict(list)
    forbs_seen: dict[str, set[str]] = defaultdict(set)
    notes_by_src: dict[str, list[str]] = defaultdict(list)
    notes_seen: dict[str, set[str]] = defaultdict(set)

    for entry in raw_entries:
        src_key = entry.source_term.casefold()
        if src_key not in display_src:
            display_src[src_key] = entry.source_term
            order.append(src_key)
        for t in entry.target_terms:
            if t.casefold() not in targets_seen[src_key]:
                targets_seen[src_key].add(t.casefold())
                targets_by_src[src_key].append(t)
        for f in entry.forbidden_targets:
            if f.casefold() not in forbs_seen[src_key]:
                forbs_seen[src_key].add(f.casefold())
                forbs_by_src[src_key].append(f)
        if entry.notes and entry.notes.casefold() not in notes_seen[src_key]:
            notes_seen[src_key].add(entry.notes.casefold())
            notes_by_src[src_key].append(entry.notes)

    return [
        GlossaryEntry(
            source_term=display_src[k],
            target_term="|".join(targets_by_src[k]),
            forbidden_targets=tuple(forbs_by_src[k]),
            notes="; ".join(notes_by_src[k]),
        )
        for k in order
    ]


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
            if item.target_res and not any(
                tgt_re.search(seg.target_text) for _, tgt_re in item.target_res
            ):
                preferred_label = _format_target_variants(item.entry.target_terms)
                findings.append(
                    Finding(
                        severity=Severity.TERMINOLOGY,
                        check_type="GLOSSARY_MISSING_TERM",
                        location_id=seg.segment_id,
                        source_quote=seg.source_text,
                        target_quote=seg.target_text,
                        message=(
                            f"Glossary violation: source contains '{item.entry.source_term}', "
                            f"but required target term {preferred_label} is absent"
                            f"{note_suffix}."
                        ),
                    )
                )

            preferred_display = _format_target_variants(item.entry.target_terms) if item.entry.target_terms else "''"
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
                                f"(preferred: {preferred_display}){note_suffix}."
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

        if item.target_res:
            has_required_target = any(
                tgt_re.search(b.text) for b in target_blocks for _, tgt_re in item.target_res
            )
            if not has_required_target:
                preferred_label = _format_target_variants(item.entry.target_terms)
                findings.append(
                    Finding(
                        severity=Severity.TERMINOLOGY,
                        check_type="GLOSSARY_MISSING_TERM",
                        location_id=first_src.location_id,
                        source_quote=f"[{first_src.location_id}] {first_src.text}",
                        target_quote="",
                        message=(
                            f"Glossary violation: source contains '{item.entry.source_term}', "
                            f"but required target term {preferred_label} was not found "
                            f"in target document{note_suffix}."
                        ),
                    )
                )

        preferred_display = _format_target_variants(item.entry.target_terms) if item.entry.target_terms else "''"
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
                                f"(preferred: {preferred_display}){note_suffix}."
                            ),
                        )
                    )

    return findings
