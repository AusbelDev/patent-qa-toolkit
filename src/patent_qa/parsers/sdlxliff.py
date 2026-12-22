"""Read-only lxml parser for Trados Studio .sdlxliff files."""

from __future__ import annotations

import re
from pathlib import Path

from lxml import etree

from patent_qa.models import Finding, SdlxliffParseResult, Segment, Severity

XLIFF_NS = "urn:oasis:names:tc:xliff:document:1.2"
SDL_NS = "http://sdl.com/FileTypes/SdlXliff/1.0"

_NS: dict[str, str] = {
    "x": XLIFF_NS,
    "sdl": SDL_NS,
}

# Inline XLIFF tags whose inner text contains native formatting code rather than prose.
_OPAQUE_INLINE_TAGS: frozenset[str] = frozenset({"bpt", "ept", "ph", "x", "it"})

_WHITESPACE_RE = re.compile(r"\s+")


def _local_name(tag: object) -> str:
    """Return the local XML tag name without namespace prefix, or empty string for non-elements."""
    if not isinstance(tag, str):
        return ""
    if tag.startswith("{"):
        return tag.rsplit("}", 1)[1]
    return tag


def _flatten_inline_nodes(element: etree._Element) -> str:
    """Flatten XLIFF inline markup (<g>, <x/>, <ph>, <bpt>, <ept>, <mrk>) into plain text."""
    parts: list[str] = []

    def _walk(node: etree._Element) -> None:
        if node.text:
            parts.append(node.text)
        for child in node:
            local = _local_name(child.tag)
            if not local:
                # XML comment or processing instruction: preserve tail only.
                if child.tail:
                    parts.append(child.tail)
                continue
            if local in _OPAQUE_INLINE_TAGS:
                equiv = child.get("equiv-text")
                if equiv:
                    parts.append(equiv)
            else:
                _walk(child)
            if child.tail:
                parts.append(child.tail)

    _walk(element)
    raw = "".join(parts)
    return _WHITESPACE_RE.sub(" ", raw).strip()


def _extract_sdl_seg_metadata(
    trans_unit: etree._Element,
) -> dict[str, tuple[bool, str | None]]:
    """Extract per-segment (is_locked, confirmation_status) from <sdl:seg-defs>."""
    metadata: dict[str, tuple[bool, str | None]] = {}
    seg_elements = trans_unit.xpath(".//sdl:seg-defs/sdl:seg", namespaces=_NS)
    for seg_el in seg_elements:
        seg_id = seg_el.get("id")
        if seg_id is None:
            continue
        is_locked = seg_el.get("locked", "false").strip().lower() == "true"
        conf = seg_el.get("conf")
        metadata[seg_id] = (is_locked, conf)
    return metadata


def parse_sdlxliff(path: str | Path) -> SdlxliffParseResult:
    """Parse a Trados .sdlxliff file strictly read-only into segments and parser findings.

    Args:
        path: Path to the input .sdlxliff file (opened read-only, never modified).

    Returns:
        SdlxliffParseResult containing extracted Segments and any CRITICAL_OMISSION findings.
    """
    file_path = Path(path)
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    with file_path.open("rb") as fh:
        tree = etree.parse(fh, parser=parser)

    root = tree.getroot()
    file_el = root.find(f"{{{XLIFF_NS}}}file")
    source_language = file_el.get("source-language") if file_el is not None else None
    target_language = file_el.get("target-language") if file_el is not None else None

    segments: list[Segment] = []
    findings: list[Finding] = []

    trans_units = root.xpath(".//x:trans-unit", namespaces=_NS)
    for tu in trans_units:
        tu_locked = tu.get("translate", "yes").strip().lower() == "no"
        seg_meta = _extract_sdl_seg_metadata(tu)

        seg_source = tu.find(f"{{{XLIFF_NS}}}seg-source")
        target_el = tu.find(f"{{{XLIFF_NS}}}target")

        if seg_source is not None:
            src_mrks = seg_source.xpath('.//x:mrk[@mtype="seg"]', namespaces=_NS)
            tgt_mrk_map: dict[str, etree._Element] = {}
            if target_el is not None:
                for tgt_mrk in target_el.xpath('.//x:mrk[@mtype="seg"]', namespaces=_NS):
                    mid = tgt_mrk.get("mid")
                    if mid is not None:
                        tgt_mrk_map[mid] = tgt_mrk

            for src_mrk in src_mrks:
                mid = src_mrk.get("mid", "")
                source_text = _flatten_inline_nodes(src_mrk)
                tgt_mrk = tgt_mrk_map.get(mid)
                target_text = _flatten_inline_nodes(tgt_mrk) if tgt_mrk is not None else ""

                seg_locked, conf = seg_meta.get(mid, (False, None))
                is_locked = tu_locked or seg_locked

                segment = Segment(
                    segment_id=mid,
                    source_text=source_text,
                    target_text=target_text,
                    is_locked=is_locked,
                    confirmation_status=conf,
                )
                segments.append(segment)

                if source_text and not target_text and not is_locked:
                    findings.append(
                        Finding(
                            severity=Severity.CRITICAL_SCOPE,
                            check_type="CRITICAL_OMISSION",
                            location_id=mid,
                            source_quote=source_text,
                            target_quote="",
                            message=(
                                f"Segment '{mid}' has an empty target for a non-empty, "
                                "unlocked source segment."
                            ),
                        )
                    )
        else:
            source_el = tu.find(f"{{{XLIFF_NS}}}source")
            if source_el is None:
                continue

            source_text = _flatten_inline_nodes(source_el)
            target_text = _flatten_inline_nodes(target_el) if target_el is not None else ""
            if not source_text and not target_text:
                continue

            tu_id = tu.get("id", "")
            seg_locked, conf = seg_meta.get(tu_id, (False, None))
            is_locked = tu_locked or seg_locked

            segment = Segment(
                segment_id=tu_id,
                source_text=source_text,
                target_text=target_text,
                is_locked=is_locked,
                confirmation_status=conf,
            )
            segments.append(segment)

            if source_text and not target_text and not is_locked:
                findings.append(
                    Finding(
                        severity=Severity.CRITICAL_SCOPE,
                        check_type="CRITICAL_OMISSION",
                        location_id=tu_id,
                        source_quote=source_text,
                        target_quote="",
                        message=(
                            f"Segment '{tu_id}' has an empty target for a non-empty, "
                            "unlocked source segment."
                        ),
                    )
                )

    return SdlxliffParseResult(
        segments=segments,
        findings=findings,
        source_language=source_language,
        target_language=target_language,
    )
