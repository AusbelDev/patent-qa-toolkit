"""100% local, CPU-only, read-only patent glossary extraction (EN <-> ES).

Combines two deterministic pure-Python strategies (zero GPU/heavy NLP dependencies):
1. Reference-Numeral Anchoring: extracts 1-5 word phrases immediately preceding patent
   reference numerals (10, 10a, (102)), pairs majority source/target phrases per numeral,
   and flags minority target variants as INCONSISTENT_VARIANT in notes.
2. Claim & Frequency Extraction: extracts recurring technical 2-4 grams and phrases
   following patent triggers (comprising, said, wherein, que comprende, dicho, en donde),
   pairing co-occurring phrases in .sdlxliff and leaving target_term blank for unaligned .docx.
"""

from __future__ import annotations

import csv
import io
import re
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from patent_qa.checks.units import UNIT_QUANTITY_RE
from patent_qa.models import DocxBlock, Segment
from patent_qa.parsers.docx_parser import parse_docx
from patent_qa.parsers.sdlxliff import parse_sdlxliff

ExtractionStrategy = Literal["numeral_anchor", "claim_ngram"]

_CSV_COLUMNS: tuple[str, ...] = (
    "source_term",
    "target_term",
    "forbidden_target",
    "notes",
)

# Non-numeral masks shared with reference numeral rules so units/decimals/claims/figures are ignored.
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

# Matches either parenthetical "(10a)" or bare "10a" / "102'" patent reference numerals.
_ANCHORED_NUMERAL_RE = re.compile(
    r"(?:\(\s*(?P<pnum>\d{1,4}(?:[a-zA-Z]|'{1,2})?)\s*\)"
    r"|(?<![\w/-])(?<!\d[.,])(?P<bnum>\d{1,4}(?:[a-zA-Z]|'{1,2})?)(?![\w/-])(?![.,]\d))"
)

_CLAUSE_SPLIT_RE = re.compile(r"[.!?;:,\[\]()]+")

# Clause / patent verb boundaries used to isolate the noun phrase right before a numeral.
_PRE_NUMERAL_BOUNDARY_RE = re.compile(
    r"\b(?:"
    r"comprising|comprises|including|includes|having|wherein|whereby|"
    r"characterized\s+by|consisting\s+of|according\s+to|said|such|"
    r"engages|connects|connected|biases|receives|received|supports|supported|"
    r"couples|coupled|operates|illustrates|houses|housed|forms|formed|forming|"
    r"extends|extended|extending|disposed|mounted|located|positioned|provided|"
    r"arranged|attached|fixed|secured|joined|defined|defines|surrounds|covers|seals|"
    r"que\s+comprende|comprende|que\s+incluye|incluye|en\s+donde|donde|"
    r"caracterizad[oa]\s+por|que\s+consiste\s+en|consiste\s+en|de\s+acuerdo\s+con|"
    r"dich[oa]s?|tales?|acopla|acoplan|acoplar(?:se)?|acoplad[oa]s?|"
    r"aloja|alojan|alojar(?:se)?|alojad[oa]s?|"
    r"forma|forman|formar(?:se)?|formad[oa]s?|"
    r"dispone|disponen|disponer(?:se)?|dispuest[oa]s?|"
    r"extiende|extienden|extender(?:se)?|extendid[oa]s?|"
    r"conecta|conectan|conectar(?:se)?|conectad[oa]s?|"
    r"fija|fijan|fijar(?:se)?|fijad[oa]s?|"
    r"sit[uú]a|sit[uú]an|situar(?:se)?|situad[oa]s?|"
    r"ubica|ubican|ubicar(?:se)?|ubicad[oa]s?|"
    r"define|definen|definir(?:se)?|definid[oa]s?|"
    r"encuentra|encuentran|encontrar(?:se)?|"
    r"presenta|presentan|presentar|tiene|tienen|tener|"
    r"recibe|reciben|recibir|soporta|soportan|soportar|"
    r"proporciona|proporcionan|proporcionar|"
    r"monta|montan|montar(?:se)?|montad[oa]s?|"
    r"inserta|insertan|insertar(?:se)?|insertad[oa]s?|"
    r"une|unen|unir(?:se)?|unid[oa]s?|adherid[oa]s?|"
    r"empuja|ilustra|opera|rodea|rodear|cubre|cubrir|sella|sellar|previst[oa]s?|"
    r"and|or|with|between|into|onto|from|through|by|for|to|in|on|at|inside|outside|within|"
    r"y|o|con|entre|hacia|mediante|seg[uú]n|para|por|desde|sobre|bajo|dentro|fuera|en"
    r")\b",
    re.IGNORECASE,
)

