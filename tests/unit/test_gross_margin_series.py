"""Пара валовой прибыли и выручки для gross_margin.

Каскад по-прежнему назначает одну основную выручку на всю книгу.
Для валовой маржи этого недостаточно: на АШАНе основная выручка лежит
на прогнозной оси, а сопоставимая историческая пара — на форме.
"""

from datetime import date
from decimal import Decimal

import pytest

from finance_analysis.domain.calculation import ratio_cells
from finance_analysis.domain.calculation.composed_ratio import composed_ratio
from finance_analysis.domain.model_types import Composed, Side

STATEMENT = "Фин отчетность РСБУ"
STATEMENT_AXIS = f"{STATEMENT}!r24"
QUARTER_BLOCK = f"{STATEMENT}!r127"
YTD_BLOCK = f"{STATEMENT}!r24"
FORECAST = "Денежные потоки"
FORECAST_AXIS = f"{FORECAST}!r31"
FORECAST_BLOCK = FORECAST_AXIS
OUTPUTS = "Outputs"
OUTPUTS_AXIS = f"{OUTPUTS}!r67"
QUARTER_PATH = f"{STATEMENT} › Изменения OПиУ за кв."
YTD_PATH = f"{STATEMENT} › ОПиУ"
GROSS_QUARTER = f"{STATEMENT}!J130"
REVENUE_QUARTER = f"{STATEMENT}!J128"
GROSS_YTD = f"{STATEMENT}!J27"
REVENUE_YTD = f"{STATEMENT}!J25"
FORECAST_REVENUE = f"{FORECAST}!J32"
VEB_GROSS = f"{OUTPUTS}!J73"
VEB_REVENUE = f"{OUTPUTS}!J70"


def _period(
    axis: str, period_id: str, *, index: int, start: date, end: date, grain: str
) -> dict:
    return {
        "axis_id": axis,
        "period_id": period_id,
        "period_index": index,
        "grain": grain,
        "timeline_id": axis,
        "period_start": start,
        "period_end": end,
    }


def _row(
    concept: str,
    row_key: str,
    *,
    primary: bool = False,
    source: str = "inferred",
    basis: str = "period",
    scenario: str = "base",
    path: str,
    label: str,
) -> dict:
    return {
        "effective_concept": concept,
        "concept": concept,
        "row_key": row_key,
        "binding_key": row_key,
        "is_primary": primary,
        "status": "bound",
        "source": source,
        "label_path_text": f"{path} › {label}",
        "evidence": {
            "period_basis": basis,
            "period_basis_source": "header",
            "scenario": scenario,
        },
    }


def _fact(row_key: str, axis: str, period_id: str, value: str, cell: str) -> dict:
    return {
        "row_key": row_key,
        "axis_id": axis,
        "period_id": period_id,
        "normalized_value": value,
        "cell_id": cell,
    }


def _margin(numerator: str, denominator: str) -> Composed:
    return Composed(Side((numerator,), ()), Side((denominator,), ()), "period")


def _cells(
    row: dict, facts: list[dict], bindings: list[dict], periods: list[dict]
) -> set[str]:
    return {
        fact["cell_id"]
        for fact in ratio_cells(row, facts, bindings, periods, frozenset())
    }


