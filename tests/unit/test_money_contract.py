"""Совместимость входов на границе периода и книги."""

from decimal import Decimal

import pytest

from finance_analysis.application.compare import Comparisons, _scenario_inputs
from finance_analysis.application.queries import _evaluate_expression
from finance_analysis.domain.calculation.cashflow.net_cash_flow import net_cash_flow
from finance_analysis.domain.kernel import parse_expression
from finance_analysis.domain.kernel.currency import read_amount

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


def _flows(factor, financing=None):
    names = ("operating_cash_flow", "investing_cash_flow", "financing_cash_flow")
    facts = [
        _fact(value, scale_factor=factor, normalized_value_supplied=False)
        for value in ("110", "-20")
    ]
    facts.append(
        dict(financing)
        if financing is not None
        else _fact("5", scale_factor=factor, normalized_value_supplied=False)
    )
    for name, fact in zip(names, facts, strict=True):
        fact["row_key"] = name
    data = {
        "facts": facts,
        "bindings": [_binding(k, k) for k in names],
        "periods": [PERIOD],
    }
    return {**data, "rows": net_cash_flow(**data)["rows"]}


@pytest.mark.parametrize("left_factor", [None, 1])
def test_ncf_and_component_deltas_agree_on_scale(left_factor):
    left, right = _flows(left_factor), _flows(1000)
    for a, b, sign in ((left, right, 1), (right, left, -1)):
        (metric,) = Comparisons._metric_deltas(a, b)
        concepts = Comparisons._concept_deltas(a, b)
        assert len(concepts) == 3
        if left_factor is None:
            for item in [*concepts, metric]:
                assert item["delta_abs"] is item["delta_pct"] is None
                assert item["reason"] == "scale_unconfirmed"
        else:
            assert (
                Decimal(metric["delta_abs"])
                == sum(Decimal(c["delta_abs"]) for c in concepts)
                == sign * 94905
            )


def _expr(facts, text="a+b+c"):
    return _evaluate_expression(
        parse_expression(text),
        {name: read_amount(fact) for name, fact in zip("abc", facts, strict=True)},
    )


@pytest.mark.parametrize("supplied", [True, False, None])
@pytest.mark.parametrize(
    ("raw", "stored", "expected"),
    [
        ("0.000001", "0.000001", "90.001"),
        ("1.23456789", "1.234568", "1324.56789"),
    ],
)
def test_ncf_and_expression_scale_projection_copy_once(supplied, raw, stored, expected):
    side = _flows(
        1,
        _fact(
            raw,
            scale_factor=1000,
            normalized_value=stored,
            normalized_value_supplied=supplied,
        ),
    )
    assert (
        side["rows"][0]["value"]
        == Decimal(_expr(side["facts"])["result"])
        == Decimal(expected)
    )


@pytest.mark.parametrize("supplied", [True, None])
def test_unexplained_normalization_is_not_mixed_with_unscaled_copies(supplied):
    unknown = _fact(
        "7",
        scale_factor=None,
        normalized_value="7000",
        normalized_value_supplied=supplied,
    )
    side = _flows(None, unknown)
    row = side["rows"][0]
    assert row["value"] is None
    for ordered in (side["facts"], reversed(side["facts"])):
        expression = _expr(ordered)
        assert expression["result"] is None
        assert row["reason"] == expression["reason"] == "scale_unconfirmed"
    (delta,) = _compare([unknown], [_fact("10", scale_factor=None)])
    assert delta["delta_abs"] is delta["delta_pct"] is None
    assert delta["reason"] == "scale_unconfirmed"


@pytest.mark.parametrize("text", ["a/b+c", "c+a/b", "a*b+c", "(a/b-c)*b"])
def test_money_cannot_be_added_to_a_ratio_or_product(text):
    result = _expr(_flows(1000)["facts"], text)
    assert result["result"] is None
    assert result["status"] == "unit_mismatch"


@pytest.mark.parametrize(
    ("text", "expected", "unit"),
    [
        ("a/b*c", "-27.5", "money"),
        ("a+b*10", "-90", "money"),
        ("c+1", "6", "money"),
        ("(a+b)/c", "18", None),
    ],
)
def test_ratios_and_integer_literals_keep_their_dimensions(text, expected, unit):
    result = _expr(_flows(1000)["facts"], text)
    assert (result["result"], result["unit"]) == (expected, unit)


def test_compare_price_per_distinct_units():
    prices = [_fact("54", "EUR", unit="price", unit_per=per) for per in ("MWh", "MW")]
    (row,) = _compare([prices[0]], [prices[1]])
    assert row["delta_abs"] is row["delta_pct"] is None
    assert row["reason"] == "unit_mismatch"
    assert not _compare([prices[0]], [prices[0]])


@pytest.mark.parametrize(
    ("raw", "norm"), [("1.2345678901", "1234567.890123"), ("0", "0.000040")]
)
def test_legacy_quantization_accounts_for_both_decimal_columns(raw, norm):
    fact = _fact(
        raw,
        scale_factor=1_000_000,
        normalized_value=norm,
        normalized_value_supplied=True,
    )
    assert read_amount(fact).value == Decimal(norm)
    fact["normalized_value"] = Decimal(norm) + Decimal("0.0001")
    assert read_amount(fact).problem == "scale_conflict"


def test_dimensionless_products_keep_their_value():
    facts = [_fact(v, None, unit="count") for v in ("2", "3", "4")]
    assert _expr(facts, "a*b*c")["result"] == "24"


@pytest.mark.parametrize(
    ("raw", "factor", "stored"),
    [
        ("123456.789012345", 10**6, "123456789012.345001"),
        ("-123456.789012345", 10**6, "-123456789012.345001"),
        ("10000.0000000000006", 10**6, "10000000000.000000"),
        ("20.000000000000001", 10**9, "20000000000.000000"),
        ("135.123456789012", 10**9, "135123456789.012009"),
        ("100000000.12345678", 1000, "100000000123.456772"),
        ("12345678901.0000006", 1, "12345678901.000000"),
    ],
)
def test_fcb_normalization_and_exact_decimal_are_distinct_valid_sources(
    raw, factor, stored
):
    fact = _fact(
        Decimal(raw).quantize(Decimal("1e-10")),
        value_raw=raw,
        scale_factor=factor,
        normalized_value=Decimal(stored),
        normalized_value_supplied=True,
    )
    amount = read_amount(fact)
    assert (amount.raw, amount.value) == (Decimal(raw), Decimal(stored))
    assert _flows(1, fact)["rows"][0]["value"] == Decimal(stored) + 90
    exact = Decimal(raw) * factor
    fact["normalized_value"] = exact
    assert read_amount(fact).value == exact
    fact["normalized_value"] = Decimal(stored) + Decimal("0.000002")
    assert read_amount(fact).problem == "scale_conflict"


@pytest.mark.parametrize("raw", ["#N/A", "не задано", "1_000", "nan", "1 234 руб."])
def test_bad_cache_does_not_become_a_legacy_normalized_only_amount(raw):
    fact = _fact(
        None, value_raw=raw, normalized_value="1000", normalized_value_supplied=True
    )
    assert read_amount(fact).problem == "empty_input"
    fact["value_raw"] = None
    assert read_amount(fact).value == 1000


def test_trailing_percent_does_not_create_a_money_amount():
    fact = _fact(
        None, value_raw="8%", normalized_value="8", normalized_value_supplied=True
    )
    assert read_amount({**fact, "scale_factor": 1000}).problem == "empty_input"
    assert read_amount({**fact, "currency": None, "unit": "rate"}).value == 8