# Patent triggers for Strategy 2 phrase extraction.
_PATENT_TRIGGER_RE = re.compile(
    r"\b(?:"
    r"comprising|including|having|said|wherein|"
    r"que\s+comprende|que\s+incluye|en\s+donde|dich[oa]s?"
    r")\b\s+([^.!?;:,()]+)",
    re.IGNORECASE,
)

_WORD_RE = re.compile(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]+(?:-[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]+)*")

_EN_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "the",
        "this",
        "that",
        "these",
        "those",
        "it",
        "its",
        "their",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "has",
        "have",
        "had",
        "may",
        "shall",
        "should",
        "must",
        "can",
        "could",
        "will",
        "would",
        "of",
        "in",
        "on",
        "at",
        "to",
        "for",
        "from",
        "by",
        "with",
        "into",
        "onto",
        "as",
        "and",
        "or",
        "nor",
        "but",
        "if",
        "then",
        "than",
        "which",
        "who",
        "whom",
        "where",
        "when",
        "while",
        "wherein",
        "whereby",
        "comprising",
        "comprises",
        "including",
        "includes",
        "having",
        "said",
        "such",
        "at",
        "least",
        "one",
        "two",
        "more",
        "each",
        "any",
        "other",
        "another",
        "further",
        "also",
        "thereof",
        "thereto",
        "therein",
        "claim",
        "claims",
        "fig",
        "figs",
        "figure",
        "figures",
    }
)

_ES_STOPWORDS: frozenset[str] = frozenset(
    {
        "el",
        "la",
        "los",
        "las",
        "un",
        "una",
        "unos",
        "unas",
        "lo",
        "al",
        "del",
        "este",
        "esta",
        "estos",
        "estas",
        "ese",
        "esa",
        "esos",
        "esas",
        "aquel",
        "aquella",
        "su",
        "sus",
        "se",
        "es",
        "son",
        "ser",
        "sido",
        "siendo",
        "está",
        "están",
        "ha",
        "han",
        "puede",
        "pueden",
        "podrá",
        "podrán",
        "debe",
        "deben",
        "deberá",
        "deberán",
        "debería",
        "de",
        "en",
        "con",
        "por",
        "para",
        "sin",
        "sobre",
        "entre",
        "hacia",
        "hasta",
        "desde",
        "mediante",
        "según",
        "como",
        "que",
        "cual",
        "cuales",
        "donde",
        "cuando",
        "mientras",
        "y",
        "e",
        "o",
        "u",
        "ni",
        "pero",
        "si",
        "más",
        "menos",
        "muy",
        "cada",
        "otro",
        "otra",
        "otros",
        "otras",
        "dicho",
        "dicha",
        "dichos",
        "dichas",
        "tal",
        "tales",
        "comprende",
        "incluye",
        "consiste",
        "reivindicación",
        "reivindicaciones",
        "fig",
        "figs",
        "figura",
        "figuras",
    }
)

_STOPWORDS: frozenset[str] = _EN_STOPWORDS | _ES_STOPWORDS

