"""Себестоимость прогнозного окна оборачиваемости.

Исторический основной ряд не покрывает окно. Сопоставимый ряд на другой оси
входит в числитель целиком. Подписи конкретной книги сюда не входят.
"""

from datetime import date
from decimal import Decimal

import pytest

from finance_analysis.application.analyses.definitions import composed_definitions
from finance_analysis.application.financial_catalog import load_financial_catalog
from finance_analysis.application.model_types import load_model_types
from finance_analysis.domain.calculation import (
    ratio_cells,
    resolve_metric_plan,
)
from finance_analysis.domain.calculation.composed_ratio import composed_ratio
from finance_analysis.domain.calculation.plan.execution_contract import slots_for

BALANCE = "balance"
CASH = "cash"
STATEMENT = "statement"


def _period(
    axis: str,
    index: int,
    start: date,
    end: date,
    *,
    grain: str = "quarter",
    marker: str = "plan",
) -> dict:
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
        "evidence": {
            "scenario": "base",
            "period_basis": "period",
            "period_basis_source": "header",
        },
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
    return [
        _period(axis, index, start, end, marker=marker) for index, start, end in bounds
    ]


def _window():
    """Остатки на оси баланса, история на отчёте, прогноз себестоимости на другой оси."""

    opening = _period(
        BALANCE, 0, date(2023, 10, 1), date(2023, 12, 31), marker="actual"
    )
    history = _period(
        STATEMENT, 0, date(2023, 10, 1), date(2023, 12, 31), marker="actual"
    )
    periods = [
        opening,
        history,
        *_quarters(BALANCE, 2024, "plan"),
        *_quarters(CASH, 2024, "plan"),
    ]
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


def _run(
    bindings,
    facts,
    periods,
    metric="inventory_turnover",
    flow="cogs",
    stock="inventory",
    collect=None,
    period_id="balance-4",
):
    models = load_model_types()
    definition = composed_definitions(
        models,
        load_financial_catalog(),
        outflows=frozenset({"cogs"}),
    )[metric]
    plan = resolve_metric_plan(
        metric, bindings, models.metric_expressions, definition=definition
    )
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
    if period_id is None:
        return plan, result
    row = next(item for item in result["rows"] if item["period_id"] == period_id)
    return plan, row


@pytest.mark.parametrize(
    "metric,stock",
    [("inventory_turnover", "inventory"), ("payables_turnover", "trade_payables")],
)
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
    assert row["components"]["numerator"] == [
        f"forecast-cost!cash-{index}" for index in range(1, 5)
    ]
    assert "history-cost!statement-0" not in row["components"]["numerator"]


def test_missing_quarter_does_not_sum_the_rest():
    periods, bindings, facts = _window()
    facts.extend(_forecast_facts("10", skip=2))
    _plan, row = _run(bindings, facts, periods)

    assert row["value"] is None
    assert (row["status"], row["reason"]) == ("missing_input", "no_binding")


@pytest.mark.parametrize(
    ("field", "value"), [("scenario", "upside"), ("perimeter", "other")]
)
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
        _period(
            "pnl",
            2024,
            date(2024, 1, 1),
            date(2024, 12, 31),
            grain="year",
            marker="plan",
        ),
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
    bindings[2]["evidence"] = {
        **bindings[2]["evidence"],
        "period_basis": "ltm",
        "period_basis_source": "header",
    }
    facts.extend(
        _fact("forecast-cost", CASH, index, value)
        for index, value in enumerate(("100", "110", "120", "130"), start=1)
    )
    _plan, row = _run(bindings, facts, periods)

    assert row["status"] == "computed"
    assert row["value"] == Decimal("3.2500000000")
    assert row["components"]["numerator"] == ["forecast-cost!cash-4"]


