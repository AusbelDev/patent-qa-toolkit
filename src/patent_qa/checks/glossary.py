"""Case-insensitive, word-boundary-aware CSV glossary enforcement check."""

from __future__ import annotations

import csv
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from patent_qa.models import DocxBlock, Finding, Segment, Severity

_REQUIRED_COLUMNS: frozenset[str] = frozenset(
    {"source_term", "target_term", "forbidden_target", "notes"}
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


def _compile_term(term: str) -> re.Pattern[str]:
    """Compile a case-insensitive, Unicode word-boundary regex for a glossary term."""
    return re.compile(rf"(?<!\w){re.escape(term)}(?!\w)", re.IGNORECASE)


def _compile_entries(entries: Sequence[GlossaryEntry]) -> list[_CompiledEntry]:
    compiled: list[_CompiledEntry] = []
    for entry in entries:
        if not entry.source_term.strip():
            continue
        src_re = _compile_term(entry.source_term)
        tgt_re = _compile_term(entry.target_term) if entry.target_term.strip() else None
        forb_res = tuple((f, _compile_term(f)) for f in entry.forbidden_targets if f.strip())
        compiled.append(
            _CompiledEntry(
                entry=entry,
                source_re=src_re,
                target_re=tgt_re,
                forbidden_res=forb_res,
            )
        )
    return compiled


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
            source_term = (row.get("source_term") or "").strip()
            if not source_term:
                continue
            target_term = (row.get("target_term") or "").strip()
            raw_forbidden = (row.get("forbidden_target") or "").strip()
            forbidden_targets = tuple(
                part.strip() for part in raw_forbidden.split("|") if part.strip()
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
    """Check glossary compliance across paired .docx documents."""
    compiled = _compile_entries(entries)
    if not compiled:
        return []

    findings: list[Finding] = []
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
            for tgt_blk in target_blocks:
                if forbidden_re.search(tgt_blk.text):
                    findings.append(
                        Finding(
                            severity=Severity.TERMINOLOGY,
                            check_type="GLOSSARY_FORBIDDEN_TERM",
                            location_id=tgt_blk.location_id,
                            source_quote=f"[{first_src.location_id}] {first_src.text}",
                            target_quote=f"[{tgt_blk.location_id}] {tgt_blk.text}",
                            message=(
                                f"Forbidden term '{forbidden_str}' found in target for "
                                f"source term '{item.entry.source_term}' "
                                f"(preferred: '{item.entry.target_term}'){note_suffix}."
                            ),
                        )
                    )

    return findings
