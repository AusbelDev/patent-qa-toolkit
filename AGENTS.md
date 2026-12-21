# AGENTS.md — patent-qa-toolkit

## 1. Project Purpose
`patent-qa-toolkit` is a **CPU-only**, local-first Python 3.12+ CLI and lightweight microservice that automates deterministic quality assurance for **patent and technical translation proofreading** alongside **Trados Studio 2026**.

It fills the whole-document gaps Trados's segment-level QA misses:
- Global reference numeral consistency (`10`, `10a`, `102`)
- Claim numbering continuity and dependency-chain validation
- Numeric value and physical unit preservation
- Per-client CSV glossary enforcement
- Safe `.docx` Track Changes inspection and CPU-only patent PDF preprocessing

---

## 2. Hard Constraints (Non-Negotiable)
1. **Strictly READ-ONLY on input files:** Never modify, overwrite, or write back to `.sdlxliff`, `.docx`, or `.pdf` inputs. All outputs go to separate Markdown/CSV report files (or a new converted output path for `prep-pdf`).
2. **CPU-only environment:** Target host has **no GPU**. Never add CUDA, `torch+cu*`, local LLM runners, or GPU-dependent packages. Keep Docling OCR disabled by default.
3. **Confidentiality / NDA safety:**
   - Never commit or reference real client documents.
   - All tests and fixtures MUST use synthetic patent text.
   - Default to `local_only=True`. No outbound network calls (and no external LLM APIs) unless explicitly enabled by CLI flag or environment variable.
4. **Tooling & Style:**
   - Python 3.12+, managed with `uv` (or standard `pyproject.toml`).
   - CLI built with `typer`; XML parsed with `lxml`; API built with `fastapi`; tests run with `pytest`.
   - Use type hints everywhere and keep modules small, pure, and testable.

---

## 3. Repository Layout
```text
patent-qa-toolkit/
├── AGENTS.md
├── pyproject.toml
├── Dockerfile
├── src/patent_qa/
│   ├── __init__.py
│   ├── cli.py                 # Typer CLI: `audit`, `prep-pdf`, `serve`
│   ├── models.py              # Dataclasses / Pydantic models for Segment & Finding
│   ├── parsers/
│   │   ├── sdlxliff.py        # Read-only lxml parser for Trados .sdlxliff
│   │   └── docx_parser.py     # Read-only lxml parser for .docx (Track Changes aware)
│   ├── checks/
│   │   ├── numerals.py        # Reference numeral extraction & frequency diff
│   │   ├── claims.py          # Claim numbering & antecedent dependency validator
│   │   ├── units.py           # Numbers, decimals, and physical units check
│   │   └── glossary.py        # Case/boundary-aware CSV glossary check
│   ├── pdf_prep.py            # CPU-only Docling PDF -> Markdown/DOCX wrapper
│   ├── report.py              # Severity-sorted Markdown & CSV report writer
│   └── server.py              # FastAPI webhook endpoint for Coolify / n8n
├── trados/
│   └── patent_qa_regex.md     # Ready-to-import Trados QA Checker regex patterns
└── tests/
    ├── fixtures/              # Synthetic EN-ES patent .sdlxliff, .docx, .csv
    └── test_*.py
```

---

## 4. XML Parsing Specifications

### A. `.sdlxliff` Parser (`parsers/sdlxliff.py`)
- Parse using `lxml.etree` with explicit namespace handling:
  - XLIFF 1.2: `urn:oasis:names:tc:xliff:document:1.2`
  - SDL namespace: `http://sdl.com/FileTypes/SdlXliff/1.0`
- Extract segment pairs by matching `<mrk mtype="seg" mid="...">` inside `<seg-source>` with the corresponding `<mrk mtype="seg" mid="...">` inside `<target>`.
- Fall back to `<source>` / `<target>` on `<trans-unit>` if `<seg-source>` is absent.
- Flatten inline tags (`<g>`, `<x/>`, `<ph>`, `<bpt>`, `<ept>`, `<mrk>`) cleanly into plain text without losing whitespace between adjacent text nodes.
- Capture metadata per segment: `segment_id` (`mid`), `source_text`, `target_text`, `is_locked`, and `confirmation_status` (from `sdl:seg/@conf` if present).
- Flag empty targets on non-empty, unlocked source segments as `CRITICAL_OMISSION`.

### B. `.docx` Parser (`parsers/docx_parser.py`)
- Do **not** rely on `python-docx`'s `paragraph.text` for documents that may contain Track Changes.
- Open the `.docx` archive with `zipfile` and parse `word/document.xml` directly using `lxml.etree` (WordprocessingML namespace `http://schemas.openxmlformats.org/wordprocessingml/2006/main`).
- Track Changes handling:
  - Include text inside `w:ins` as part of the current accepted text.
  - Exclude `w:del` / `w:delText` from the current text so deleted words do not pollute diffs.
  - Record a boolean flag (`has_tracked_changes=True`) and emit an informational warning in the report whenever `w:ins` or `w:del` nodes are detected.
- Extract both body paragraphs (`w:body/w:p`) and table cells (`w:tbl//w:tc/w:p`) in document order, assigning deterministic location IDs (e.g., `P-001`, `T1-R2-C1`).

---

## 5. Patent QA Check Specifications (`checks/`)