def test_period_alternative_is_not_taken_as_one_quarter_of_ltm():
    periods, bindings, facts = _window()
    bindings[1]["evidence"] = {
        **bindings[1]["evidence"],
        "period_basis": "ltm",
        "period_basis_source": "header",
    }
    facts.extend(
        _fact("forecast-cost", CASH, index, value)
        for index, value in enumerate(("10", "20", "30", "40"), start=1)
    )
    _plan, row = _run(bindings, facts, periods)

    assert row["status"] == "computed"
    assert row["value"] == Decimal("2.5000000000")
    assert row["components"]["numerator"] == [
        f"forecast-cost!cash-{index}" for index in range(1, 5)
    ]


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
    facts.append(
        _fact("history-cost", STATEMENT, 0, "15", value_dec="10", scale_factor=1000)
    )
    facts.extend(_forecast_facts("10"))
    _plan, row = _run(bindings, facts, periods)

    assert row["status"] == "computed"
    assert row["value"] == Decimal("1.0000000000")
    assert row["components"]["numerator"] == [
        f"forecast-cost!cash-{index}" for index in range(1, 5)
    ]


def test_annual_series_covers_the_window_when_its_dates_match():
    periods, bindings, facts = _window()
    periods.append(
        _period(
            "pnl",
            2024,
            date(2024, 1, 1),
            date(2024, 12, 31),
            grain="year",
            marker="plan",
        )
    )
    bindings.append(_bind("cogs", "annual-cost", is_primary=False))
    facts.append(_fact("annual-cost", "pnl", 2024, "40"))
    _plan, row = _run(bindings, facts, periods)

    assert row["status"] == "computed"
    assert row["value"] == Decimal("1.0000000000")
    assert row["components"]["numerator"] == ["annual-cost!pnl-2024"]


def test_annual_series_with_shifted_dates_is_not_a_number():
    periods, bindings, facts = _window()
    periods.append(
        _period(
            "pnl",
            2024,
            date(2024, 2, 1),
            date(2024, 12, 31),
            grain="year",
            marker="plan",
        )
    )
    bindings.append(_bind("cogs", "annual-cost", is_primary=False))
    facts.append(_fact("annual-cost", "pnl", 2024, "40"))
    _plan, row = _run(bindings, facts, periods)

    assert row["value"] is None
    assert row["status"] == "not_computed"
    assert row.get("message")


def test_annual_total_that_differs_from_the_quarters_is_not_a_number():
    periods, bindings, facts = _window()
    periods.append(
        _period(
            "pnl",
            2024,
            date(2024, 1, 1),
            date(2024, 12, 31),
            grain="year",
            marker="plan",
        )
    )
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
        periods.append(
            _period(CASH, index, start, end, marker="plan") | {"timeline_id": "shared"}
        )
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
    facts.append(
        _fact("forecast-cost", CASH, 5, "15", value_dec="10", scale_factor=1000)
    )
    _plan, row = _run(bindings, facts, periods)

    assert row["status"] == "computed"
    assert row["value"] == Decimal("1.0000000000")


def test_ltm_alternative_does_not_need_empty_quarters():
    opening = _period(
        BALANCE, 0, date(2023, 10, 1), date(2023, 12, 31), marker="actual"
    )
    closing = _period(BALANCE, 4, date(2024, 10, 1), date(2024, 12, 31), marker="plan")
    flow = _period(CASH, 4, date(2024, 10, 1), date(2024, 12, 31), marker="plan")
    periods = [opening, closing, flow]
    bindings = [
        _bind("inventory", "stock"),
        _bind("cogs", "history-cost"),
        _bind("cogs", "forecast-cost", is_primary=False),
    ]
    bindings[2]["evidence"] = {
        **bindings[2]["evidence"],
        "period_basis": "ltm",
        "period_basis_source": "header",
    }
    facts = [
        _fact("stock", BALANCE, 0, "30"),
        _fact("stock", BALANCE, 4, "50"),
        _fact("forecast-cost", CASH, 4, "40"),
    ]
    _plan, row = _run(bindings, facts, periods)

    assert row["status"] == "computed"
    assert row["value"] == Decimal("1.0000000000")
    assert row["components"]["numerator"] == ["forecast-cost!cash-4"]