def test_auchan_2015q3_uses_the_statement_pair_not_forecast_revenue():
    """АШАН, 2015Q3: J130/J128 = 23,66%. Прогнозная J32 основной выручкой остаётся."""

    quarter = _period(
        STATEMENT_AXIS,
        "2015Q3",
        index=3,
        start=date(2015, 7, 1),
        end=date(2015, 9, 30),
        grain="quarter",
    )
    forecast = _period(
        FORECAST_AXIS,
        "2017Q1",
        index=1,
        start=date(2017, 1, 1),
        end=date(2017, 3, 31),
        grain="quarter",
    )
    gross = _row(
        "gross_profit",
        f"{STATEMENT}|130|{QUARTER_BLOCK}",
        primary=True,
        path=QUARTER_PATH,
        label="Валовая прибыль",
    )
    revenue = _row(
        "revenue",
        f"{STATEMENT}|128|{QUARTER_BLOCK}",
        path=QUARTER_PATH,
        label="Выручка",
    )
    forecast_revenue = _row(
        "revenue",
        f"{FORECAST}|32|{FORECAST_BLOCK}",
        primary=True,
        path=FORECAST,
        label="Выручка",
    )
    bindings = [gross, revenue, forecast_revenue]
    facts = [
        _fact(gross["row_key"], STATEMENT_AXIS, "2015Q3", "19300030", GROSS_QUARTER),
        _fact(
            revenue["row_key"], STATEMENT_AXIS, "2015Q3", "81579323", REVENUE_QUARTER
        ),
        _fact(
            forecast_revenue["row_key"],
            FORECAST_AXIS,
            "2017Q1",
            "1000",
            FORECAST_REVENUE,
        ),
    ]
    periods = [quarter, forecast]

    result = composed_ratio(
        "gross_margin",
        _margin("gross_profit", "revenue"),
        facts=facts,
        bindings=bindings,
        periods=periods,
    )

    assert forecast_revenue["is_primary"] is True
    assert revenue["is_primary"] is False
    (row,) = [item for item in result["rows"] if item["status"] == "computed"]
    assert row["period_id"] == "2015Q3"
    assert row["axis_id"] == STATEMENT_AXIS
    assert row["value"] == Decimal("0.2365799236")
    assert _cells(row, facts, bindings, periods) == {GROSS_QUARTER, REVENUE_QUARTER}
    assert FORECAST_AXIS not in {item["axis_id"] for item in result["rows"]}


def test_veb_2019_keeps_the_outputs_pair():
    """ВЭБ, 2019: основная пара Outputs!J73/J70 сохраняется. Чужой блок парой не становится."""

    year = _period(
        OUTPUTS_AXIS,
        "2019",
        index=1,
        start=date(2019, 1, 1),
        end=date(2019, 12, 31),
        grain="year",
    )
    gross = _row(
        "gross_profit",
        f"{OUTPUTS}|73|{OUTPUTS_AXIS}",
        primary=True,
        path=OUTPUTS,
        label="Валовая прибыль",
    )
    revenue = _row(
        "revenue",
        f"{OUTPUTS}|70|{OUTPUTS_AXIS}",
        primary=True,
        path=OUTPUTS,
        label="Выручка",
    )
    other_gross = _row(
        "gross_profit",
        "BS_PL_DCF|31|BS_PL_DCF!r28",
        path="Отчет о прибылях и убытках",
        label="Валовая прибыль",
    )
    other_revenue = _row(
        "revenue",
        "BS_PL_DCF|29|BS_PL_DCF!r28",
        path="Отчет о прибылях и убытках",
        label="Выручка",
    )
    bindings = [gross, revenue, other_gross, other_revenue]
    facts = [
        _fact(gross["row_key"], OUTPUTS_AXIS, "2019", "4228382889", VEB_GROSS),
        _fact(revenue["row_key"], OUTPUTS_AXIS, "2019", "10000000000", VEB_REVENUE),
        _fact(other_gross["row_key"], "BS_PL_DCF!r2", "2019", "1", "BS_PL_DCF!G31"),
        _fact(other_revenue["row_key"], "BS_PL_DCF!r2", "2019", "1", "BS_PL_DCF!G29"),
    ]

    result = composed_ratio(
        "gross_margin",
        _margin("gross_profit", "revenue"),
        facts=facts,
        bindings=bindings,
        periods=[
            year,
            {**year, "axis_id": "BS_PL_DCF!r2", "timeline_id": "BS_PL_DCF!r2"},
        ],
    )

    (row,) = [item for item in result["rows"] if item["status"] == "computed"]
    assert row["period_id"] == "2019"
    assert row["value"] == Decimal("0.4228382889")
    assert _cells(row, facts, bindings, [year]) == {VEB_GROSS, VEB_REVENUE}


