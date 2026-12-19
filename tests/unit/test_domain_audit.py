"""Отпечаток находки и номер оси (`domain/findings/__init__.py`, §6.1)."""

from __future__ import annotations

import pytest

from finance_analysis.adapters.storage.parquet_io import load_schema, write_table
from finance_analysis.domain.audit import (
    Rule,
    RuleRunResult,
    default_finding_kind,
    promote_needs_findings,
)
from finance_analysis.domain.catalog import check_additive_evolution
from finance_analysis.domain.findings import (
    FINDING_KINDS,
    AuditInput,
    Finding,
    axis_ordinals,
    fingerprint,
)


def test_fingerprint_and_axis_ordinal():
    left = fingerprint("hardcoded_formula", "bk", "2024", "", "0")
    assert left == fingerprint("hardcoded_formula", "bk", "2024", "", "0")
    assert left != fingerprint("hardcoded_formula", "bk", "2024", "план", "0")
    assert len(left) == 40
    # Вставка строки сдвигает номер шапки, но не порядок осей листа.
    before = axis_ordinals(["PF!r7", "PF!r185", "PF!r11", "TBA!r2"])
    after = axis_ordinals(["PF!r8", "PF!r186", "PF!r12", "TBA!r3"])
    assert before == {"PF!r7": 0, "PF!r11": 1, "PF!r185": 2, "TBA!r2": 0}
    assert [after[key] for key in ("PF!r8", "PF!r12", "PF!r186", "TBA!r3")] == [
        0,
        1,
        2,
        0,
    ]


def test_default_finding_kind_by_error_class_and_severity():
    assert default_finding_kind("mechanical", "high") == "error"
    assert default_finding_kind("logic", "medium") == "error"
    assert default_finding_kind("quantitative", "critical") == "error"
    assert default_finding_kind("quantitative", "high") == "error"
    assert default_finding_kind("quantitative", "info") == "warning"
    # omission → insufficient_data is the candidate default; required vs optional
    # narrowing / Rule.finding_kind overrides remain authoritative (§6.1 / #66).
    assert default_finding_kind("omission", "medium") == "insufficient_data"
    assert default_finding_kind("qualitative", "low") == "warning"
    assert set(FINDING_KINDS) == {
        "error",
        "warning",
        "methodology",
        "insufficient_data",
        "ambiguity",
    }
    with pytest.raises(ValueError, match="error_class"):
        default_finding_kind("not_a_class", "high")


def test_invalid_finding_kind_and_error_class_rejected():
    with pytest.raises(ValueError, match="finding_kind"):
        Finding(
            code="x",
            version="1",
            error_class="logic",
            severity="high",
            params={},
            locations=(),
            fingerprint="a" * 40,
            binding_key=None,
            truncated=False,
            basis=(),
            finding_kind="not_a_kind",
        )
    with pytest.raises(ValueError, match="error_class"):
        Finding(
            code="x",
            version="1",
            error_class="bogus",
            severity="high",
            params={},
            locations=(),
            fingerprint="a" * 40,
            binding_key=None,
            truncated=False,
            basis=(),
            finding_kind="error",
        )
    with pytest.raises(ValueError, match="finding_kind"):
        Rule(
            "bad",
            "1",
            "logic",
            "high",
            (),
            "t",
            frozenset({"rows"}),
            finding_kind="nope",
        )
    with pytest.raises(ValueError, match="error_class"):
        Rule("bad", "1", "bogus", "high", (), "t", frozenset({"rows"}))
    rule = Rule("ok", "1", "logic", "high", (), "t", frozenset({"rows"}))
    with pytest.raises(ValueError, match="finding_kind"):
        rule.finding(AuditInput(), finding_kind="still_bad")


def test_finding_construction_keeps_severity_and_error_class():
    rule = Rule(
        "demo_rule",
        "1",
        "logic",
        "high",
        ("basis",),
        "demo",
        frozenset({"rows"}),
    )
    found = rule.finding(AuditInput(), params={"x": 1})
    assert isinstance(found, Finding)
    assert found.error_class == "logic"
    assert found.severity == "high"
    assert found.finding_kind == "error"
    payload = found.as_dict({"job_id": "j"})
    assert payload["finding_kind"] == "error"
    assert payload["error_class"] == "logic"
    assert payload["severity"] == "high"
    # Override на правиле не трогает severity/error_class.
    practice = Rule(
        "practice",
        "1",
        "qualitative",
        "info",
        (),
        "note",
        frozenset({"rows"}),
        finding_kind="methodology",
    )
    note = practice.finding(AuditInput())
    assert (note.finding_kind, note.severity, note.error_class) == (
        "methodology",
        "info",
        "qualitative",
    )
    # Call-site kind (ambiguity) тоже ортогонален.
    ambiguous = rule.finding(AuditInput(), finding_kind="ambiguity", severity="low")
    assert (ambiguous.finding_kind, ambiguous.severity, ambiguous.error_class) == (
        "ambiguity",
        "low",
        "logic",
    )