def _share(periods: list[dict], timeline: str) -> list[dict]:
    return [period | {"timeline_id": timeline} for period in periods]


@pytest.mark.parametrize("source", ["inferred", "confirmed"])
@pytest.mark.parametrize("holder", ["derived", "confirmed"])
def test_primary_short_period_does_not_stand_in_for_the_quarter(source, holder):
    """Выровненный ключ основного ряда не подменяет даты квартала.

    ``confirmed`` — факт на канонической оси, окно на выведенной.
    ``derived`` — наоборот. У обеих осей одна шкала.
    """

    fact_axis = "scale" if holder == "confirmed" else "view"
    window_axis = "view" if holder == "confirmed" else "scale"
    opening = _period(
        window_axis, 0, date(2023, 10, 1), date(2023, 12, 31), marker="actual"
    )
    window = _quarters(window_axis, 2024, "plan")
    facts_axis = _quarters(fact_axis, 2024, "plan")
    facts_axis[1] = _period(
        fact_axis, 2, date(2024, 5, 1), date(2024, 6, 30), marker="plan"
    )
    periods = _share([opening, *window, *facts_axis], "scale")
    bindings = [_bind("inventory", "stock"), _bind("cogs", "cost", source=source)]
    facts = [
        _fact("stock", window_axis, 0, "30"),
        _fact("stock", window_axis, 4, "50"),
        *[_fact("cost", fact_axis, index, "10") for index in range(1, 5)],
    ]
    _plan, row = _run(bindings, facts, periods, period_id=f"{window_axis}-4")

    assert row["value"] is None
    assert row["status"] == "not_computed"


@pytest.mark.parametrize("source", ["inferred", "confirmed"])
def test_primary_grain_does_not_stand_in_for_the_quarter(source):
    periods = _share(
        [
            _period(BALANCE, 0, date(2023, 10, 1), date(2023, 12, 31), marker="actual"),
            *_quarters(BALANCE, 2024, "plan"),
            *_quarters(CASH, 2024, "plan"),
        ],
        "scale",
    )
    for period in periods:
        if period["axis_id"] == CASH and period["period_index"] == 2:
            period["grain"] = "month"
    bindings = [_bind("inventory", "stock"), _bind("cogs", "cost", source=source)]
    facts = [
        _fact("stock", BALANCE, 0, "30"),
        _fact("stock", BALANCE, 4, "50"),
        *[_fact("cost", CASH, index, "10") for index in range(1, 5)],
    ]
    _plan, row = _run(bindings, facts, periods)

    assert row["value"] is None
    assert row["status"] == "not_computed"


def test_ytd_predecessor_currency_is_checked():
    periods = [
        *_quarters(BALANCE, 2024, "plan"),
        _period(BALANCE, 5, date(2025, 1, 1), date(2025, 3, 31), marker="plan"),
    ]
    periods[0] = periods[0] | {"marker_class": "actual"}
    bindings = [_bind("inventory", "stock"), _bind("cogs", "cost")]
    bindings[1]["evidence"] = {**bindings[1]["evidence"], "period_basis": "ytd"}
    amounts = {1: "10", 2: "20", 3: "30", 4: "40", 5: "10"}
    facts = [
        _fact("stock", BALANCE, 1, "30", currency="RUB"),
        _fact("stock", BALANCE, 5, "50", currency="RUB"),
    ]
    for index, amount in amounts.items():
        facts.append(
            _fact(
                "cost", BALANCE, index, amount, currency="USD" if index == 1 else "RUB"
            )
        )
    _plan, row = _run(bindings, facts, periods, period_id="balance-5")

    assert row["value"] is None
    assert row["status"] == "not_computed"
    assert row["reason"] == "unit_mismatch"