def test_quarter_and_ytd_with_the_same_period_label_stay_apart():
    """Одинаковая метка 2015Q3 не смешивает квартал J130/J128 и накопительные J27/J25."""

    quarter = _period(
        STATEMENT_AXIS,
        "2015Q3",
        index=3,
        start=date(2015, 7, 1),
        end=date(2015, 9, 30),
        grain="quarter",
    )
    gross_q = _row(
        "gross_profit",
        f"{STATEMENT}|130|{QUARTER_BLOCK}",
        primary=True,
        path=QUARTER_PATH,
        label="Валовая прибыль",
    )
    revenue_q = _row(
        "revenue",
        f"{STATEMENT}|128|{QUARTER_BLOCK}",
        path=QUARTER_PATH,
        label="Выручка",
    )
    gross_ytd = _row(
        "gross_profit",
        f"{STATEMENT}|27|{YTD_BLOCK}",
        basis="ytd",
        path=YTD_PATH,
        label="Валовая прибыль",
    )
    revenue_ytd = _row(
        "revenue",
        f"{STATEMENT}|25|{YTD_BLOCK}",
        basis="ytd",
        path=YTD_PATH,
        label="Выручка",
    )
    forecast_revenue = _row(
        "revenue",
        f"{FORECAST}|32|{FORECAST_BLOCK}",
        primary=True,
        path=FORECAST,
        label="Выручка",
    )
    bindings = [gross_q, revenue_q, gross_ytd, revenue_ytd, forecast_revenue]
    facts = [
        _fact(gross_q["row_key"], STATEMENT_AXIS, "2015Q3", "19300030", GROSS_QUARTER),
        _fact(
            revenue_q["row_key"], STATEMENT_AXIS, "2015Q3", "81579323", REVENUE_QUARTER
        ),
        _fact(gross_ytd["row_key"], STATEMENT_AXIS, "2015Q3", "55755292", GROSS_YTD),
        _fact(
            revenue_ytd["row_key"], STATEMENT_AXIS, "2015Q3", "249333390", REVENUE_YTD
        ),
    ]

    result = composed_ratio(
        "gross_margin",
        _margin("gross_profit", "revenue"),
        facts=facts,
        bindings=bindings,
        periods=[quarter],
    )

    (row,) = [item for item in result["rows"] if item["status"] == "computed"]
    assert row["value"] == Decimal("0.2365799236")
    assert _cells(row, facts, bindings, [quarter]) == {GROSS_QUARTER, REVENUE_QUARTER}
    assert forecast_revenue["is_primary"] is True


def test_competing_period_pairs_are_refused():
    """Две равноценные квартальные пары не выбираются по порядку списка."""

    quarter = _period(
        STATEMENT_AXIS,
        "2015Q3",
        index=3,
        start=date(2015, 7, 1),
        end=date(2015, 9, 30),
        grain="quarter",
    )
    first_gross = _row(
        "gross_profit",
        f"{STATEMENT}|130|{QUARTER_BLOCK}",
        primary=True,
        path=QUARTER_PATH,
        label="Валовая прибыль",
    )
    first_revenue = _row(
        "revenue",
        f"{STATEMENT}|128|{QUARTER_BLOCK}",
        path=QUARTER_PATH,
        label="Выручка",
    )
    second_block = f"{STATEMENT}!r200"
    second_path = f"{STATEMENT} › Другой периметр"
    second_gross = _row(
        "gross_profit",
        f"{STATEMENT}|210|{second_block}",
        path=second_path,
        label="Валовая прибыль",
    )
    second_revenue = _row(
        "revenue", f"{STATEMENT}|208|{second_block}", path=second_path, label="Выручка"
    )
    forecast_revenue = _row(
        "revenue",
        f"{FORECAST}|32|{FORECAST_BLOCK}",
        primary=True,
        path=FORECAST,
        label="Выручка",
    )
    bindings = [
        first_gross,
        first_revenue,
        second_gross,
        second_revenue,
        forecast_revenue,
    ]
    facts = [
        _fact(first_gross["row_key"], STATEMENT_AXIS, "2015Q3", "30", GROSS_QUARTER),
        _fact(
            first_revenue["row_key"], STATEMENT_AXIS, "2015Q3", "100", REVENUE_QUARTER
        ),
        _fact(
            second_gross["row_key"], STATEMENT_AXIS, "2015Q3", "10", f"{STATEMENT}!J210"
        ),
        _fact(
            second_revenue["row_key"],
            STATEMENT_AXIS,
            "2015Q3",
            "100",
            f"{STATEMENT}!J208",
        ),
    ]

    result = composed_ratio(
        "gross_margin",
        _margin("gross_profit", "revenue"),
        facts=facts,
        bindings=bindings,
        periods=[quarter],
    )

    assert result["status"] == "not_computed"
    assert result["rows"][0]["reason"] == "ambiguous_pair"
    assert result["rows"][0]["value"] is None
    assert "несколько" in result["message"].casefold()
    assert forecast_revenue["is_primary"] is True


