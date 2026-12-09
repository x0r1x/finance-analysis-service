"""Сверка долга: остаток внутри периода и перенос на следующий."""

from decimal import Decimal

import pytest

from finance_analysis.application.rule_engine import (
    execute_rules,
    load_rules,
    select_rules,
)
from finance_analysis.domain.audit import AuditInput
from tests.unit.rule_inputs import fact, link, row

BREAK = "debt_rollforward_identity_break"
CARRY = "debt_rollforward_carry_break"
UNCHECKED = "debt_rollforward_identity_unchecked"
AXIS = "Debt!r4"
PERIOD = "2025"
NEXT = "2026"
PARENT = "Транш 1"
OTHER = "Транш 2"


def _periods(*names: str) -> list[dict]:
    return [
        {"axis_id": AXIS, "period_id": name, "period_index": index, "grain": "year"}
        for index, name in enumerate(names)
    ]


def _line(
    data, concept, value, number, label, *, period=PERIOD, parent=PARENT, status=None, cell=None, **extra,
):
    key = f"Debt|{number}|{AXIS}"
    data.rows.append(row(
        key, label=label, parent_label=parent, currency="RUB", scale_factor=1, unit="money",
        has_formula=False, formula=None, **extra,
    ))
    data.bindings.append({
        "row_key": key, "binding_key": data.rows[-1]["binding_key"],
        "effective_concept": concept, "is_primary": True, "status": "bound", "source": "confirmed",
    })
    data.facts.append(fact(
        key, cell or f"Debt!C{number}", period, value,
        status or ("empty" if value is None else "cached"), AXIS,
    ))
    return key


def _schedule(opening="100", draw="50", repayment="20", closing="130", *, repayment_status="cached") -> AuditInput:
    data = AuditInput(periods=_periods(PERIOD))
    _line(data, "opening_balance", opening, 5, "Остаток на начало")
    _line(data, "financing_inflows", draw, 6, "Привлечение")
    _line(data, "principal", repayment, 7, "Погашение", status=repayment_status)
    _line(data, "closing_balance", closing, 8, "Остаток на конец")
    return data


def _run(data, codes=(BREAK, CARRY, UNCHECKED)):
    return execute_rules(select_rules(load_rules(), list(codes)), data)


def _codes(result, code):
    return [item for item in result.findings if item.code == code]


def test_opening_plus_draw_minus_repayment_matches_the_closing():
    """100 + 50 − 20 = 130. Расхождение не объявляется."""

    result = _run(_schedule())
    assert _codes(result, BREAK) == []
    assert _codes(result, CARRY) == []
    assert _codes(result, UNCHECKED) == []
    [evidence] = result.calculation_evidence
    step = evidence.period_results[0].steps[0]
    assert step.output_value == 0
    assert step.parameters["expected"] == "130"
    assert step.parameters["published"] == "130"
    assert step.parameters["delta"] == "0"
    assert step.parameters["gap"] == "within_period"
    assert step.parameters["repayment_sign"] == "subtract"
    assert step.parameters["formula_covers"] is True
    assert {item.cell_id for item in evidence.fact_uses} == {"Debt!C5", "Debt!C6", "Debt!C7", "Debt!C8"}


def test_closing_above_the_identity_reports_calculated_minus_published():
    """Опубликованный конец 140: дельта 130 − 140 = −10."""

    result = _run(_schedule(closing="140"))
    [finding] = _codes(result, BREAK)
    assert _codes(result, CARRY) == []
    assert finding.params["gap"] == "within_period"
    assert finding.params["expected"] == "130"
    assert finding.params["published"] == "140"
    assert finding.params["delta"] == "-10"
    assert finding.params["inputs"] == {
        "opening": "Debt!C5", "draw": "Debt!C6", "repayment": "Debt!C7", "closing": "Debt!C8",
    }
    assert {item.cell_id for item in finding.locations} == {"Debt!C5", "Debt!C6", "Debt!C7", "Debt!C8"}
    assert result.calculation_evidence[0].period_results[0].value == Decimal(-10)