def test_ytd_predecessor_scale_is_checked():
    periods = [
        *_quarters(BALANCE, 2024, "plan"),
        _period(BALANCE, 5, date(2025, 1, 1), date(2025, 3, 31), marker="plan"),
    ]
    bindings = [_bind("inventory", "stock"), _bind("cogs", "cost")]
    bindings[1]["evidence"] = {**bindings[1]["evidence"], "period_basis": "ytd"}
    facts = [
        _fact("stock", BALANCE, 1, "30", currency="RUB"),
        _fact("stock", BALANCE, 5, "50", currency="RUB"),
        _fact(
            "cost", BALANCE, 1, "15", currency="RUB", value_dec="10", scale_factor=1000
        ),
    ]
    for index, amount in {2: "20", 3: "30", 4: "40", 5: "10"}.items():
        facts.append(_fact("cost", BALANCE, index, amount, currency="RUB"))
    _plan, row = _run(bindings, facts, periods, period_id="balance-5")

    assert row["value"] is None
    assert row["status"] == "not_computed"
    assert row["reason"] == "scale_unconfirmed"


def test_the_same_mix_of_currencies_is_not_comparable():
    periods, bindings, facts = _window()
    facts.extend(_forecast_facts("10"))
    for fact in facts:
        if fact["row_key"] == "forecast-cost":
            fact["currency"] = (
                "RUB" if fact["period_id"] in {"cash-1", "cash-2"} else "USD"
            )
        if fact["row_key"] == "stock":
            fact["currency"] = "RUB" if fact["period_id"] == "balance-0" else "USD"
    _plan, row = _run(bindings, facts, periods)

    assert row["value"] is None
    assert row["reason"] == "unit_mismatch"


def test_primary_year_that_differs_from_its_quarters_is_not_a_number():
    periods, bindings, facts = _window()
    periods.append(
        _period(
            "pnl",
            2024,
            date(2024, 1, 1),
            date(2024, 12, 31),
            grain="year",
            marker="plan",
        )
    )
    bindings.append(_bind("cogs", "annual-cost", is_primary=False))
    facts.extend(_fact("history-cost", BALANCE, index, "10") for index in range(1, 5))
    facts.append(_fact("annual-cost", "pnl", 2024, "41"))
    _plan, row = _run(bindings, facts, periods)

    assert row["value"] is None
    assert row["status"] == "not_computed"
    assert row["reason"] == "incomparable_inputs"


def test_closing_quarter_does_not_hide_an_ltm_series():
    opening = _period(
        BALANCE, 0, date(2023, 10, 1), date(2023, 12, 31), marker="actual"
    )
    closing = _period(BALANCE, 4, date(2024, 10, 1), date(2024, 12, 31), marker="plan")
    flow = _period(CASH, 4, date(2024, 10, 1), date(2024, 12, 31), marker="plan")
    bindings = [
        _bind("inventory", "stock"),
        _bind("cogs", "history-cost"),
        _bind("cogs", "forecast-cost", is_primary=False),
    ]
    bindings[2]["evidence"] = {**bindings[2]["evidence"], "period_basis": "ltm"}
    facts = [
        _fact("stock", BALANCE, 0, "30"),
        _fact("stock", BALANCE, 4, "50"),
        _fact("history-cost", BALANCE, 4, "99"),
        _fact("forecast-cost", CASH, 4, "40"),
    ]
    _plan, row = _run(bindings, facts, [opening, closing, flow])

    assert row["status"] == "computed"
    assert row["reason"] is None
    assert row["value"] == Decimal("1.0000000000")
    assert row["components"]["numerator"] == ["forecast-cost!cash-4"]


def test_primary_currency_does_not_displace_a_matching_series():
    periods, bindings, facts = _window()
    facts.extend(
        _fact("history-cost", BALANCE, index, "10", currency="USD")
        for index in range(1, 5)
    )
    facts.extend(_forecast_facts("10", currency="RUB"))
    for fact in facts:
        if fact["row_key"] == "stock":
            fact["currency"] = "RUB"
    _plan, row = _run(bindings, facts, periods)

    assert row["status"] == "computed"
    assert row["reason"] is None
    assert row["value"] == Decimal("1.0000000000")
    assert row["components"]["numerator"] == [
        f"forecast-cost!cash-{index}" for index in range(1, 5)
    ]


