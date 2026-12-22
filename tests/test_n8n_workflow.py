"""Validation tests for the n8n workflow JSON and documentation in n8n/."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
N8N_DIR = REPO_ROOT / "n8n"
WORKFLOW_JSON = N8N_DIR / "patent_qa_audit_workflow.json"
N8N_README = N8N_DIR / "README.md"

# Patterns that must never appear hardcoded in committed n8n workflow or docs.
_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bn8n_api_[A-Za-z0-9_-]{16,}\b", re.IGNORECASE),
    re.compile(r"\bBearer\s+[A-Za-z0-9._-]{20,}\b"),
    re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    re.compile(r"\b192\.168\.\d+\.\d+\b"),
    re.compile(r"\b100\.\d+\.\d+\.\d+\b"),
    re.compile(r"\.ts\.net\b"),
)


def _load_workflow() -> dict[str, Any]:
    assert WORKFLOW_JSON.is_file(), f"Missing workflow file: {WORKFLOW_JSON}"
    data = json.loads(WORKFLOW_JSON.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_workflow_top_level_schema_and_node_uniqueness() -> None:
    wf = _load_workflow()
    for key in ("name", "active", "nodes", "connections", "settings"):
        assert key in wf, f"Missing required workflow key: {key}"

    assert wf["active"] is False
    assert isinstance(wf["nodes"], list) and len(wf["nodes"]) >= 8
    assert isinstance(wf["connections"], dict)

    node_ids: set[str] = set()
    node_names: set[str] = set()
    for node in wf["nodes"]:
        for field in ("id", "name", "type", "typeVersion", "position", "parameters"):
            assert field in node, f"Node missing required field '{field}': {node}"
        assert node["id"] not in node_ids, f"Duplicate node id: {node['id']}"
        assert node["name"] not in node_names, f"Duplicate node name: {node['name']}"
        assert "credentials" not in node, f"Unexpected credentials block on node {node['name']}"
        node_ids.add(node["id"])
        node_names.add(node["name"])


def test_workflow_connections_are_valid_and_connected() -> None:
    wf = _load_workflow()
    node_names = {node["name"] for node in wf["nodes"]}
    connections: dict[str, Any] = wf["connections"]

    referenced_targets: set[str] = set()
    for src_name, channels in connections.items():
        assert src_name in node_names, f"Connection source not in nodes: {src_name}"
        assert "main" in channels and isinstance(channels["main"], list)
        for output_branch in channels["main"]:
            assert isinstance(output_branch, list)
            for edge in output_branch:
                tgt = edge["node"]
                assert tgt in node_names, f"Connection target not in nodes: {tgt}"
                assert edge["type"] == "main"
                assert isinstance(edge["index"], int) and edge["index"] >= 0
                referenced_targets.add(tgt)

    # Every node except the trigger must have an incoming connection.
    triggers = {
        node["name"] for node in wf["nodes"] if node["type"] == "n8n-nodes-base.formTrigger"
    }
    assert len(triggers) == 1
    orphans = node_names - referenced_targets - triggers
    assert orphans == set(), f"Disconnected orphan nodes found: {orphans}"


def test_form_trigger_fields_switch_routing_and_http_nodes() -> None:
    wf = _load_workflow()
    by_name = {node["name"]: node for node in wf["nodes"]}

    # 1. Verify Form Trigger fields
    trigger = by_name["Patent QA Form"]
    fields = trigger["parameters"]["formFields"]["values"]
    fields_by_label = {f["fieldLabel"]: f for f in fields}
    assert set(fields_by_label.keys()) == {
        "mode",
        "direction",
        "primary_file",
        "target_docx",
        "glossary_csv",
        "enable_ocr",
    }
    mode_options = [opt["option"] for opt in fields_by_label["mode"]["fieldOptions"]["values"]]
    assert mode_options == [
        "Audit SDLXLIFF",
        "Audit Paired DOCX",
        "Prep PDF",
        "Extract Glossary",
    ]
    dir_options = [opt["option"] for opt in fields_by_label["direction"]["fieldOptions"]["values"]]
    assert "EN -> ES" in dir_options and "ES -> EN" in dir_options
    assert fields_by_label["direction"]["requiredField"] is False
    assert fields_by_label["primary_file"]["fieldType"] == "file"
    assert fields_by_label["primary_file"]["requiredField"] is True
    assert fields_by_label["target_docx"]["requiredField"] is False
    assert fields_by_label["glossary_csv"]["requiredField"] is False
    assert fields_by_label["enable_ocr"]["fieldType"] == "checkbox"

    # 2. Verify Switch node routes all modes cleanly (including optional glossary & extract branches)
    switch_node = by_name["Route by Mode"]
    rules = switch_node["parameters"]["rules"]["values"]
    assert [r["outputKey"] for r in rules] == [
        "Audit SDLXLIFF + Glossary",
        "Audit SDLXLIFF",
        "Audit Paired DOCX + Glossary",
        "Audit Paired DOCX",
        "Prep PDF",
        "Extract Glossary (Paired DOCX)",
        "Extract Glossary (SDLXLIFF)",
    ]
    switch_edges = wf["connections"]["Route by Mode"]["main"]
    assert len(switch_edges) == 7

    # 3. Verify all HTTP Request nodes use configurable PATENT_QA_URL, multipart, non-empty binary
    # field names (avoiding n8n v4.2+ prepareRequestBody crash on empty binary expressions), and error output
    http_nodes = [
        ("HTTP Audit SDLXLIFF + Glossary", "/audit"),
        ("HTTP Audit SDLXLIFF", "/audit"),
        ("HTTP Audit Paired DOCX + Glossary", "/audit"),
        ("HTTP Audit Paired DOCX", "/audit"),
        ("HTTP Prep PDF", "/prep-pdf"),
        ("HTTP Extract Glossary (DOCX)", "/extract-glossary"),
        ("HTTP Extract Glossary (SDLXLIFF)", "/extract-glossary"),
    ]
    for node_name, expected_path in http_nodes:
        node = by_name[node_name]
        assert node["type"] == "n8n-nodes-base.httpRequest"
        assert node["onError"] == "continueErrorOutput"
        params = node["parameters"]
        assert params["method"] == "POST"
        assert params["contentType"] == "multipart-form-data"
        assert "$env.PATENT_QA_URL" in params["url"]
        assert "http://patent-qa:8000" in params["url"]
        assert params["url"].endswith(expected_path)

        for bp in params["bodyParameters"]["parameters"]:
            if bp["parameterType"] == "formBinaryData":
                assert bp["inputDataFieldName"] in {"primary_file", "target_docx", "glossary_csv"}

        if expected_path == "/audit":
            form_names = {
                bp["name"]
                for bp in params["bodyParameters"]["parameters"]
                if bp["parameterType"] == "formData"
            }
            assert "direction" in form_names

        # Must wire both success (main[0]) and error (main[1]) outputs
        out_branches = wf["connections"][node_name]["main"]
        assert len(out_branches) == 2
        assert out_branches[1][0]["node"] == "Format Error Response"

    # 4. Verify Form Ending completion nodes
    audit_end = by_name["Form Ending: Audit Report"]
    assert audit_end["parameters"]["operation"] == "completion"
    assert audit_end["parameters"]["respondWith"] == "returnBinary"
    assert "report_md" in audit_end["parameters"]["inputDataFieldName"]
    assert "report_csv" in audit_end["parameters"]["inputDataFieldName"]

    pdf_end = by_name["Form Ending: PDF Markdown"]
    assert pdf_end["parameters"]["operation"] == "completion"
    assert pdf_end["parameters"]["respondWith"] == "returnBinary"
    assert pdf_end["parameters"]["inputDataFieldName"] == "report_md"

    gloss_end = by_name["Form Ending: Draft Glossary"]
    assert gloss_end["parameters"]["operation"] == "completion"
    assert gloss_end["parameters"]["respondWith"] == "returnBinary"
    assert gloss_end["parameters"]["inputDataFieldName"] == "glossary_csv"

    err_end = by_name["Form Ending: Error"]
    assert err_end["parameters"]["operation"] == "completion"
    assert err_end["parameters"]["respondWith"] == "text"


def test_no_hardcoded_secrets_or_private_host_info_in_n8n_files() -> None:
    assert N8N_README.is_file()
    for path in (WORKFLOW_JSON, N8N_README):
        content = path.read_text(encoding="utf-8")
        for pattern in _SECRET_PATTERNS:
            match = pattern.search(content)
            assert match is None, f"Forbidden secret/private pattern matched in {path.name}: {match.group(0)}"
