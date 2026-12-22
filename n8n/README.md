# n8n Automation Setup — `patent-qa-toolkit`

This directory contains a ready-to-import **n8n v2.x** Form Trigger workflow ([patent_qa_audit_workflow.json](./patent_qa_audit_workflow.json)) that exposes a local browser upload form for patent translators and proofreaders, routing requests to the internal `patent-qa` FastAPI microservice over Coolify's Docker network.

---

## 1. Connect `patent-qa` and `n8n` on the Same Coolify Docker Network

For NDA safety, keep `patent-qa` internal-only (no public domain required):

1. **In Coolify → `patent-qa` application:**
   - **Build Pack:** `Dockerfile` (set Build Variable `INSTALL_PDF=true` for CPU-only Docling PDF support, or `INSTALL_PDF=false` for the 252 MB audit-only image).
   - **Ports Exposes:** `8000` (do **not** bind host port `8000`, which Coolify itself uses).
   - **Advanced → Network:** Enable **Connect to Predefined Network** (`coolify`) and set a predictable container/service hostname (e.g., `patent-qa`).
   - **Optional NDA Hardening:** Add custom Docker options `--read-only --tmpfs /tmp:size=256m,mode=1777`.
2. **In Coolify → `n8n` service:**
   - **Advanced → Network:** Confirm **Connect to Predefined Network** (`coolify`) is enabled.
   - **Environment Variables (optional):** By default the workflow calls `http://patent-qa:8000`. If your `patent-qa` container has a different internal hostname or port, set:
     ```dotenv
     PATENT_QA_URL=http://<your-patent-qa-hostname>:8000
     ```
     and redeploy `n8n`.
   - *(Note: On n8n v2, ensure `N8N_BLOCK_ENV_ACCESS_IN_NODE` is not set to `true` if using `$env.PATENT_QA_URL`; if you prefer not to use `$env`, you can edit the URL expression in the three `HTTP Request` nodes directly.)*

Verify internal connectivity from inside the `n8n` container:
```bash
docker exec <n8n-container-name> wget -qO- http://patent-qa:8000/health
# Expected: {"status":"ok","version":"0.1.0","local_only":true,"pdf_enabled":true}
```

---

## 2. Import the Workflow into n8n

### Option A — Import via n8n Web UI (Fastest)
1. Open your LAN n8n URL (e.g., `http://n8n.<your-lan-ip>.sslip.io`).
2. Click **Workflows → Create Workflow** (or open the **`⋮`** menu in the top-right of a blank workflow).
3. Select **Import from File…** and choose `n8n/patent_qa_audit_workflow.json`.
4. Review the nodes, click **Save**, and toggle the workflow **Active** (Published).
5. Open the **`Patent QA Form`** trigger node and copy the **Production Form URL** (e.g., `http://n8n.<your-lan-ip>.sslip.io/form/patent-qa`).

### Option B — Import via n8n REST API
1. Generate an API key in n8n under **Settings → n8n API**.
2. Import the workflow with `curl`:
   ```bash
   export N8N_URL="http://n8n.<your-lan-ip>.sslip.io"
   export N8N_API_KEY="<your-n8n-api-key>"

   curl -sf -X POST "${N8N_URL}/api/v1/workflows" \
     -H "X-N8N-API-KEY: ${N8N_API_KEY}" \
     -H "Content-Type: application/json" \
     --data-binary @n8n/patent_qa_audit_workflow.json
   ```
3. Activate the newly created workflow in the n8n UI (or via `POST /api/v1/workflows/<id>/activate`).

---

## 3. Test with the Synthetic Patent Fixtures

Open the Production Form URL in your browser and test each mode using the synthetic NDA-safe fixtures in `tests/fixtures/`:

### Mode 1: `Audit SDLXLIFF`
- **`mode`:** `Audit SDLXLIFF`
- **`primary_file`:** `tests/fixtures/synthetic_patent.sdlxliff`
- **`glossary_csv`:** `tests/fixtures/glossary.csv` *(optional)*
- **Expected result:** Completion screen shows severity counts (`CRITICAL_SCOPE: 3`, `NUMERAL_MISMATCH: 4`, `UNIT_OR_MATH: 1`, `TERMINOLOGY: 6`, `INFO: 1`) with top findings preview, and downloads `synthetic_patent_qa_report.md` and `synthetic_patent_qa_report.csv`.

### Mode 2: `Audit Paired DOCX`
- **`mode`:** `Audit Paired DOCX`
- **`primary_file`:** `tests/fixtures/synthetic_patent_en.docx`
- **`target_docx`:** `tests/fixtures/synthetic_patent_es.docx`
- **`glossary_csv`:** `tests/fixtures/glossary.csv` *(optional)*
- **Expected result:** Completion screen reports `Track Changes Detected: Yes` (with `w:ins` included and `w:del` excluded), `UNIT_OR_MATH: 1` (`25 MPa` → `25 psi`, zero false positives on `1.250,5 mm`), and downloads the `.md` and `.csv` reports.

### Mode 3: `Prep PDF`
- **`mode`:** `Prep PDF`
- **`primary_file`:** Any synthetic `.pdf` file
- **`enable_ocr`:** Leave unchecked for digital PDFs (check only for scanned PDFs)
- **Expected result:** Returns cleaned Markdown download `<stem>.md` (or a clean HTTP `501` error screen if `patent-qa` was built with `INSTALL_PDF=false`).

### Error Handling Test
- Select `Audit SDLXLIFF` and upload `tests/fixtures/glossary.csv` as `primary_file`.
- **Expected result:** The **`Form Ending: Error`** page renders cleanly with `Status: 400` and the extension validation error instead of an unhandled workflow failure.