def test_stock_scale_outside_the_window_does_not_reject_it():
    periods, bindings, facts = _window()
    periods.append(
        _period(BALANCE, 5, date(2025, 1, 1), date(2025, 3, 31), marker="plan")
    )
    facts.extend(_forecast_facts("10"))
    facts.append(_fact("stock", BALANCE, 5, "15", value_dec="10", scale_factor=1000))
    _plan, row = _run(bindings, facts, periods)

    assert row["status"] == "computed"
    assert row["value"] == Decimal("1.0000000000")


def test_the_next_window_does_not_cite_the_previous_alternative():
    periods = _share(
        [
            _period(BALANCE, 0, date(2023, 10, 1), date(2023, 12, 31), marker="actual"),
            *_quarters(BALANCE, 2024, "plan"),
            _period(BALANCE, 5, date(2025, 1, 1), date(2025, 3, 31), marker="plan"),
            *_quarters(CASH, 2024, "plan"),
        ],
        "shared",
    )
    bindings = [
        _bind("inventory", "stock"),
        _bind("cogs", "history-cost"),
        _bind("cogs", "forecast-cost", is_primary=False),
    ]
    facts = [
        _fact("stock", BALANCE, 0, "30"),
        _fact("stock", BALANCE, 1, "30"),
        _fact("stock", BALANCE, 4, "50"),
        _fact("stock", BALANCE, 5, "50"),
        *[_fact("history-cost", BALANCE, index, "10") for index in (2, 3, 4, 5)],
        *[_fact("forecast-cost", CASH, index, "10") for index in range(1, 5)],
    ]
    _plan, result = _run(bindings, facts, periods, period_id=None)
    first = next(item for item in result["rows"] if item["period_id"] == "balance-4")
    second = next(item for item in result["rows"] if item["period_id"] == "balance-5")

    assert first["components"]["numerator"] == [
        f"forecast-cost!cash-{index}" for index in range(1, 5)
    ]
    assert second["status"] == "computed"
    assert second["components"]["numerator"] == [
        f"history-cost!balance-{index}" for index in (2, 3, 4, 5)
    ]


def test_a_repeated_physical_quarter_is_counted_once():
    """Два столбца одного квартала на одной оси не входят в числитель дважды."""

    periods, bindings, facts = _window()
    duplicate = _period(CASH, 1, date(2024, 1, 1), date(2024, 3, 31), marker="plan")
    duplicate["period_id"] = "cash-1b"
    periods.append(duplicate)
    facts.extend(_forecast_facts("10"))
    facts.append(
        _fact(
            "forecast-cost",
            CASH,
            1,
            "10",
            period_id="cash-1b",
            cell_id="forecast-cost!cash-1b",
        )
    )
    _plan, row = _run(bindings, facts, periods)

    assert row["status"] == "computed"
    assert row["value"] == Decimal("1.0000000000")
    assert row["components"]["numerator"] == [
        f"forecast-cost!cash-{index}" for index in range(1, 5)
    ]
    assert "forecast-cost!cash-1b" not in ratio_cells(
        row, facts, bindings, periods, frozenset()
    )


