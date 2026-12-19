from datetime import date

import pytest

from finance_analysis.domain.identities import CashProfileQuery
from finance_analysis.domain.identities.cash_balance_profile import cash_balance_profile


def _row(key, number, *, label="Closing cash balance", **extra):
    return {
        "row_key": key,
        "row_num": number,
        "kind": "fact",
        "sheet": "Cash",
        "block_id": "cash",
        "label": label,
        "label_path_text": f"Forecast › {label}",
        "unit": "money",
        "currency": "RUB",
        "scale_factor": 1000,
        **extra,
    }


def _period(period, index, *, axis="q", **extra):
    return {
        "axis_id": axis,
        "axis_kind": "time",
        "grain": "quarter",
        "period_id": period,
        "period_key_base": period,
        "period_index": index,
        "col": 2 + index,
        "period_start": date(2030, (index - 1) * 3 + 1, 1),
        "period_end": date(2030, index * 3, (31, 30, 30)[index - 1]),
        **extra,
    }


def _fact(row, number, period, index, value, *, axis="q", **extra):
    return {
        "axis_id": axis,
        "axis_kind": "time",
        "row_key": row,
        "period_id": period,
        "cell_id": f"Cash!{chr(66 + index)}{number}",
        "value_raw": value,
        "value_status": "empty"
        if value is None
        else "zero_explicit"
        if value == "0"
        else "cached",
        **extra,
    }


P1, P2, P3 = (_period(f"2030Q{i}", i) for i in (1, 2, 3))
CLOSE = _row("close", 10)
AFTER = _row("funded", 21)


def _run(rows, facts, *, periods=(P1, P2, P3), links=(), **selection):
    return cash_balance_profile(
        rows, facts, periods, links, CashProfileQuery(**selection)
    )


def test_negative_minima_tie_in_physical_period_order_and_cite_cells():
    out = _run(
        [CLOSE],
        [
            _fact("close", 10, "2030Q3", 3, "-5"),
            _fact("close", 10, "2030Q1", 1, "12"),
            _fact("close", 10, "2030Q2", 2, "-5"),
        ],
    )
    assert out["status"] == "computed"
    (p,) = out["profiles"]
    assert p["role"] == "reported"
    assert p["minimum"] == "-5"
    assert p["shortfall_depth"] == "5"
    assert [(c["period_id"], c["cell_id"]) for c in p["citations"]] == [
        ("2030Q2", "Cash!D10"),
        ("2030Q3", "Cash!E10"),
    ]


def test_real_zero_survives_and_missing_or_bad_facts_cannot_create_a_minimum():
    out = _run(
        [CLOSE],
        [
            _fact("close", 10, "2030Q1", 1, "0"),
            _fact("close", 10, "2030Q2", 2, None, normalized_value=0),
            _fact("close", 10, "2030Q3", 3, "NaN"),
        ],
    )
    assert out["status"] == "partial"
    (p,) = out["profiles"]
    assert p["minimum"] == "0"
    assert p["shortfall_depth"] == "0"
    assert p["missing_periods"] == [
        {"period_id": "2030Q2", "reason": "value_unavailable"},
        {"period_id": "2030Q3", "reason": "value_unavailable"},
    ]


def test_default_refuses_to_relabel_or_choose_between_series():
    out = _run(
        [AFTER, CLOSE],
        [_fact("close", 10, "2030Q1", 1, "7"), _fact("funded", 21, "2030Q1", 1, "2")],
    )
    assert out["status"] == "selection_required"
    assert out["profiles"] == []
    assert [x["row_key"] for x in out["candidates"]] == ["close", "funded"]


def test_confirmed_pair_one_axis_same_window_and_no_delta_invented():
    out = _run(
        [CLOSE, AFTER],
        [
            _fact("close", 10, "2030Q1", 1, "-4"),
            _fact("funded", 21, "2030Q1", 1, "0"),
            _fact("funded", 21, "2030Q2", 2, "-100"),
        ],
        before_row_key="close",
        after_row_key="funded",
        start_period="2030Q1",
        end_period="2030Q1",
    )
    assert out["status"] == "computed"
    assert [
        (p["role"], p["minimum"], p["shortfall_depth"]) for p in out["profiles"]
    ] == [
        ("before_adjustment_financing", "-4", "4"),
        ("after_adjustment_financing", "0", "0"),
    ]
    assert all(p["role_source"] == "request" for p in out["profiles"])


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"currency": "EUR"}, "incomparable_measure"),
        ({"scale_factor": 1000000}, "incomparable_measure"),
        ({"label_path_text": "Stress › Closing cash balance"}, "incomparable_scope"),
        (
            {"label_path_text": "Standalone › Closing cash balance"},
            "incomparable_scope",
        ),
        ({"block_id": "outside"}, "incomparable_scope"),
    ],
)
def test_pair_refuses_currency_scale_scenario_same_block_other_path_or_other_scope(
    change, reason
):
    out = _run(
        [CLOSE, {**AFTER, **change}],
        [_fact("close", 10, "2030Q1", 1, "-4"), _fact("funded", 21, "2030Q1", 1, "0")],
        before_row_key="close",
        after_row_key="funded",
    )
    assert out["status"] == "insufficient_data"
    assert out["reason"] == reason
    assert out["profiles"] == []