def test_missing_comparable_input_is_refused():
    """Прогнозная выручка без валовой прибыли на том же периметре не делится на историческую прибыль."""

    quarter = _period(
        STATEMENT_AXIS,
        "2015Q3",
        index=3,
        start=date(2015, 7, 1),
        end=date(2015, 9, 30),
        grain="quarter",
    )
    forecast = _period(
        FORECAST_AXIS,
        "2017Q1",
        index=1,
        start=date(2017, 1, 1),
        end=date(2017, 3, 31),
        grain="quarter",
    )
    gross = _row(
        "gross_profit",
        f"{STATEMENT}|130|{QUARTER_BLOCK}",
        primary=True,
        path=QUARTER_PATH,
        label="Валовая прибыль",
    )
    forecast_revenue = _row(
        "revenue",
        f"{FORECAST}|32|{FORECAST_BLOCK}",
        primary=True,
        path=FORECAST,
        label="Выручка",
    )
    bindings = [gross, forecast_revenue]
    facts = [
        _fact(gross["row_key"], STATEMENT_AXIS, "2015Q3", "19300030", GROSS_QUARTER),
        _fact(
            forecast_revenue["row_key"],
            FORECAST_AXIS,
            "2017Q1",
            "1000",
            FORECAST_REVENUE,
        ),
    ]

    result = composed_ratio(
        "gross_margin",
        _margin("gross_profit", "revenue"),
        facts=facts,
        bindings=bindings,
        periods=[quarter, forecast],
    )

    assert result["status"] == "not_computed"
    assert result["rows"][0]["reason"] == "no_comparable_pair"
    assert result["rows"][0]["value"] is None
    assert all(row["value"] is None for row in result["rows"])
    assert "сопоставим" in result["message"].casefold()


def test_confirmed_forecast_revenue_is_not_replaced():
    """Явный выбор прогнозной выручки не подменяется исторической парой."""

    quarter = _period(
        STATEMENT_AXIS,
        "2015Q3",
        index=3,
        start=date(2015, 7, 1),
        end=date(2015, 9, 30),
        grain="quarter",
    )
    forecast = _period(
        FORECAST_AXIS,
        "2017Q1",
        index=1,
        start=date(2017, 1, 1),
        end=date(2017, 3, 31),
        grain="quarter",
    )
    gross = _row(
        "gross_profit",
        f"{STATEMENT}|130|{QUARTER_BLOCK}",
        primary=True,
        path=QUARTER_PATH,
        label="Валовая прибыль",
    )
    revenue = _row(
        "revenue",
        f"{STATEMENT}|128|{QUARTER_BLOCK}",
        path=QUARTER_PATH,
        label="Выручка",
    )
    forecast_revenue = _row(
        "revenue",
        f"{FORECAST}|32|{FORECAST_BLOCK}",
        primary=True,
        source="confirmed",
        path=FORECAST,
        label="Выручка",
    )
    forecast_gross = _row(
        "gross_profit",
        f"{FORECAST}|40|{FORECAST_BLOCK}",
        path=FORECAST,
        label="Валовая прибыль",
    )
    bindings = [gross, revenue, forecast_revenue, forecast_gross]
    facts = [
        _fact(gross["row_key"], STATEMENT_AXIS, "2015Q3", "19300030", GROSS_QUARTER),
        _fact(
            revenue["row_key"], STATEMENT_AXIS, "2015Q3", "81579323", REVENUE_QUARTER
        ),
        _fact(
            forecast_revenue["row_key"],
            FORECAST_AXIS,
            "2017Q1",
            "1000",
            FORECAST_REVENUE,
        ),
        _fact(
            forecast_gross["row_key"], FORECAST_AXIS, "2017Q1", "100", f"{FORECAST}!J40"
        ),
    ]

    result = composed_ratio(
        "gross_margin",
        _margin("gross_profit", "revenue"),
        facts=facts,
        bindings=bindings,
        periods=[quarter, forecast],
    )

    (row,) = [item for item in result["rows"] if item["status"] == "computed"]
    assert row["axis_id"] == FORECAST_AXIS
    assert row["period_id"] == "2017Q1"
    assert row["value"] == Decimal("0.1000000000")
    assert _cells(row, facts, bindings, [quarter, forecast]) == {
        f"{FORECAST}!J40",
        FORECAST_REVENUE,
    }
    assert "2015Q3" not in {
        item["period_id"] for item in result["rows"] if item["value"] is not None
    }