# Additional leading patent stop-verbs & prepositions trimmed from extracted numeral phrases.
_LEADING_STOP_VERBS: frozenset[str] = frozenset(
    {
        "a",
        "al",
        "de",
        "del",
        "en",
        "para",
        "por",
        "con",
        "sobre",
        "bajo",
        "dentro",
        "fuera",
        "respecto",
        "junto",
        "cerca",
        "alrededor",
        "aloja",
        "alojan",
        "alojar",
        "alojarse",
        "alojado",
        "alojada",
        "alojados",
        "alojadas",
        "forma",
        "forman",
        "formar",
        "formarse",
        "formado",
        "formada",
        "formados",
        "formadas",
        "acopla",
        "acoplan",
        "acoplar",
        "acoplarse",
        "acoplado",
        "acoplada",
        "acoplados",
        "acopladas",
        "dispone",
        "disponen",
        "disponer",
        "disponerse",
        "dispuesto",
        "dispuesta",
        "dispuestos",
        "dispuestas",
        "extiende",
        "extienden",
        "extender",
        "extenderse",
        "extendido",
        "extendida",
        "conecta",
        "conectan",
        "conectar",
        "conectarse",
        "conectado",
        "conectada",
        "fija",
        "fijan",
        "fijar",
        "fijarse",
        "fijado",
        "fijada",
        "sitúa",
        "sitúan",
        "situar",
        "situarse",
        "situado",
        "situada",
        "ubica",
        "ubican",
        "ubicar",
        "ubicarse",
        "ubicado",
        "ubicada",
        "define",
        "definen",
        "definir",
        "definirse",
        "definido",
        "definida",
        "encuentra",
        "encuentran",
        "encontrarse",
        "presenta",
        "presentan",
        "presentar",
        "tiene",
        "tienen",
        "tener",
        "recibe",
        "reciben",
        "recibir",
        "soporta",
        "soportan",
        "soportar",
        "proporciona",
        "proporcionan",
        "proporcionar",
        "monta",
        "montan",
        "montar",
        "montarse",
        "montado",
        "montada",
        "inserta",
        "insertan",
        "insertar",
        "insertarse",
        "insertado",
        "insertada",
        "une",
        "unen",
        "unir",
        "unirse",
        "unido",
        "unida",
        "adherido",
        "adherida",
        "rodea",
        "rodear",
        "cubre",
        "cubrir",
        "sella",
        "sellar",
        "previsto",
        "prevista",
        "houses",
        "housed",
        "forms",
        "formed",
        "forming",
        "couples",
        "coupled",
        "coupling",
        "extends",
        "extended",
        "extending",
        "disposed",
        "mounted",
        "located",
        "positioned",
        "provided",
        "arranged",
        "attached",
        "fixed",
        "secured",
        "connected",
        "joined",
        "received",
        "supported",
        "defined",
        "defines",
        "surrounds",
        "covers",
        "seals",
        "inside",
        "outside",
        "within",
        "above",
        "below",
        "around",
        "near",
        "toward",
        "towards",
    }
)

_LEADING_NOISE_WORDS: frozenset[str] = _STOPWORDS | _LEADING_STOP_VERBS

# Prepositional/relational connectors that indicate a spatial wrapper around the canonical term
# (e.g., "interior de la carcasa" vs "carcasa").
_PREP_WRAPPER_TOKENS: frozenset[str] = frozenset(
    {
        "de",
        "del",
        "al",
        "a",
        "en",
        "por",
        "para",
        "con",
        "sobre",
        "bajo",
        "hacia",
        "desde",
        "entre",
        "of",
        "in",
        "on",
        "at",
        "to",
        "from",
        "for",
        "with",
        "by",
    }
)

_ARTICLE_TOKENS: frozenset[str] = frozenset(
    {"el", "la", "los", "las", "un", "una", "unos", "unas", "the", "a", "an", "said", "dicho", "dicha"}
)

_EXCLUDED_LABELS: frozenset[str] = frozenset(
    {"fig", "figs", "figure", "figures", "figura", "figuras", "claim", "claims", "reivindicación", "reivindicaciones"}
)


@dataclass(frozen=True, slots=True)
class ExtractedTerm:
    """Single candidate glossary entry extracted from a patent document."""

    source_term: str
    target_term: str = ""
    forbidden_target: str = ""
    notes: str = ""
    frequency: int = 1
    has_inconsistency: bool = False
    strategy: ExtractionStrategy = "numeral_anchor"
    anchor_numeral: str | None = None


@dataclass(frozen=True, slots=True)
class GlossaryExtractResult:
    """Result returned by local glossary extraction."""

    input_description: str
    entries: list[ExtractedTerm] = field(default_factory=list)
    term_count: int = 0
    inconsistency_count: int = 0
    csv_content: str = ""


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


def _normalize_word(word: str) -> str:
    """Keep true all-caps acronyms (e.g., LED, CPU); lowercase standard words."""
    if len(word) > 1 and word.isupper():
        return word
    return word.lower()


