"""Стандартные строки отчётности и коэффициенты каталога. Подписи одной книги сюда не входят."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from finance_analysis.application.catalog import load_catalog
from finance_analysis.application.model_types import load_model_types
from finance_analysis.application.semantic_guard import SemanticWriteGuard
from finance_analysis.domain.covenant import composed_ratio
from finance_analysis.domain.mapping import assign_rows
from finance_analysis.domain.validation.semantics import check_derived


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
    assert got["open"].is_primary is True
    assert got["again"].concept == "opening_balance"
    assert got["again"].is_primary is True
    assert got["close"].concept == "closing_balance"
    assert got["close"].is_primary is True
    leftover = assign_rows([_row("raw", "Остаток сырья на начало периода")], [], load_catalog())
    assert leftover["raw"].concept is None


def test_several_opening_balances_pass_the_derived_guard():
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
    assert guard.review_derived(tables, row_keys=keys).accepted
    revenue = {
        "bindings": [
            {"concept": "revenue", "effective_concept": "revenue", "is_primary": True, "row_key": "a"},
            {"concept": "revenue", "effective_concept": "revenue", "is_primary": True, "row_key": "b"},
        ]
    }
    assert guard.review_derived(revenue, row_keys=keys).code == "concept_already_bound"


def test_standard_statement_lines_bind_without_taking_another_primary():
    got = assign_rows(
        [
            _row("cogs", "Себестоимость реализации товаров, продукции, работ, услуг"),
            _row("wc", "Оборотный капитал"),
            _row("ppe", "Приобретение основных средств"),
            _row("invest", "Доходные вложения в материальные ценности"),
            _row("other", "Прочая выручка"),
        ],
        [],
        load_catalog(),
    )
    assert got["cogs"].concept == "cogs" and got["cogs"].is_primary is True
    assert got["wc"].concept == "working_capital" and got["wc"].is_primary is True
    assert got["ppe"].concept == "ppe_purchases" and got["ppe"].is_primary is True
    assert got["invest"].concept == "income_investments" and got["invest"].is_primary is True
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


def test_inventory_turnover_uses_the_ending_stock():
    formula = load_model_types().composed["inventory_turnover"]
    periods = [
        _quarter(1, date(2024, 1, 1), date(2024, 3, 31)),
        _quarter(2, date(2024, 4, 1), date(2024, 6, 30)),
        _quarter(3, date(2024, 7, 1), date(2024, 9, 30)),
        _quarter(4, date(2024, 10, 1), date(2024, 12, 31)),
    ]
    facts = []
    for index, stock in ((1, "40"), (2, "40"), (3, "40"), (4, "50")):
        facts.append(_fact("cogs", f"Q{index}", "10"))
        facts.append(_fact("stock", f"Q{index}", stock))
    got = composed_ratio(
        "inventory_turnover",
        formula,
        facts=facts,
        bindings=[_bind("cogs", "cogs"), _bind("inventory", "stock")],
        periods=periods,
        aggregations={"cogs": "sum", "inventory": "last"},
    )
    by_period = {row["period_id"]: row for row in got["rows"]}
    assert by_period["Q4"]["status"] == "computed"
    assert by_period["Q4"]["value"] == Decimal("0.8000000000")
    assert by_period["Q1"]["status"] == "not_computed"
