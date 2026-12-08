"""Себестоимость прогнозного окна оборачиваемости.

Исторический основной ряд не покрывает окно. Сопоставимый ряд на другой оси
входит в числитель целиком. Подписи конкретной книги сюда не входят.
"""

from datetime import date
from decimal import Decimal

import pytest

from finance_analysis.application.analyses import _composed_definitions
from finance_analysis.application.financial_catalog import load_financial_catalog
from finance_analysis.application.model_types import load_model_types
from finance_analysis.domain.covenant import composed_ratio
from finance_analysis.domain.execution_contract import slots_for
from finance_analysis.domain.semantic_input import resolve_metric_plan

BALANCE = "balance"
CASH = "cash"
STATEMENT = "statement"


def _period(axis: str, index: int, start: date, end: date, *, grain: str = "quarter", marker: str = "plan") -> dict:
    return {
        "axis_id": axis,
        "period_id": f"{axis}-{index}",
        "period_index": index,
        "grain": grain,
        "timeline_id": axis,
        "period_start": start,
        "period_end": end,
        "marker_class": marker,
    }


def _bind(concept: str, row: str, **extra) -> dict:
    item = {
        "effective_concept": concept,
        "concept": concept,
        "row_key": row,
        "binding_key": row,
        "is_primary": True,
        "status": "bound",
        "source": "inferred",
        "unit": "money",
        "evidence": {"scenario": "base", "period_basis": "period", "period_basis_source": "header"},
    }
    item.update(extra)
    return item


def _fact(row: str, axis: str, index: int, value: str, **extra) -> dict:
    item = {
        "row_key": row,
        "axis_id": axis,
        "period_id": f"{axis}-{index}",
        "normalized_value": value,
        "cell_id": f"{row}!{axis}-{index}",
    }
    item.update(extra)
    return item


def _quarters(axis: str, year: int, marker: str) -> list[dict]:
    bounds = (
        (1, date(year, 1, 1), date(year, 3, 31)),
        (2, date(year, 4, 1), date(year, 6, 30)),
        (3, date(year, 7, 1), date(year, 9, 30)),
        (4, date(year, 10, 1), date(year, 12, 31)),
    )
    return [_period(axis, index, start, end, marker=marker) for index, start, end in bounds]


def _window():
    """Остатки на оси баланса, история на отчёте, прогноз себестоимости на другой оси."""

    opening = _period(BALANCE, 0, date(2023, 10, 1), date(2023, 12, 31), marker="actual")
    history = _period(STATEMENT, 0, date(2023, 10, 1), date(2023, 12, 31), marker="actual")
    periods = [opening, history, *_quarters(BALANCE, 2024, "plan"), *_quarters(CASH, 2024, "plan")]
    bindings = [
        _bind("inventory", "stock"),
        _bind("cogs", "history-cost"),
        _bind("cogs", "forecast-cost", is_primary=False),
    ]
    facts = [
        _fact("stock", BALANCE, 0, "30"),
        _fact("stock", BALANCE, 4, "50"),
        _fact("history-cost", STATEMENT, 0, "5"),
    ]
    return periods, bindings, facts


def _forecast_facts(value: str, *, skip: int | None = None, **extra) -> list[dict]:
    return [
        _fact("forecast-cost", CASH, index, value, **extra)
        for index in range(1, 5)
        if index != skip
    ]


def _run(bindings, facts, periods, metric="inventory_turnover", flow="cogs", stock="inventory", collect=None):
    models = load_model_types()
    definition = _composed_definitions(
        models, load_financial_catalog(), outflows=frozenset({"cogs"}),
    )[metric]
    plan = resolve_metric_plan(metric, bindings, models.metric_expressions, definition=definition)
    result = composed_ratio(
        metric,
        models.composed[metric],
        facts=facts,
        bindings=bindings,
        periods=periods,
        aggregations={flow: "sum", stock: "last"},
        plan=plan,
        definition=definition,
        slots=slots_for(definition, plan),
        collect=[] if collect is None else collect,
    )
    row = next(item for item in result["rows"] if (item["axis_id"], item["period_id"]) == (BALANCE, "balance-4"))
    return plan, row