def test_confirmed_statement_revenue_overrides_the_global_primary():
    """Подтверждённая историческая выручка входит в пару, глобальная основная строка не меняется."""

    quarter = _period(
        STATEMENT_AXIS,
        "2015Q3",
        index=3,
        start=date(2015, 7, 1),
        end=date(2015, 9, 30),
        grain="quarter",
    )
    forecast = _period(
        FORECAST_AXIS,
        "2017Q1",
        index=1,
        start=date(2017, 1, 1),
        end=date(2017, 3, 31),
        grain="quarter",
    )
    gross = _row(
        "gross_profit",
        f"{STATEMENT}|130|{QUARTER_BLOCK}",
        primary=True,
        path=QUARTER_PATH,
        label="Валовая прибыль",
    )
    revenue = _row(
        "revenue",
        f"{STATEMENT}|128|{QUARTER_BLOCK}",
        source="confirmed",
        path=QUARTER_PATH,
        label="Выручка",
    )
    forecast_revenue = _row(
        "revenue",
        f"{FORECAST}|32|{FORECAST_BLOCK}",
        primary=True,
        path=FORECAST,
        label="Выручка",
    )
    bindings = [gross, revenue, forecast_revenue]
    facts = [
        _fact(gross["row_key"], STATEMENT_AXIS, "2015Q3", "19300030", GROSS_QUARTER),
        _fact(
            revenue["row_key"], STATEMENT_AXIS, "2015Q3", "81579323", REVENUE_QUARTER
        ),
        _fact(
            forecast_revenue["row_key"],
            FORECAST_AXIS,
            "2017Q1",
            "1000",
            FORECAST_REVENUE,
        ),
    ]

    result = composed_ratio(
        "gross_margin",
        _margin("gross_profit", "revenue"),
        facts=facts,
        bindings=bindings,
        periods=periods_of(quarter, forecast),
    )

    (row,) = [item for item in result["rows"] if item["status"] == "computed"]
    assert row["value"] == Decimal("0.2365799236")
    assert _cells(row, facts, bindings, [quarter, forecast]) == {
        GROSS_QUARTER,
        REVENUE_QUARTER,
    }
    assert forecast_revenue["is_primary"] is True
    assert revenue["is_primary"] is False


def test_operating_margin_keeps_the_global_revenue_binding():
    """Смена пары валовой маржи не переносит основную выручку в рентабельность продаж."""

    quarter = _period(
        STATEMENT_AXIS,
        "2015Q3",
        index=3,
        start=date(2015, 7, 1),
        end=date(2015, 9, 30),
        grain="quarter",
    )
    forecast = _period(
        FORECAST_AXIS,
        "2017Q1",
        index=1,
        start=date(2017, 1, 1),
        end=date(2017, 3, 31),
        grain="quarter",
    )
    gross = _row(
        "gross_profit",
        f"{STATEMENT}|130|{QUARTER_BLOCK}",
        primary=True,
        path=QUARTER_PATH,
        label="Валовая прибыль",
    )
    revenue = _row(
        "revenue",
        f"{STATEMENT}|128|{QUARTER_BLOCK}",
        path=QUARTER_PATH,
        label="Выручка",
    )
    forecast_revenue = _row(
        "revenue",
        f"{FORECAST}|32|{FORECAST_BLOCK}",
        primary=True,
        path=FORECAST,
        label="Выручка",
    )
    sales = _row(
        "profit_from_sales",
        f"{FORECAST}|36|{FORECAST_BLOCK}",
        primary=True,
        path=FORECAST,
        label="Прибыль от продаж",
    )
    bindings = [gross, revenue, forecast_revenue, sales]
    facts = [
        _fact(gross["row_key"], STATEMENT_AXIS, "2015Q3", "19300030", GROSS_QUARTER),
        _fact(
            revenue["row_key"], STATEMENT_AXIS, "2015Q3", "81579323", REVENUE_QUARTER
        ),
        _fact(
            forecast_revenue["row_key"],
            FORECAST_AXIS,
            "2017Q1",
            "1000",
            FORECAST_REVENUE,
        ),
        _fact(sales["row_key"], FORECAST_AXIS, "2017Q1", "-5", f"{FORECAST}!J36"),
    ]
    periods = [quarter, forecast]

    gross_result = composed_ratio(
        "gross_margin",
        _margin("gross_profit", "revenue"),
        facts=facts,
        bindings=bindings,
        periods=periods,
    )
    operating = composed_ratio(
        "operating_margin",
        _margin("profit_from_sales", "revenue"),
        facts=facts,
        bindings=bindings,
        periods=periods,
    )

    (gross_row,) = [
        item for item in gross_result["rows"] if item["status"] == "computed"
    ]
    (operating_row,) = [
        item for item in operating["rows"] if item["status"] == "computed"
    ]
    assert _cells(gross_row, facts, bindings, periods) == {
        GROSS_QUARTER,
        REVENUE_QUARTER,
    }
    assert operating_row["axis_id"] == FORECAST_AXIS
    assert operating_row["value"] == Decimal("-0.0050000000")
    assert _cells(operating_row, facts, bindings, periods) == {
        f"{FORECAST}!J36",
        FORECAST_REVENUE,
    }


