"""Роль component и сценарий alt (§5.5.2)."""

from __future__ import annotations

import json
import time

from finance_analysis.application.catalog import load_catalog
from finance_analysis.application.model_types import load_model_types
from finance_analysis.application.sheet_roles import load_sheet_roles
from finance_analysis.domain.book import (
    FAS_SCHEMA_VERSION,
    FAS_VERSION,
)
from finance_analysis.domain.findings import AuditInput
from finance_analysis.domain.mapping import (
    assign_rows,
    concept_questions,
    debt_instrument,
    scenario_of,
)
from finance_analysis.domain.mapping.rows.references import (
    referenced_row,
    summed_row_refs,
)
from tests.unit.rule_inputs import check
from tests.unit.test_row_selection import _row

_ROLES = load_sheet_roles()


def _assigned(rows, **extra):
    return assign_rows(
        rows, extra.pop("events", []), load_catalog(), roles=_ROLES, **extra
    )


def test_sum_formula_marks_the_rows_it_adds():
    assert summed_row_refs("=C10+C11", default_sheet="Debt") == (
        ("Debt", 10),
        ("Debt", 11),
    )
    assert summed_row_refs("=SUM(C10:C12)", default_sheet="Debt") == (
        ("Debt", 10),
        ("Debt", 11),
        ("Debt", 12),
    )
    assert summed_row_refs("=C10", default_sheet="Debt") is None
    assert summed_row_refs("=C10*1.1", default_sheet="Debt") is None
    rows = [
        _row("total", "Interest", sheet="Debt", row_num=30, formula="=C10+C11"),
        _row(
            "senior", "Interest", sheet="Debt", row_num=10, parent_label="Senior loan"
        ),
        _row("bond", "Interest", sheet="Debt", row_num=11, parent_label="Bond"),
    ]
    got = _assigned(rows)
    assert got["total"].is_primary and got["total"].evidence["selection"] == "component"
    assert got["total"].evidence["scenario"] == "base"
    for key in ("senior", "bond"):
        assert got[key].is_primary is False
        assert got[key].status == "bound"
        assert got[key].evidence["role"] == "component"
        assert got[key].evidence["component_of"] == "total"
        assert got[key].evidence["total_row"] == "total"
    assert got["senior"].evidence["member"]
    assert "role" not in got["total"].evidence


def test_cross_sheet_sum_without_links_marks_components():
    assert summed_row_refs("=Notes!C10+Model!C11", default_sheet="Debt") == (
        ("Notes", 10),
        ("Model", 11),
    )
    assert summed_row_refs("=SUM(Notes!C10:C12)", default_sheet="Debt") == (
        ("Notes", 10),
        ("Notes", 11),
        ("Notes", 12),
    )
    assert summed_row_refs("='Debt Book'!C10+'P&L'!C11", default_sheet="Debt") == (
        ("Debt Book", 10),
        ("P&L", 11),
    )
    assert referenced_row("P&L!AA19", default_sheet="Debt") == ("P&L", 19)
    rows = [
        _row(
            "total",
            "Interest",
            sheet="Debt",
            row_num=30,
            formula="=Notes!C10+Model!C11",
        ),
        _row("one", "Interest", sheet="Notes", row_num=10),
        _row("two", "Interest", sheet="Model", row_num=11),
    ]
    got = _assigned(rows)
    assert got["total"].is_primary
    assert got["one"].evidence["role"] == "component"
    assert got["one"].evidence["component_of"] == "total"
    assert got["two"].evidence["role"] == "component"
    assert got["one"].is_primary is False and got["two"].is_primary is False


def test_wide_sum_range_does_not_scan_the_whole_list():
    started = time.perf_counter()
    found = summed_row_refs("=SUM(C5:C200000)", default_sheet="Debt")
    assert time.perf_counter() - started < 2
    assert found is not None
    assert found[0] == ("Debt", 5)
    assert found[-1] == ("Debt", 200000)
    assert len(found) == 199996


