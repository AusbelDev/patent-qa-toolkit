"""Local-first FastAPI microservice for patent QA audits and CPU-only PDF preprocessing."""

from __future__ import annotations

import importlib.util
import os
import shutil
import tempfile
import zipfile
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile, status
from lxml import etree
from pydantic import BaseModel

from patent_qa import __version__
from patent_qa.checks import run_docx_pair_audit, run_sdlxliff_audit
from patent_qa.models import AuditReport, LanguageDirection
from patent_qa.pdf_prep import PdfExportFormat, PdfPrepDependencyError, prep_pdf
from patent_qa.report import render_csv, render_markdown

_CHUNK_SIZE = 65_536
DEFAULT_MAX_UPLOAD_MB = 25


class HealthResponse(BaseModel):
    status: str
    version: str
    local_only: bool
    pdf_enabled: bool


class FindingResponse(BaseModel):
    severity: str
    check_type: str
    location_id: str
    source_quote: str
    target_quote: str
    message: str


class AuditResponse(BaseModel):
    input_description: str
    total_segments: int
    locked_segments_skipped: int
    has_tracked_changes: bool
    counts_by_severity: dict[str, int]
    findings: list[FindingResponse]
    markdown: str
    csv: str


class PrepPdfResponse(BaseModel):
    filename: str
    ocr_enabled: bool
    markdown: str


def is_pdf_enabled() -> bool:
    """Return True when the optional Docling PDF extra is installed."""
    return importlib.util.find_spec("docling") is not None


def _default_max_upload_bytes() -> int:
    raw = os.environ.get("PATENT_QA_MAX_UPLOAD_MB", str(DEFAULT_MAX_UPLOAD_MB)).strip()
    try:
        mb = int(raw)
        if mb <= 0:
            raise ValueError
    except ValueError:
        mb = DEFAULT_MAX_UPLOAD_MB
    return mb * 1024 * 1024


def _safe_display_name(filename: str | None, fallback: str) -> str:
    if not filename:
        return fallback
    name = Path(filename).name.strip()
    return name or fallback


def _parse_query_bool(raw: str | None) -> bool:
    if raw is None:
        return False
    norm = raw.strip().lower()
    if norm in {"1", "true", "yes", "on"}:
        return True
    if norm in {"0", "false", "no", "off"}:
        return False
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=f"Invalid boolean value for 'ocr': {raw!r}",
    )


def _parse_direction(raw: str | None) -> LanguageDirection:
    if not raw or not raw.strip():
        return LanguageDirection.AUTO
    norm = raw.strip().lower()
    try:
        return LanguageDirection(norm)
    except ValueError as exc:
        valid = ", ".join(d.value for d in LanguageDirection)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid language direction {raw!r}. Expected one of: {valid}.",
        ) from exc


async def _save_upload_strict(
    upload: UploadFile,
    dest_dir: Path,
    *,
    expected_ext: str,
    safe_stem: str,
    max_bytes: int,
) -> Path:
    """Validate extension, stream upload with size cap, and save under a safe filename."""
    original_name = _safe_display_name(upload.filename, "")
    actual_ext = Path(original_name).suffix.lower()
    if actual_ext != expected_ext:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Invalid file extension for '{original_name or safe_stem}': "
                f"expected '{expected_ext}', got '{actual_ext or '(none)'}'."
            ),
        )

    dest_path = dest_dir / f"{safe_stem}{expected_ext}"
    total_written = 0
    with dest_path.open("wb") as out_fh:
        while True:
            chunk = await upload.read(_CHUNK_SIZE)
            if not chunk:
                break
            total_written += len(chunk)
            if total_written > max_bytes:
                raise HTTPException(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail=(
                        f"Uploaded file '{original_name}' exceeds maximum allowed size "
                        f"({max_bytes} bytes)."
                    ),
                )
            out_fh.write(chunk)
    return dest_path


def _serialize_audit_report(report: AuditReport, display_input: str) -> AuditResponse:
    display_report = AuditReport(
        input_description=display_input,
        total_segments=report.total_segments,
        locked_segments_skipped=report.locked_segments_skipped,
        has_tracked_changes=report.has_tracked_changes,
        findings=report.findings,
    )
    return AuditResponse(
        input_description=display_report.input_description,
        total_segments=display_report.total_segments,
        locked_segments_skipped=display_report.locked_segments_skipped,
        has_tracked_changes=display_report.has_tracked_changes,
        counts_by_severity={
            sev.value: count for sev, count in display_report.counts_by_severity.items()
        },
        findings=[
            FindingResponse(
                severity=f.severity.value,
                check_type=f.check_type,
                location_id=f.location_id,
                source_quote=f.source_quote,
                target_quote=f.target_quote,
                message=f.message,
            )
            for f in display_report.findings
        ],
        markdown=render_markdown(display_report),
        csv=render_csv(display_report),
    )


