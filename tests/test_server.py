"""Unit and integration tests for the FastAPI patent QA microservice and CLI `serve`."""

from __future__ import annotations

import hashlib
import sys
import types
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from patent_qa import pdf_prep
from patent_qa.cli import app as cli_app
from patent_qa.pdf_prep import PdfPrepDependencyError
from patent_qa.server import create_app, is_pdf_enabled

FIXTURES_DIR = Path(__file__).parent / "fixtures"
SYNTHETIC_SDLXLIFF = FIXTURES_DIR / "synthetic_patent.sdlxliff"
SYNTHETIC_EN_DOCX = FIXTURES_DIR / "synthetic_patent_en.docx"
SYNTHETIC_ES_DOCX = FIXTURES_DIR / "synthetic_patent_es.docx"
GLOSSARY_CSV = FIXTURES_DIR / "glossary.csv"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_health_endpoint(tmp_path: Path) -> None:
    client = TestClient(create_app(temp_root=tmp_path))
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["local_only"] is True
    assert body["pdf_enabled"] is is_pdf_enabled()


def test_audit_sdlxliff_with_glossary_and_zero_temp_leftovers(tmp_path: Path) -> None:
    before_xliff = _sha256(SYNTHETIC_SDLXLIFF)
    client = TestClient(create_app(temp_root=tmp_path))

    with SYNTHETIC_SDLXLIFF.open("rb") as xliff_fh, GLOSSARY_CSV.open("rb") as gloss_fh:
        resp = client.post(
            "/audit",
            files={
                "sdlxliff": ("synthetic_patent.sdlxliff", xliff_fh, "application/xml"),
                "glossary_csv": ("glossary.csv", gloss_fh, "text/csv"),
            },
        )

    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["input_description"] == "synthetic_patent.sdlxliff"
    assert data["total_segments"] == 8
    assert data["locked_segments_skipped"] == 2
    assert data["has_tracked_changes"] is False
    assert data["counts_by_severity"]["CRITICAL_SCOPE"] >= 3
    assert data["counts_by_severity"]["NUMERAL_MISMATCH"] >= 4
    assert data["counts_by_severity"]["UNIT_OR_MATH"] == 1
    assert data["counts_by_severity"]["TERMINOLOGY"] == 6
    assert data["counts_by_severity"]["INFO"] == 1
    assert data["findings"][0]["severity"] == "CRITICAL_SCOPE"
    assert "# Patent QA Audit Report" in data["markdown"]
    assert "severity,check_type,location_id" in data["csv"]

    # NDA hygiene: zero leftover temp files/dirs and untouched fixture
    assert list(tmp_path.iterdir()) == []
    assert _sha256(SYNTHETIC_SDLXLIFF) == before_xliff


def test_audit_paired_docx_with_track_changes_and_zero_temp_leftovers(tmp_path: Path) -> None:
    client = TestClient(create_app(temp_root=tmp_path))

    with (
        SYNTHETIC_EN_DOCX.open("rb") as en_fh,
        SYNTHETIC_ES_DOCX.open("rb") as es_fh,
        GLOSSARY_CSV.open("rb") as gloss_fh,
    ):
        resp = client.post(
            "/audit",
            files={
                "source_docx": (
                    "synthetic_patent_en.docx",
                    en_fh,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                ),
                "target_docx": (
                    "synthetic_patent_es.docx",
                    es_fh,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                ),
                "glossary_csv": ("glossary.csv", gloss_fh, "text/csv"),
            },
        )

    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["input_description"] == "synthetic_patent_en.docx -> synthetic_patent_es.docx"
    assert data["has_tracked_changes"] is True
    assert data["counts_by_severity"]["UNIT_OR_MATH"] == 1
    assert "**Track Changes Detected:** Yes" in data["markdown"]
    assert list(tmp_path.iterdir()) == []


def test_audit_direction_es_en_and_invalid_direction_400(tmp_path: Path) -> None:
    client = TestClient(create_app(temp_root=tmp_path))

    # Swapped ES -> EN paired docx with explicit direction=es-en succeeds cleanly
    with SYNTHETIC_ES_DOCX.open("rb") as es_fh, SYNTHETIC_EN_DOCX.open("rb") as en_fh:
        resp = client.post(
            "/audit",
            files={
                "source_docx": (
                    "synthetic_patent_es.docx",
                    es_fh,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                ),
                "target_docx": (
                    "synthetic_patent_en.docx",
                    en_fh,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                ),
            },
            data={"direction": "es-en"},
        )
    assert resp.status_code == 200, resp.text
    assert resp.json()["counts_by_severity"]["UNIT_OR_MATH"] == 1
    assert list(tmp_path.iterdir()) == []

    # Invalid direction returns 400 and leaves zero temp files
    with SYNTHETIC_SDLXLIFF.open("rb") as xliff_fh:
        bad = client.post(
            "/audit",
            files={"sdlxliff": ("synthetic_patent.sdlxliff", xliff_fh, "application/xml")},
            data={"direction": "fr-de"},
        )
    assert bad.status_code == 400
    assert "Invalid language direction" in bad.json()["detail"]
    assert list(tmp_path.iterdir()) == []


