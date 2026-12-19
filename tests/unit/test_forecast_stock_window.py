"""Остаток окна оборачиваемости.

Основной ряд остатка не закрывает окно. Сопоставимый ряд на другой оси
даёт обе границы. Ряд другого окна эту пару неоднозначной не делает.
Подписи конкретной книги сюда не входят.
"""

from datetime import date
from decimal import Decimal

from finance_analysis.application.analyses.definitions import composed_definitions
from finance_analysis.application.financial_catalog import load_financial_catalog
from finance_analysis.application.model_types import load_model_types
from finance_analysis.domain.calculation import resolve_metric_plan
from finance_analysis.domain.calculation.composed_ratio import composed_ratio
from finance_analysis.domain.calculation.plan.execution_contract import slots_for

MODEL = "model"
BALANCE = "balance"
HISTORY = "history"


def _period(axis, index, start, end, *, marker="actual"):
    return {
        "axis_id": axis,
        "period_id": f"{axis}-{index}",
        "period_index": index,
        "grain": "quarter",
        "timeline_id": axis,
        "period_start": start,
        "period_end": end,
        "marker_class": marker,
    }


def _bind(concept, row, **extra):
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


def _fact(row, axis, index, value):
    return {
        "row_key": row,
        "axis_id": axis,
        "period_id": f"{axis}-{index}",
        "normalized_value": value,
        "cell_id": f"{row}!{axis}-{index}",
    }


def _turnover(bindings, facts, periods, target):
    models = load_model_types()
    definition = composed_definitions(
        models,
        load_financial_catalog(),
        outflows=frozenset({"cogs"}),
    )["inventory_turnover"]
    plan = resolve_metric_plan(
        "inventory_turnover",
        bindings,
        models.metric_expressions,
        definition=definition,
    )
    result = composed_ratio(
        "inventory_turnover",
        models.composed["inventory_turnover"],
        facts=facts,
        bindings=bindings,
        periods=periods,
        aggregations={"cogs": "sum", "inventory": "last"},
        plan=plan,
        definition=definition,
        slots=slots_for(definition, plan),
        collect=[],
    )
    row = next(
        item
        for item in result["rows"]
        if (item["axis_id"], item["period_id"]) == target
    )
    return row


def _early_window():
    """Окно до первого остатка баланса. На оси результата есть чужая точка, не пара."""

    periods = [
        _period(HISTORY, 0, date(2014, 7, 1), date(2014, 9, 30)),
        _period(MODEL, 1, date(2014, 10, 1), date(2014, 12, 31)),
        _period(MODEL, 2, date(2015, 1, 1), date(2015, 3, 31)),
        _period(MODEL, 3, date(2015, 4, 1), date(2015, 6, 30)),
        _period(MODEL, 4, date(2015, 7, 1), date(2015, 9, 30)),
        _period(HISTORY, 4, date(2015, 7, 1), date(2015, 9, 30)),
        _period(BALANCE, 8, date(2017, 10, 1), date(2017, 12, 31)),
    ]
    bindings = [
        _bind("inventory", "balance-stock"),
        _bind("inventory", "gap-stock", is_primary=False),
        _bind("inventory", "history-stock", is_primary=False),
        _bind("cogs", "model-cost"),
    ]
    facts = [
        _fact("balance-stock", BALANCE, 8, "20"),
        _fact("gap-stock", MODEL, 4, "5"),
        _fact("history-stock", HISTORY, 0, "20"),
        _fact("history-stock", HISTORY, 4, "20"),
        *[_fact("model-cost", MODEL, index, "10") for index in range(1, 5)],
    ]
    return periods, bindings, facts


def test_window_uses_the_stock_series_that_covers_it():
    periods, bindings, facts = _early_window()
    primaries = {row["row_key"]: row["is_primary"] for row in bindings}
    row = _turnover(bindings, facts, periods, (MODEL, "model-4"))

    assert {item["row_key"]: item["is_primary"] for item in bindings} == primaries
    assert row["status"] == "computed"
    assert row["value"] == Decimal("2.0000000000")
    assert row["components"]["denominator"] == [
        "history-stock!history-0",
        "history-stock!history-4",
    ]
    assert "gap-stock!model-4" not in row["components"]["denominator"]


def test_primary_stock_keeps_the_window_it_covers():
    periods = [
        _period(BALANCE, 0, date(2017, 10, 1), date(2017, 12, 31)),
        _period(BALANCE, 1, date(2018, 1, 1), date(2018, 3, 31)),
        _period(BALANCE, 2, date(2018, 4, 1), date(2018, 6, 30)),
        _period(BALANCE, 3, date(2018, 7, 1), date(2018, 9, 30)),
        _period(BALANCE, 4, date(2018, 10, 1), date(2018, 12, 31)),
        _period(HISTORY, 0, date(2017, 10, 1), date(2017, 12, 31)),
        _period(HISTORY, 4, date(2018, 10, 1), date(2018, 12, 31)),
    ]
    bindings = [
        _bind("inventory", "balance-stock"),
        _bind("inventory", "history-stock", is_primary=False),
        _bind("cogs", "balance-cost"),
    ]
    facts = [
        _fact("balance-stock", BALANCE, 0, "20"),
        _fact("balance-stock", BALANCE, 4, "20"),
        _fact("history-stock", HISTORY, 0, "100"),
        _fact("history-stock", HISTORY, 4, "100"),
        *[_fact("balance-cost", BALANCE, index, "10") for index in range(1, 5)],
    ]
    row = _turnover(bindings, facts, periods, (BALANCE, "balance-4"))

    assert bindings[0]["is_primary"] is True
    assert bindings[1]["is_primary"] is False
    assert row["status"] == "computed"
    assert row["value"] == Decimal("2.0000000000")
    assert row["components"]["denominator"] == [
        "balance-stock!balance-0",
        "balance-stock!balance-4",
    ]


