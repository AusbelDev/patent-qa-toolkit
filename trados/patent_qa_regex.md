# Trados Studio 2026 — Patent QA Checker Regular Expressions (EN–ES)

Ready-to-import regular expression rules for **Trados Studio 2026** designed to complement `patent-qa-toolkit`'s whole-document checks with instant segment-level alerts while translating or proofreading patent specifications and claims.

---

## How to Import into Trados Studio 2026

1. Open your project (or project template) in **Trados Studio 2026**.
2. Navigate to **Project Settings → Verification → QA Checker 3.0 → Regular Expressions**.
3. For each rule below:
   - Enter the **Rule ID & Description** in the *Description* field.
   - Copy **RegEx Source** and **RegEx Target** verbatim (leave blank when marked `(none)`).
   - Select the exact **Condition** from the dropdown (note that rules using `$1` / `$2` require a **Grouped search expression** condition).
   - Set **Action** (*Error* or *Warning*) and check **Ignore case** only when `Ignore Case: Yes`.
   - Click **Add item**.
4. Click **Export Items…** once added to save a reusable `.xml` QA regex preset for future patent projects.
5. Run verification via **F8** (*Verify*) in the Editor view.

> **Note:** Trados QA Checker operates segment-by-segment. Always run `patent-qa audit` alongside Trados for whole-document reference numeral frequency diffs, full claim numbering continuity, and Track Changes inspection.

---

## 1. Patent Reference Numerals

### `NUM-01` — Alphanumeric Reference Numeral Missing in Target
- **Condition:** `Grouped search expression - report if source matches but not target`
- **Severity:** `Error`
- **Ignore Case:** `No`
- **RegEx Source:** `(?<![\w/-])(\d{1,4}[a-zA-Z]'?)(?![\w/-])`
- **RegEx Target:** `(?<![\w/-])$1(?![\w/-])`
- **Purpose:** Catches altered or omitted alphanumeric patent reference numerals (e.g., `10a` translated as `10b` or dropped).

### `NUM-02` — Unexpected Alphanumeric Reference Numeral Added in Target
- **Condition:** `Grouped search expression - report if target matches but not source`
- **Severity:** `Error`
- **Ignore Case:** `No`
- **RegEx Source:** `(?<![\w/-])$1(?![\w/-])`
- **RegEx Target:** `(?<![\w/-])(\d{1,4}[a-zA-Z]'?)(?![\w/-])`
- **Purpose:** Catches spurious or mistyped alphanumeric numerals introduced in the target (e.g., `10b` appearing when absent from source).

### `NUM-03` — Parenthetical Reference Numeral Missing in Target
- **Condition:** `Grouped search expression - report if source matches but not target`
- **Severity:** `Error`
- **Ignore Case:** `No`
- **RegEx Source:** `\((\d{1,4}[a-zA-Z]?'?)\)`
- **RegEx Target:** `\($1\)`
- **Purpose:** Ensures parenthetical reference signs such as `(10a)` or `(14)` are preserved intact in target claims and abstracts.

---

## 2. Claim Dependency References (EN–ES)

### `CLM-01` — Singular Claim Dependency Number Mismatch (EN → ES)
- **Condition:** `Grouped search expression - report if source matches but not target`
- **Severity:** `Error`
- **Ignore Case:** `Yes`
- **RegEx Source:** `\b(?:according\s+to|of)\s+claim\s+(\d+)\b`
- **RegEx Target:** `\b(?:seg[uú]n|de)\s+la\s+reivindicaci[oó]n\s+$1\b`
- **Purpose:** Flags when a singular English dependency (`according to claim 1` / `of claim 1`) does not cite the matching Spanish claim number (`según la reivindicación 1`).

### `CLM-02` — Multiple / Range Claim Dependency Mismatch (EN → ES)
- **Condition:** `Grouped search expression - report if source matches but not target`
- **Severity:** `Error`
- **Ignore Case:** `Yes`
- **RegEx Source:** `\bclaims\s+(\d+)\s+(?:to|through|-)\s+(\d+)\b`
- **RegEx Target:** `\breivindicaciones\s+$1\s+(?:a|al|hasta|-)\s+$2\b`
- **Purpose:** Verifies claim range bounds (`claims 1 to 3` → `reivindicaciones 1 a 3`).