def create_app(
    *,
    max_upload_bytes: int | None = None,
    temp_root: Path | None = None,
) -> FastAPI:
    """Build the local-first FastAPI application with ephemeral per-request storage."""
    upload_limit = max_upload_bytes if max_upload_bytes is not None else _default_max_upload_bytes()
    tmp_parent = str(temp_root) if temp_root is not None else None

    api = FastAPI(
        title="patent-qa-toolkit",
        version=__version__,
        description=(
            "CPU-only, local-first patent translation QA microservice "
            "with ephemeral zero-persistence upload handling."
        ),
    )

    @api.get("/health", response_model=HealthResponse)
    def health() -> HealthResponse:
        return HealthResponse(
            status="ok",
            version=__version__,
            local_only=True,
            pdf_enabled=is_pdf_enabled(),
        )

    @api.post("/audit", response_model=AuditResponse)
    async def audit_endpoint(
        request: Request,
        sdlxliff: UploadFile | None = File(default=None),
        source_docx: UploadFile | None = File(default=None),
        target_docx: UploadFile | None = File(default=None),
        glossary_csv: UploadFile | None = File(default=None),
        direction_form: str | None = Form(default=None, alias="direction"),
    ) -> AuditResponse:
        using_sdlxliff = sdlxliff is not None
        using_docx = source_docx is not None or target_docx is not None

        uploads = [u for u in (sdlxliff, source_docx, target_docx, glossary_csv) if u is not None]
        tmp_dir = Path(tempfile.mkdtemp(prefix="patent_qa_audit_", dir=tmp_parent))

        try:
            direction = _parse_direction(
                direction_form
                if direction_form is not None
                else request.query_params.get("direction")
            )
            if using_sdlxliff and using_docx:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Upload either 'sdlxliff' OR paired 'source_docx'/'target_docx', not both.",
                )
            if not using_sdlxliff and not using_docx:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Upload either 'sdlxliff' or both 'source_docx' and 'target_docx'.",
                )
            if using_docx and (source_docx is None or target_docx is None):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Both 'source_docx' and 'target_docx' are required for paired .docx audits.",
                )

            glossary_path: Path | None = None
            if glossary_csv is not None:
                glossary_path = await _save_upload_strict(
                    glossary_csv,
                    tmp_dir,
                    expected_ext=".csv",
                    safe_stem="glossary",
                    max_bytes=upload_limit,
                )

            if sdlxliff is not None:
                xliff_path = await _save_upload_strict(
                    sdlxliff,
                    tmp_dir,
                    expected_ext=".sdlxliff",
                    safe_stem="input",
                    max_bytes=upload_limit,
                )
                display_name = _safe_display_name(sdlxliff.filename, "input.sdlxliff")
                try:
                    report = run_sdlxliff_audit(
                        xliff_path,
                        glossary_path=glossary_path,
                        direction=direction,
                    )
                except (ValueError, etree.XMLSyntaxError) as exc:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Failed to parse uploaded .sdlxliff or glossary: {exc}",
                    ) from exc
                return _serialize_audit_report(report, display_name)

            assert source_docx is not None and target_docx is not None
            src_path = await _save_upload_strict(
                source_docx,
                tmp_dir,
                expected_ext=".docx",
                safe_stem="source",
                max_bytes=upload_limit,
            )
            tgt_path = await _save_upload_strict(
                target_docx,
                tmp_dir,
                expected_ext=".docx",
                safe_stem="target",
                max_bytes=upload_limit,
            )
            src_name = _safe_display_name(source_docx.filename, "source.docx")
            tgt_name = _safe_display_name(target_docx.filename, "target.docx")
            try:
                report = run_docx_pair_audit(
                    src_path,
                    tgt_path,
                    glossary_path=glossary_path,
                    direction=direction,
                )
            except (ValueError, etree.XMLSyntaxError, zipfile.BadZipFile) as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Failed to parse uploaded .docx or glossary: {exc}",
                ) from exc
            return _serialize_audit_report(report, f"{src_name} -> {tgt_name}")
        finally:
            for upload in uploads:
                await upload.close()
            shutil.rmtree(tmp_dir, ignore_errors=True)

    @api.post("/prep-pdf", response_model=PrepPdfResponse)
    async def prep_pdf_endpoint(
        request: Request,
        pdf: UploadFile = File(...),
        ocr_form: bool | None = Form(default=None, alias="ocr"),
    ) -> PrepPdfResponse:
        tmp_dir = Path(tempfile.mkdtemp(prefix="patent_qa_pdf_", dir=tmp_parent))
        try:
            ocr_enabled = (
                ocr_form
                if ocr_form is not None
                else _parse_query_bool(request.query_params.get("ocr"))
            )
            pdf_path = await _save_upload_strict(
                pdf,
                tmp_dir,
                expected_ext=".pdf",
                safe_stem="input",
                max_bytes=upload_limit,
            )
            out_dir = tmp_dir / "out"
            try:
                result = prep_pdf(
                    pdf_path,
                    out_dir,
                    ocr=ocr_enabled,
                    fmt=PdfExportFormat.MD,
                )
            except PdfPrepDependencyError as exc:
                raise HTTPException(
                    status_code=status.HTTP_501_NOT_IMPLEMENTED,
                    detail=str(exc),
                ) from exc
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=str(exc),
                ) from exc

            return PrepPdfResponse(
                filename=_safe_display_name(pdf.filename, "input.pdf"),
                ocr_enabled=result.ocr_enabled,
                markdown=result.markdown,
            )
        finally:
            await pdf.close()
            shutil.rmtree(tmp_dir, ignore_errors=True)

    return api


app = create_app()