def test_named_scenario_does_not_take_another_scenarios_cogs():
    """Совпадение дат не подставляет себестоимость другого именованного сценария."""

    def tagged(axis, index, start, end, scenario, marker="plan"):
        period = _period(axis, index, start, end, marker=marker)
        period["period_id"] = (
            f"2024Q{index}@{scenario}" if index else f"2023Q4@{scenario}"
        )
        period["period_key_base"] = period["period_id"].split("@", 1)[0]
        period["period_marker"] = scenario
        return period

    optimistic = "оптимистичный"
    pessimistic = "пессимистичный"
    periods = [
        tagged(
            "opt", 0, date(2023, 10, 1), date(2023, 12, 31), optimistic, marker="actual"
        ),
        tagged("opt", 1, date(2024, 1, 1), date(2024, 3, 31), optimistic),
        tagged("opt", 2, date(2024, 4, 1), date(2024, 6, 30), optimistic),
        tagged("opt", 3, date(2024, 7, 1), date(2024, 9, 30), optimistic),
        tagged("opt", 4, date(2024, 10, 1), date(2024, 12, 31), optimistic),
        tagged("pes", 1, date(2024, 1, 1), date(2024, 3, 31), pessimistic),
        tagged("pes", 2, date(2024, 4, 1), date(2024, 6, 30), pessimistic),
        tagged("pes", 3, date(2024, 7, 1), date(2024, 9, 30), pessimistic),
        tagged("pes", 4, date(2024, 10, 1), date(2024, 12, 31), pessimistic),
    ]
    bindings = [_bind("inventory", "stock"), _bind("cogs", "pessimistic-cost")]
    facts = [
        _fact(
            "stock",
            "opt",
            0,
            "30",
            period_id=f"2023Q4@{optimistic}",
            cell_id="stock!opt-0",
        ),
        _fact(
            "stock",
            "opt",
            4,
            "50",
            period_id=f"2024Q4@{optimistic}",
            cell_id="stock!opt-4",
        ),
        *[
            _fact(
                "pessimistic-cost",
                "pes",
                index,
                "10",
                period_id=f"2024Q{index}@{pessimistic}",
                cell_id=f"pessimistic-cost!pes-{index}",
            )
            for index in range(1, 5)
        ],
    ]
    _plan, row = _run(bindings, facts, periods, period_id=f"2024Q4@{optimistic}")

    assert row["value"] is None
    assert (row["status"], row["reason"]) == ("missing_input", "no_binding")


def test_ytd_predecessor_stays_in_the_trace():
    """Предшественник YTD, который меняет итог окна, остаётся в ссылках числителя."""

    periods = [
        *_quarters(BALANCE, 2024, "plan"),
        _period(BALANCE, 5, date(2025, 1, 1), date(2025, 3, 31), marker="plan"),
    ]
    bindings = [_bind("inventory", "stock"), _bind("cogs", "cost")]
    bindings[1]["evidence"] = {**bindings[1]["evidence"], "period_basis": "ytd"}
    facts = [
        _fact("stock", BALANCE, 1, "30"),
        _fact("stock", BALANCE, 5, "50"),
    ]
    for index, amount in {1: "10", 2: "20", 3: "30", 4: "40", 5: "10"}.items():
        facts.append(_fact("cost", BALANCE, index, amount))
    _plan, row = _run(bindings, facts, periods, period_id="balance-5")

    assert row["status"] == "computed"
    assert row["value"] == Decimal("1.0000000000")
    assert "cost!balance-1" in row["components"]["numerator"]
    cited = {
        fact["cell_id"]
        for fact in ratio_cells(row, facts, bindings, periods, frozenset())
    }
    assert "cost!balance-1" in cited


def _q1_representations(second: str, *, duplicate_first: bool):
    """Два id одного квартала на оси себестоимости: 2024Q1 и 2024-03-31."""

    periods, bindings, facts = _window()
    original = next(period for period in periods if period["period_id"] == "cash-1")
    original["period_id"] = "2024Q1"
    duplicate = _period(CASH, 1, date(2024, 1, 1), date(2024, 3, 31), marker="plan")
    duplicate["period_id"] = "2024-03-31"
    periods.append(duplicate)
    quarters = []
    for index in range(1, 5):
        period_id = "2024Q1" if index == 1 else f"cash-{index}"
        quarters.append(
            _fact(
                "forecast-cost",
                CASH,
                index,
                "10",
                period_id=period_id,
                cell_id=f"forecast-cost!{period_id}",
            )
        )
    extra = _fact(
        "forecast-cost",
        CASH,
        1,
        second,
        period_id="2024-03-31",
        cell_id="forecast-cost!2024-03-31",
    )
    facts.extend([extra, *quarters] if duplicate_first else [*quarters, extra])
    return periods, bindings, facts