def test_stock_row_of_another_window_does_not_make_this_one_ambiguous():
    periods = [
        _period(HISTORY, 0, date(2016, 7, 1), date(2016, 9, 30), marker="actual"),
        _period("statutory", 0, date(2014, 7, 1), date(2014, 9, 30), marker="actual"),
        _period("statutory", 4, date(2015, 7, 1), date(2015, 9, 30), marker="actual"),
        _period("statutory", 8, date(2016, 7, 1), date(2016, 9, 30), marker="actual"),
        _period(BALANCE, 1, date(2016, 10, 1), date(2016, 12, 31), marker="plan"),
        _period(BALANCE, 2, date(2017, 1, 1), date(2017, 3, 31), marker="plan"),
        _period(BALANCE, 3, date(2017, 4, 1), date(2017, 6, 30), marker="plan"),
        _period(BALANCE, 4, date(2017, 7, 1), date(2017, 9, 30), marker="plan"),
    ]
    bindings = [
        _bind("inventory", "balance-stock"),
        _bind("inventory", "history-stock", is_primary=False),
        _bind("inventory", "statutory-stock", is_primary=False),
        _bind("cogs", "balance-cost"),
    ]
    facts = [
        _fact("balance-stock", BALANCE, 4, "40"),
        _fact("history-stock", HISTORY, 0, "40"),
        _fact("history-stock", BALANCE, 4, "40"),
        _fact("statutory-stock", "statutory", 0, "10"),
        _fact("statutory-stock", "statutory", 4, "10"),
        _fact("statutory-stock", "statutory", 8, "90"),
        *[_fact("balance-cost", BALANCE, index, "10") for index in range(1, 5)],
    ]
    row = _turnover(bindings, facts, periods, (BALANCE, "balance-4"))

    assert row["status"] == "computed"
    assert row["reason"] != "ambiguous_stock"
    assert row["value"] == Decimal("1.0000000000")


def test_opening_stays_when_the_other_row_covers_a_different_window():
    periods = [
        _period(HISTORY, 0, date(2016, 7, 1), date(2016, 9, 30), marker="actual"),
        _period("statutory", 0, date(2014, 7, 1), date(2014, 9, 30), marker="actual"),
        _period("statutory", 4, date(2015, 7, 1), date(2015, 9, 30), marker="actual"),
        _period("statutory", 8, date(2016, 7, 1), date(2016, 9, 30), marker="actual"),
        _period(BALANCE, 1, date(2016, 10, 1), date(2016, 12, 31), marker="plan"),
        _period(BALANCE, 2, date(2017, 1, 1), date(2017, 3, 31), marker="plan"),
        _period(BALANCE, 3, date(2017, 4, 1), date(2017, 6, 30), marker="plan"),
        _period(BALANCE, 4, date(2017, 7, 1), date(2017, 9, 30), marker="plan"),
    ]
    bindings = [
        _bind("inventory", "balance-stock"),
        _bind("inventory", "history-stock", is_primary=False),
        _bind("inventory", "statutory-stock", is_primary=False),
        _bind("cogs", "balance-cost"),
    ]
    facts = [
        _fact("balance-stock", BALANCE, 4, "50"),
        _fact("history-stock", HISTORY, 0, "30"),
        _fact("statutory-stock", "statutory", 0, "10"),
        _fact("statutory-stock", "statutory", 4, "10"),
        _fact("statutory-stock", "statutory", 8, "90"),
        *[_fact("balance-cost", BALANCE, index, "10") for index in range(1, 5)],
    ]
    row = _turnover(bindings, facts, periods, (BALANCE, "balance-4"))

    assert row["status"] == "computed"
    assert row["reason"] != "ambiguous_stock"
    assert row["value"] == Decimal("1.0000000000")
    assert row["components"]["denominator"] == [
        "history-stock!history-0",
        "balance-stock!balance-4",
    ]


def _year_window():
    return [
        _period(BALANCE, 0, date(2023, 10, 1), date(2023, 12, 31)),
        _period(BALANCE, 1, date(2024, 1, 1), date(2024, 3, 31)),
        _period(BALANCE, 2, date(2024, 4, 1), date(2024, 6, 30)),
        _period(BALANCE, 3, date(2024, 7, 1), date(2024, 9, 30)),
        _period(BALANCE, 4, date(2024, 10, 1), date(2024, 12, 31)),
        _period(HISTORY, 0, date(2023, 10, 1), date(2023, 12, 31)),
        _period(HISTORY, 4, date(2024, 10, 1), date(2024, 12, 31)),
    ]