### `CLM-03` — Self-Referencing Claim Detected in Spanish Target
- **Condition:** `Report if target matches (target check only)`
- **Severity:** `Error`
- **Ignore Case:** `Yes`
- **RegEx Source:** `(none)`
- **RegEx Target:** `^\s*(\d+)\.\s+.*\breivindicaci[oó]n\s+\1\b`
- **Purpose:** Immediately flags a claim whose Spanish translation cites its own claim number (e.g., `2. ... según la reivindicación 2`).

---

## 3. Physical Units & Numeric Formatting / Spacing

### `UNIT-01` — Physical Unit Missing or Changed in Target
- **Condition:** `Grouped search expression - report if source matches but not target`
- **Severity:** `Error`
- **Ignore Case:** `No`
- **RegEx Source:** `\b\d+(?:[.,]\d+)?\s*(MPa|kPa|GPa|psi|°C|°F|mm|cm|µm|kHz|MHz|Hz|mA|kW|kg|mol|%)(?![\wµ°%])`
- **RegEx Target:** `(?<![A-Za-zµ°%])$1(?![\wµ°%])`
- **Purpose:** Catches changed or dropped physical units (e.g., `25 MPa` mistranslated as `25 psi`).

### `UNIT-02` — Missing Space Before Physical Unit or Degree Symbol in Target
- **Condition:** `Report if target matches (target check only)`
- **Severity:** `Warning`
- **Ignore Case:** `No`
- **RegEx Source:** `(none)`
- **RegEx Target:** `\b\d+(?:[.,]\d+)?(?:MPa|kPa|GPa|psi|°C|°F|mm|cm|µm|kHz|MHz|Hz|mA|kW|kg|mol)(?![\wµ°%])`
- **Purpose:** Flags numbers glued directly to SI/physical units (e.g., `25MPa`, `80°C`) where a space (preferably non-breaking space `Ctrl+Shift+Space`) is required in Spanish technical style.

### `UNIT-03` — Untranslated English Thousands/Decimal Format in Spanish Target
- **Condition:** `Report if target matches (target check only)`
- **Severity:** `Warning`
- **Ignore Case:** `No`
- **RegEx Source:** `(none)`
- **RegEx Target:** `(?<!\d)\d{1,3}(?:,\d{3})+\.\d+(?!\d)`
- **Purpose:** Catches English-formatted numbers such as `1,250.5` left unlocalized in Spanish target segments (where `1.250,5` or `1 250,5` is expected).

---

## 4. Patent Modal Verbs (`shall` / `should` / `may` / `must`)

### `MOD-01` — Mandatory `shall` / `must` Weakened to Permissive in Target
- **Condition:** `Report if both target and source match`
- **Severity:** `Error`
- **Ignore Case:** `Yes`
- **RegEx Source:** `\b(?:shall|must)\b`
- **RegEx Target:** `\b(?:puede|pueden|podr[ií]a|podr[ií]an)\b`
- **Purpose:** Prevents weakening mandatory patent obligations (`shall` / `must` → `deberá` / `debe`) into permissive language (`puede` / `podría`).

### `MOD-02` — Permissive `may` Strengthened to Mandatory Obligation in Target
- **Condition:** `Report if both target and source match`
- **Severity:** `Error`
- **Ignore Case:** `Yes`
- **RegEx Source:** `\bmay\b`
- **RegEx Target:** `\b(?:debe|deben|deber[aá]|deber[aá]n|tiene\s+que)\b`
- **Purpose:** Prevents narrowing optional embodiment or claim scope (`may` → `puede` / `podrá`) into a mandatory requirement (`debe` / `deberá`).

### `MOD-03` — Advisory `should` Missing Advisory Equivalent in Target
- **Condition:** `Report if source matches but not target`
- **Severity:** `Warning`
- **Ignore Case:** `Yes`
- **RegEx Source:** `\bshould\b`
- **RegEx Target:** `\b(?:deber[ií]a|deber[ií]an|conviene|preferiblemente|se\s+recomienda)\b`
- **Purpose:** Flags segments where `should` is translated without an appropriate Spanish advisory/preferred phrasing.

