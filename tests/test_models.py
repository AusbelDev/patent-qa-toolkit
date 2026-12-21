"""Unit tests for core data models."""

from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from patent_qa.models import DocxBlock, Finding, Segment, Severity


def test_severity_sort_order() -> None:
    severities = [
        Severity.INFO,
        Severity.TERMINOLOGY,
        Severity.UNIT_OR_MATH,
        Severity.NUMERAL_MISMATCH,
        Severity.CRITICAL_SCOPE,
    ]
    sorted_sevs = sorted(severities, key=lambda s: s.rank)
    assert sorted_sevs == [
        Severity.CRITICAL_SCOPE,
        Severity.NUMERAL_MISMATCH,
        Severity.UNIT_OR_MATH,
        Severity.TERMINOLOGY,
        Severity.INFO,
    ]


def test_finding_sort_key_orders_by_severity_then_location() -> None:
    f_info = Finding(Severity.INFO, "TRACKED_CHANGES", "DOC", "", "", "info")
    f_term = Finding(Severity.TERMINOLOGY, "GLOSSARY", "3", "a", "b", "term")
    f_crit_b = Finding(Severity.CRITICAL_SCOPE, "CLAIM_DEP", "4", "a", "b", "dep")
    f_crit_a = Finding(Severity.CRITICAL_SCOPE, "CRITICAL_OMISSION", "2", "a", "", "omit")

    ordered = sorted([f_info, f_term, f_crit_b, f_crit_a], key=lambda f: f.sort_key)
    assert ordered == [f_crit_a, f_crit_b, f_term, f_info]


def test_models_are_immutable() -> None:
    seg = Segment(segment_id="1", source_text="src", target_text="tgt")
    with pytest.raises(FrozenInstanceError):
        seg.target_text = "mutated"  # type: ignore[misc]

    block = DocxBlock(location_id="P-001", text="hello")
    with pytest.raises(FrozenInstanceError):
        block.text = "mutated"  # type: ignore[misc]