def test_alt_scenario_does_not_mix_with_the_base_pair():
    """Сценарий alt на том же блоке и с той же меткой периода в базовую пару не входит."""

    quarter = _period(
        STATEMENT_AXIS,
        "2015Q3",
        index=3,
        start=date(2015, 7, 1),
        end=date(2015, 9, 30),
        grain="quarter",
    )
    gross = _row(
        "gross_profit",
        f"{STATEMENT}|130|{QUARTER_BLOCK}",
        primary=True,
        path=QUARTER_PATH,
        label="Валовая прибыль",
    )
    revenue = _row(
        "revenue",
        f"{STATEMENT}|128|{QUARTER_BLOCK}",
        path=QUARTER_PATH,
        label="Выручка",
    )
    alt_revenue = _row(
        "revenue",
        f"{STATEMENT}|328|{QUARTER_BLOCK}",
        scenario="alt",
        path=QUARTER_PATH,
        label="Выручка",
    )
    forecast_revenue = _row(
        "revenue",
        f"{FORECAST}|32|{FORECAST_BLOCK}",
        primary=True,
        path=FORECAST,
        label="Выручка",
    )
    bindings = [gross, revenue, alt_revenue, forecast_revenue]
    facts = [
        _fact(gross["row_key"], STATEMENT_AXIS, "2015Q3", "30", GROSS_QUARTER),
        _fact(revenue["row_key"], STATEMENT_AXIS, "2015Q3", "100", REVENUE_QUARTER),
        _fact(
            alt_revenue["row_key"], STATEMENT_AXIS, "2015Q3", "10", f"{STATEMENT}!J328"
        ),
    ]

    result = composed_ratio(
        "gross_margin",
        _margin("gross_profit", "revenue"),
        facts=facts,
        bindings=bindings,
        periods=[quarter],
    )

    (row,) = [item for item in result["rows"] if item["status"] == "computed"]
    assert row["value"] == Decimal("0.3000000000")
    assert _cells(row, facts, bindings, [quarter]) == {GROSS_QUARTER, REVENUE_QUARTER}


def periods_of(*items: dict) -> list[dict]:
    return list(items)


def _two_quarter_pairs(*, profit_primary=True, revenue_primary=True, source="inferred"):
    periods = [
        _period(
            "History!r5",
            "2015Q3",
            index=3,
            start=date(2015, 7, 1),
            end=date(2015, 9, 30),
            grain="quarter",
        ),
        _period(
            "Plan!r9",
            "2015Q4",
            index=4,
            start=date(2015, 10, 1),
            end=date(2015, 12, 31),
            grain="quarter",
        ),
    ]
    bindings = [
        _row(
            "gross_profit",
            "History|17|block",
            primary=not profit_primary,
            path="History",
            label="Profit",
        ),
        _row("revenue", "History|14|block", path="History", label="Revenue"),
        _row(
            "gross_profit",
            "Plan|23|block",
            primary=profit_primary,
            path="Plan",
            label="Profit",
        ),
        _row(
            "revenue",
            "Plan|21|block",
            primary=revenue_primary,
            source=source,
            path="Plan",
            label="Revenue",
        ),
    ]
    facts = [
        _fact(bindings[0]["row_key"], "History!r5", "2015Q3", "30", "History!D17"),
        _fact(bindings[1]["row_key"], "History!r5", "2015Q3", "100", "History!D14"),
        _fact(bindings[2]["row_key"], "Plan!r9", "2015Q4", "50", "Plan!E23"),
        _fact(bindings[3]["row_key"], "Plan!r9", "2015Q4", "200", "Plan!E21"),
    ]
    return periods, bindings, facts