def test_sum_range_and_cross_sheet_links_are_components():
    rows = [
        _row("total", "Interest", sheet="Debt", row_num=40, has_formula=True),
        _row("one", "Interest", sheet="Debt", row_num=10),
        _row("two", "Interest", sheet="Notes", row_num=11),
    ]
    links = [
        {
            "row_key": "total",
            "cell": "Debt!C40",
            "formula": "=SUM(C10:C11)",
            "ref_cell": "Debt!C10",
        },
        {
            "row_key": "total",
            "cell": "Debt!C40",
            "formula": "=SUM(C10:C11)",
            "ref_cell": "Notes!C11",
        },
    ]
    got = _assigned(rows, links=links)
    assert got["one"].evidence["total_row"] == "total"
    assert got["two"].evidence["component_of"] == "total"
    assert got["total"].is_primary
    assert got["one"].is_primary is False and got["two"].is_primary is False


def test_single_link_and_scale_are_not_components():
    rows = [
        _row("src", "Interest", sheet="Debt", row_num=10),
        _row("echo", "Interest", sheet="Notes", row_num=20, formula="=Debt!C10"),
    ]
    got = _assigned(rows)
    assert got["echo"].evidence["role"] == "reference"
    assert got["echo"].evidence["reference_of"] == "src"
    assert got["src"].is_primary
    uplift = _assigned(
        [
            _row("src", "Interest", sheet="Debt", row_num=10),
            _row(
                "uplift", "Interest", sheet="Model", row_num=21, formula="=Debt!C10*1.1"
            ),
        ]
    )
    assert "role" not in uplift["uplift"].evidence
    horizontal = [
        _row("total", "Interest", sheet="Debt", row_num=30, has_formula=True),
        _row("src", "Interest", sheet="Debt", row_num=10),
    ]
    links = [
        {"row_key": "total", "formula": "SUM(C30:Z30)", "ref_cell": "Debt!C30"},
        {"row_key": "total", "formula": "-C10", "ref_cell": "Debt!C10"},
    ]
    signed = _assigned(horizontal, links=links)
    assert "role" not in signed["src"].evidence
    assert "role" not in signed["total"].evidence


def test_a_sum_of_another_concept_does_not_mark_a_component():
    rows = [
        _row("ebitda", "EBITDA", sheet="P&L", row_num=5, formula="=C10+C11"),
        _row("interest", "Interest", sheet="P&L", row_num=10),
        _row("tax", "Tax", sheet="P&L", row_num=11),
    ]
    got = _assigned(rows)
    assert "role" not in got["interest"].evidence
    assert got["interest"].is_primary
    assert got["ebitda"].is_primary


def test_debt_parents_mark_a_component_when_there_is_no_formula():
    rows = [
        _row("total", "Interest", sheet="Debt", parent_label="Итого"),
        _row("loan", "Interest", sheet="Debt", parent_label="Кредит senior"),
        _row("tranche", "Interest", sheet="Debt", parent_label="Транш A"),
    ]
    got = _assigned(rows)
    assert got["total"].is_primary and got["total"].evidence["selection"] == "component"
    assert got["loan"].evidence["role"] == "component"
    assert got["loan"].evidence["component_of"] == "total"
    assert "total_row" not in got["loan"].evidence
    assert got["tranche"].is_primary is False
    assert got["loan"].evidence["member"]
    plain = [
        _row("ops", "Interest", sheet="Debt", parent_label="Операционные"),
        _row("tax", "Interest", sheet="Debt", parent_label="Налог"),
    ]
    repeated = _assigned(plain)
    assert "role" not in repeated["ops"].evidence
    assert "role" not in repeated["tax"].evidence
    indented = [
        _row("head", "Interest", sheet="Debt", indent=0),
        _row("child", "Interest", sheet="Debt", indent=2, parent_label="Interest"),
    ]
    nest = _assigned(indented)
    assert "role" not in nest["child"].evidence


def test_product_under_a_debt_parent_is_a_component_when_the_total_is_not_a_sum():
    assert debt_instrument("Kredit senior")
    assert debt_instrument("Transh A")
    assert not debt_instrument("Itogo")
    assert not debt_instrument("Kreditor")
    rows = [
        _row("total", "Interest", sheet="Debt", parent_label="Itogo"),
        _row(
            "senior",
            "Interest",
            sheet="Debt",
            parent_label="Kredit senior",
            formula="=B10*C5",
        ),
        _row(
            "tranche",
            "Interest",
            sheet="Debt",
            parent_label="Transh A",
            formula="=B11*C5",
        ),
    ]
    got = _assigned(rows)
    assert got["total"].is_primary
    assert got["senior"].evidence["role"] == "component"
    assert got["senior"].evidence["component_of"] == "total"
    assert got["tranche"].evidence["role"] == "component"
    assert got["senior"].is_primary is False
    assert got["tranche"].is_primary is False
    assert got["senior"].status == "bound"