def _clean_phrase_tokens(tokens: Sequence[str], *, max_words: int = 5) -> str:
    """Trim leading/trailing stopwords and stop-verbs, and cap length to 1..max_words."""
    cleaned = [_normalize_word(t) for t in tokens if len(t) >= 2 or t.lower() in {"a", "e", "o", "y"}]
    while cleaned and cleaned[0].lower() in _LEADING_NOISE_WORDS:
        cleaned.pop(0)
    while cleaned and cleaned[-1].lower() in _STOPWORDS:
        cleaned.pop()
    if len(cleaned) > max_words:
        cleaned = cleaned[-max_words:]
        while cleaned and cleaned[0].lower() in _LEADING_NOISE_WORDS:
            cleaned.pop(0)
    if not cleaned:
        return ""
    if len(cleaned) == 1 and (len(cleaned[0]) < 3 or cleaned[0].lower() in _EXCLUDED_LABELS):
        return ""
    if all(w.lower() in _LEADING_NOISE_WORDS for w in cleaned):
        return ""
    return " ".join(cleaned)


def _singular_stem(word: str) -> str:
    w = word.lower()
    if len(w) >= 5 and w.endswith("iones"):
        return w[:-5] + "ión"
    if len(w) >= 5 and w.endswith("es") and w[-3] in "lrndz":
        return w[:-2]
    if len(w) >= 4 and w.endswith("s"):
        return w[:-1]
    return w


def _is_non_variant_extension(variant: str, canonical: str) -> bool:
    """Return True if variant is a trivial inflection or prepositional wrapper of canonical.

    Examples returning True (NOT an inconsistency):
      - "interior de la carcasa" vs "carcasa" (prepositional suffix wrapper)
      - "extremo del pistón" vs "pistón" (prepositional suffix wrapper)
      - "carcasas" vs "carcasa" (plural inflection)

    Examples returning False (genuine inconsistency):
      - "placa de tapa" vs "placa de cubierta"
      - "saliente colector de corriente" vs "colector de corriente" (different head noun)
    """
    v_tokens = variant.lower().split()
    c_tokens = canonical.lower().split()
    if not v_tokens or not c_tokens:
        return True

    # Trivial singular/plural equivalence
    if [_singular_stem(w) for w in v_tokens] == [_singular_stem(w) for w in c_tokens]:
        return True

    # Prepositional/relational wrapper ending with canonical (e.g., "... de la <canonical>", "... del <canonical>")
    if len(v_tokens) > len(c_tokens):
        tail = v_tokens[-len(c_tokens) :]
        if [_singular_stem(w) for w in tail] == [_singular_stem(w) for w in c_tokens]:
            prefix = v_tokens[: -len(c_tokens)]
            # Strip optional article(s) right before canonical; require a prepositional bridge before it.
            while prefix and prefix[-1] in _ARTICLE_TOKENS:
                prefix.pop()
            if prefix and prefix[-1] in _PREP_WRAPPER_TOKENS:
                return True

    return False


def extract_numeral_anchored_phrases(text: str) -> list[tuple[str, str]]:
    """Extract (numeral_id, phrase) pairs for 1-5 word phrases immediately preceding patent numerals."""
    masked = _mask_non_numerals(text)
    pairs: list[tuple[str, str]] = []

    for match in _ANCHORED_NUMERAL_RE.finditer(masked):
        numeral = match.group("pnum") or match.group("bnum")
        if not numeral or _is_standalone_year(numeral):
            continue

        window_start = max(0, match.start() - 120)
        prefix = masked[window_start : match.start()]
        # Take only the text after the last clause punctuation or verb/trigger boundary.
        prefix = _CLAUSE_SPLIT_RE.split(prefix)[-1]
        prefix = _PRE_NUMERAL_BOUNDARY_RE.split(prefix)[-1]

        tokens = _WORD_RE.findall(prefix)
        phrase = _clean_phrase_tokens(tokens, max_words=5)
        if phrase:
            pairs.append((numeral, phrase))

    return pairs