def test_audit_rejects_invalid_inputs_and_cleans_temp_files(tmp_path: Path) -> None:
    client = TestClient(create_app(temp_root=tmp_path))

    # No files uploaded
    resp_empty = client.post("/audit")
    assert resp_empty.status_code == 400
    assert list(tmp_path.iterdir()) == []

    # Unexpected extension (.txt)
    resp_ext = client.post(
        "/audit",
        files={"sdlxliff": ("notes.txt", b"plain text", "text/plain")},
    )
    assert resp_ext.status_code == 400
    assert "Invalid file extension" in resp_ext.json()["detail"]
    assert list(tmp_path.iterdir()) == []

    # Half docx pair
    resp_half = client.post(
        "/audit",
        files={"source_docx": ("only_en.docx", b"PK\x03\x04", "application/octet-stream")},
    )
    assert resp_half.status_code == 400
    assert list(tmp_path.iterdir()) == []

    # Mixed sdlxliff and docx
    resp_mix = client.post(
        "/audit",
        files={
            "sdlxliff": ("a.sdlxliff", b"<xliff/>", "application/xml"),
            "source_docx": ("b.docx", b"PK\x03\x04", "application/octet-stream"),
            "target_docx": ("c.docx", b"PK\x03\x04", "application/octet-stream"),
        },
    )
    assert resp_mix.status_code == 400
    assert list(tmp_path.iterdir()) == []

    # Malformed XML inside .sdlxliff
    resp_bad_xml = client.post(
        "/audit",
        files={"sdlxliff": ("broken.sdlxliff", b"<xliff><unclosed>", "application/xml")},
    )
    assert resp_bad_xml.status_code == 400
    assert list(tmp_path.iterdir()) == []


def test_upload_size_limit_returns_413_and_cleans_up(tmp_path: Path) -> None:
    client = TestClient(create_app(max_upload_bytes=64, temp_root=tmp_path))

    resp_xliff = client.post(
        "/audit",
        files={"sdlxliff": ("big.sdlxliff", b"x" * 128, "application/xml")},
    )
    assert resp_xliff.status_code == 413
    assert list(tmp_path.iterdir()) == []

    resp_pdf = client.post(
        "/prep-pdf",
        files={"pdf": ("big.pdf", b"%PDF-1.4\n" + b"0" * 128, "application/pdf")},
    )
    assert resp_pdf.status_code == 413
    assert list(tmp_path.iterdir()) == []

    resp_gloss = client.post(
        "/extract-glossary",
        files={"sdlxliff": ("big.sdlxliff", b"x" * 128, "application/xml")},
    )
    assert resp_gloss.status_code == 413
    assert list(tmp_path.iterdir()) == []


def test_extract_glossary_endpoint_sdlxliff_docx_and_cleanup(tmp_path: Path) -> None:
    client = TestClient(create_app(temp_root=tmp_path))

    # 1. Single .sdlxliff upload
    with SYNTHETIC_SDLXLIFF.open("rb") as xliff_fh:
        resp_xliff = client.post(
            "/extract-glossary",
            files={"sdlxliff": ("synthetic_patent.sdlxliff", xliff_fh, "application/xml")},
            data={"min_freq": "2"},
        )
    assert resp_xliff.status_code == 200, resp_xliff.text
    d1 = resp_xliff.json()
    assert d1["filename"] == "draft_glossary.csv"
    assert d1["term_count"] == len(d1["entries"]) and d1["term_count"] > 0
    assert d1["csv"].startswith("source_term,target_term,forbidden_target,notes\n")
    assert list(tmp_path.iterdir()) == []

    # 2. Paired .docx upload
    with SYNTHETIC_EN_DOCX.open("rb") as en_fh, SYNTHETIC_ES_DOCX.open("rb") as es_fh:
        resp_docx = client.post(
            "/extract-glossary",
            files={
                "source_docx": (
                    "synthetic_patent_en.docx",
                    en_fh,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                ),
                "target_docx": (
                    "synthetic_patent_es.docx",
                    es_fh,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                ),
            },
        )
    assert resp_docx.status_code == 200, resp_docx.text
    d2 = resp_docx.json()
    assert d2["input_description"] == "synthetic_patent_en.docx -> synthetic_patent_es.docx"
    assert d2["term_count"] > 0
    assert list(tmp_path.iterdir()) == []

    # 3. Invalid extension and invalid min_freq -> 400 + zero temp leftovers
    resp_bad_ext = client.post(
        "/extract-glossary",
        files={"sdlxliff": ("notes.txt", b"hello", "text/plain")},
    )
    assert resp_bad_ext.status_code == 400
    assert list(tmp_path.iterdir()) == []

    with SYNTHETIC_SDLXLIFF.open("rb") as xliff_fh:
        resp_bad_freq = client.post(
            "/extract-glossary",
            files={"sdlxliff": ("synthetic_patent.sdlxliff", xliff_fh, "application/xml")},
            data={"min_freq": "0"},
        )
    assert resp_bad_freq.status_code == 400
    assert list(tmp_path.iterdir()) == []