def test_payables_and_a_trench_are_not_debt_parents():
    assert debt_instrument("Кредиты и займы")
    assert debt_instrument("Кредит senior")
    assert debt_instrument("Транш A")
    assert debt_instrument("credit line")
    assert not debt_instrument("Кредиторская задолженность")
    assert not debt_instrument("Аккредитив")
    assert not debt_instrument("Незаёмные средства")
    assert not debt_instrument("Траншея")
    rows = [
        _row(
            "payables",
            "Проценты",
            sheet="Debt",
            parent_label="Кредиторская задолженность",
        ),
        _row("loans", "Проценты", sheet="Debt", parent_label="Кредиты и займы"),
    ]
    got = _assigned(rows)
    assert got["payables"].is_primary
    assert got["payables"].evidence["scenario"] == "base"
    assert "role" not in got["payables"].evidence
    assert got["loans"].evidence["role"] == "component"
    assert got["loans"].evidence["component_of"] == "payables"
    assert got["loans"].is_primary is False


def test_stress_and_optimistic_blocks_leave_the_base_row():
    rows = [
        _row("base", "Interest", sheet="Model", label_path=["Базовый"]),
        _row("stress", "Interest", sheet="Model", label_path=["Стресс-сценарий"]),
        _row("up", "Interest", sheet="Model", parent_label="Optimistic case"),
        _row("down", "Interest", sheet="Debt", parent_label="Downside case"),
    ]
    got = _assigned(rows)
    assert got["base"].is_primary and got["base"].evidence["selection"] == "scenario"
    assert got["base"].evidence["scenario"] == "base"
    for key in ("stress", "up", "down"):
        assert got[key].is_primary is False
        assert got[key].status == "bound"
        assert got[key].evidence["scenario"] == "alt"
    mixed = [_row("both", "Interest", sheet="Model", label_path=["Базовый стресс"])]
    alone = _assigned(mixed)
    assert alone["both"].evidence["scenario"] == "alt"
    assert alone["both"].is_primary is False
    assert alone["both"].status == "bound"


def test_unstressed_stays_base_when_stressed_is_alt():
    assert scenario_of({"label": "Unstressed case"}) == "base"
    assert scenario_of({"label": "бесстрессовый"}) == "base"
    assert scenario_of({"label": "Stressed case"}) == "alt"
    assert scenario_of({"label": "стрессовый"}) == "alt"
    rows = [
        _row("plain", "Interest", sheet="Model", parent_label="Unstressed case"),
        _row("hard", "Interest", sheet="Model", parent_label="Stressed case"),
    ]
    got = _assigned(rows)
    assert got["plain"].is_primary
    assert got["plain"].evidence["scenario"] == "base"
    assert got["hard"].is_primary is False
    assert got["hard"].status == "bound"
    assert got["hard"].evidence["scenario"] == "alt"


def test_forecast_headers_stay_base_and_alt_headers_leave():
    assert scenario_of({"label": "Текущий прогноз"}) == "base"
    assert scenario_of({"label_path": ["ТЕКУЩИЙ ПРОГНОЗ (БАЗОВЫЙ)"]}) == "base"
    assert scenario_of({"parent_label": "базовый"}) == "base"
    assert scenario_of({"label": "BASE"}) == "base"
    assert scenario_of({"label": "Стресс"}) == "alt"
    assert scenario_of({"label": "STRESS"}) == "alt"
    assert scenario_of({"label": "Оптимистичный"}) == "alt"
    assert scenario_of({"label": "Optimistic"}) == "alt"
    assert scenario_of({"label": "Пессимистичный"}) == "alt"
    assert scenario_of({"label": "Downside"}) == "alt"
    rows = [
        _row("now", "Interest", sheet="Scenarios", label_path=["Текущий прогноз"]),
        _row(
            "official",
            "Interest",
            sheet="Scenarios",
            label_path=["ТЕКУЩИЙ ПРОГНОЗ (БАЗОВЫЙ)"],
        ),
        _row("english", "Interest", sheet="Scenarios", parent_label="Base"),
        _row("stress", "Interest", sheet="Scenarios", parent_label="Стресс"),
        _row("stress_en", "Interest", sheet="Scenarios", parent_label="Stress"),
        _row("opt", "Interest", sheet="Scenarios", parent_label="Оптимистичный"),
        _row("opt_en", "Interest", sheet="Scenarios", parent_label="Optimistic"),
        _row("pess", "Interest", sheet="Scenarios", parent_label="Пессимистичный"),
        _row("down", "Interest", sheet="Scenarios", parent_label="Downside"),
    ]
    got = _assigned(rows)
    for key in ("now", "official", "english"):
        assert got[key].evidence["scenario"] == "base"
    for key in ("stress", "stress_en", "opt", "opt_en", "pess", "down"):
        assert got[key].evidence["scenario"] == "alt"
        assert got[key].is_primary is False
        assert got[key].status == "bound"


