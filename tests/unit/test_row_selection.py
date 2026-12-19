"""Каскад выбора одной строки среди точных совпадений (§5.5)."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

from finance_analysis.application.catalog import load_catalog
from finance_analysis.application.model_types import load_model_types
from finance_analysis.application.sheet_roles import load_sheet_roles
from finance_analysis.domain.mapping import (
    Candidate,
    RowEvidence,
    assign_rows,
    concept_questions,
)

_ROLES = load_sheet_roles()


def _row(key: str, label: str, **extra) -> dict:
    row = {
        "kind": "fact",
        "binding_key": key,
        "row_key": key,
        "label": label,
        "sign": None,
        "sheet": "Model",
    }
    row.update(extra)
    return row


def _assigned(rows: list[dict], **extra):
    return assign_rows(rows, [], load_catalog(), roles=_ROLES, **extra)


def _calendar(periods: dict, *, grain: str = "quarter") -> dict:
    """Календарь тех же ключей, что в рядах: один grain, даты без разрывов."""

    found: dict[tuple[str, str], dict] = {}
    by_axis: dict[str, set[str]] = {}
    for series in periods.values():
        for axis, period in series:
            by_axis.setdefault(axis, set()).add(period)
    for axis, ids in by_axis.items():
        ordered = sorted(
            ids,
            key=lambda item: (0, int(item)) if str(item).isdigit() else (1, str(item)),
        )
        for index, period in enumerate(ordered):
            if grain == "year":
                start = date(2010 + index, 1, 1)
                end = date(2010 + index, 12, 31)
            else:
                month = 1 + 3 * index
                year = 2020 + (month - 1) // 12
                month = (month - 1) % 12 + 1
                start = date(year, month, 1)
                next_month = month + 3
                next_year = year + (next_month - 1) // 12
                next_month = (next_month - 1) % 12 + 1
                end = date(next_year, next_month, 1) - timedelta(days=1)
            found[(axis, period)] = {
                "grain": grain,
                "period_start": start,
                "period_end": end,
                "period_index": index,
                "calendar_year": start.year,
            }
    return found


def test_statement_roles_come_from_corporate_groups_without_a_second_copy():
    raw = (
        Path(__file__).resolve().parents[2] / "configs" / "sheet_roles.yaml"
    ).read_text(encoding="utf-8")
    assert "P&L" not in raw and "ОПиУ" not in raw
    assert "P&L" in _ROLES.statement
    assert "Отчет о финансовых результатах" in _ROLES.statement
    assert "Допущения" in _ROLES.assumptions
    assert "Предпосылки" in _ROLES.assumptions
    assert "Предпосылки модели" in _ROLES.assumptions
    assert "Итоги" in _ROLES.outputs


def test_single_exact_match_is_not_cascaded():
    got = _assigned([_row("a", "EBITDA", sheet="Assumptions")])
    assert got["a"].status == "bound" and got["a"].is_primary
    assert "selection" not in got["a"].evidence


def test_statement_sheet_beats_assumptions_and_outputs():
    rows = [
        _row("form", "Interest", sheet="P&L"),
        _row("out", "Interest", sheet="Итоги"),
        _row("asm", "Interest", sheet="Допущения"),
    ]
    got = _assigned(rows)
    assert got["form"].is_primary and got["form"].evidence["selection"] == "sheet_role"
    assert got["out"].is_primary is False and got["asm"].is_primary is False


def test_outputs_beat_an_unranked_sheet_and_assumptions():
    rows = [
        _row("out", "Interest", sheet="Outputs"),
        _row("plain", "Interest", sheet="Model"),
        _row("asm", "Interest", sheet="Inputs"),
    ]
    got = _assigned(rows)
    assert got["out"].is_primary and got["out"].evidence["selection"] == "sheet_role"
    assert got["plain"].is_primary is False


def test_preconditions_sheet_is_assumptions_and_loses_to_a_statement():
    rows = [
        _row("form", "Interest", sheet="P&L"),
        _row("asm", "Interest", sheet="Предпосылки"),
        _row("model", "Interest", sheet="Предпосылки модели"),
    ]
    got = _assigned(rows)
    assert got["form"].is_primary and got["form"].evidence["selection"] == "sheet_role"
    assert got["asm"].is_primary is False and got["model"].is_primary is False


def test_unranked_sheet_beats_assumptions():
    rows = [
        _row("plain", "Interest", sheet="Model"),
        _row("asm", "Interest", sheet="Assumptions"),
    ]
    got = _assigned(rows)
    assert (
        got["plain"].is_primary and got["plain"].evidence["selection"] == "sheet_role"
    )


def test_unranked_peer_stays_beside_a_statement_formula():
    """CFS не алиас формы, поэтому строка денежного потока не проигрывает P&L молча."""

    rows = [
        _row("form", "Interest", sheet="P&L", has_formula=True),
        _row("cash", "Interest", sheet="CFS", has_formula=True),
    ]
    got = _assigned(rows)
    assert got["form"].status == "ambiguous" and got["cash"].status == "ambiguous"
    assert got["form"].is_primary is False and got["cash"].is_primary is False


def test_same_sheet_role_does_not_split_balance_sections():
    rows = [
        _row("long", "Interest", sheet="Баланс"),
        _row("short", "Interest", sheet="Бухгалтерский баланс"),
    ]
    got = _assigned(rows)
    assert got["long"].status == "ambiguous" and got["short"].status == "ambiguous"


def test_formula_on_the_form_beats_an_input_on_the_same_form():
    rows = [
        _row("calc", "Interest", sheet="P&L", has_formula=True),
        _row("driver", "Interest", sheet="P&L", has_formula=False),
    ]
    got = _assigned(rows)
    assert got["calc"].is_primary and got["calc"].evidence["selection"] == "formula"
    assert got["driver"].is_primary is False


def test_formula_without_a_form_sheet_does_not_pick_a_winner():
    rows = [
        _row("calc", "Interest", sheet="Model", has_formula=True),
        _row("driver", "Interest", sheet="Notes", has_formula=False),
    ]
    got = _assigned(rows)
    assert got["calc"].status == "ambiguous" and got["driver"].status == "ambiguous"


def test_check_formula_does_not_beat_a_statement_input():
    rows = [
        _row("form", "Interest", sheet="P&L", has_formula=False),
        _row("check", "Interest", sheet="Notes", has_formula=True),
    ]
    got = _assigned(rows)
    assert got["form"].is_primary and got["form"].evidence["selection"] == "formula"
    assert got["check"].is_primary is False


def test_aggregate_beats_a_component_and_indent_breaks_two_aggregates():
    rows = [
        _row("total", "Interest", sheet="Model", aggregation="aggregate", indent=2),
        _row("part", "Interest", sheet="Model", indent=0),
    ]
    got = _assigned(rows)
    assert got["total"].is_primary and got["total"].evidence["selection"] == "aggregate"
    tied = [
        _row("shallow", "Interest", sheet="Model", aggregation="aggregate", indent=0),
        _row("deep", "Interest", sheet="Model", aggregation="aggregate", indent=3),
    ]
    again = _assigned(tied)
    assert again["shallow"].is_primary and again["deep"].is_primary is False


def test_parent_in_the_label_path_beats_the_child():
    rows = [
        _row("parent", "Interest", sheet="Model", label_path=[]),
        _row("child", "Interest", sheet="Model", label_path=["Interest"]),
    ]
    got = _assigned(rows)
    assert (
        got["parent"].is_primary and got["parent"].evidence["selection"] == "aggregate"
    )
    assert got["child"].is_primary is False


def test_same_indent_total_and_parent_fall_through_to_coverage():
    rows = [
        _row("line", "Interest", sheet="Model", indent=0),
        _row(
            "total",
            "Interest",
            sheet="Model",
            indent=0,
            aggregation="aggregate",
            label_path=["Interest"],
        ),
    ]
    periods = {
        "line": {("ax", str(i)): 1 for i in range(20)},
        "total": {("ax", str(i)): 9 for i in range(2)},
    }
    got = _assigned(rows, periods=periods, calendar=_calendar(periods))
    assert (
        got["line"].is_primary
        and got["line"].evidence["selection"] == "period_coverage"
    )
    assert got["total"].is_primary is False


def test_plain_indent_does_not_pick_a_winner():
    rows = [
        _row("a", "Interest", sheet="Model", indent=0),
        _row("b", "Interest", sheet="Model", indent=2),
    ]
    got = _assigned(rows)
    assert got["a"].status == "ambiguous" and got["b"].status == "ambiguous"


def test_period_coverage_on_one_axis_picks_the_longer_row_and_is_silent_under_one_period():
    rows = [
        _row("long", "Interest", sheet="Model"),
        _row("short", "Interest", sheet="Model"),
    ]
    periods = {
        "long": {("ax", str(i)): 1 for i in range(5)},
        "short": {("ax", str(i)): 4 for i in range(3)},
    }
    got = _assigned(rows, periods=periods, calendar=_calendar(periods))
    assert (
        got["long"].is_primary
        and got["long"].evidence["selection"] == "period_coverage"
    )
    equal = {
        "long": {("ax", str(i)): 1 for i in range(4)},
        "short": {("ax", str(i)): 1 for i in range(4)},
    }
    tied = _assigned(rows, periods=equal, calendar=_calendar(equal))
    assert tied["long"].status == "ambiguous" and tied["short"].status == "ambiguous"


def test_period_coverage_compares_the_same_grain_across_axes():
    rows = [
        _row("scenarios", "Interest", sheet="Model"),
        _row("cash", "Interest", sheet="Notes"),
    ]
    periods = {
        "scenarios": {("scenario", str(i)): 1 for i in range(4)},
        "cash": {("cash", str(i)): 1 for i in range(12)},
    }
    got = _assigned(rows, periods=periods, calendar=_calendar(periods))
    assert (
        got["cash"].is_primary
        and got["cash"].evidence["selection"] == "period_coverage"
    )
    assert got["scenarios"].is_primary is False


def test_missing_series_scores_zero_on_the_one_axis():
    rows = [
        _row("long", "Interest", sheet="Model"),
        _row("empty", "Interest", sheet="Notes"),
    ]
    got = _assigned(rows, periods={"long": {("ax", str(i)): 1 for i in range(12)}})
    assert got["long"].is_primary and got["long"].evidence["selection"] == "zero"
    assert got["empty"].is_primary is False
    trio = [
        _row("wide", "Interest", sheet="Model"),
        _row("short", "Interest", sheet="Notes"),
        _row("other", "Interest", sheet="Debt"),
    ]
    periods = {
        "wide": {("ax", str(i)): 1 for i in range(10)},
        "short": {("ax", str(i)): 4 for i in range(2)},
        "other": {("side", str(i)): 1 for i in range(8)},
    }
    again = _assigned(trio, periods=periods, calendar=_calendar(periods))
    assert (
        again["wide"].is_primary
        and again["wide"].evidence["selection"] == "period_coverage"
    )
    assert again["short"].is_primary is False and again["other"].is_primary is False


def test_quarterly_cash_flow_row_stays_primary_over_a_ytd_statement():
    labels = (
        "Выручка за кв.",
        "Операционная прибыль за кв.",
        "Чистая прибыль (убыток) за кв.",
    )
    for label in labels:
        got = _assigned(
            [
                _row("cash", label, sheet="Денежные потоки"),
                _row(
                    "form",
                    label.removesuffix(" за кв."),
                    sheet="ОФР",
                    label_path=["нарастающим итогом"],
                ),
            ]
        )
        assert (
            got["cash"].is_primary
            and got["cash"].evidence["selection"] == "period_basis"
        )
        assert got["form"].is_primary is False


def test_cash_balance_stays_tied_when_coverage_cannot_separate_the_rows():
    label = "Остаток денежных средств на конец периода"
    rows = [
        _row("cash", label, sheet="Денежные потоки"),
        _row("form", label, sheet="Баланс"),
    ]
    equal = {
        "cash": {("left", str(index)): 1 for index in range(8)},
        "form": {("right", str(index)): 1 for index in range(8)},
    }
    tied = _assigned(rows, periods=equal, calendar=_calendar(equal))
    assert tied["cash"].status == "ambiguous" and tied["form"].status == "ambiguous"
    years = {"form": {("right", str(index)): 1 for index in range(6)}}
    calendar = _calendar({"cash": equal["cash"]})
    calendar.update(_calendar(years, grain="year"))
    mixed = _assigned(rows, periods={"cash": equal["cash"], **years}, calendar=calendar)
    assert mixed["cash"].status == "ambiguous" and mixed["form"].status == "ambiguous"
    short = {"form": {("right", str(index)): 1 for index in range(2)}}
    chosen = _assigned(
        rows,
        periods={"cash": equal["cash"], **short},
        calendar=_calendar({"cash": equal["cash"], **short}),
    )
    assert (
        chosen["cash"].is_primary
        and chosen["cash"].evidence["selection"] == "period_coverage"
    )


def test_cash_capex_without_acquisitions_wins_by_quarterly_coverage():
    rows = [
        _row("short", "Капитальные затраты", sheet="Model"),
        _row(
            "cash",
            "Капитальные затраты без учета приобретений с учетом НДС за кв.",
            sheet="Notes",
        ),
    ]
    periods = {
        "short": {("left", str(i)): 1 for i in range(2)},
        "cash": {("right", str(i)): 1 for i in range(8)},
    }
    got = _assigned(rows, periods=periods, calendar=_calendar(periods))
    assert (
        got["cash"].is_primary
        and got["cash"].evidence["selection"] == "period_coverage"
    )
    assert got["short"].is_primary is False


def test_period_coverage_does_not_compare_quarters_with_years():
    rows = [
        _row("quarters", "Interest", sheet="Model"),
        _row("years", "Interest", sheet="Notes"),
    ]
    periods = {
        "quarters": {("left", str(i)): 1 for i in range(8)},
        "years": {("right", str(i)): 1 for i in range(6)},
    }
    calendar = _calendar({"quarters": periods["quarters"]})
    calendar.update(_calendar({"years": periods["years"]}, grain="year"))
    got = _assigned(rows, periods=periods, calendar=calendar)
    assert got["quarters"].status == "ambiguous" and got["years"].status == "ambiguous"


def test_tie_asks_only_for_a_required_metric_input():
    catalog = load_catalog()
    types = load_model_types()
    interest = [
        _row("long", "Interest", sheet="Баланс"),
        _row("short", "Interest", sheet="Баланс"),
    ]
    assigned = assign_rows(interest, [], catalog, roles=_ROLES)
    questions = _questions(
        interest,
        assigned,
        labels=("corporate",),
        catalog=types,
        concepts=catalog.concepts,
    )
    asked = next(item for item in questions if item["subject"] == "interest")
    assert asked["reason"] == "ambiguous"
    assert {item["binding_key"] for item in asked["candidates"]} == {"long", "short"}
    assert asked["candidates"][0]["reasons"] == []
    mixed = [
        _row("pnl", "Interest", sheet="P&L"),
        _row("balance", "Interest", sheet="Баланс"),
        _row("asm", "Interest", sheet="Допущения"),
    ]
    mixed_assigned = assign_rows(mixed, [], catalog, roles=_ROLES)
    mixed_questions = _questions(
        mixed,
        mixed_assigned,
        labels=("corporate",),
        catalog=types,
        concepts=catalog.concepts,
    )
    mixed_asked = next(
        item for item in mixed_questions if item["subject"] == "interest"
    )
    assert mixed_asked["candidates"][0]["reasons"] == ["sheet_role"]
    assert {item["binding_key"] for item in mixed_asked["candidates"]} == {
        "pnl",
        "balance",
    }
    assert (
        mixed_assigned["asm"].status == "bound"
        and mixed_assigned["asm"].is_primary is False
    )
    capex = [
        _row("a", "CAPEX", sheet="Model"),
        _row("b", "CAPEX", sheet="Notes"),
    ]
    capex_assigned = assign_rows(capex, [], catalog, roles=_ROLES)
    optional = _questions(
        capex,
        capex_assigned,
        labels=("project_finance",),
        catalog=types,
        concepts=catalog.concepts,
    )
    assert all(item["subject"] != "capex" for item in optional)
    assert capex_assigned["a"].status == "ambiguous"


def test_model_hit_does_not_block_the_exact_cascade():
    rows = [
        _row("form", "Interest", sheet="P&L"),
        _row("asm", "Interest", sheet="Допущения"),
        _row("model", "Coupon", sheet="Model", unit="money"),
    ]
    evidence = {
        "model": RowEvidence(
            candidates=(
                Candidate("interest", recall_cos=0.92, rerank_rank=1, rerank_gap=0.6),
            )
        )
    }
    got = assign_rows(rows, [], load_catalog(), roles=_ROLES, evidence=evidence)
    assert got["form"].is_primary and got["form"].evidence["selection"] == "sheet_role"
    assert got["asm"].status == "bound" and got["asm"].is_primary is False
    assert got["model"].status == "ambiguous" and got["model"].is_primary is False


def test_assumptions_winner_is_not_bound_when_a_statement_row_was_filtered():
    rows = [
        _row("asm", "Interest", sheet="Допущения"),
        _row("form", "Interest", sheet="P&L", unit="%"),
    ]
    got = _assigned(rows)
    assert got["asm"].status == "ambiguous" and got["asm"].is_primary is False
    assert got["form"].status == "unknown"


def _questions(rows, assigned, **extra):
    bindings = [
        {
            "binding_key": key,
            "row_key": key,
            "status": item.status,
            "source": item.source,
            "effective_concept": item.concept,
            "is_primary": item.is_primary,
            "evidence_json": json.dumps(item.evidence),
        }
        for key, item in assigned.items()
    ]
    dim = [
        {
            "binding_key": row["binding_key"],
            "row_key": row["row_key"],
            "sheet": row["sheet"],
            "label": row["label"],
        }
        for row in rows
    ]
    base = {
        "job_id": "synthetic",
        "bindings": bindings,
        "rows": dim,
        "events": [],
        "limit": 5,
    }
    base.update(extra)
    return concept_questions(**base)