def _extract_candidate_ngrams(text: str) -> list[str]:
    """Extract candidate 2-4 word technical phrases + patent trigger phrases from a text unit."""
    masked = _mask_non_numerals(text)
    found: list[str] = []

    # 1. Phrases directly following patent triggers (comprising, said, wherein, que comprende, dicho, en donde)
    for match in _PATENT_TRIGGER_RE.finditer(masked):
        tail = match.group(1)
        tail = _PRE_NUMERAL_BOUNDARY_RE.split(tail)[0]
        tokens = _WORD_RE.findall(tail)
        # Keep leading 2-4 words after trigger
        trimmed = [_normalize_word(t) for t in tokens]
        while trimmed and trimmed[0].lower() in _STOPWORDS:
            trimmed.pop(0)
        if len(trimmed) > 4:
            trimmed = trimmed[:4]
        while trimmed and trimmed[-1].lower() in _STOPWORDS:
            trimmed.pop()
        if 2 <= len(trimmed) <= 4 and not all(w.lower() in _STOPWORDS for w in trimmed):
            found.append(" ".join(trimmed))

    # 2. All 2-4 grams within clause boundaries
    for clause in _CLAUSE_SPLIT_RE.split(masked):
        tokens = [_normalize_word(t) for t in _WORD_RE.findall(clause)]
        n_tok = len(tokens)
        for n in (2, 3, 4):
            for i in range(0, n_tok - n + 1):
                span = tokens[i : i + n]
                if span[0].lower() in _LEADING_NOISE_WORDS or span[-1].lower() in _STOPWORDS:
                    continue
                if any(len(w) < 2 for w in span):
                    continue
                if all(w.lower() in _LEADING_NOISE_WORDS for w in span):
                    continue
                found.append(" ".join(span))

    return found


def _prune_subsumed_ngrams(counts: Counter[str]) -> Counter[str]:
    """Drop shorter n-grams that are strictly subsumed by a longer n-gram with the exact same count."""
    items = sorted(counts.items(), key=lambda kv: (-len(kv[0].split()), -kv[1], kv[0]))
    kept: Counter[str] = Counter()
    for phrase, cnt in items:
        is_subsumed = any(
            cnt == kept_cnt and f" {phrase} " in f" {kept_phrase} "
            for kept_phrase, kept_cnt in kept.items()
        )
        if not is_subsumed:
            kept[phrase] = cnt
    return kept


def _build_strategy1_entries(
    src_texts: Sequence[str],
    tgt_texts: Sequence[str],
) -> list[ExtractedTerm]:
    """Strategy 1: Group 1-5 word phrases by patent reference numeral anchor and flag minority variants."""
    src_by_num: dict[str, Counter[str]] = defaultdict(Counter)
    tgt_by_num: dict[str, Counter[str]] = defaultdict(Counter)

    for text in src_texts:
        for num, phrase in extract_numeral_anchored_phrases(text):
            src_by_num[num][phrase] += 1

    for text in tgt_texts:
        for num, phrase in extract_numeral_anchored_phrases(text):
            tgt_by_num[num][phrase] += 1

    raw_entries: list[ExtractedTerm] = []
    for numeral in sorted(src_by_num.keys()):
        src_counter = src_by_num[numeral]
        tgt_counter = tgt_by_num.get(numeral, Counter())

        src_ranked = sorted(src_counter.items(), key=lambda kv: (-kv[1], kv[0]))
        tgt_ranked = sorted(tgt_counter.items(), key=lambda kv: (-kv[1], kv[0]))

        primary_src = src_ranked[0][0]
        primary_tgt = tgt_ranked[0][0] if tgt_ranked else ""

        src_total = sum(src_counter.values())
        tgt_total = sum(tgt_counter.values())
        minority_tgt = [
            (phrase, cnt)
            for phrase, cnt in tgt_ranked[1:]
            if not _is_non_variant_extension(phrase, primary_tgt)
        ]
        has_inconsistency = len(minority_tgt) > 0

        note_parts: list[str] = []
        if minority_tgt:
            variants = ", ".join(f"{p} (x{c})" for p, c in minority_tgt)
            note_parts.append(f"INCONSISTENT_VARIANT: {variants}")
        if tgt_total == 0:
            note_parts.append(f"anchor={numeral} (src x{src_total}, missing in target)")
        else:
            note_parts.append(f"anchor={numeral} (src x{src_total}, tgt x{tgt_total})")

        raw_entries.append(
            ExtractedTerm(
                source_term=primary_src,
                target_term=primary_tgt,
                forbidden_target="",
                notes=" | ".join(note_parts),
                frequency=src_total + tgt_total,
                has_inconsistency=has_inconsistency,
                strategy="numeral_anchor",
                anchor_numeral=numeral,
            )
        )

    # Deduplicate rows that share the exact same source_term (merging frequencies and preserving inconsistencies).
    merged: dict[str, ExtractedTerm] = {}
    for entry in raw_entries:
        key = entry.source_term.casefold()
        existing = merged.get(key)
        if existing is None:
            merged[key] = entry
            continue
        # Prefer whichever has an inconsistency or higher frequency as the primary target pairing.
        if (entry.has_inconsistency and not existing.has_inconsistency) or (
            entry.has_inconsistency == existing.has_inconsistency
            and entry.frequency > existing.frequency
        ):
            primary, secondary = entry, existing
        else:
            primary, secondary = existing, entry

        merged[key] = ExtractedTerm(
            source_term=primary.source_term,
            target_term=primary.target_term or secondary.target_term,
            forbidden_target="",
            notes=f"{primary.notes}; {secondary.notes}",
            frequency=primary.frequency + secondary.frequency,
            has_inconsistency=primary.has_inconsistency or secondary.has_inconsistency,
            strategy="numeral_anchor",
            anchor_numeral=primary.anchor_numeral,
        )

    return list(merged.values())