def test_prep_pdf_endpoint_mocked_docling_and_501_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = TestClient(create_app(temp_root=tmp_path))
    ocr_calls: list[bool] = []

    class _FakeDoc:
        def export_to_markdown(self) -> str:
            return "# Synthetic Patent\n\n1. A valve assembly."

    class _FakeResult:
        document = _FakeDoc()

    class _FakeConverter:
        def convert(self, path: str) -> _FakeResult:
            return _FakeResult()

    def _fake_builder(ocr: bool = False) -> _FakeConverter:
        ocr_calls.append(ocr)
        return _FakeConverter()

    monkeypatch.setattr(pdf_prep, "_build_docling_converter", _fake_builder)

    # Default ocr=False
    resp_default = client.post(
        "/prep-pdf",
        files={"pdf": ("patent.pdf", b"%PDF-1.4\n%%EOF\n", "application/pdf")},
    )
    assert resp_default.status_code == 200, resp_default.text
    assert resp_default.json() == {
        "filename": "patent.pdf",
        "ocr_enabled": False,
        "markdown": "# Synthetic Patent\n\n1. A valve assembly.",
    }
    assert list(tmp_path.iterdir()) == []

    # Query param ?ocr=true
    resp_query = client.post(
        "/prep-pdf?ocr=true",
        files={"pdf": ("scanned.pdf", b"%PDF-1.4\n%%EOF\n", "application/pdf")},
    )
    assert resp_query.status_code == 200
    assert resp_query.json()["ocr_enabled"] is True
    assert list(tmp_path.iterdir()) == []

    # Form field ocr=true
    resp_form = client.post(
        "/prep-pdf",
        files={"pdf": ("scanned_form.pdf", b"%PDF-1.4\n%%EOF\n", "application/pdf")},
        data={"ocr": "true"},
    )
    assert resp_form.status_code == 200
    assert resp_form.json()["ocr_enabled"] is True
    assert ocr_calls == [False, True, True]
    assert list(tmp_path.iterdir()) == []

    # Bad extension -> 400
    resp_bad_ext = client.post(
        "/prep-pdf",
        files={"pdf": ("not_a_pdf.docx", b"PK\x03\x04", "application/octet-stream")},
    )
    assert resp_bad_ext.status_code == 400
    assert list(tmp_path.iterdir()) == []

    # Missing docling -> 501
    def _raise_missing(ocr: bool = False) -> Any:
        raise PdfPrepDependencyError("Install with: uv sync --extra pdf")

    monkeypatch.setattr(pdf_prep, "_build_docling_converter", _raise_missing)
    resp_501 = client.post(
        "/prep-pdf",
        files={"pdf": ("patent.pdf", b"%PDF-1.4\n%%EOF\n", "application/pdf")},
    )
    assert resp_501.status_code == 501
    assert "uv sync --extra pdf" in resp_501.json()["detail"]
    assert list(tmp_path.iterdir()) == []


def test_cli_serve_delegates_to_uvicorn(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}
    fake_uvicorn = types.ModuleType("uvicorn")

    def _fake_run(app_str: str, *, host: str, port: int, reload: bool) -> None:
        captured.update({"app": app_str, "host": host, "port": port, "reload": reload})

    fake_uvicorn.run = _fake_run  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)

    runner = CliRunner()
    res = runner.invoke(cli_app, ["serve", "--host", "127.0.0.1", "--port", "8123"])
    assert res.exit_code == 0, res.output
    assert captured == {
        "app": "patent_qa.server:app",
        "host": "127.0.0.1",
        "port": 8123,
        "reload": False,
    }