def test_conflicting_physical_quarter_is_not_a_number():
    """10 и 15 за один квартал одной оси и сценария не складываются в число."""

    periods, bindings, facts = _q1_representations("15", duplicate_first=False)
    _plan, row = _run(bindings, facts, periods)

    assert row["value"] is None
    assert row["status"] == "not_computed"
    assert row["reason"] == "incomparable_inputs"
    assert row.get("message")


def test_equal_physical_duplicate_quote_does_not_depend_on_order():
    """Равные 10 и 10 дают одну и ту же цитату при перестановке входов."""

    cited = []
    for duplicate_first in (False, True):
        periods, bindings, facts = _q1_representations(
            "10", duplicate_first=duplicate_first
        )
        _plan, row = _run(bindings, facts, periods)
        assert row["status"] == "computed"
        assert row["value"] == Decimal("1.0000000000")
        numerator = row["components"]["numerator"]
        q1 = [
            cell
            for cell in numerator
            if cell in {"forecast-cost!2024Q1", "forecast-cost!2024-03-31"}
        ]
        assert q1 == [min(q1)]
        assert len(numerator) == 4
        cited.append(numerator)
    assert cited[0] == cited[1]


def _named_year(scenario: str):
    periods, bindings, facts = _window()
    for period in periods:
        if period["axis_id"] == BALANCE and period["period_index"]:
            period["period_marker"] = "оптимистичный"
    year = _period(
        "pnl", 2024, date(2024, 1, 1), date(2024, 12, 31), grain="year", marker="plan"
    )
    year["period_id"] = f"2024@{scenario}"
    year["period_marker"] = scenario
    periods.append(year)
    bindings.append(_bind("cogs", "annual-cost", is_primary=False))
    facts.append(
        _fact(
            "annual-cost",
            "pnl",
            2024,
            "40",
            period_id=year["period_id"],
            cell_id="annual-cost!2024",
        )
    )
    return periods, bindings, facts


def test_annual_fallback_does_not_take_another_named_scenario():
    """Год @пессимистичный не закрывает окно 2024Q4@оптимистичный."""

    periods, bindings, facts = _named_year("пессимистичный")
    _plan, row = _run(bindings, facts, periods)

    assert row["value"] is None
    assert (row["status"], row["reason"]) == ("missing_input", "no_binding")


def _share_year_timeline(scenario: str):
    """Год COGS и соседний год делят timeline_id и индекс. У соседа COGS нет."""

    periods, bindings, facts = _named_year(scenario)
    year = next(
        period for period in periods if period["period_id"] == f"2024@{scenario}"
    )
    year["timeline_id"] = "shared-year"
    neighbor = _period(
        "alt", 2024, date(2024, 1, 1), date(2024, 12, 31), grain="year", marker="plan"
    )
    neighbor["period_id"] = "2024@оптимистичный"
    neighbor["period_marker"] = "оптимистичный"
    neighbor["timeline_id"] = "shared-year"
    periods.append(neighbor)
    bindings.append(_bind("revenue", "alt-revenue"))
    facts.append(
        _fact(
            "alt-revenue",
            "alt",
            2024,
            "150",
            period_id=neighbor["period_id"],
            cell_id="alt-revenue!year",
        )
    )
    return periods, bindings, facts


def test_shared_timeline_does_not_lend_another_scenarios_cogs():
    """Маркер соседнего года не подтверждает факт другого сценария на том же ключе."""

    periods, bindings, facts = _share_year_timeline("пессимистичный")
    _plan, row = _run(bindings, facts, periods)

    assert row["value"] is None
    assert (row["status"], row["reason"]) == ("missing_input", "no_binding")