def _build_strategy2_sdlxliff_entries(
    segments: Sequence[Segment],
    covered_source_terms: set[str],
    min_freq: int,
) -> list[ExtractedTerm]:
    """Strategy 2 for aligned .sdlxliff: extract recurring 2-4 grams and pair by segment co-occurrence."""
    src_counts: Counter[str] = Counter()
    src_seg_sets: dict[str, set[str]] = defaultdict(set)
    tgt_seg_sets: dict[str, set[str]] = defaultdict(set)

    for seg in segments:
        if seg.is_locked or not seg.source_text.strip() or not seg.target_text.strip():
            continue
        src_phrases = set(_extract_candidate_ngrams(seg.source_text))
        tgt_phrases = set(_extract_candidate_ngrams(seg.target_text))

        for phrase in src_phrases:
            src_counts[phrase] += 1
            src_seg_sets[phrase].add(seg.segment_id)
        for phrase in tgt_phrases:
            tgt_seg_sets[phrase].add(seg.segment_id)

    qualifying = Counter({p: c for p, c in src_counts.items() if c >= min_freq})
    pruned = _prune_subsumed_ngrams(qualifying)

    entries: list[ExtractedTerm] = []
    for src_phrase, freq in pruned.items():
        if src_phrase.casefold() in covered_source_terms:
            continue

        s_segs = src_seg_sets[src_phrase]
        best_tgt = ""
        best_score: tuple[float, int, int] = (0.0, 0, 0)

        for tgt_phrase, t_segs in tgt_seg_sets.items():
            overlap = len(s_segs & t_segs)
            if overlap == 0:
                continue
            dice = (2.0 * overlap) / (len(s_segs) + len(t_segs))
            score = (dice, overlap, len(tgt_phrase.split()))
            if score > best_score:
                best_score = score
                best_tgt = tgt_phrase

        note = (
            f"claim_ngram (freq={freq}, co-occur={best_score[1]})"
            if best_tgt
            else f"claim_ngram (freq={freq}); fill target_term manually"
        )
        entries.append(
            ExtractedTerm(
                source_term=src_phrase,
                target_term=best_tgt,
                forbidden_target="",
                notes=note,
                frequency=freq,
                has_inconsistency=False,
                strategy="claim_ngram",
                anchor_numeral=None,
            )
        )

    return entries