@pytest.mark.parametrize("profit_primary", [True, False])
def test_each_quarter_uses_its_only_complete_pair(profit_primary):
    periods, bindings, facts = _two_quarter_pairs(profit_primary=profit_primary)

    result = composed_ratio(
        "gross_margin",
        _margin("gross_profit", "revenue"),
        facts=facts,
        bindings=bindings,
        periods=periods,
    )

    rows = {row["period_id"]: row for row in result["rows"]}
    assert set(rows) == {"2015Q3", "2015Q4"}
    assert rows["2015Q3"]["value"] == Decimal("0.3")
    assert rows["2015Q4"]["value"] == Decimal("0.25")
    assert rows["2015Q3"]["components"] == {
        "numerator": ["History!D17"],
        "denominator": ["History!D14"],
    }
    assert rows["2015Q4"]["components"] == {
        "numerator": ["Plan!E23"],
        "denominator": ["Plan!E21"],
    }
    assert _cells(rows["2015Q3"], facts, bindings, periods) == {
        "History!D17",
        "History!D14",
    }
    assert _cells(rows["2015Q4"], facts, bindings, periods) == {"Plan!E23", "Plan!E21"}


def test_ambiguity_is_limited_to_the_overlapping_quarter():
    periods, bindings, facts = _two_quarter_pairs(profit_primary=False)
    periods.append({**periods[1], "axis_id": "History!r5", "timeline_id": "History!r5"})
    facts.extend(
        [
            _fact(bindings[0]["row_key"], "History!r5", "2015Q4", "60", "History!E17"),
            _fact(bindings[1]["row_key"], "History!r5", "2015Q4", "100", "History!E14"),
        ]
    )

    result = composed_ratio(
        "gross_margin",
        _margin("gross_profit", "revenue"),
        facts=facts,
        bindings=list(reversed(bindings)),
        periods=list(reversed(periods)),
    )

    assert result["status"] == "succeeded"
    assert len(result["rows"]) == 2
    rows = {row["period_id"]: row for row in result["rows"]}
    assert rows["2015Q3"]["value"] == Decimal("0.3")
    assert rows["2015Q4"]["status"] == "not_computed"
    assert rows["2015Q4"]["reason"] == "ambiguous_pair"
    assert rows["2015Q4"]["value"] is None


@pytest.mark.parametrize("source", ["confirmed", "profile"])
def test_pinned_revenue_leaves_a_diagnostic_for_its_uncovered_quarter(source):
    periods, bindings, facts = _two_quarter_pairs(source=source)

    result = composed_ratio(
        "gross_margin",
        _margin("gross_profit", "revenue"),
        facts=facts,
        bindings=bindings,
        periods=periods,
    )

    rows = {row["period_id"]: row for row in result["rows"]}
    assert rows["2015Q3"]["status"] == "missing_input"
    assert rows["2015Q3"]["reason"] == "no_binding"
    assert rows["2015Q4"]["value"] == Decimal("0.25")


def test_incomplete_primary_pair_does_not_displace_complete_pair():
    periods, bindings, facts = _two_quarter_pairs()
    periods.append({**periods[0], "axis_id": "Plan!r9", "timeline_id": "Plan!r9"})
    facts.append(_fact(bindings[2]["row_key"], "Plan!r9", "2015Q3", "50", "Plan!D23"))
    facts.append(_fact(bindings[3]["row_key"], "Plan!r9", "2015Q3", "", "Plan!D21"))

    result = composed_ratio(
        "gross_margin",
        _margin("gross_profit", "revenue"),
        facts=facts,
        bindings=bindings,
        periods=periods,
    )

    assert {row["period_id"]: row["value"] for row in result["rows"]} == {
        "2015Q3": Decimal("0.3"),
        "2015Q4": Decimal("0.25"),
    }


def test_primary_pair_with_incompatible_units_yields_to_complete_pair():
    periods, bindings, facts = _two_quarter_pairs()
    periods.append({**periods[0], "axis_id": "Plan!r9", "timeline_id": "Plan!r9"})
    facts.extend(
        [
            {
                **_fact(bindings[2]["row_key"], "Plan!r9", "2015Q3", "50", "Plan!D23"),
                "unit": "USD",
            },
            {
                **_fact(bindings[3]["row_key"], "Plan!r9", "2015Q3", "200", "Plan!D21"),
                "unit": "RUB",
            },
        ]
    )
    facts[0].update(
        unit="RUB", scale_factor="1000", value_dec="30", normalized_value="30000"
    )
    facts[1].update(
        unit="RUB", scale_factor="1", value_dec="100000", normalized_value="100000"
    )

    result = composed_ratio(
        "gross_margin",
        _margin("gross_profit", "revenue"),
        facts=facts,
        bindings=bindings,
        periods=periods,
    )

    rows = {row["period_id"]: row for row in result["rows"]}
    assert rows["2015Q3"]["value"] == Decimal("0.3")
    assert rows["2015Q3"]["axis_id"] == "History!r5"
    assert rows["2015Q4"]["value"] == Decimal("0.25")