def test_next_opening_above_the_closing_breaks_only_the_carry():
    """Конец 130 сходится. Открытие следующего периода 140 нарушает только перенос."""

    data = AuditInput(periods=_periods(PERIOD, NEXT))
    opening = _line(data, "opening_balance", "100", 5, "Остаток на начало")
    _line(data, "financing_inflows", "50", 6, "Привлечение")
    _line(data, "principal", "20", 7, "Погашение")
    _line(data, "closing_balance", "130", 8, "Остаток на конец")
    data.facts.append(fact(opening, "Debt!D5", NEXT, "140", "cached", AXIS))
    result = _run(data)
    assert _codes(result, BREAK) == []
    assert _codes(result, UNCHECKED) == []
    [finding] = _codes(result, CARRY)
    assert finding.params["gap"] == "carry_forward"
    assert finding.params["expected"] == "130"
    assert finding.params["published"] == "140"
    assert finding.params["delta"] == "-10"
    assert finding.params["inputs"] == {"closing": "Debt!C8", "opening": "Debt!D5"}
    assert {item.cell_id for item in finding.locations} == {"Debt!C8", "Debt!D5"}


def test_missing_opening_is_a_diagnostic_skip_without_an_invented_address():
    """Строки открытия нет в фактах. Сверка не подставляет адрес."""

    data = AuditInput(periods=_periods(PERIOD))
    _line(data, "financing_inflows", "50", 6, "Привлечение")
    _line(data, "principal", "20", 7, "Погашение")
    _line(data, "closing_balance", "70", 8, "Остаток на конец")
    result = _run(data)
    assert _codes(result, BREAK) == []
    [finding] = _codes(result, UNCHECKED)
    assert {"role": "opening", "reason": "missing_row"} in finding.params["issues"]
    assert {item.cell_id for item in finding.locations} == {"Debt!C6", "Debt!C7", "Debt!C8"}
    assert result.calculation_evidence == ()


def test_missing_repayment_is_a_diagnostic_skip():
    data = _schedule()
    data.rows.pop(2)
    data.bindings.pop(2)
    data.facts.pop(2)
    result = _run(data)
    assert _codes(result, BREAK) == []
    [finding] = _codes(result, UNCHECKED)
    assert {"role": "repayment", "reason": "missing_row"} in finding.params["issues"]
    assert {item.cell_id for item in finding.locations} == {"Debt!C5", "Debt!C6", "Debt!C8"}
    assert result.calculation_evidence == ()


def test_explicit_zero_repayment_reconciles():
    result = _run(_schedule(repayment="0", closing="150", repayment_status="zero_explicit"))
    assert _codes(result, BREAK) == []
    assert _codes(result, UNCHECKED) == []
    step = result.calculation_evidence[0].period_results[0].steps[0]
    assert step.parameters["expected"] == "150"
    assert step.output_value == 0
    assert step.parameters["repayment_sign"] == "subtract"


def test_repayment_of_another_tranche_is_not_used():
    data = _schedule()
    data.rows[2]["parent_label"] = OTHER
    result = _run(data)
    assert _codes(result, BREAK) == []
    [finding] = _codes(result, UNCHECKED)
    assert {"role": "repayment", "reason": "instrument_mismatch"} in finding.params["issues"]
    assert "Debt!C7" in {item.cell_id for item in finding.locations}
    assert result.calculation_evidence == ()


def test_repayment_of_another_scenario_is_not_used():
    data = _schedule()
    data.bindings[2]["evidence"] = {"scenario": "alt"}
    result = _run(data)
    assert _codes(result, BREAK) == []
    [finding] = _codes(result, UNCHECKED)
    assert {"role": "repayment", "reason": "scenario_mismatch"} in finding.params["issues"]
    assert "Debt!C7" in {item.cell_id for item in finding.locations}


@pytest.mark.parametrize(("field", "value", "reason"), [
    ("unit", "rate", "unit_mismatch"),
    ("currency", "USD", "currency_mismatch"),
    ("scale_factor", 1000, "scale_mismatch"),
])
def test_incompatible_measure_is_a_diagnostic_skip(field, value, reason):
    data = _schedule()
    data.rows[2][field] = value
    result = _run(data)
    assert _codes(result, BREAK) == []
    [finding] = _codes(result, UNCHECKED)
    assert {"role": "repayment", "reason": reason} in finding.params["issues"]
    assert "Debt!C7" in {item.cell_id for item in finding.locations}
    assert result.calculation_evidence == ()


def test_capitalized_interest_is_outside_the_checked_formula():
    data = _schedule()
    _line(data, "capitalized_interest", "5", 9, "Капитализированные проценты")
    result = _run(data)
    assert _codes(result, BREAK) == []
    [finding] = _codes(result, UNCHECKED)
    assert finding.params["formula_covers"] is False
    assert finding.params["formula"] == "opening + draw - repayment"
    assert "capitalized_interest" in finding.params["components"]
    assert "Debt!C9" in {item.cell_id for item in finding.locations}
    assert result.calculation_evidence == ()