Every check returns a list of `Finding` objects with:
`severity`, `check_type`, `location_id`, `source_quote`, `target_quote`, `message`.

### Severity Levels (Sort Order)
1. `CRITICAL_SCOPE` — Claim numbering breaks, invalid claim dependency chains, omissions
2. `NUMERAL_MISMATCH` — Missing, added, or altered reference numerals (`10a` vs `10b`)
3. `UNIT_OR_MATH` — Changed numbers, decimal separators, or physical units
4. `TERMINOLOGY` — Glossary violations or inconsistent translations of defined terms
5. `INFO` — Detected Track Changes, locked segments skipped, parser notes

### Check Rules
1. **`numerals.py` (Reference Numerals):**
   - Extract patent reference numerals (e.g., `\b\d{1,4}[a-zA-Z]?'?\b` in technical/parenthetical contexts, excluding standalone years, claim numbers, and plain quantities tied to units).
   - Run both **segment-level** comparison (for `.sdlxliff`) and **document-wide frequency diff** (for `.sdlxliff` and paired `.docx`).
   - Flag any numeral whose count differs between source and target.
2. **`claims.py` (Claim Numbering & Dependencies):**
   - Detect claim headers (e.g., `1.`, `Claim 1`, `Reivindicación 1`) and verify sequential numbering with no gaps or duplicates.
   - Parse dependency references (EN: `according to claim(s) N`, `of claim N`; ES: `según la(s) reivindicación(es) N`, `de la reivindicación N`).
   - Flag any claim referencing a claim number `>=` itself, referencing a non-existent claim, or referencing a different claim number than the source.
3. **`units.py` (Numbers & Physical Units):**
   - Normalize locale decimal/thousands formatting carefully (e.g., EN `1,250.5` vs ES `1.250,5` or `1 250,5`) so valid locale formatting does not trigger false positives.
   - Flag missing/altered numeric values and mismatched physical units (`MPa`, `kPa`, `psi`, `°C`, `°F`, `mm`, `cm`, `µm`, `Hz`, `kHz`, `V`, `mA`, `W`, `kg`, `mol`, `%`).
4. **`glossary.py` (CSV Termbase):**
   - Load a UTF-8 CSV with columns: `source_term,target_term,forbidden_target,notes`.
   - Match `source_term` using word-boundary, case-insensitive regex.
   - Flag when `source_term` appears in source but `target_term` is absent in target, or when any pipe-delimited `forbidden_target` appears in target.

---

## 6. Report Output (`report.py`)
- Sort findings by severity (`CRITICAL_SCOPE` first), then by `location_id`.
- Always quote exact verbatim snippets from source and target.
- Support `--format md`, `--format csv`, or `--format both` (default).
- Include a top summary block: total segments checked, counts by severity, and whether Track Changes were detected.

---

## 7. CPU-Only PDF Preprocessing (`pdf_prep.py`)
- Wrap **Docling** (`DocumentConverter`) configured strictly for CPU execution.
- Set `do_ocr=False` by default for fast processing of digital patent PDFs; expose `--ocr` CLI flag for scanned PDFs only.
- Preserve multi-column reading order, section headings, tables, and claim numbering.
- Export clean `.md` (and `.docx` if requested) to a user-specified output directory without modifying the source PDF.

---

## 8. Microservice & Coolify Deployment (`server.py` & `Dockerfile`)
- Expose a minimal FastAPI app on port `8000` (intended for internal Docker/Coolify network + n8n):
  - `GET /health`
  - `POST /audit` — accepts uploaded `.sdlxliff` (or `source` + `target` `.docx`) + optional `glossary.csv`; returns JSON findings + rendered Markdown report.
  - `POST /prep-pdf` — accepts an uploaded `.pdf` + `ocr: bool = False`; returns extracted Markdown.
- Clean up all temporary uploaded files immediately in a `finally:` block—never persist client documents on disk.
- Base `Dockerfile` on `python:3.12-slim` (CPU-only, non-root user).

---

## 9. Testing & Verification Rules
- Every parser and check module MUST have corresponding `pytest` tests in `tests/`.
- Synthetic fixtures in `tests/fixtures/` MUST include planted defects:
  1. Mismatched reference numeral (`10a` in source -> `10b` in target)
  2. Broken claim dependency (source cites claim 1; target cites claim 2 or self-references)
  3. Changed unit (`25 MPa` -> `25 psi`) AND a valid locale number (`1,250.5` -> `1.250,5`) that MUST NOT trigger a false positive
  4. Glossary violation + forbidden term hit
  5. `.docx` containing both `w:ins` and `w:del` Track Changes
- Run `pytest -q` after every implementation step. Do not consider a task complete until all tests pass with zero warnings on our own code.

---

## 10. Agent Workflow Rules (for `agy`)
- Always propose a concise file-by-file plan before creating or editing code.
- Implement one phase at a time:
  - **Phase 1:** Scaffold, `models.py`, synthetic fixtures, `parsers/`
  - **Phase 2:** `checks/` + `report.py` + CLI `audit` command
  - **Phase 3:** `pdf_prep.py` + `trados/patent_qa_regex.md`
  - **Phase 4:** `server.py` + `Dockerfile`
- Keep dependencies minimal; check `pyproject.toml` before adding new libraries.