def _bound_turnover(primary_facts, other_facts):
    bindings = [
        _bind("inventory", "balance-stock"),
        _bind("inventory", "history-stock", is_primary=False),
        _bind("cogs", "balance-cost"),
    ]
    facts = [
        *primary_facts,
        *other_facts,
        *[_fact("balance-cost", BALANCE, index, "10") for index in range(1, 5)],
    ]
    return _turnover(bindings, facts, _year_window(), (BALANCE, "balance-4"))


def test_replacement_stock_that_disagrees_on_the_shared_close_is_not_a_number():
    row = _bound_turnover(
        [_fact("balance-stock", BALANCE, 4, "50")],
        [
            _fact("history-stock", HISTORY, 0, "30"),
            _fact("history-stock", HISTORY, 4, "60"),
        ],
    )

    assert row["value"] is None
    assert row["status"] == "not_computed"
    assert row["reason"] == "incomparable_inputs"


def test_replacement_stock_that_disagrees_on_the_shared_open_is_not_a_number():
    row = _bound_turnover(
        [_fact("balance-stock", BALANCE, 0, "31")],
        [
            _fact("history-stock", HISTORY, 0, "30"),
            _fact("history-stock", HISTORY, 4, "50"),
        ],
    )

    assert row["value"] is None
    assert row["status"] == "not_computed"
    assert row["reason"] == "incomparable_inputs"


def test_replacement_stock_keeps_a_boundary_the_primary_already_has():
    row = _bound_turnover(
        [_fact("balance-stock", BALANCE, 4, "50")],
        [
            _fact("history-stock", HISTORY, 0, "30"),
            _fact("history-stock", HISTORY, 4, "50"),
        ],
    )

    assert row["status"] == "computed"
    assert row["value"] == Decimal("1.0000000000")


def test_primary_stock_keeps_its_cells_after_an_earlier_replacement():
    """Следующее окно основного остатка не теряет ячейки знаменателя."""

    periods = [
        _period(BALANCE, 0, date(2014, 7, 1), date(2014, 9, 30)),
        _period(BALANCE, 1, date(2014, 10, 1), date(2014, 12, 31)),
        _period(BALANCE, 2, date(2015, 1, 1), date(2015, 3, 31)),
        _period(BALANCE, 3, date(2015, 4, 1), date(2015, 6, 30)),
        _period(BALANCE, 4, date(2015, 7, 1), date(2015, 9, 30)),
        _period(BALANCE, 8, date(2017, 10, 1), date(2017, 12, 31)),
        _period(BALANCE, 9, date(2018, 1, 1), date(2018, 3, 31)),
        _period(BALANCE, 10, date(2018, 4, 1), date(2018, 6, 30)),
        _period(BALANCE, 11, date(2018, 7, 1), date(2018, 9, 30)),
        _period(BALANCE, 12, date(2018, 10, 1), date(2018, 12, 31)),
        _period(HISTORY, 0, date(2014, 7, 1), date(2014, 9, 30)),
        _period(HISTORY, 4, date(2015, 7, 1), date(2015, 9, 30)),
    ]
    bindings = [
        _bind("inventory", "balance-stock"),
        _bind("inventory", "history-stock", is_primary=False),
        _bind("cogs", "balance-cost"),
    ]
    facts = [
        _fact("history-stock", HISTORY, 0, "20"),
        _fact("history-stock", HISTORY, 4, "20"),
        _fact("balance-stock", BALANCE, 8, "30"),
        _fact("balance-stock", BALANCE, 12, "50"),
        *[
            _fact("balance-cost", BALANCE, index, "10")
            for index in (1, 2, 3, 4, 9, 10, 11, 12)
        ],
    ]
    early = _turnover(bindings, facts, periods, (BALANCE, "balance-4"))
    later = _turnover(bindings, facts, periods, (BALANCE, "balance-12"))

    assert early["status"] == "computed"
    assert early["components"]["denominator"] == [
        "history-stock!history-0",
        "history-stock!history-4",
    ]
    assert later["status"] == "computed"
    assert later["value"] == Decimal("1.0000000000")
    assert later["components"]["denominator"] == [
        "balance-stock!balance-8",
        "balance-stock!balance-12",
    ]


def test_two_stocks_that_cover_one_window_are_not_a_number():
    periods, bindings, facts = _early_window()
    bindings.append(_bind("inventory", "other-stock", is_primary=False))
    facts.extend(
        [
            _fact("other-stock", "other", 0, "30"),
            _fact("other-stock", "other", 4, "30"),
        ]
    )
    periods.extend(
        [
            _period("other", 0, date(2014, 7, 1), date(2014, 9, 30)),
            _period("other", 4, date(2015, 7, 1), date(2015, 9, 30)),
        ]
    )
    row = _turnover(bindings, facts, periods, (MODEL, "model-4"))

    assert row["value"] is None
    assert row["status"] == "not_computed"
    assert row["reason"] == "incomparable_inputs"
    assert not row.get("components")