def test_negative_repayment_is_added_and_a_conflicting_formula_is_not_flipped():
    added = _run(_schedule(repayment="-20"))
    assert _codes(added, BREAK) == []
    assert added.calculation_evidence[0].period_results[0].steps[0].parameters["repayment_sign"] == "add"

    conflict = _schedule()
    closing = conflict.rows[3]["row_key"]
    conflict.links.extend(link(
        "Debt!C8", "=C5+C6+C7", closing, PERIOD, ("Debt!C5", "Debt!C6", "Debt!C7"),
    ))
    skipped = _run(conflict)
    assert _codes(skipped, BREAK) == []
    [finding] = _codes(skipped, UNCHECKED)
    assert {"role": "repayment", "reason": "sign_evidence_conflict"} in finding.params["issues"]


def test_two_component_tranches_each_keep_their_own_break():
    """Одинаковые подписи двух инструментов не выпадают из сверки как component."""

    data = AuditInput(periods=_periods(PERIOD))
    for parent, number, closing in ((PARENT, 5, "140"), (OTHER, 15, "150")):
        _line(data, "opening_balance", "100", number, "Остаток на начало", parent=parent)
        _line(data, "financing_inflows", "50", number + 1, "Привлечение", parent=parent)
        _line(data, "principal", "20", number + 2, "Погашение", parent=parent)
        _line(data, "closing_balance", closing, number + 3, "Остаток на конец", parent=parent)
    for binding in data.bindings:
        binding["source"] = "inferred"
        binding["evidence"] = {"role": "component"}
    result = _run(data)
    assert _codes(result, UNCHECKED) == []
    assert sorted(item.params["delta"] for item in _codes(result, BREAK)) == ["-10", "-20"]


def test_carry_of_one_schedule_without_a_money_unit_is_unit_mismatch():
    """Оба остатка без единицы money не сходятся в перенос: это не разрыв числа."""

    data = AuditInput(periods=_periods(PERIOD, NEXT))
    opening = _line(data, "opening_balance", "130", 5, "Остаток на начало")
    _line(data, "principal", "20", 7, "Погашение")
    _line(data, "closing_balance", "130", 8, "Остаток на конец")
    data.facts.append(fact(opening, "Debt!D5", NEXT, "130", "cached", AXIS))
    data.rows[0]["unit"] = None
    data.rows[2]["unit"] = None
    result = _run(data)
    carry = [item for item in _codes(result, UNCHECKED) if item.params.get("gap") == "carry_forward"]
    [finding] = carry
    assert {"role": "opening", "reason": "unit_mismatch"} in finding.params["issues"]
    assert {"role": "closing", "reason": "unit_mismatch"} in finding.params["issues"]
    assert "delta" not in finding.params
    assert {item.cell_id for item in finding.locations} == {"Debt!C8", "Debt!D5"}
    assert _codes(result, CARRY) == []


def test_linked_carry_stays_with_the_existing_rollforward_rule():
    """Голая ссылка на прошлый конец уже покрыта rollforward_break."""

    periods = [
        {"axis_id": "S!r2", "period_id": name, "period_index": index}
        for index, name in enumerate(("2024", "2025", "2026"))
    ]
    data = AuditInput(periods=periods)
    opening, closing = "S|5|S!r2", "S|6|S!r2"
    for key, number, label, concept in (
        (opening, 5, "Остаток на начало", "opening_balance"),
        (closing, 6, "Остаток на конец", "closing_balance"),
    ):
        data.rows.append(row(
            key, label=label, parent_label=PARENT, currency="RUB", scale_factor=1, unit="money",
            has_formula=False, formula=None,
        ))
        data.bindings.append({
            "row_key": key, "binding_key": data.rows[-1]["binding_key"],
            "effective_concept": concept, "is_primary": True, "status": "bound", "source": "confirmed",
        })
    data.facts.extend([
        fact(opening, "S!C5", "2024", "0"),
        fact(opening, "S!D5", "2025", "10"),
        fact(opening, "S!E5", "2026", "99"),
        fact(closing, "S!C6", "2024", "10"),
        fact(closing, "S!D6", "2025", "20"),
        fact(closing, "S!E6", "2026", "30"),
    ])
    data.links.extend(
        link("S!D5", "=C6", opening, "2025", ("S!C6",))
        + link("S!E5", "=D6", opening, "2026", ("S!D6",))
    )
    result = _run(data, (CARRY, "rollforward_break"))
    assert _codes(result, CARRY) == []
    found = _codes(result, "rollforward_break")
    assert [(item.locations[0].cell_id, item.params["reason"]) for item in found] == [("S!E5", "value_differs")]