def _build_strategy2_docx_entries(
    source_blocks: Sequence[DocxBlock],
    covered_source_terms: set[str],
    min_freq: int,
) -> list[ExtractedTerm]:
    """Strategy 2 for unaligned .docx pairs: emit top recurring source phrases with blank target_term."""
    src_counts: Counter[str] = Counter()
    for block in source_blocks:
        for phrase in set(_extract_candidate_ngrams(block.text)):
            src_counts[phrase] += 1

    qualifying = Counter({p: c for p, c in src_counts.items() if c >= min_freq})
    pruned = _prune_subsumed_ngrams(qualifying)

    entries: list[ExtractedTerm] = []
    for src_phrase, freq in pruned.items():
        if src_phrase.casefold() in covered_source_terms:
            continue
        entries.append(
            ExtractedTerm(
                source_term=src_phrase,
                target_term="",
                forbidden_target="",
                notes=f"claim_ngram (freq={freq}); unaligned .docx - fill target_term manually",
                frequency=freq,
                has_inconsistency=False,
                strategy="claim_ngram",
                anchor_numeral=None,
            )
        )
    return entries


def render_glossary_csv(entries: Sequence[ExtractedTerm]) -> str:
    """Render extracted entries as UTF-8 RFC 4180 CSV matching the audit glossary schema."""
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=_CSV_COLUMNS, lineterminator="\n")
    writer.writeheader()
    for entry in entries:
        writer.writerow(
            {
                "source_term": entry.source_term,
                "target_term": entry.target_term,
                "forbidden_target": entry.forbidden_target,
                "notes": entry.notes,
            }
        )
    return buffer.getvalue()


def _finalize_result(input_description: str, entries: list[ExtractedTerm]) -> GlossaryExtractResult:
    ordered = sorted(
        entries,
        key=lambda e: (
            not e.has_inconsistency,
            -e.frequency,
            0 if e.strategy == "numeral_anchor" else 1,
            e.source_term.casefold(),
        ),
    )
    inconsistency_count = sum(1 for e in ordered if e.has_inconsistency)
    return GlossaryExtractResult(
        input_description=input_description,
        entries=ordered,
        term_count=len(ordered),
        inconsistency_count=inconsistency_count,
        csv_content=render_glossary_csv(ordered),
    )


def extract_glossary_from_sdlxliff(
    sdlxliff_path: str | Path,
    *,
    min_freq: int = 2,
) -> GlossaryExtractResult:
    """Extract a draft bilingual CSV glossary from a Trados .sdlxliff file (strictly read-only)."""
    if min_freq < 1:
        raise ValueError("min_freq must be >= 1")

    path = Path(sdlxliff_path)
    parsed = parse_sdlxliff(path)
    active = [
        seg
        for seg in parsed.segments
        if not seg.is_locked and seg.source_text.strip() and seg.target_text.strip()
    ]

    src_texts = [seg.source_text for seg in active]
    tgt_texts = [seg.target_text for seg in active]

    s1_entries = _build_strategy1_entries(src_texts, tgt_texts)
    covered = {e.source_term.casefold() for e in s1_entries}
    s2_entries = _build_strategy2_sdlxliff_entries(active, covered, min_freq=min_freq)

    return _finalize_result(path.name, s1_entries + s2_entries)


def extract_glossary_from_docx_pair(
    source_path: str | Path,
    target_path: str | Path,
    *,
    min_freq: int = 2,
) -> GlossaryExtractResult:
    """Extract a draft CSV glossary from paired source/target .docx files (strictly read-only)."""
    if min_freq < 1:
        raise ValueError("min_freq must be >= 1")

    src_path = Path(source_path)
    tgt_path = Path(target_path)

    src_parsed = parse_docx(src_path)
    tgt_parsed = parse_docx(tgt_path)

    s1_entries = _build_strategy1_entries(
        [b.text for b in src_parsed.blocks],
        [b.text for b in tgt_parsed.blocks],
    )
    covered = {e.source_term.casefold() for e in s1_entries}
    s2_entries = _build_strategy2_docx_entries(src_parsed.blocks, covered, min_freq=min_freq)

    return _finalize_result(f"{src_path.name} -> {tgt_path.name}", s1_entries + s2_entries)


def write_glossary_csv(result: GlossaryExtractResult, output_path: str | Path) -> Path:
    """Write an extracted draft glossary CSV to output_path without modifying any input files."""
    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(result.csv_content, encoding="utf-8")
    return dest