def test_cross_block_roles_need_formula_arithmetic_not_a_conditional_reference():
    rows = [
        CLOSE,
        {
            **AFTER,
            "block_id": "adjusted",
            "label_path_text": "Financing adjustment › Closing cash balance",
        },
    ]
    facts = [
        _fact("close", 10, "2030Q1", 1, "-4"),
        _fact("funded", 21, "2030Q1", 1, "0"),
    ]
    options = {
        "before_row_key": "close",
        "after_row_key": "funded",
        "start_period": "2030Q1",
        "end_period": "2030Q1",
    }
    links = [{"cell": "Cash!C21", "ref_cell": "Cash!C10", "formula": "IF(C10<0,0,0)"}]
    assert _run(rows, facts, links=links, **options)["reason"] == "incomparable_scope"
    links[0]["formula"] = "C10+4"
    assert _run(rows, facts, links=links, **options)["status"] == "computed"


def test_duplicate_value_fact_axisless_and_wrong_grain_are_not_combined():
    a = _fact("close", 10, "2030Q1", 1, "-9")
    b = _fact("close", 10, "2030Q2", 2, "7")
    extra = _fact("close", 10, "2030Q1", 1, "-99", axis="yr")
    out = _run(
        [CLOSE],
        [a, {**a, "cell_id": "Cash!Z10"}, b, extra],
        periods=(
            P1,
            P2,
            {**P3, "axis_id": "yr", "period_id": "2030Q1", "grain": "year"},
        ),
        row_key="close",
        axis_id="q",
    )
    (p,) = out["profiles"]
    assert p["minimum"] == "7"
    assert p["shortfall_depth"] == "0"
    assert p["missing_periods"] == [
        {"period_id": "2030Q1", "reason": "ambiguous_value"}
    ]


def test_missing_role_and_mixed_period_markers_fail_safely():
    facts = [_fact("close", 10, "2030Q1", 1, "1"), _fact("close", 10, "2030Q2", 2, "2")]
    out = _run([CLOSE], facts, before_row_key="close")
    assert out["reason"] == "both_financing_rows_required"
    out = _run([CLOSE], facts, periods=(P1, {**P2, "period_marker": "stress"}))
    assert out["reason"] == "incomparable_window"


def test_single_reported_row_does_not_claim_financing_roles():
    row = _row("close", 10, label="Баланс денежных средств на конец периода")
    out = _run(
        [row],
        [_fact("close", 10, "2030Q2", 2, "13")],
        start_period="2030Q2",
        end_period="2030Q2",
    )
    assert out["status"] == "computed"
    assert out["profiles"][0]["role"] == "reported"
    assert out["profiles"][0]["minimum"] == "13"
    assert out["profiles"][0]["shortfall_depth"] == "0"


def test_cross_block_pair_is_not_certified_by_one_period_of_a_changed_formula():
    rows = [
        CLOSE,
        {
            **AFTER,
            "block_id": "adjusted",
            "label_path_text": "Financing adjustment › Closing cash balance",
        },
    ]
    facts = [
        _fact("close", 10, "2030Q1", 1, "-4"),
        _fact("funded", 21, "2030Q1", 1, "0"),
        _fact("close", 10, "2030Q2", 2, "-7"),
        _fact("funded", 21, "2030Q2", 2, "1"),
    ]
    links = [
        {"cell": "Cash!C21", "ref_cell": "Cash!C10", "formula": "C10+4"},
        {"cell": "Cash!D21", "ref_cell": "Cash!D10", "formula": "D10+D10+15"},
    ]
    out = _run(
        rows,
        facts,
        periods=(P1, P2),
        links=links,
        before_row_key="close",
        after_row_key="funded",
    )
    assert out["reason"] == "incomparable_scope"


def test_no_matching_window_or_missing_axis_for_paired_rows():
    facts = [
        _fact("close", 10, "2030Q1", 1, "-4"),
        _fact("funded", 21, "2030Q1", 1, "0", axis="other"),
    ]
    out = _run(
        [CLOSE, AFTER],
        facts,
        periods=(P1, {**P1, "axis_id": "other"}),
        before_row_key="close",
        after_row_key="funded",
    )
    assert out["reason"] == "incomparable_axis"
    assert _run([CLOSE], facts, start_period="2030Q5")["reason"] == "window_not_found"


def test_calendar_hole_cannot_be_called_full_window_even_with_adjacent_indexes():
    facts = [
        _fact("close", 10, "2030Q1", 1, "17"),
        _fact("close", 10, "2030Q3", 3, "4"),
    ]
    out = _run([CLOSE], facts, periods=(P1, {**P3, "period_index": 2}))
    assert out["reason"] == "incomparable_window"


def test_parent_scope_is_authoritative_even_when_block_and_rendered_path_match():
    rows = [{**CLOSE, "parent_label": "Base"}, {**AFTER, "parent_label": "Stress Case"}]
    facts = [
        _fact("close", 10, "2030Q1", 1, "-4"),
        _fact("funded", 21, "2030Q1", 1, "0"),
    ]
    out = _run(rows, facts, before_row_key="close", after_row_key="funded")
    assert out["reason"] == "incomparable_scope"
