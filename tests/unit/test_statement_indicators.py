"""Стандартные строки отчётности и коэффициенты каталога. Подписи одной книги сюда не входят."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from finance_analysis.application.analyses.definitions import composed_definitions
from finance_analysis.application.catalog import load_catalog
from finance_analysis.application.financial_catalog import load_financial_catalog
from finance_analysis.application.model_types import load_model_types
from finance_analysis.application.project import prepare_rows
from finance_analysis.application.semantic_guard import SemanticWriteGuard
from finance_analysis.domain.calculation import resolve_metric_plan
from finance_analysis.domain.calculation.composed_ratio import composed_ratio
from finance_analysis.domain.calculation.plan.execution_contract import slots_for
from finance_analysis.domain.mapping import assign_rows, check_derived
from finance_analysis.domain.periods import classify_period_basis


def _row(key: str, label: str, **extra) -> dict:
    item = {
        "kind": "fact",
        "binding_key": key,
        "row_key": key,
        "label": label,
        "unit": "money",
        "sheet": "Statement",
    }
    item.update(extra)
    return item


def _bind(concept: str, row: str) -> dict:
    return {
        "effective_concept": concept,
        "row_key": row,
        "is_primary": True,
        "status": "bound",
        "source": "inferred",
    }


def _fact(row: str, period: str, value: str) -> dict:
    return {
        "row_key": row,
        "axis_id": "a",
        "period_id": period,
        "normalized_value": value,
        "cell_id": f"{row}!{period}",
    }


def _year() -> dict:
    return {
        "axis_id": "a",
        "period_id": "Y1",
        "period_index": 1,
        "grain": "year",
        "timeline_id": "t",
        "start": date(2024, 1, 1),
        "end": date(2024, 12, 31),
    }


def test_opening_and_closing_balances_stay_off_the_cash_primary():
    got = assign_rows(
        [
            _row("cash", "Денежные средства"),
            _row("open", "Остаток на начало периода"),
            _row("close", "Остаток на конец периода"),
            _row("again", "Opening balance"),
        ],
        [],
        load_catalog(),
    )
    assert got["cash"].concept == "cash"
    assert got["cash"].is_primary is True
    assert got["open"].concept == "opening_balance"
    assert got["open"].status == "bound"
    assert got["open"].is_primary is False
    assert got["again"].concept == "opening_balance"
    assert got["again"].is_primary is False
    assert got["close"].concept == "closing_balance"
    assert got["close"].is_primary is False
    leftover = assign_rows(
        [_row("raw", "Остаток сырья на начало периода")], [], load_catalog()
    )
    assert leftover["raw"].concept is None


def test_derived_guard_rejects_global_primaries_for_local_balances():
    tables = {
        "bindings": [
            {
                "concept": "opening_balance",
                "effective_concept": "opening_balance",
                "is_primary": True,
                "row_key": "a",
            },
            {
                "concept": "opening_balance",
                "effective_concept": "opening_balance",
                "is_primary": True,
                "row_key": "b",
            },
        ]
    }
    keys = frozenset({"a", "b"})
    catalog = frozenset({"opening_balance", "revenue"})
    bare = check_derived(tables, catalog=catalog, row_keys=keys)
    assert bare.code == "concept_already_bound"
    guard = SemanticWriteGuard(None, catalog=catalog)
    assert guard.review_derived(tables, row_keys=keys).code == "concept_already_bound"
    revenue = {
        "bindings": [
            {
                "concept": "revenue",
                "effective_concept": "revenue",
                "is_primary": True,
                "row_key": "a",
            },
            {
                "concept": "revenue",
                "effective_concept": "revenue",
                "is_primary": True,
                "row_key": "b",
            },
        ]
    }
    assert guard.review_derived(revenue, row_keys=keys).code == "concept_already_bound"


def test_standard_statement_lines_bind_without_taking_another_primary():
    got = assign_rows(
        [
            _row("cogs", "Себестоимость реализации товаров, продукции, работ, услуг"),
            _row("wc", "Чистый оборотный капитал"),
            _row("ppe", "Приобретение основных средств"),
            _row("invest", "Доходные вложения в материальные ценности"),
            _row("other", "Прочая выручка"),
        ],
        [],
        load_catalog(),
    )
    assert got["cogs"].concept == "cogs" and got["cogs"].is_primary is True
    assert got["wc"].concept == "working_capital" and got["wc"].is_primary is True
    assert got["ppe"].concept == "ppe_purchases" and got["ppe"].is_primary is False
    assert (
        got["invest"].concept == "income_investments"
        and got["invest"].is_primary is True
    )
    assert got["other"].concept == "other_revenue" and got["other"].is_primary is True


def test_current_ratio_is_missing_without_one_side_and_does_not_invent_zero():
    formula = load_model_types().composed["current_ratio"]
    missing = composed_ratio(
        "current_ratio",
        formula,
        facts=[_fact("assets", "Y1", "200")],
        bindings=[_bind("current_assets_total", "assets")],
        periods=[_year()],
    )
    assert missing["status"] == "missing_input"
    assert missing["rows"] == []
    assert missing["missing_inputs"] == ["current_liabilities_total"]


def test_current_ratio_divides_the_two_stocks():
    formula = load_model_types().composed["current_ratio"]
    got = composed_ratio(
        "current_ratio",
        formula,
        facts=[_fact("assets", "Y1", "200"), _fact("debt", "Y1", "100")],
        bindings=[
            _bind("current_assets_total", "assets"),
            _bind("current_liabilities_total", "debt"),
        ],
        periods=[_year()],
    )
    assert got["rows"][0]["status"] == "computed"
    assert got["rows"][0]["value"] == Decimal("2.0000000000")


def test_current_ratio_does_not_average_two_primaries():
    formula = load_model_types().composed["current_ratio"]
    got = composed_ratio(
        "current_ratio",
        formula,
        facts=[
            _fact("a1", "Y1", "200"),
            _fact("a2", "Y1", "50"),
            _fact("debt", "Y1", "100"),
        ],
        bindings=[
            _bind("current_assets_total", "a1"),
            _bind("current_assets_total", "a2"),
            _bind("current_liabilities_total", "debt"),
        ],
        periods=[_year()],
    )
    assert got["status"] == "needs_input"
    assert got["rows"] == []


def _quarter(index: int, start: date, end: date) -> dict:
    return {
        "axis_id": "a",
        "period_id": f"Q{index}",
        "period_index": index,
        "grain": "quarter",
        "timeline_id": "t",
        "period_start": start,
        "period_end": end,
    }


@pytest.mark.parametrize(
    ("metric", "flow", "stock"),
    [
        ("asset_turnover", "revenue", "total_assets"),
        ("inventory_turnover", "cogs", "inventory"),
        ("receivables_turnover", "revenue", "receivables"),
        ("payables_turnover", "cogs", "trade_payables"),
        ("working_capital_turnover", "revenue", "working_capital"),
    ],
)
def test_turnover_uses_the_opening_and_closing_stock(metric, flow, stock):
    periods = [
        _quarter(0, date(2023, 10, 1), date(2023, 12, 31)),
        _quarter(1, date(2024, 1, 1), date(2024, 3, 31)),
        _quarter(2, date(2024, 4, 1), date(2024, 6, 30)),
        _quarter(3, date(2024, 7, 1), date(2024, 9, 30)),
        _quarter(4, date(2024, 10, 1), date(2024, 12, 31)),
    ]
    facts = [_fact("stock", "Q0", "30")]
    for index, balance in ((1, "100"), (2, "110"), (3, "120"), (4, "50")):
        facts.append(_fact("flow", f"Q{index}", "10"))
        facts.append(_fact("stock", f"Q{index}", balance))
    formula = load_model_types().composed[metric]
    got = composed_ratio(
        metric,
        formula,
        facts=facts,
        bindings=[_bind(flow, "flow"), _bind(stock, "stock")],
        periods=periods,
        aggregations={flow: "sum", stock: "last"},
    )
    by_period = {row["period_id"]: row for row in got["rows"]}
    assert by_period["Q4"]["status"] == "computed"
    assert by_period["Q4"]["value"] == Decimal("1.0000000000")
    assert by_period["Q1"]["status"] == "not_computed"
    missing = composed_ratio(
        metric,
        formula,
        facts=facts[1:],
        bindings=[_bind(flow, "flow"), _bind(stock, "stock")],
        periods=periods,
        aggregations={flow: "sum", stock: "last"},
    )
    assert missing["rows"][-1]["reason"] == "stock_boundaries_absent"
    assert missing["rows"][-1]["value"] is None


def test_turnover_uses_an_annual_flow_once_and_requires_the_prior_year_balance():
    prior = _year() | {
        "period_id": "Y0",
        "period_index": 0,
        "period_start": date(2023, 1, 1),
        "period_end": date(2023, 12, 31),
    }
    current = _year() | {
        "period_start": date(2024, 1, 1),
        "period_end": date(2024, 12, 31),
    }
    formula = load_model_types().composed["asset_turnover"]
    result = composed_ratio(
        "asset_turnover",
        formula,
        facts=[
            _fact("sales", "Y1", "120"),
            _fact("assets", "Y0", "40"),
            _fact("assets", "Y1", "80"),
        ],
        bindings=[_bind("revenue", "sales"), _bind("total_assets", "assets")],
        periods=[prior, current],
    )
    assert result["rows"][-1]["value"] == 2


def test_turnover_does_not_sum_ytd_entries():
    quarters = [
        _quarter(1, date(2024, 1, 1), date(2024, 3, 31)),
        _quarter(2, date(2024, 4, 1), date(2024, 6, 30)),
        _quarter(3, date(2024, 7, 1), date(2024, 9, 30)),
        _quarter(4, date(2024, 10, 1), date(2024, 12, 31)),
    ]
    periods = [
        dict(
            q,
            period_id=f"prior-{q['period_id']}",
            period_index=q["period_index"] - 4,
            period_start=q["period_start"].replace(year=2023),
            period_end=q["period_end"].replace(year=2023),
            period_key_base=f"2023{q['period_id']}",
        )
        for q in quarters
    ] + [dict(q, period_key_base=f"2024{q['period_id']}") for q in quarters]
    facts = [_fact("sales", f"Q{i}", str(10 * i)) for i in range(1, 5)]
    facts += [_fact("sales", "prior-Q3", "30"), _fact("sales", "prior-Q4", "35")]
    facts += [_fact("assets", "prior-Q4", "30"), _fact("assets", "Q4", "50")]
    facts += [_fact("assets", "prior-Q3", "25"), _fact("assets", "Q3", "75")]
    got = composed_ratio(
        "asset_turnover",
        load_model_types().composed["asset_turnover"],
        facts=facts,
        bindings=[
            _bind("revenue", "sales")
            | {"evidence": {"period_basis": "ytd", "period_basis_source": "header"}},
            _bind("total_assets", "assets"),
        ],
        periods=periods,
        aggregations={"revenue": "sum", "total_assets": "last"},
    )
    by_period = {row["period_id"]: row for row in got["rows"]}
    assert by_period["Q3"]["value"] == Decimal("0.7")
    assert by_period["Q4"]["value"] == 1


@pytest.mark.parametrize("last_quarter", ["10", "99"])
def test_quarterly_derivative_proves_the_source_is_ytd_only_if_the_cache_agrees(
    last_quarter,
):
    rows = [
        _row("accumulated", "Выручка", row_num=4),
        _row(
            "quarterly",
            "Выручка",
            row_num=10,
            label_path=["ОПиУ за кв."],
            formula='=IF(R9C[0]="1",R[-6]C[0],R[-6]C[0]-R[-6]C[-1])',
        ),
    ]
    periods = [
        _quarter(1, date(2024, 1, 1), date(2024, 3, 31)),
        _quarter(2, date(2024, 4, 1), date(2024, 6, 30)),
        _quarter(3, date(2024, 7, 1), date(2024, 9, 30)),
    ]
    facts = [
        _fact(key, f"Q{i}", value)
        for key, values in (
            ("accumulated", ("10", "20", "30")),
            ("quarterly", ("10", "10", last_quarter)),
        )
        for i, value in enumerate(values, 1)
    ]
    got = prepare_rows(
        {"dim_row": rows, "dim_period": periods}, [], load_catalog(), facts
    )
    basis = classify_period_basis(got[0], calendar=None, links=None, series=None)
    assert basis == (
        ("ytd", "formula") if last_quarter == "10" else ("period", "default")
    )


@pytest.mark.parametrize(
    ("metric", "num", "den"),
    [
        ("debt_to_equity", "total_debt", "equity_total"),
        ("net_margin", "net_income", "revenue"),
    ],
)
def test_statement_ratio_rejects_a_negative_denominator(metric, num, den):
    got = composed_ratio(
        metric,
        load_model_types().composed[metric],
        facts=[_fact("n", "Y1", "-20"), _fact("d", "Y1", "-100")],
        bindings=[_bind(num, "n"), _bind(den, "d")],
        periods=[_year()],
    )
    assert got["rows"][0]["reason"] == "negative_denominator"
    assert got["rows"][0]["value"] is None


def test_inventory_stock_excludes_turnover_days_in_parallel_block():
    got = assign_rows(
        [
            _row("days", "Запасы", unit=None, label_path=["Оборачиваемость"]),
            _row(
                "stock", "Запасы, в т.ч.,", unit=None, label_path=["Оборотные активы"]
            ),
            _row("english_days", "Inventory stock", unit="days"),
        ],
        [],
        load_catalog(),
    )
    assert got["stock"].concept == "inventory"
    assert got["stock"].is_primary
    assert got["days"].concept is None
    assert got["english_days"].concept is None


def test_only_explicit_net_working_capital_binds():
    got = assign_rows(
        [
            _row("funding", "Оборотный капитал"),
            _row("gross", "Working capital"),
            _row("net", "Чистый оборотный капитал (ЧОК)"),
        ],
        [],
        load_catalog(),
    )
    assert got["funding"].concept is None
    assert got["gross"].concept is None
    assert got["net"].concept == "working_capital"
    assert got["net"].is_primary


def test_new_repayment_parts_do_not_become_the_whole_principal():
    catalog = load_catalog()
    for label in (
        "Погашено новых займов и кредитов",
        "Погашено существующих займов и кредитов",
    ):
        got = assign_rows([_row("part", label)], [], catalog)
        assert not got["part"].is_primary
    got = assign_rows([_row("total", "Погашение кредитов и займов")], [], catalog)
    assert got["total"].concept == "principal"
    assert got["total"].is_primary


def test_local_purchases_preserve_input_and_reference_without_primary():
    got = assign_rows(
        [
            _row("plan", "Приобретение основных средств (со знаком +)", row_num=5),
            _row(
                "report",
                "Приобретение основных средств",
                row_num=10,
                formula="=R[-5]C[0]",
            ),
        ],
        [],
        load_catalog(),
    )
    assert all(
        item.concept == "ppe_purchases" and item.status == "bound"
        for item in got.values()
    )
    assert all(not item.is_primary for item in got.values())
    assert got["report"].evidence["role"] == "reference"


def test_financing_total_replaces_primary_parts():
    got = assign_rows(
        [
            _row("total", "Поступления - всего", line_code="4310"),
            _row("loan", "Получение кредитов и займов", line_code="4311"),
            _row("stock", "Вклады участников", line_code="4312"),
        ],
        [],
        load_catalog(),
    )
    assert all(
        item.concept == "financing_inflows" and item.status == "bound"
        for item in got.values()
    )
    assert [key for key, item in got.items() if item.is_primary] == ["total"]


def _forecast_quarters() -> list[dict]:
    bounds = (
        (1, date(2024, 1, 1), date(2024, 3, 31)),
        (2, date(2024, 4, 1), date(2024, 6, 30)),
        (3, date(2024, 7, 1), date(2024, 9, 30)),
        (4, date(2024, 10, 1), date(2024, 12, 31)),
    )
    return [
        {
            "axis_id": "forecast",
            "period_id": f"F{index}",
            "period_index": index,
            "grain": "quarter",
            "timeline_id": "forecast",
            "period_start": start,
            "period_end": end,
        }
        for index, start, end in bounds
    ]


def _opening_period(**extra) -> dict:
    period = {
        "axis_id": "history",
        "period_id": "H0",
        "period_index": 0,
        "grain": "quarter",
        "timeline_id": "history",
        "period_start": date(2023, 10, 1),
        "period_end": date(2023, 12, 31),
    }
    period.update(extra)
    return period


@pytest.mark.parametrize(
    ("metric", "flow", "stock"),
    [
        ("asset_turnover", "revenue", "total_assets"),
        ("inventory_turnover", "cogs", "inventory"),
        ("receivables_turnover", "revenue", "receivables"),
        ("payables_turnover", "cogs", "trade_payables"),
        ("working_capital_turnover", "revenue", "working_capital"),
    ],
)
def test_first_forecast_turnover_borrows_the_opening_stock(metric, flow, stock):
    """История и прогноз на разных осях: начальный остаток берётся с исторической оси."""

    periods = [_opening_period(), *_forecast_quarters()]
    primary = _bind(stock, "forecast-stock") | {"binding_key": "forecast-stock"}
    historical = _bind(stock, "history-stock") | {
        "binding_key": "history-stock",
        "is_primary": False,
        "evidence": {"scenario": "base"},
    }
    bindings = [
        primary,
        _bind(flow, "forecast-flow")
        | {"binding_key": "forecast-flow", "evidence": {"scenario": "base"}},
        historical,
    ]
    facts = [
        _fact("forecast-flow", f"F{index}", "10") | {"axis_id": "forecast"}
        for index in range(1, 5)
    ]
    facts.append(_fact("forecast-stock", "F4", "50") | {"axis_id": "forecast"})
    facts.append(_fact("history-stock", "H0", "30") | {"axis_id": "history"})
    models = load_model_types()
    definition = composed_definitions(models, load_financial_catalog())[metric]
    plan = resolve_metric_plan(
        metric, bindings, models.metric_expressions, definition=definition
    )
    evidence = []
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
        collect=evidence,
    )
    row = next(
        item
        for item in result["rows"]
        if (item["axis_id"], item["period_id"]) == ("forecast", "F4")
    )
    assert row["status"] == "computed"
    assert row["value"] == Decimal("1.0000000000")
    assert row["components"]["denominator"] == ["history-stock!H0", "forecast-stock!F4"]
    assert row["components"]["numerator"] == [
        f"forecast-flow!F{index}" for index in range(1, 5)
    ]
    (trace,) = evidence
    assert {use.cell_id for use in trace.fact_uses if use.operand == "denominator"} == {
        "history-stock!H0",
        "forecast-stock!F4",
    }


@pytest.mark.parametrize(
    "change",
    [
        "scenario",
        "neighbor",
        "perimeter",
        "company",
        "forecast_version",
        "component",
        "duplicate",
        "duplicate_cell",
        "missing_closing",
        "aliased_date",
        "manual",
    ],
)
def test_rejected_opening_stock_keeps_the_boundary_gap(change):
    periods = [_opening_period(), *_forecast_quarters()]
    if change == "neighbor":
        periods[0] = _opening_period(
            period_end=date(2024, 3, 31), period_start=date(2024, 1, 1)
        )
    if change == "aliased_date":
        periods.append(
            _opening_period(
                axis_id="alias",
                period_id="A0",
                period_start=date(2024, 1, 1),
                period_end=date(2024, 3, 31),
            )
        )
    if change == "missing_closing":
        periods.append(
            _opening_period(
                period_id="H4",
                period_index=4,
                period_start=date(2024, 10, 1),
                period_end=date(2024, 12, 31),
            )
        )
    evidence = {"scenario": "stress"} if change == "scenario" else {"scenario": "base"}
    if change == "perimeter":
        evidence["perimeter"] = "subsidiary"
    if change == "company":
        evidence["company"] = "other"
    if change == "forecast_version":
        evidence["forecast_version"] = "case-2"
    if change == "component":
        evidence["role"] = "component"
        evidence["component_of"] = "forecast-stock"
    historical = _bind("receivables", "history-stock") | {
        "binding_key": "history-stock",
        "is_primary": False,
        "evidence": evidence,
    }
    bindings = [
        _bind("receivables", "forecast-stock")
        | {
            "binding_key": "forecast-stock",
            "source": "confirmed" if change == "manual" else "inferred",
            "evidence": {"scenario": "base"},
        },
        _bind("revenue", "forecast-flow")
        | {"binding_key": "forecast-flow", "evidence": {"scenario": "base"}},
        historical,
    ]
    if change == "duplicate":
        bindings.append(
            _bind("receivables", "history-other")
            | {
                "binding_key": "history-other",
                "is_primary": False,
                "evidence": {"scenario": "base"},
            }
        )
    facts = [
        _fact("forecast-flow", f"F{index}", "10") | {"axis_id": "forecast"}
        for index in range(1, 5)
    ]
    facts += [
        _fact("forecast-stock", "F4", "50") | {"axis_id": "forecast"},
        (
            _fact("history-stock", "A0", "30") | {"axis_id": "alias"}
            if change == "aliased_date"
            else _fact("history-stock", "H0", "30") | {"axis_id": "history"}
        ),
    ]
    if change == "duplicate":
        facts.append(_fact("history-other", "H0", "30") | {"axis_id": "history"})
    if change == "duplicate_cell":
        facts.append(
            _fact("history-stock", "H0", "30")
            | {"axis_id": "history", "cell_id": "other!H0"}
        )
    if change == "missing_closing":
        facts = [fact for fact in facts if fact["row_key"] != "forecast-stock"]
        facts.extend(
            [
                _fact("forecast-stock", "F3", "45") | {"axis_id": "forecast"},
                _fact("history-stock", "H4", "50") | {"axis_id": "history"},
            ]
        )
    formula = load_model_types().composed["receivables_turnover"]
    result = composed_ratio(
        "receivables_turnover",
        formula,
        facts=facts,
        bindings=bindings,
        periods=periods,
        aggregations={"revenue": "sum", "receivables": "last"},
    )
    row = next(
        item
        for item in result["rows"]
        if (item["axis_id"], item["period_id"]) == ("forecast", "F4")
    )
    assert row["value"] is None
    assert row["reason"] == "stock_boundaries_absent"


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("complete", 1),
        ("planned", 1),
        ("actual_marker", 1),
        ("plan_marker", None),
        ("estimate_marker", None),
        ("missing_opening", None),
        ("split", None),
        ("different_scenario", None),
        ("manual", None),
    ],
)
def test_inventory_turnover_uses_a_coherent_earlier_reporting_axis(mode, expected):
    historical = [
        _quarter(0, date(2023, 10, 1), date(2023, 12, 31)),
        _quarter(1, date(2024, 1, 1), date(2024, 3, 31)),
        _quarter(2, date(2024, 4, 1), date(2024, 6, 30)),
        _quarter(3, date(2024, 7, 1), date(2024, 9, 30)),
        _quarter(4, date(2024, 10, 1), date(2024, 12, 31)),
    ]
    if mode.endswith("_marker"):
        historical[-1]["marker_class"] = mode.removesuffix("_marker")
    projected = [
        dict(
            historical[0],
            axis_id="forecast",
            timeline_id="forecast",
            period_end=date(2025, 12, 31),
            period_start=date(2025, 10, 1),
        ),
    ]
    inventory = _bind("inventory", "projection") | {
        "source": "confirmed" if mode == "manual" else "inferred"
    }
    bindings = [
        inventory,
        _bind("cogs", "cost"),
        _bind("inventory", "historical")
        | {
            "is_primary": False,
            "evidence": {"scenario": "stress"} if mode == "different_scenario" else {},
        },
        _bind("inventory", "other_scenario") | {"is_primary": False},
        _bind("inventory", "days") | {"is_primary": False, "unit": "days"},
    ]
    facts = [
        _fact("projection", "Q0", "80") | {"axis_id": "forecast"},
        *(_fact("cost", f"Q{i}", "10") for i in range(1, 5)),
        _fact("historical" if mode != "split" else "other_scenario", "Q4", "50"),
        _fact("days", "Q0", "17"),
        _fact("days", "Q4", "21"),
    ]
    if mode != "missing_opening":
        facts.append(_fact("historical", "Q0", "30"))
    models = load_model_types()
    plan = definition = slots = None
    evidence = []
    if mode == "planned":
        definition = composed_definitions(models, load_financial_catalog())[
            "inventory_turnover"
        ]
        plan = resolve_metric_plan(
            "inventory_turnover",
            bindings,
            models.metric_expressions,
            definition=definition,
        )
        assert plan is not None and plan.status == "resolved"
        assert {item.row_key for item in plan.execution_control} == {
            "historical",
            "other_scenario",
        }
        slots = slots_for(definition, plan)
    result = composed_ratio(
        "inventory_turnover",
        models.composed["inventory_turnover"],
        facts=facts,
        bindings=bindings,
        periods=historical + projected,
        aggregations={"cogs": "sum", "inventory": "last"},
        plan=plan,
        definition=definition,
        slots=slots,
        collect=evidence,
    )
    calculated = {
        (row["axis_id"], row["period_id"]): row["value"] for row in result["rows"]
    }
    assert calculated.get(("a", "Q4")) == expected
    if mode in {"plan_marker", "estimate_marker"}:
        assert ("a", "Q4") not in calculated
    if mode == "missing_opening":
        target = next(
            row
            for row in result["rows"]
            if (row["axis_id"], row["period_id"]) == ("a", "Q4")
        )
        assert target["reason"] == "stock_boundaries_absent"
    if mode == "planned":
        (trace,) = evidence
        assert trace.evidence_status == "evidence_available"
        assert {
            use.cell_id for use in trace.fact_uses if use.operand == "denominator"
        } == {
            "historical!Q0",
            "historical!Q4",
        }


_TURNOVER_MODES = (
    "rub",
    "rub_fact",
    "unknown_opening",
    "usd_fact",
    "usd_row",
    "usd_flow",
    "usd_closing",
    "scales",
    "first_missing",
    "late_own",
    "opening_plan",
    "unrelated_usd",
)


@pytest.mark.parametrize(
    ("metric", "flow", "stock", "reverse", "mode"),
    [
        ("inventory_turnover", "cogs", "inventory", False, mode)
        for mode in _TURNOVER_MODES
    ]
    + [("receivables_turnover", "revenue", "receivables", True, "rub")],
)
def test_forecast_turnover_opening_is_comparable_and_for_first_window_only(
    metric,
    flow,
    stock,
    reverse,
    mode,
):
    home = "Сводка" if reverse else "Forecast"
    history = "Отчёт" if reverse else "History"
    col = "L" if reverse else "D"
    periods = [
        _opening_period(
            axis_id=history,
            timeline_id=history,
            period_index=year - 2023,
            period_id=f"S{year}",
            period_end=date(year, 12, 31),
            period_start=date(year, 10, 1),
            marker_class="plan"
            if mode == "opening_plan" and year == 2023
            else "actual",
        )
        for year in (2023, 2025)
    ]
    for year in (2024, 2025, 2026):
        periods.extend(
            p
            | {
                "axis_id": home,
                "timeline_id": home,
                "period_id": f"{year}-{i}",
                "period_index": (year - 2024) * 4 + i,
                "period_start": p["period_start"].replace(year=year),
                "period_end": p["period_end"].replace(year=year),
                "marker_class": "plan",
            }
            for i, p in enumerate(_forecast_quarters(), 1)
        )
    bindings = [
        _bind(stock, "close") | {"binding_key": "close", "currency": "RUB"},
        _bind(flow, "flow")
        | {"binding_key": "flow", "currency": "RUB", "evidence": {"scenario": "base"}},
        _bind(stock, "opening")
        | {
            "binding_key": "opening",
            "is_primary": False,
            "evidence": {"scenario": "base"},
            "currency": {
                "usd_row": "USD",
                "unknown_opening": None,
                "rub_fact": "  ",
            }.get(mode, "RUB"),
        },
    ]
    facts = [
        _fact("flow", f"{year}-{q}", "10")
        | {
            "axis_id": home,
            "cell_id": f"{home}!{col}{year - 2024 + 10 + q * 10}",
            **(
                {"currency": "USD"}
                if mode == "usd_flow" and (year, q) == (2024, 2)
                else {}
            ),
        }
        for year in (2024, 2025, 2026)
        for q in range(1, 5)
        if not (mode == "first_missing" and (year, q) == (2024, 2))
    ]
    facts += [
        _fact("opening", "S2023", "30")
        | {"axis_id": history, "cell_id": f"{history}!{col}9"},
        _fact("opening", "S2025", "30")
        | {"axis_id": history, "cell_id": f"{history}!{col}18"},
        _fact("close", "2024-4", "50")
        | {"axis_id": home, "cell_id": f"{home}!{col}51"},
        _fact("close", "2026-4", "50")
        | {"axis_id": home, "cell_id": f"{home}!{col}53"},
    ]
    if mode == "late_own":
        facts.append(
            _fact("close", "2025-4", "30")
            | {"axis_id": home, "cell_id": f"{home}!{col}52"}
        )
    if mode in {"usd_fact", "rub_fact"}:
        facts[-4]["currency"] = "USD" if mode == "usd_fact" else "RUB"
    if mode == "usd_closing":
        facts[-2]["currency"] = "USD"
    if mode == "unrelated_usd":
        facts[-3]["currency"] = "USD"
    if mode == "scales":
        for fact in facts:
            if fact["row_key"] == "opening":
                fact.update(value_dec="0.03", scale_factor=1000)
            else:
                fact.update(value_dec=fact["normalized_value"], scale_factor=1)
    if reverse:
        facts.reverse()
        bindings.reverse()
        periods.reverse()
    models = load_model_types()
    definition = composed_definitions(models, load_financial_catalog())[metric]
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
        collect=[],
    )
    selected = {
        item["period_id"]: item for item in result["rows"] if item["axis_id"] == home
    }
    first = selected["2024-4"]
    if mode == "unknown_opening":
        assert (first["status"], first["value"], first["reason"]) == (
            "not_computed",
            None,
            "unit_unknown",
        )
        assert not first.get("components")
        assert not first.get("cell_ids")
    elif mode.startswith("usd"):
        assert (first["value"], first["reason"]) == (None, "unit_mismatch")
    elif mode in {"first_missing", "opening_plan"}:
        assert first["value"] is None
    else:
        assert first["value"] == Decimal("1.0000000000")
        assert first["components"] == {
            "denominator": [f"{history}!{col}9", f"{home}!{col}51"],
            "numerator": [f"{home}!{col}{10 + q * 10}" for q in range(1, 5)],
        }
    late = selected["2026-4"]
    if mode == "late_own":
        assert late["value"] == Decimal("1.0000000000")
        assert late["components"]["denominator"] == [
            f"{home}!{col}52",
            f"{home}!{col}53",
        ]
    else:
        assert (late["value"], late["reason"]) == (None, "stock_boundaries_absent")
