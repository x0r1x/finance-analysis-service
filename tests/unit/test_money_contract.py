"""Совместимость входов на границе периода и книги."""

from decimal import Decimal

import pytest

from finance_analysis.application.compare import Comparisons, _scenario_inputs
from finance_analysis.domain.calculation.cashflow.net_cash_flow import net_cash_flow

PERIOD = {
    "axis_id": "a",
    "period_id": "Y1",
    "period_index": 1,
    "timeline_id": "t",
    "grain": "year",
}


def _fact(raw, currency="RUB", **fields):
    return {
        "axis_id": "a",
        "period_id": "Y1",
        "row_key": "sales",
        "unit": "money",
        "currency": currency,
        "value_dec": raw,
        "normalized_value": raw,
        "value_status": "cached",
        "scale_factor": 1,
        **fields,
    }


def _binding(concept="revenue", key="sales"):
    return {
        "effective_concept": concept,
        "row_key": key,
        "binding_key": key,
        "is_primary": True,
        "source": "inferred",
        "status": "bound",
        "sheet": "ОДДС",
    }


def _compare(left, right):
    def side(facts):
        return {"periods": [PERIOD], "facts": facts, "bindings": [_binding()]}

    return Comparisons._concept_deltas(side(left), side(right))


@pytest.mark.parametrize(
    ("other", "reason"),
    [
        (_fact("350", "USD"), "currency_conflict"),
        (_fact("300", "USD"), "currency_conflict"),
        (_fact("300", None), "currency_unconfirmed"),
        (_fact("300", None, unit="count"), "unit_mismatch"),
        (_fact("9", scale_factor=1000, normalized_value="700"), "scale_conflict"),
        (
            _fact("300", scale_factor=None, normalized_value_supplied=False),
            "scale_unconfirmed",
        ),
    ],
)
def test_compare_checks_units_even_for_equal_numbers(other, reason):
    for left, right in (([_fact("300")], [other]), ([other], [_fact("300")])):
        (row,) = _compare(left, right)
        assert row["delta_abs"] is row["delta_pct"] is None
        assert row["reason"] == reason


@pytest.mark.parametrize("supplied", [True, False, None])
def test_compare_scales_once_and_preserves_original_label(supplied):
    left = _fact(
        "7",
        "xyz",
        scale_factor=1000,
        normalized_value="7000" if supplied else "7",
        normalized_value_supplied=supplied,
    )
    (row,) = _compare([left], [_fact("7700", "XYZ")])
    assert (row["base"], row["other"], row["delta_abs"], row["delta_pct"]) == (
        "7000",
        "7700",
        "700",
        "0.1",
    )
    assert row["base_currency"] == "xyz"
    assert row["other_currency"] == "XYZ"


def test_compare_never_adds_mixed_currencies_on_one_side():
    (row,) = _compare([_fact("200"), _fact("30", "USD")], [_fact("230")])
    assert row["base"] is row["delta_abs"] is row["delta_pct"] is None
    assert row["reason"] == "currency_conflict"


def test_compare_ignores_unchanged_blanks_but_retains_explicit_zero():
    empty = _fact(None, value_status="empty")
    zero = _fact(None, value_status="zero_explicit")
    assert _compare([empty], [empty]) == []
    (row,) = _compare([empty], [zero])
    assert (row["base"], row["other"], row["delta_abs"]) == (None, "0", None)


def test_compare_does_not_multiply_a_computed_metric_again():
    def side(value):
        return {
            "periods": [PERIOD],
            "rows": [
                {
                    **PERIOD,
                    "metric": "ncf",
                    "status": "computed",
                    "value": Decimal(value),
                    "unit": "money",
                    "currency": "USD",
                    "scale_factor": 1000,
                }
            ],
        }

    (row,) = Comparisons._metric_deltas(side("2000"), side("3000"))
    assert (row["base"], row["other"], row["delta_abs"]) == ("2000", "3000", "1000")