def test_shared_timeline_keeps_the_optimistic_annual_cogs():
    """Факт оптимистичного года на той же шкале по-прежнему даёт 1×."""

    periods, bindings, facts = _named_year("оптимистичный")
    year = next(
        period for period in periods if period["period_id"] == "2024@оптимистичный"
    )
    year["timeline_id"] = "shared-year"
    neighbor = _period(
        "alt", 2024, date(2024, 1, 1), date(2024, 12, 31), grain="year", marker="plan"
    )
    neighbor["period_id"] = "2024@оптимистичный-alt"
    neighbor["period_marker"] = "оптимистичный"
    neighbor["timeline_id"] = "shared-year"
    periods.append(neighbor)
    bindings.append(_bind("revenue", "alt-revenue"))
    facts.append(
        _fact(
            "alt-revenue",
            "alt",
            2024,
            "150",
            period_id=neighbor["period_id"],
            cell_id="alt-revenue!year",
        )
    )
    _plan, row = _run(bindings, facts, periods)

    assert row["status"] == "computed"
    assert row["value"] == Decimal("1.0000000000")
    assert row["components"]["numerator"] == ["annual-cost!2024"]


def test_annual_fallback_keeps_the_matching_named_scenario():
    """Год с тем же маркером по-прежнему даёт 1×."""

    periods, bindings, facts = _named_year("оптимистичный")
    _plan, row = _run(bindings, facts, periods)

    assert row["status"] == "computed"
    assert row["value"] == Decimal("1.0000000000")
    assert row["components"]["numerator"] == ["annual-cost!2024"]


def test_equal_annual_duplicate_still_covers_the_window():
    """Два равных годовых факта 40 и 40 закрывают окно так же, как один."""

    cited = []
    for copy_first in (False, True):
        periods, bindings, facts = _named_year("оптимистичный")
        copy = _period(
            "pnl",
            2025,
            date(2024, 1, 1),
            date(2024, 12, 31),
            grain="year",
            marker="plan",
        )
        copy["period_id"] = "2024-12-31@оптимистичный"
        copy["period_marker"] = "оптимистичный"
        extra = _fact(
            "annual-cost",
            "pnl",
            2025,
            "40",
            period_id=copy["period_id"],
            cell_id="annual-cost!copy",
        )
        if copy_first:
            periods.insert(0, copy)
            facts.insert(0, extra)
        else:
            periods.append(copy)
            facts.append(extra)
        _plan, row = _run(bindings, facts, periods)
        assert row["status"] == "computed"
        assert row["value"] == Decimal("1.0000000000")
        assert row["components"]["numerator"] == [
            min("annual-cost!2024", "annual-cost!copy")
        ]
        cited.append(row["components"]["numerator"])
    assert cited[0] == cited[1]


def test_equal_quarter_with_another_index_keeps_its_quote():
    """Равный квартал с другим индексом цитируется одинаково при перестановке календаря."""

    cited = []
    for period_first in (False, True):
        periods, bindings, facts = _window()
        facts.extend(_forecast_facts("10"))
        other = _period(CASH, 9, date(2024, 1, 1), date(2024, 3, 31), marker="plan")
        other["period_id"] = "cash-q1-other"
        facts.append(
            _fact(
                "forecast-cost",
                CASH,
                9,
                "10",
                period_id="cash-q1-other",
                cell_id="forecast-cost!cash-q1-other",
            )
        )
        if period_first:
            periods.insert(0, other)
        else:
            periods.append(other)
        _plan, row = _run(bindings, facts, periods)
        assert row["status"] == "computed"
        assert row["value"] == Decimal("1.0000000000")
        q1 = [
            cell
            for cell in row["components"]["numerator"]
            if cell in {"forecast-cost!cash-1", "forecast-cost!cash-q1-other"}
        ]
        assert q1 == [min("forecast-cost!cash-1", "forecast-cost!cash-q1-other")]
        cited.append(q1)
    assert cited[0] == cited[1]


def test_revenue_turnover_keeps_its_primary_series():
    periods, bindings, facts = _window()
    bindings[0] = _bind("receivables", "stock")
    bindings[1] = _bind("revenue", "history-cost")
    bindings[2] = _bind("revenue", "forecast-cost", is_primary=False)
    facts.extend(_fact("forecast-cost", CASH, index, "10") for index in range(1, 5))
    _plan, row = _run(
        bindings,
        facts,
        periods,
        metric="receivables_turnover",
        flow="revenue",
        stock="receivables",
    )

    assert row["value"] is None
    assert (row["status"], row["reason"]) == ("missing_input", "no_binding")