def test_promote_needs_findings_dedupes_subjects():
    needs = [
        {
            "kind": "concept",
            "reason": "concept_unknown",
            "subject": "cfads",
            "binding_key": "bk-1",
        },
        {
            "kind": "concept",
            "reason": "concept_unknown",
            "subject": "cfads",
            "binding_key": "bk-1",
        },
        {"kind": "concept", "reason": "ambiguous", "subject": "debt_service"},
        {"kind": "concept", "reason": "other", "subject": "ignored"},
    ]
    found = promote_needs_findings(needs)
    assert [
        (item.code, item.finding_kind, item.params["subject"], item.binding_key)
        for item in found
    ] == [
        ("insufficient_input", "insufficient_data", "cfads", "bk-1"),
        ("binding_ambiguity", "ambiguity", "debt_service", None),
    ]


def test_findings_schema_includes_finding_kind_append_only():
    doc = load_schema("findings")
    assert doc["version"] == "1.1"
    names = [column["name"] for column in doc["columns"]]
    assert names[-1] == "finding_kind"
    column = next(item for item in doc["columns"] if item["name"] == "finding_kind")
    assert column["nullable"] is True and column["since"] == "1.1"
    assert check_additive_evolution(doc) == []
    payload, count = write_table(
        "findings",
        [
            {
                "analysis_id": "01TEST",
                "model_id": "j" * 64,
                "build_key": "b" * 16,
                "state_seq": 1,
                "code": "hardcoded_formula",
                "rule_version": "1",
                "error_class": "logic",
                "severity": "high",
                "fingerprint": "a" * 40,
                "binding_key": None,
                "row_key": None,
                "axis_id": None,
                "period_id": None,
                "cell_id": None,
                "params_json": "{}",
                "basis_json": "[]",
                "locations_json": "[]",
                "truncated": False,
                "finding_kind": "error",
            }
        ],
        build_key="b" * 16,
    )
    assert count == 1
    assert payload[:4] == b"PAR1"


def test_moved_public_names_are_not_audit_attributes():
    import typing

    import finance_analysis.domain.audit as audit_module

    moved = (
        "SEVERITIES",
        "ERROR_CLASSES",
        "FINDING_KINDS",
        "check_finding_kind",
        "severity_rank",
        "fingerprint",
        "axis_ordinals",
        "Location",
        "Finding",
        "LinkCell",
        "AuditInput",
        "strongly_connected",
    )
    for name in moved:
        assert hasattr(audit_module, name) is False
        with pytest.raises(ImportError):
            exec(f"from finance_analysis.domain.audit import {name}", {})  # noqa: S102
    assert typing.get_type_hints(Rule.run)
    assert typing.get_type_hints(Rule.finding)
    assert typing.get_type_hints(RuleRunResult)


def test_identity_checks_run_once_including_an_empty_result(monkeypatch):
    import finance_analysis.domain.audit.checks as audit_checks
    from finance_analysis.domain import audit

    calls = {"sections": 0, "bridges": 0, "profit": 0, "debt": 0}

    def sections(_data):
        calls["sections"] += 1
        return []

    def bridges(_data):
        calls["bridges"] += 1
        return []

    def profit(_data):
        calls["profit"] += 1
        return []

    def debt(_data):
        calls["debt"] += 1
        return []

    monkeypatch.setattr(audit_checks, "check_sections", sections)
    monkeypatch.setattr(audit_checks, "check_bridges", bridges)
    monkeypatch.setattr(audit_checks, "check_gross_profit", profit)
    monkeypatch.setattr(audit_checks, "check_debt_rollforward", debt)
    first = AuditInput()
    second = AuditInput()
    for name, key in (
        ("cash_section_checks", "sections"),
        ("cfo_bridges", "bridges"),
        ("gross_profit_checks", "profit"),
        ("debt_rollforward_checks", "debt"),
    ):
        function = getattr(audit, name)
        assert function(first) == []
        assert function(first) == []
        assert calls[key] == 1
        assert function(second) == []
        assert calls[key] == 2


def test_old_check_attributes_raise_on_a_cold_and_a_warm_input():
    from finance_analysis.domain import audit

    data = AuditInput()
    names = (
        "cash_section_checks",
        "cfo_bridges",
        "gross_profit_checks",
        "debt_rollforward_checks",
    )
    for name in names:
        with pytest.raises(AttributeError):
            getattr(data, name)
    audit.cash_section_checks(data)
    audit.cfo_bridges(data)
    audit.gross_profit_checks(data)
    audit.debt_rollforward_checks(data)
    for name in names:
        with pytest.raises(AttributeError):
            getattr(data, name)


def test_memo_keys_do_not_collide():
    import dataclasses

    keys = {
        "_audit_cash_section_checks",
        "_audit_cfo_bridges",
        "_audit_gross_profit_checks",
        "_audit_debt_rollforward_checks",
    }
    fields = {item.name for item in dataclasses.fields(AuditInput)}
    attributes = set(vars(AuditInput))
    occupied = {"selected_rule_codes", "_formula_shapes"}
    assert keys.isdisjoint(fields)
    assert keys.isdisjoint(attributes)
    assert keys.isdisjoint(occupied)