def test_pair_with_different_row_currencies_is_refused():
    periods, bindings, facts = _two_quarter_pairs()
    bindings[0]["currency"] = "USD"
    bindings[1]["currency"] = "RUB"

    result = composed_ratio(
        "gross_margin",
        _margin("gross_profit", "revenue"),
        facts=facts,
        bindings=bindings,
        periods=periods,
    )

    rows = {row["period_id"]: row for row in result["rows"]}
    assert rows["2015Q3"]["reason"] == "unit_mismatch"
    assert rows["2015Q4"]["value"] == Decimal("0.25")


def test_same_quarter_label_with_different_dates_does_not_merge_calendars():
    periods, bindings, facts = _two_quarter_pairs(profit_primary=False)
    periods[1] = {**periods[1], "period_id": "2015Q3"}
    for fact in facts[2:]:
        fact["period_id"] = "2015Q3"

    result = composed_ratio(
        "gross_margin",
        _margin("gross_profit", "revenue"),
        facts=facts,
        bindings=bindings,
        periods=periods,
    )

    assert {(row["axis_id"], row["value"]) for row in result["rows"]} == {
        ("History!r5", Decimal("0.3")),
        ("Plan!r9", Decimal("0.25")),
    }


def test_matching_axis_and_period_are_insufficient_to_mix_quarter_and_ytd_inputs():
    periods, bindings, facts = _two_quarter_pairs(profit_primary=False)
    bindings[1]["is_primary"] = True
    bindings[1]["evidence"]["period_basis"] = "ytd"

    result = composed_ratio(
        "gross_margin",
        _margin("gross_profit", "revenue"),
        facts=facts[:2],
        bindings=bindings[:2],
        periods=periods[:1],
    )

    # The concept is available; only the calculation basis prevents the pair.
    assert result["rows"][0]["reason"] == "no_comparable_pair"


def test_ytd_pair_supplies_its_own_period_with_both_source_cells_per_operand():
    periods, bindings, facts = _two_quarter_pairs(profit_primary=False)
    for binding in bindings[2:]:
        binding["evidence"]["period_basis"] = "ytd"
    periods.append({**periods[0], "axis_id": "Plan!r9", "timeline_id": "Plan!r9"})
    periods.append(
        _period(
            "Plan!r9",
            "2015Q2",
            index=2,
            start=date(2015, 4, 1),
            end=date(2015, 6, 30),
            grain="quarter",
        )
    )
    facts.extend(
        [
            _fact(bindings[2]["row_key"], "Plan!r9", "2015Q3", "30", "Plan!D23"),
            _fact(bindings[3]["row_key"], "Plan!r9", "2015Q3", "100", "Plan!D21"),
            _fact(bindings[2]["row_key"], "Plan!r9", "2015Q2", "20", "Plan!C23"),
            _fact(bindings[3]["row_key"], "Plan!r9", "2015Q2", "50", "Plan!C21"),
        ]
    )

    result = composed_ratio(
        "gross_margin",
        _margin("gross_profit", "revenue"),
        facts=facts,
        bindings=bindings,
        periods=periods,
    )

    rows = {row["period_id"]: row for row in result["rows"]}
    assert rows["2015Q2"]["reason"] == "no_binding"
    assert rows["2015Q3"]["components"] == {
        "numerator": ["History!D17"],
        "denominator": ["History!D14"],
    }
    assert rows["2015Q4"]["value"] == Decimal("0.2")
    assert rows["2015Q4"]["components"] == {
        "numerator": ["Plan!E23", "Plan!D23"],
        "denominator": ["Plan!E21", "Plan!D21"],
    }
    assert _cells(rows["2015Q4"], facts, bindings, periods) == {
        "Plan!E23",
        "Plan!D23",
        "Plan!E21",
        "Plan!D21",
    }
