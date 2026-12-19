"""Сценарий сравнивает входы одного периода и не тащит формулы."""

from finance_analysis.application.compare import (
    _input_deltas,
    _input_index,
    _scenario_inputs,
    match_periods,
)


def test_scenario_deltas_are_inputs_only():
    periods = [
        {
            "header_text": "Live",
            "period_marker": "fact",
            "marker_class": "fact",
            "axis_id": "a",
            "period_id": "p1",
        },
        {
            "header_text": "Case 1",
            "axis_id": "b",
            "period_id": "p2",
            "axis_kind": "params",
        },
    ]
    assert match_periods(periods, "case 1")[0]["period_id"] == "p2"
    assert match_periods(periods, "FACT")[0]["period_id"] == "p1"
    facts = [
        {"axis_id": "a", "period_id": "p1", "row_key": "row", "value": "4"},
        {"axis_id": "b", "period_id": "p2", "row_key": "row", "value": "10"},
    ]
    deltas = _input_deltas(
        _input_index(facts, match_periods(periods, "Live")),
        _input_index(facts, match_periods(periods, "Case 1")),
    )
    assert deltas
    assert all("metric" not in row for row in deltas)
    assert {"row_key", "base", "other", "delta_abs", "delta_pct"} <= set(deltas[0])


def test_scenario_case_lines_up_on_the_same_period():
    live = [
        {
            "header_text": "Live",
            "axis_kind": "params",
            "axis_id": "p",
            "period_id": "c1",
            "period_key_base": "2024",
        }
    ]
    fact = [
        {
            "period_marker": "fact",
            "axis_id": "t",
            "period_id": "2024",
            "period_key_base": "2024",
        }
    ]
    facts = [
        {"axis_id": "p", "period_id": "c1", "row_key": "row", "value": "10"},
        {"axis_id": "t", "period_id": "2024", "row_key": "row", "value": "4"},
    ]
    [row] = _scenario_inputs(facts, [], live, fact)
    assert row["period_key_base"] == "2024"
    assert row["base"] == "10"
    assert row["other"] == "4"
    assert row["delta_abs"] == "-6"


def test_case_columns_pair_on_the_row_and_skip_formulas():
    left = [
        {
            "header_text": "Case 1",
            "axis_kind": "params",
            "axis_id": "p",
            "period_id": "case-1",
            "period_key_base": "case-1",
        }
    ]
    right = [
        {
            "header_text": "Case 2",
            "axis_kind": "params",
            "axis_id": "p",
            "period_id": "case-2",
            "period_key_base": "case-2",
        }
    ]
    facts = [
        {"axis_id": "p", "period_id": "case-1", "row_key": "gen", "value": "50"},
        {"axis_id": "p", "period_id": "case-2", "row_key": "gen", "value": "75"},
        {"axis_id": "p", "period_id": "case-1", "row_key": "npv", "value": "10"},
        {"axis_id": "p", "period_id": "case-2", "row_key": "npv", "value": "4"},
    ]
    rows = [{"row_key": "gen"}, {"row_key": "npv", "formula": "=1"}]
    [row] = _scenario_inputs(facts, rows, left, right)
    assert row["row_key"] == "gen"
    assert row["base"] == "50"
    assert row["other"] == "75"
    assert row["delta_abs"] == "25"