def test_confirmed_component_keeps_primary_and_warns():
    rows = [
        _row("total", "Interest", sheet="Debt", row_num=30, formula="=C10+C11"),
        _row(
            "senior", "Interest", sheet="Debt", row_num=10, parent_label="Senior loan"
        ),
        _row("bond", "Interest", sheet="Debt", row_num=11, parent_label="Bond"),
    ]
    events = [
        {
            "seq": 1,
            "type": "concept.set",
            "target": "senior",
            "binding_key": "senior",
            "value": "interest",
        }
    ]
    got = _assigned(rows, events=events)
    assert got["senior"].source == "confirmed"
    assert got["senior"].is_primary
    assert got["senior"].status == "bound"
    assert got["senior"].evidence["warnings"] == ["component_over_total"]
    assert got["total"].is_primary is False
    assert got["bond"].is_primary is False
    assert FAS_SCHEMA_VERSION == "1.1"
    assert FAS_VERSION == "0.23.0"


def test_confirmed_component_over_a_bound_total_does_not_raise_missing_total_row():
    rows = [
        _row("total", "Interest", sheet="Debt", row_num=30, formula="=C10+C11"),
        _row(
            "senior", "Interest", sheet="Debt", row_num=10, parent_label="Senior loan"
        ),
        _row("bond", "Interest", sheet="Debt", row_num=11, parent_label="Bond"),
    ]
    events = [
        {
            "seq": 1,
            "type": "concept.set",
            "target": "senior",
            "binding_key": "senior",
            "value": "interest",
        }
    ]
    got = _assigned(rows, events=events)
    assert got["senior"].is_primary
    assert got["senior"].evidence["role"] == "component"
    assert got["total"].status == "bound"
    assert got["total"].is_primary is False
    assert "role" not in got["total"].evidence
    data = AuditInput(
        bindings=[
            {
                "row_key": key,
                "effective_concept": "interest",
                "status": item.status,
                "is_primary": item.is_primary,
                "evidence_json": json.dumps(item.evidence),
            }
            for key, item in got.items()
        ]
    )
    assert check("missing_total_row", data) == []


def test_components_without_a_total_raise_missing_total_row():
    rows = [
        _row("loan", "Interest", sheet="Debt", parent_label="Кредит"),
        _row("bond", "Interest", sheet="Debt", parent_label="Облигации"),
    ]
    got = _assigned(rows)
    assert got["loan"].is_primary is False and got["bond"].is_primary is False
    assert got["loan"].evidence["role"] == "component"
    assert got["loan"].evidence["component_of"] == "interest"
    data = AuditInput(
        bindings=[
            {
                "row_key": key,
                "effective_concept": "interest",
                "status": "bound",
                "is_primary": item.is_primary,
                "evidence_json": json.dumps(item.evidence),
            }
            for key, item in got.items()
        ]
    )
    found = check("missing_total_row", data)
    assert found[0].params["concept"] == "interest"
    assert "icr" in found[0].params["needed_by"]
    assert sorted(found[0].params["components"]) == ["bond", "loan"]


def test_component_and_reference_rows_skip_the_question_pack():
    asked = concept_questions(
        job_id="synthetic",
        bindings=[
            {
                "binding_key": "part",
                "row_key": "part",
                "status": "ambiguous",
                "effective_concept": "interest",
                "evidence_json": json.dumps(
                    {
                        "role": "component",
                        "candidates": [{"concept": "interest", "structure_pass": True}],
                    }
                ),
            }
        ],
        rows=[{"binding_key": "part", "sheet": "Debt", "label": "Interest"}],
        events=[],
        catalog=load_model_types(),
        labels=("corporate",),
        concepts=load_catalog().concepts,
        limit=5,
    )
    interest = next(item for item in asked if item["subject"] == "interest")
    assert interest["candidates"] == []
