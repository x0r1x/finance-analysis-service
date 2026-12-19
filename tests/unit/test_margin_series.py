"""Сопоставимая пара чистой и операционной маржи по каждому периоду.

На АШАНе основная выручка — прогнозная строка «Денежные потоки|32».
Исторический квартал при этом есть в РСБУ. Выбор пары не должен зависеть
от порядка строк и от физического адреса.
"""

from datetime import date
from decimal import Decimal

import pytest

from finance_analysis.domain.calculation import ratio_cells
from finance_analysis.domain.calculation.composed_ratio import composed_ratio
from finance_analysis.domain.calculation.coverage.engine.metrics import quantize_ratio
from finance_analysis.domain.model_types import Composed, Side

STATEMENT = "Фин отчетность РСБУ"
STATEMENT_AXIS = f"{STATEMENT}!r24"
QUARTER_BLOCK = f"{STATEMENT}!r127"
QUARTER_PATH = f"{STATEMENT} › Изменения ОПиУ за кв."
FORECAST = "Денежные потоки"
FORECAST_AXIS = f"{FORECAST}!r31"
FORECAST_BLOCK = FORECAST_AXIS
NET_QUARTER = f"{STATEMENT}!J144"
SALES_QUARTER = f"{STATEMENT}!J133"
REVENUE_QUARTER = f"{STATEMENT}!J128"
FORECAST_REVENUE = f"{FORECAST}!J32"
AUCHAN_NET = quantize_ratio(Decimal(3_591_649) / Decimal(81_579_323))