@pytest.mark.parametrize("metric,stock", [("inventory_turnover", "inventory"), ("payables_turnover", "trade_payables")])
@pytest.mark.parametrize("amount", ["10", "-10"])
def test_forecast_window_uses_the_cogs_series_that_covers_it(metric, stock, amount):
    periods, bindings, facts = _window()
    if stock != "inventory":
        bindings[0] = _bind(stock, "stock")
    facts.extend(_forecast_facts(amount))
    primaries = {row["row_key"]: row["is_primary"] for row in bindings}
    plan, row = _run(bindings, facts, periods, metric=metric, stock=stock)

    assert plan is not None and plan.status == "resolved"
    assert {row["row_key"]: row["is_primary"] for row in bindings} == primaries
    assert row["status"] == "computed"
    assert row["value"] == Decimal("1.0000000000")
    assert row["components"]["numerator"] == [f"forecast-cost!cash-{index}" for index in range(1, 5)]
    assert "history-cost!statement-0" not in row["components"]["numerator"]


def test_missing_quarter_does_not_sum_the_rest():
    periods, bindings, facts = _window()
    facts.extend(_forecast_facts("10", skip=2))
    _plan, row = _run(bindings, facts, periods)

    assert row["value"] is None
    assert (row["status"], row["reason"]) == ("missing_input", "no_binding")


@pytest.mark.parametrize(("field", "value"), [("scenario", "upside"), ("perimeter", "other")])
def test_other_scope_does_not_fill_the_window(field, value):
    periods, bindings, facts = _window()
    bindings[2]["evidence"] = {**bindings[2]["evidence"], field: value}
    facts.extend(_forecast_facts("10"))
    _plan, row = _run(bindings, facts, periods)

    assert row["value"] is None
    assert (row["status"], row["reason"]) == ("missing_input", "no_binding")


@pytest.mark.parametrize(
    ("mode", "reason"),
    [("currency", "unit_mismatch"), ("scale", "scale_unconfirmed")],
)
def test_incomparable_cogs_is_skipped(mode, reason):
    periods, bindings, facts = _window()
    bindings[0]["currency"] = "RUB"
    if mode == "currency":
        facts.extend(_forecast_facts("10", currency="USD"))
        bindings[2]["currency"] = "USD"
    else:
        facts.extend(
            _forecast_facts("15", value_dec="10", scale_factor=1000),
        )
    _plan, row = _run(bindings, facts, periods)

    assert row["value"] is None
    assert row["status"] == "not_computed"
    assert row["reason"] == reason
    assert not row.get("components")


def test_pinned_series_without_coverage_stays_empty():
    periods, bindings, facts = _window()
    bindings[1]["source"] = "confirmed"
    facts.extend(_forecast_facts("10"))
    _plan, row = _run(bindings, facts, periods)

    assert bindings[1]["is_primary"] is True
    assert bindings[2]["is_primary"] is False
    assert row["value"] is None
    assert (row["status"], row["reason"]) == ("missing_input", "no_binding")


def test_annual_total_and_quarters_are_one_sum():
    periods, bindings, facts = _window()
    periods.append(
        _period("pnl", 2024, date(2024, 1, 1), date(2024, 12, 31), grain="year", marker="plan"),
    )
    bindings.append(_bind("cogs", "annual-cost", is_primary=False))
    bindings.append(_bind("cogs", "copy-cost", is_primary=False))
    facts.extend(_forecast_facts("10"))
    facts.append(_fact("annual-cost", "pnl", 2024, "40"))
    facts.extend(_fact("copy-cost", CASH, index, "10") for index in range(1, 5))
    _plan, row = _run(bindings, facts, periods)

    assert row["value"] == Decimal("1.0000000000")
    numerator = row["components"]["numerator"]
    assert len(numerator) == 4
    assert "annual-cost!pnl-2024" not in numerator
    assert len({cell.split("!", 1)[0] for cell in numerator}) == 1


def test_disagreeing_cogs_series_is_not_a_number():
    periods, bindings, facts = _window()
    bindings.append(_bind("cogs", "other-cost", is_primary=False))
    facts.extend(_forecast_facts("10"))
    facts.extend(_fact("other-cost", CASH, index, "11") for index in range(1, 5))
    _plan, row = _run(bindings, facts, periods)

    assert row["value"] is None
    assert row["status"] == "not_computed"
    assert row["reason"] == "incomparable_inputs"
    assert row.get("message")