@pytest.mark.parametrize(
    ("amount", "expected"), [("0.015", "75"), ("0.000001", "60.001")]
)
def test_ncf_keeps_legacy_normalized_only_and_scales_exactly_once(amount, expected):
    names = ("operating_cash_flow", "investing_cash_flow", "financing_cash_flow")
    facts = [
        _fact(
            "0.1",
            scale_factor=1000,
            normalized_value="100",
            normalized_value_supplied=True,
        ),
        _fact(None, scale_factor=None, normalized_value="-40"),
        _fact(amount, scale_factor=1000, normalized_value_supplied=False),
    ]
    for key, fact in zip(names, facts, strict=True):
        fact["row_key"] = key
    result = net_cash_flow(
        facts=facts, bindings=[_binding(k, k) for k in names], periods=[PERIOD]
    )
    (row,) = result["rows"]
    assert (row["value"], row["currency"]) == (Decimal(expected), "RUB")


def test_scenario_inputs_use_row_metadata():
    left = {**PERIOD, "period_key_base": "2026"}
    right = {**left, "period_id": "Y2", "period_index": 2}
    facts = [
        _fact("7", scale_factor=1000, normalized_value_supplied=False),
        _fact("14", "USD", period_id="Y2", scale_factor=1000, normalized_value="14000"),
    ]
    rows = [
        {"row_key": "sales", "unit": "money", "scale_factor": 1000, "currency": "RUB"}
    ]
    (mixed,) = _scenario_inputs(facts, rows, [left], [right])
    assert mixed["reason"] == "currency_conflict"
    assert mixed["delta_abs"] is mixed["delta_pct"] is None
    for fact in facts:
        del fact["currency"], fact["unit"], fact["scale_factor"]
    (matched,) = _scenario_inputs(facts, rows, [left], [right])
    assert matched["delta_pct"] == "1"
    assert Decimal(matched["other"]) == 2 * Decimal(matched["base"])


def test_comparing_ncf_keeps_the_metric_currency_and_ratios_still_compare():
    def side(currency, value):
        row = {
            **PERIOD,
            "metric": "ncf",
            "value": Decimal(value),
            "unit": "money",
            "currency": currency,
            "status": "computed",
        }
        ratio = {
            **PERIOD,
            "metric": "dscr",
            "value": Decimal(value),
            "status": "computed",
        }
        return {"periods": [PERIOD], "rows": [row, ratio]}

    rows = Comparisons._metric_deltas(side("RUB", "2"), side("USD", "3"))
    by_name = {row["metric"]: row for row in rows}
    assert by_name["ncf"]["delta_abs"] is by_name["ncf"]["delta_pct"] is None
    assert by_name["ncf"]["reason"] == "currency_conflict"
    assert by_name["dscr"]["delta_pct"] == "0.5"


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"currency": "USD"}, "currency_conflict"),
        ({"currency": None}, "currency_unconfirmed"),
        ({"unit": "count", "currency": None}, "unit_mismatch"),
        (
            {"scale_factor": None, "normalized_value_supplied": False},
            "scale_unconfirmed",
        ),
    ],
)
def test_ncf_refusal_is_local_to_the_period(fields, reason):
    names = ("operating_cash_flow", "investing_cash_flow", "financing_cash_flow")
    periods = [PERIOD, {**PERIOD, "period_id": "Y2", "period_index": 2}]
    facts = [
        _fact(
            value, row_key=key, period_id=period["period_id"], cell_id=f"ОДДС!{col}{i}"
        )
        for col, period in zip(("B", "C"), periods, strict=True)
        for i, (key, value) in enumerate(
            zip(names, ("110", "-20", "5"), strict=True), 2
        )
    ]
    facts[1].update(fields)
    result = net_cash_flow(
        facts=list(reversed(facts)),
        bindings=[_binding(k, k) for k in names],
        periods=periods,
    )
    bad, good = result["rows"]
    assert bad["value"] is None
    assert (bad["status"], bad["reason"]) == ("not_computed", reason)
    assert bad["inputs"] == list(names)
    assert (good["value"], good["currency"]) == (Decimal(95), "RUB")