def _period(
    axis: str,
    period_id: str,
    *,
    index: int,
    start: date,
    end: date,
    grain: str = "quarter",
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
    currency: str | None = None,
) -> dict:
    row = {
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
    if currency is not None:
        row["currency"] = currency
    return row


def _fact(
    row_key: str, axis: str, period_id: str, value: str, cell: str, **extra
) -> dict:
    return {
        "row_key": row_key,
        "axis_id": axis,
        "period_id": period_id,
        "normalized_value": value,
        "cell_id": cell,
        **extra,
    }


def _margin(numerator: str) -> Composed:
    return Composed(Side((numerator,), ()), Side(("revenue",), ()), "period")


def _cells(
    row: dict, facts: list[dict], bindings: list[dict], periods: list[dict]
) -> set[str]:
    return {
        fact["cell_id"]
        for fact in ratio_cells(row, facts, bindings, periods, frozenset())
    }


def _auchan_bindings(
    *, profit: str, profit_key: str, profit_label: str, profit_primary: bool = False
):
    quarter = _period(
        STATEMENT_AXIS, "2015Q3", index=3, start=date(2015, 7, 1), end=date(2015, 9, 30)
    )
    forecast = _period(
        FORECAST_AXIS,
        "2015Q4",
        index=4,
        start=date(2015, 10, 1),
        end=date(2015, 12, 31),
    )
    statement_profit = _row(
        profit,
        profit_key,
        primary=profit_primary,
        path=QUARTER_PATH,
        label=profit_label,
    )
    statement_revenue = _row(
        "revenue",
        f"{STATEMENT}|128|{QUARTER_BLOCK}",
        path=QUARTER_PATH,
        label="Выручка",
    )
    forecast_profit = _row(
        profit,
        f"{FORECAST}|40|{FORECAST_BLOCK}",
        primary=True,
        path=FORECAST,
        label=profit_label,
    )
    forecast_revenue = _row(
        "revenue",
        f"{FORECAST}|32|{FORECAST_BLOCK}",
        primary=True,
        path=FORECAST,
        label="Выручка",
    )
    return (
        quarter,
        forecast,
        [forecast_revenue, forecast_profit, statement_revenue, statement_profit],
    )


def test_auchan_2015q3_net_margin_uses_the_statement_pair():
    """АШАН, 2015Q3: J144/J128 = 3 591 649 / 81 579 323 ≈ 4,40%. Прогнозная выручка остаётся основной."""

    quarter, forecast, bindings = _auchan_bindings(
        profit="net_income",
        profit_key=f"{STATEMENT}|144|{QUARTER_BLOCK}",
        profit_label="Чистая прибыль",
    )
    forecast_revenue = bindings[0]
    facts = [
        _fact(bindings[3]["row_key"], STATEMENT_AXIS, "2015Q3", "3591649", NET_QUARTER),
        _fact(
            bindings[2]["row_key"],
            STATEMENT_AXIS,
            "2015Q3",
            "81579323",
            REVENUE_QUARTER,
        ),
        _fact(bindings[1]["row_key"], FORECAST_AXIS, "2015Q4", "10", f"{FORECAST}!J40"),
        _fact(
            forecast_revenue["row_key"],
            FORECAST_AXIS,
            "2015Q4",
            "1000",
            FORECAST_REVENUE,
        ),
    ]
    periods = [forecast, quarter]

    result = composed_ratio(
        "net_margin",
        _margin("net_income"),
        facts=facts,
        bindings=list(reversed(bindings)),
        periods=periods,
    )

    assert forecast_revenue["is_primary"] is True
    assert bindings[2]["is_primary"] is False
    rows = {row["period_id"]: row for row in result["rows"]}
    assert rows["2015Q3"]["status"] == "computed"
    assert rows["2015Q3"]["axis_id"] == STATEMENT_AXIS
    assert rows["2015Q3"]["value"] == AUCHAN_NET
    assert _cells(rows["2015Q3"], facts, bindings, periods) == {
        NET_QUARTER,
        REVENUE_QUARTER,
    }
    assert rows["2015Q4"]["axis_id"] == FORECAST_AXIS
    assert rows["2015Q4"]["value"] == Decimal("0.0100000000")


def test_operating_margin_uses_profit_from_sales_not_the_label_or_forecast_revenue():
    """Строка 133 входит в расчёт только как profit_from_sales. Подпись сама понятие не заменяет."""

    quarter, forecast, bindings = _auchan_bindings(
        profit="profit_from_sales",
        profit_key=f"{STATEMENT}|133|{QUARTER_BLOCK}",
        profit_label="Прибыль (убыток) от реализации",
    )
    decoy = _row(
        "operating_profit",
        f"{STATEMENT}|133b|{QUARTER_BLOCK}",
        path=QUARTER_PATH,
        label="Прибыль (убыток) от реализации",
    )
    bindings.append(decoy)
    facts = [
        _fact(
            bindings[3]["row_key"], STATEMENT_AXIS, "2015Q3", "8000000", SALES_QUARTER
        ),
        _fact(
            bindings[2]["row_key"],
            STATEMENT_AXIS,
            "2015Q3",
            "81579323",
            REVENUE_QUARTER,
        ),
        _fact(decoy["row_key"], STATEMENT_AXIS, "2015Q3", "1", f"{STATEMENT}!J133b"),
        _fact(bindings[1]["row_key"], FORECAST_AXIS, "2015Q4", "4", f"{FORECAST}!J40"),
        _fact(
            bindings[0]["row_key"], FORECAST_AXIS, "2015Q4", "1000", FORECAST_REVENUE
        ),
    ]

    result = composed_ratio(
        "operating_margin",
        _margin("profit_from_sales"),
        facts=facts,
        bindings=bindings,
        periods=[quarter, forecast],
    )

    rows = {row["period_id"]: row for row in result["rows"]}
    assert rows["2015Q3"]["value"] == quantize_ratio(
        Decimal(8_000_000) / Decimal(81_579_323)
    )
    assert _cells(rows["2015Q3"], facts, bindings, [quarter, forecast]) == {
        SALES_QUARTER,
        REVENUE_QUARTER,
    }
    assert f"{STATEMENT}!J133b" not in _cells(
        rows["2015Q3"], facts, bindings, [quarter, forecast]
    )
    assert rows["2015Q4"]["axis_id"] == FORECAST_AXIS
    assert bindings[0]["is_primary"] is True


def test_sales_profit_label_without_profit_from_sales_stays_unbound():
    """Та же подпись, привязанная к operating_profit, формулу операционной маржи не открывает."""

    quarter = _period(
        STATEMENT_AXIS, "2015Q3", index=3, start=date(2015, 7, 1), end=date(2015, 9, 30)
    )
    labeled = _row(
        "operating_profit",
        f"{STATEMENT}|133|{QUARTER_BLOCK}",
        primary=True,
        path=QUARTER_PATH,
        label="Прибыль (убыток) от реализации",
    )
    revenue = _row(
        "revenue",
        f"{STATEMENT}|128|{QUARTER_BLOCK}",
        primary=True,
        path=QUARTER_PATH,
        label="Выручка",
    )
    result = composed_ratio(
        "operating_margin",
        _margin("profit_from_sales"),
        facts=[
            _fact(
                labeled["row_key"], STATEMENT_AXIS, "2015Q3", "8000000", SALES_QUARTER
            ),
            _fact(
                revenue["row_key"],
                STATEMENT_AXIS,
                "2015Q3",
                "81579323",
                REVENUE_QUARTER,
            ),
        ],
        bindings=[labeled, revenue],
        periods=[quarter],
    )

    assert result["rows"] == []
    assert result["needs_input"] == [
        {"kind": "concept", "reason": "concept_unknown", "subject": "profit_from_sales"}
    ]


def _two_axes(concept: str, *, source: str = "inferred", currency: str | None = None):
    periods = [
        _period(
            "History!r5",
            "2015Q3",
            index=3,
            start=date(2015, 7, 1),
            end=date(2015, 9, 30),
        ),
        _period(
            "Plan!r9",
            "2015Q4",
            index=4,
            start=date(2015, 10, 1),
            end=date(2015, 12, 31),
        ),
    ]
    bindings = [
        _row(concept, "Plan|40|block", primary=True, path="Plan", label="Profit"),
        _row(
            "revenue",
            "Plan|32|block",
            primary=True,
            source=source,
            path="Plan",
            label="Revenue",
        ),
        _row(
            concept,
            "History|17|block",
            path="History",
            label="Profit",
            currency=currency,
        ),
        _row(
            "revenue",
            "History|14|block",
            path="History",
            label="Revenue",
            currency=currency,
        ),
    ]
    facts = [
        _fact(bindings[0]["row_key"], "Plan!r9", "2015Q4", "50", "Plan!E40"),
        _fact(bindings[1]["row_key"], "Plan!r9", "2015Q4", "200", "Plan!E32"),
        _fact(bindings[2]["row_key"], "History!r5", "2015Q3", "30", "History!D17"),
        _fact(bindings[3]["row_key"], "History!r5", "2015Q3", "100", "History!D14"),
    ]
    return periods, bindings, facts


@pytest.mark.parametrize(
    ("metric", "concept"),
    [("net_margin", "net_income"), ("operating_margin", "profit_from_sales")],
)
def test_each_quarter_uses_its_only_complete_pair(metric, concept):
    periods, bindings, facts = _two_axes(concept)

    result = composed_ratio(
        metric,
        _margin(concept),
        facts=list(reversed(facts)),
        bindings=list(reversed(bindings)),
        periods=periods,
    )

    rows = {row["period_id"]: row for row in result["rows"]}
    assert rows["2015Q3"]["value"] == Decimal("0.3")
    assert rows["2015Q3"]["components"] == {
        "numerator": ["History!D17"],
        "denominator": ["History!D14"],
    }
    assert rows["2015Q4"]["value"] == Decimal("0.25")
    assert rows["2015Q4"]["axis_id"] == "Plan!r9"
    assert bindings[1]["is_primary"] is True


def test_reordered_addresses_follow_coverage_not_position():
    """Другие адреса и обратный порядок строк оставляют ту же пару и то же число."""

    periods, bindings, facts = _two_axes("net_income")
    moved = []
    for fact in facts:
        if fact["cell_id"] == "History!D17":
            moved.append({**fact, "cell_id": "Other!Z9"})
        elif fact["cell_id"] == "History!D14":
            moved.append({**fact, "cell_id": "Other!A1"})
        else:
            moved.append(fact)

    result = composed_ratio(
        "net_margin",
        _margin("net_income"),
        facts=moved,
        bindings=list(reversed(bindings)),
        periods=list(reversed(periods)),
    )

    rows = {row["period_id"]: row for row in result["rows"]}
    assert rows["2015Q3"]["value"] == Decimal("0.3")
    assert rows["2015Q3"]["components"] == {
        "numerator": ["Other!Z9"],
        "denominator": ["Other!A1"],
    }
    assert rows["2015Q4"]["value"] == Decimal("0.25")


def test_ambiguity_is_limited_to_the_overlapping_quarter():
    periods, bindings, facts = _two_axes("net_income")
    other_profit = _row(
        "net_income",
        "History|90|other",
        path="History › Прочий периметр",
        label="Profit",
    )
    other_revenue = _row(
        "revenue", "History|80|other", path="History › Прочий периметр", label="Revenue"
    )
    facts.extend(
        [
            _fact(other_profit["row_key"], "History!r5", "2015Q3", "10", "History!D90"),
            _fact(
                other_revenue["row_key"], "History!r5", "2015Q3", "100", "History!D80"
            ),
        ]
    )

    result = composed_ratio(
        "net_margin",
        _margin("net_income"),
        facts=facts,
        bindings=[*bindings, other_profit, other_revenue],
        periods=periods,
    )

    rows = {row["period_id"]: row for row in result["rows"]}
    assert rows["2015Q3"]["status"] == "not_computed"
    assert rows["2015Q3"]["reason"] == "ambiguous_pair"
    assert rows["2015Q3"]["value"] is None
    assert rows["2015Q4"]["value"] == Decimal("0.25")
    assert result["status"] == "succeeded"


@pytest.mark.parametrize("source", ["confirmed", "profile"])
def test_pinned_revenue_leaves_a_diagnostic_for_its_uncovered_quarter(source):
    periods, bindings, facts = _two_axes("net_income", source=source)

    result = composed_ratio(
        "net_margin",
        _margin("net_income"),
        facts=facts,
        bindings=bindings,
        periods=periods,
    )

    rows = {row["period_id"]: row for row in result["rows"]}
    assert rows["2015Q3"]["status"] == "missing_input"
    assert rows["2015Q3"]["reason"] == "no_binding"
    assert rows["2015Q3"]["value"] is None
    assert rows["2015Q4"]["value"] == Decimal("0.25")
    assert bindings[1]["is_primary"] is True


def test_different_currencies_refuse_only_the_mismatched_quarter():
    periods, bindings, facts = _two_axes("profit_from_sales", currency="RUB")
    bindings[2]["currency"] = "USD"
    bindings[3]["currency"] = "RUB"

    result = composed_ratio(
        "operating_margin",
        _margin("profit_from_sales"),
        facts=facts,
        bindings=bindings,
        periods=periods,
    )

    rows = {row["period_id"]: row for row in result["rows"]}
    assert rows["2015Q3"]["reason"] == "unit_mismatch"
    assert rows["2015Q3"]["value"] is None
    assert rows["2015Q4"]["value"] == Decimal("0.25")


def test_compatible_scales_use_the_common_normalized_amounts():
    periods, bindings, facts = _two_axes("net_income")
    periods.append({**periods[0], "axis_id": "Plan!r9", "timeline_id": "Plan!r9"})
    facts.extend(
        [
            {
                **_fact(bindings[0]["row_key"], "Plan!r9", "2015Q3", "50", "Plan!D40"),
                "unit": "USD",
            },
            {
                **_fact(bindings[1]["row_key"], "Plan!r9", "2015Q3", "200", "Plan!D32"),
                "unit": "RUB",
            },
        ]
    )
    facts[2].update(
        unit="RUB", scale_factor="1000", value_dec="30", normalized_value="30000"
    )
    facts[3].update(
        unit="RUB", scale_factor="1", value_dec="100000", normalized_value="100000"
    )

    result = composed_ratio(
        "net_margin",
        _margin("net_income"),
        facts=facts,
        bindings=bindings,
        periods=periods,
    )

    rows = {row["period_id"]: row for row in result["rows"]}
    assert rows["2015Q3"]["value"] == Decimal("0.3")
    assert rows["2015Q3"]["axis_id"] == "History!r5"
    assert rows["2015Q4"]["value"] == Decimal("0.25")


def test_ytd_subtraction_keeps_four_source_cells_on_the_covering_pair():
    periods, bindings, facts = _two_axes("net_income")
    for binding in bindings[:2]:
        binding["evidence"]["period_basis"] = "ytd"
    periods.append(
        _period(
            "Plan!r9", "2015Q3", index=3, start=date(2015, 7, 1), end=date(2015, 9, 30)
        )
    )
    facts.extend(
        [
            _fact(bindings[0]["row_key"], "Plan!r9", "2015Q3", "30", "Plan!D40"),
            _fact(bindings[1]["row_key"], "Plan!r9", "2015Q3", "100", "Plan!D32"),
        ]
    )

    result = composed_ratio(
        "net_margin",
        _margin("net_income"),
        facts=facts,
        bindings=bindings,
        periods=periods,
    )

    rows = {row["period_id"]: row for row in result["rows"]}
    assert rows["2015Q3"]["value"] == Decimal("0.3")
    assert rows["2015Q3"]["components"] == {
        "numerator": ["History!D17"],
        "denominator": ["History!D14"],
    }
    assert rows["2015Q4"]["value"] == Decimal("0.2")
    assert rows["2015Q4"]["components"] == {
        "numerator": ["Plan!E40", "Plan!D40"],
        "denominator": ["Plan!E32", "Plan!D32"],
    }


async def test_late_axis_start_keeps_previous_ytd_missing_beside_another_primary():
    """Пропуск предыдущего квартала остаётся previous_ytd_missing, даже если другая ось уже основная."""

    from tests.unit.test_composed_definition import _metrics

    q2 = _period(
        "History!r5", "2015Q3", index=3, start=date(2015, 7, 1), end=date(2015, 9, 30)
    )
    q4 = _period(
        "History!r5", "2015Q4", index=4, start=date(2015, 10, 1), end=date(2015, 12, 31)
    )
    plan = _period(
        "Plan!r9", "2016Q1", index=1, start=date(2016, 1, 1), end=date(2016, 3, 31)
    )
    ytd = {"period_basis": "ytd", "period_basis_source": "header"}
    history_profit = _row(
        "net_income", "History|17|block", path="History", label="Profit"
    )
    history_revenue = _row(
        "revenue", "History|14|block", path="History", label="Revenue"
    )
    plan_profit = _row(
        "net_income", "Plan|40|block", primary=True, path="Plan", label="Profit"
    )
    plan_revenue = _row(
        "revenue", "Plan|32|block", primary=True, path="Plan", label="Revenue"
    )
    for binding in (history_profit, history_revenue):
        binding["evidence"] = ytd
    facts = [
        _fact(history_profit["row_key"], "History!r5", "2015Q3", "50", "History!D17"),
        _fact(history_revenue["row_key"], "History!r5", "2015Q3", "300", "History!D14"),
        _fact(history_profit["row_key"], "History!r5", "2015Q4", "80", "History!E17"),
        _fact(history_revenue["row_key"], "History!r5", "2015Q4", "400", "History!E14"),
        _fact(plan_profit["row_key"], "Plan!r9", "2016Q1", "5", "Plan!B40"),
        _fact(plan_revenue["row_key"], "Plan!r9", "2016Q1", "100", "Plan!B32"),
    ]

    got = await _metrics(
        ["net_margin"],
        facts=facts,
        bindings=[plan_revenue, plan_profit, history_revenue, history_profit],
        periods=[q2, q4, plan],
    )

    rows = {row["period_id"]: row for row in got["rows"]}
    assert rows["2015Q3"]["status"] == "missing_input"
    assert rows["2015Q3"]["reason"] == "no_binding"
    assert rows["2016Q1"]["value"] == Decimal("0.05")
    (evidence,) = got["evidences"]
    gap = next(item for item in evidence.period_results if item.period_id == "2015Q3")
    assert gap.steps
    assert all(
        step.parameters["reason"] == "previous_ytd_missing" for step in gap.steps
    )
    used = {
        item.cell_id for item in evidence.fact_uses if item.result_period_id == "2015Q4"
    }
    assert used == {"History!D17", "History!E17", "History!D14", "History!E14"}


async def test_quarterly_trace_does_not_cite_the_ytd_row_on_the_same_calendar():
    """Квартальная пара и накопительная на одной оси не смешиваются в трассе."""

    from tests.unit.test_composed_definition import _metrics

    axis = "Sheet!r1"
    q2 = _period(axis, "2015Q2", index=2, start=date(2015, 4, 1), end=date(2015, 6, 30))
    q3 = _period(axis, "2015Q3", index=3, start=date(2015, 7, 1), end=date(2015, 9, 30))
    profit_q = _row(
        "net_income", "Sheet|17|q", primary=True, path="Sheet › Квартал", label="Profit"
    )
    revenue_q = _row(
        "revenue", "Sheet|14|q", primary=True, path="Sheet › Квартал", label="Revenue"
    )
    profit_y = _row(
        "net_income",
        "Sheet|41|y",
        basis="ytd",
        path="Sheet › Накоплено",
        label="Profit",
    )
    revenue_y = _row(
        "revenue", "Sheet|25|y", basis="ytd", path="Sheet › Накоплено", label="Revenue"
    )
    facts = [
        _fact(profit_q["row_key"], axis, "2015Q3", "30", "Q!D17"),
        _fact(revenue_q["row_key"], axis, "2015Q3", "100", "Q!D14"),
        _fact(profit_y["row_key"], axis, "2015Q2", "20", "Y!C41"),
        _fact(revenue_y["row_key"], axis, "2015Q2", "40", "Y!C25"),
        _fact(profit_y["row_key"], axis, "2015Q3", "90", "Y!D41"),
        _fact(revenue_y["row_key"], axis, "2015Q3", "200", "Y!D25"),
    ]

    got = await _metrics(
        ["net_margin"],
        facts=facts,
        bindings=[profit_y, revenue_y, profit_q, revenue_q],
        periods=[q2, q3],
    )

    row = next(item for item in got["rows"] if item["period_id"] == "2015Q3")
    assert row["value"] == Decimal("0.3")
    assert row["components"] == {"numerator": ["Q!D17"], "denominator": ["Q!D14"]}
    (evidence,) = got["evidences"]
    used = {
        item.cell_id for item in evidence.fact_uses if item.result_period_id == "2015Q3"
    }
    assert used == {"Q!D17", "Q!D14"}
    period = next(
        item for item in evidence.period_results if item.period_id == "2015Q3"
    )
    assert [step.operation for step in period.steps] == [
        "numerator_assembly",
        "denominator_assembly",
        "ratio",
    ]