def test_ltm_alternative_is_the_window_end_not_the_sum_of_snapshots():
    periods, bindings, facts = _window()
    bindings[2]["evidence"] = {**bindings[2]["evidence"], "period_basis": "ltm", "period_basis_source": "header"}
    facts.extend(_fact("forecast-cost", CASH, index, value) for index, value in enumerate(("100", "110", "120", "130"), start=1))
    _plan, row = _run(bindings, facts, periods)

    assert row["status"] == "computed"
    assert row["value"] == Decimal("3.2500000000")
    assert row["components"]["numerator"] == ["forecast-cost!cash-4"]


def test_period_alternative_is_not_taken_as_one_quarter_of_ltm():
    periods, bindings, facts = _window()
    bindings[1]["evidence"] = {**bindings[1]["evidence"], "period_basis": "ltm", "period_basis_source": "header"}
    facts.extend(_fact("forecast-cost", CASH, index, value) for index, value in enumerate(("10", "20", "30", "40"), start=1))
    _plan, row = _run(bindings, facts, periods)

    assert row["status"] == "computed"
    assert row["value"] == Decimal("2.5000000000")
    assert row["components"]["numerator"] == [f"forecast-cost!cash-{index}" for index in range(1, 5)]


def test_confirmed_scales_of_the_selected_pair_are_normalized():
    periods, bindings, facts = _window()
    facts = [item for item in facts if item["row_key"] != "stock"]
    facts.append(_fact("stock", BALANCE, 0, "300", value_dec="30", scale_factor=10))
    facts.append(_fact("stock", BALANCE, 4, "500", value_dec="50", scale_factor=10))
    facts.extend(_forecast_facts("10000", value_dec="10", scale_factor=1000))
    _plan, row = _run(bindings, facts, periods)

    assert row["status"] == "computed"
    assert row["reason"] is None
    assert row["value"] == Decimal("100.0000000000")


def test_unconfirmed_primary_scale_does_not_hide_a_comparable_forecast():
    periods, bindings, facts = _window()
    facts = [item for item in facts if item["row_key"] != "history-cost"]
    facts.append(_fact("history-cost", STATEMENT, 0, "15", value_dec="10", scale_factor=1000))
    facts.extend(_forecast_facts("10"))
    _plan, row = _run(bindings, facts, periods)

    assert row["status"] == "computed"
    assert row["value"] == Decimal("1.0000000000")
    assert row["components"]["numerator"] == [f"forecast-cost!cash-{index}" for index in range(1, 5)]


def test_annual_series_covers_the_window_when_its_dates_match():
    periods, bindings, facts = _window()
    periods.append(_period("pnl", 2024, date(2024, 1, 1), date(2024, 12, 31), grain="year", marker="plan"))
    bindings.append(_bind("cogs", "annual-cost", is_primary=False))
    facts.append(_fact("annual-cost", "pnl", 2024, "40"))
    _plan, row = _run(bindings, facts, periods)

    assert row["status"] == "computed"
    assert row["value"] == Decimal("1.0000000000")
    assert row["components"]["numerator"] == ["annual-cost!pnl-2024"]


def test_annual_series_with_shifted_dates_is_not_a_number():
    periods, bindings, facts = _window()
    periods.append(_period("pnl", 2024, date(2024, 2, 1), date(2024, 12, 31), grain="year", marker="plan"))
    bindings.append(_bind("cogs", "annual-cost", is_primary=False))
    facts.append(_fact("annual-cost", "pnl", 2024, "40"))
    _plan, row = _run(bindings, facts, periods)

    assert row["value"] is None
    assert row["status"] == "not_computed"
    assert row.get("message")


def test_annual_total_that_differs_from_the_quarters_is_not_a_number():
    periods, bindings, facts = _window()
    periods.append(_period("pnl", 2024, date(2024, 1, 1), date(2024, 12, 31), grain="year", marker="plan"))
    bindings.append(_bind("cogs", "annual-cost", is_primary=False))
    facts.extend(_forecast_facts("10"))
    facts.append(_fact("annual-cost", "pnl", 2024, "41"))
    _plan, row = _run(bindings, facts, periods)

    assert row["value"] is None
    assert row["status"] == "not_computed"
    assert row["reason"] == "incomparable_inputs"