---

## 5. Mirrored ES → EN Patent QA Rules (Spanish Source → English Target)

Import `NUM-01..03` and `UNIT-01` above (they are bidirectional) together with the ES → EN rules below for Spanish-to-English patent projects.

### `CLM-ESEN-01` — Singular Claim Dependency Number Mismatch (ES → EN)
- **Condition:** `Grouped search expression - report if source matches but not target`
- **Severity:** `Error`
- **Ignore Case:** `Yes`
- **RegEx Source:** `\b(?:seg[uú]n|de)\s+la\s+reivindicaci[oó]n\s+(\d+)\b`
- **RegEx Target:** `\b(?:according\s+to|of)\s+claim\s+$1\b`
- **Purpose:** Flags when a Spanish singular dependency (`según la reivindicación 1`) does not cite the matching English claim number (`according to claim 1` / `of claim 1`).

### `CLM-ESEN-02` — Multiple / Range Claim Dependency Mismatch (ES → EN)
- **Condition:** `Grouped search expression - report if source matches but not target`
- **Severity:** `Error`
- **Ignore Case:** `Yes`
- **RegEx Source:** `\breivindicaciones\s+(\d+)\s+(?:a|al|hasta|-)\s+(\d+)\b`
- **RegEx Target:** `\bclaims\s+$1\s+(?:to|through|-)\s+$2\b`
- **Purpose:** Verifies ES → EN claim range bounds (`reivindicaciones 1 a 3` → `claims 1 to 3`).

### `CLM-ESEN-03` — Self-Referencing Claim Detected in English Target
- **Condition:** `Report if target matches (target check only)`
- **Severity:** `Error`
- **Ignore Case:** `Yes`
- **RegEx Source:** `(none)`
- **RegEx Target:** `^\s*(\d+)\.\s+.*\bclaim\s+\1\b`
- **Purpose:** Immediately flags a claim whose English translation cites its own claim number (e.g., `2. ... according to claim 2`).

### `UNIT-ESEN-01` — Untranslated Spanish Thousands/Decimal Format in English Target
- **Condition:** `Report if target matches (target check only)`
- **Severity:** `Warning`
- **Ignore Case:** `No`
- **RegEx Source:** `(none)`
- **RegEx Target:** `(?<!\d)\d{1,3}(?:\.\d{3})+,\d+(?!\d)`
- **Purpose:** Catches Spanish-formatted numbers such as `1.250,5` left unlocalized in English target segments (where `1,250.5` is expected).

### `MOD-ESEN-01` — Mandatory `deberá` / `debe` Weakened to Permissive in English Target
- **Condition:** `Report if both target and source match`
- **Severity:** `Error`
- **Ignore Case:** `Yes`
- **RegEx Source:** `\b(?:deber[aá]|deber[aá]n|debe|deben|ha\s+de)\b`
- **RegEx Target:** `\b(?:may|might|could)\b`
- **Purpose:** Prevents weakening mandatory Spanish obligations (`deberá` / `debe`) into permissive English (`may` / `could`).

### `MOD-ESEN-02` — Permissive `puede` / `podrá` Strengthened to Mandatory in English Target
- **Condition:** `Report if both target and source match`
- **Severity:** `Error`
- **Ignore Case:** `Yes`
- **RegEx Source:** `\b(?:puede|pueden|podr[aá]|podr[aá]n)\b`
- **RegEx Target:** `\b(?:shall|must)\b`
- **Purpose:** Prevents narrowing permissive Spanish language (`puede` / `podrá`) into mandatory English obligation (`shall` / `must`).

### `MOD-ESEN-03` — Advisory `debería` Missing Advisory Equivalent in English Target
- **Condition:** `Report if source matches but not target`
- **Severity:** `Warning`
- **Ignore Case:** `Yes`
- **RegEx Source:** `\b(?:deber[ií]a|deber[ií]an)\b`
- **RegEx Target:** `\b(?:should|preferably|ought\s+to)\b`
- **Purpose:** Flags segments where Spanish `debería` lacks an English advisory/preferred equivalent.