def test_short_period_does_not_stand_in_for_the_quarter():
    periods, bindings, facts = _window()
    periods = [period for period in periods if period["axis_id"] != CASH]
    for period in periods:
        if period["axis_id"] == BALANCE and period["period_index"]:
            period["timeline_id"] = "shared"
    spans = (
        (1, date(2024, 1, 1), date(2024, 3, 31)),
        (2, date(2024, 5, 1), date(2024, 6, 30)),
        (3, date(2024, 7, 1), date(2024, 9, 30)),
        (4, date(2024, 10, 1), date(2024, 12, 31)),
    )
    for index, start, end in spans:
        periods.append(_period(CASH, index, start, end, marker="plan") | {"timeline_id": "shared"})
        facts.append(_fact("forecast-cost", CASH, index, "10"))
    _plan, row = _run(bindings, facts, periods)

    assert row["value"] is None


def test_normalized_stock_is_what_the_evidence_records():
    periods, bindings, facts = _window()
    facts = [item for item in facts if item["row_key"] != "stock"]
    facts.append(_fact("stock", BALANCE, 0, "300", value_dec="30", scale_factor=10))
    facts.append(_fact("stock", BALANCE, 4, "500", value_dec="50", scale_factor=10))
    facts.extend(_forecast_facts("10000", value_dec="10", scale_factor=1000))
    trace = []
    _plan, row = _run(bindings, facts, periods, collect=trace)

    assert row["value"] == Decimal("100.0000000000")
    uses = [item for item in trace[0].fact_uses if item.operand == "denominator"]
    assert {item.effective_value for item in uses} == {Decimal(300), Decimal(500)}
    assert all(item.sheet is False for item in uses)


def test_scale_outside_the_window_does_not_reject_it():
    periods, bindings, facts = _window()
    periods.append(_period(CASH, 5, date(2025, 1, 1), date(2025, 3, 31), marker="plan"))
    facts.extend(_forecast_facts("10"))
    facts.append(_fact("forecast-cost", CASH, 5, "15", value_dec="10", scale_factor=1000))
    _plan, row = _run(bindings, facts, periods)

    assert row["status"] == "computed"
    assert row["value"] == Decimal("1.0000000000")


def test_ltm_alternative_does_not_need_empty_quarters():
    opening = _period(BALANCE, 0, date(2023, 10, 1), date(2023, 12, 31), marker="actual")
    closing = _period(BALANCE, 4, date(2024, 10, 1), date(2024, 12, 31), marker="plan")
    flow = _period(CASH, 4, date(2024, 10, 1), date(2024, 12, 31), marker="plan")
    periods = [opening, closing, flow]
    bindings = [
        _bind("inventory", "stock"),
        _bind("cogs", "history-cost"),
        _bind("cogs", "forecast-cost", is_primary=False),
    ]
    bindings[2]["evidence"] = {**bindings[2]["evidence"], "period_basis": "ltm", "period_basis_source": "header"}
    facts = [
        _fact("stock", BALANCE, 0, "30"),
        _fact("stock", BALANCE, 4, "50"),
        _fact("forecast-cost", CASH, 4, "40"),
    ]
    _plan, row = _run(bindings, facts, periods)

    assert row["status"] == "computed"
    assert row["value"] == Decimal("1.0000000000")
    assert row["components"]["numerator"] == ["forecast-cost!cash-4"]


def test_revenue_turnover_keeps_its_primary_series():
    periods, bindings, facts = _window()
    bindings[0] = _bind("receivables", "stock")
    bindings[1] = _bind("revenue", "history-cost")
    bindings[2] = _bind("revenue", "forecast-cost", is_primary=False)
    facts.extend(_fact("forecast-cost", CASH, index, "10") for index in range(1, 5))
    _plan, row = _run(
        bindings, facts, periods, metric="receivables_turnover", flow="revenue", stock="receivables",
    )

    assert row["value"] is None
    assert (row["status"], row["reason"]) == ("missing_input", "no_binding")
