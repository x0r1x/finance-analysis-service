"""Сверка долга: остаток внутри периода и перенос на следующий."""

from decimal import Decimal

import pytest

from finance_analysis.application.rule_engine import (
    execute_rules,
    load_rules,
    select_rules,
)
from finance_analysis.domain.findings import AuditInput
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
    data,
    concept,
    value,
    number,
    label,
    *,
    period=PERIOD,
    parent=PARENT,
    status=None,
    cell=None,
    sheet="Debt",
    axis=AXIS,
    block_id=None,
    scenario=None,
    **extra,
):
    key = f"{sheet}|{number}|{axis}"
    data.rows.append(
        row(
            key,
            label=label,
            parent_label=parent,
            currency="RUB",
            scale_factor=1,
            unit="money",
            has_formula=False,
            formula=None,
            **extra,
        )
    )
    if block_id is not None:
        data.rows[-1]["block_id"] = block_id
    data.bindings.append(
        {
            "row_key": key,
            "binding_key": data.rows[-1]["binding_key"],
            "effective_concept": concept,
            "is_primary": True,
            "status": "bound",
            "source": "confirmed",
        }
    )
    if scenario is not None:
        data.bindings[-1]["evidence"] = {"scenario": scenario}
    data.facts.append(
        fact(
            key,
            cell or f"{sheet}!C{number}",
            period,
            value,
            status or ("empty" if value is None else "cached"),
            axis,
        )
    )
    return key


def _schedule(
    opening="100",
    draw="50",
    repayment="20",
    closing="130",
    *,
    repayment_status="cached",
) -> AuditInput:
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
    assert {item.cell_id for item in evidence.fact_uses} == {
        "Debt!C5",
        "Debt!C6",
        "Debt!C7",
        "Debt!C8",
    }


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
        "opening": "Debt!C5",
        "draw": "Debt!C6",
        "repayment": "Debt!C7",
        "closing": "Debt!C8",
    }
    assert {item.cell_id for item in finding.locations} == {
        "Debt!C5",
        "Debt!C6",
        "Debt!C7",
        "Debt!C8",
    }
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
    [skipped] = _codes(result, UNCHECKED)
    assert skipped.params["periods"] == [NEXT]
    assert skipped.params["gap"] == "within_period"
    assert "delta" not in skipped.params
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
    assert {item.cell_id for item in finding.locations} == {
        "Debt!C6",
        "Debt!C7",
        "Debt!C8",
    }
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
    assert {item.cell_id for item in finding.locations} == {
        "Debt!C5",
        "Debt!C6",
        "Debt!C8",
    }
    assert result.calculation_evidence == ()


def test_explicit_zero_repayment_reconciles():
    result = _run(
        _schedule(repayment="0", closing="150", repayment_status="zero_explicit")
    )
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
    assert {"role": "repayment", "reason": "instrument_mismatch"} in finding.params[
        "issues"
    ]
    assert "Debt!C7" in {item.cell_id for item in finding.locations}
    assert result.calculation_evidence == ()


def test_repayment_of_another_scenario_is_not_used():
    data = _schedule()
    data.bindings[2]["evidence"] = {"scenario": "alt"}
    result = _run(data)
    assert _codes(result, BREAK) == []
    [finding] = _codes(result, UNCHECKED)
    assert {"role": "repayment", "reason": "scenario_mismatch"} in finding.params[
        "issues"
    ]
    assert "Debt!C7" in {item.cell_id for item in finding.locations}


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("unit", "rate", "unit_mismatch"),
        ("currency", "USD", "currency_mismatch"),
        ("scale_factor", 1000, "scale_mismatch"),
    ],
)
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
    assert (
        added.calculation_evidence[0]
        .period_results[0]
        .steps[0]
        .parameters["repayment_sign"]
        == "add"
    )

    conflict = _schedule()
    closing = conflict.rows[3]["row_key"]
    conflict.links.extend(
        link(
            "Debt!C8",
            "=C5+C6+C7",
            closing,
            PERIOD,
            ("Debt!C5", "Debt!C6", "Debt!C7"),
        )
    )
    skipped = _run(conflict)
    assert _codes(skipped, BREAK) == []
    [finding] = _codes(skipped, UNCHECKED)
    assert {"role": "repayment", "reason": "sign_evidence_conflict"} in finding.params[
        "issues"
    ]


def test_two_component_tranches_each_keep_their_own_break():
    """Одинаковые подписи двух инструментов не выпадают из сверки как component."""

    data = AuditInput(periods=_periods(PERIOD))
    for parent, number, closing in ((PARENT, 5, "140"), (OTHER, 15, "150")):
        _line(
            data, "opening_balance", "100", number, "Остаток на начало", parent=parent
        )
        _line(data, "financing_inflows", "50", number + 1, "Привлечение", parent=parent)
        _line(data, "principal", "20", number + 2, "Погашение", parent=parent)
        _line(
            data,
            "closing_balance",
            closing,
            number + 3,
            "Остаток на конец",
            parent=parent,
        )
    for binding in data.bindings:
        binding["source"] = "inferred"
        binding["evidence"] = {"role": "component"}
    result = _run(data)
    assert _codes(result, UNCHECKED) == []
    assert sorted(item.params["delta"] for item in _codes(result, BREAK)) == [
        "-10",
        "-20",
    ]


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
    carry = [
        item
        for item in _codes(result, UNCHECKED)
        if item.params.get("gap") == "carry_forward"
    ]
    [finding] = carry
    assert {"role": "opening", "reason": "unit_mismatch"} in finding.params["issues"]
    assert {"role": "closing", "reason": "unit_mismatch"} in finding.params["issues"]
    assert "delta" not in finding.params
    assert {item.cell_id for item in finding.locations} == {"Debt!C8", "Debt!D5"}
    assert _codes(result, CARRY) == []


def test_unrelated_rollforward_address_does_not_suppress_the_numeric_carry():
    """E5 ссылается на D9 и попадает в rollforward_break. Конец D8 сверяется числом."""

    data = AuditInput(periods=_periods("2024", PERIOD, NEXT))
    opening = _line(
        data,
        "opening_balance",
        "10",
        5,
        "Остаток на начало",
        period=PERIOD,
        cell="Debt!D5",
    )
    _line(
        data,
        "closing_balance",
        "20",
        8,
        "Остаток на конец",
        period=PERIOD,
        cell="Debt!D8",
    )
    data.rows.append(
        row("Debt|9|Debt!r4", label="Чужая строка", has_formula=False, formula=None)
    )
    other = data.rows[-1]["row_key"]
    data.facts.extend(
        [
            fact(opening, "Debt!E5", NEXT, "99", "cached", AXIS),
            fact(other, "Debt!C9", "2024", "10", "cached", AXIS),
            fact(other, "Debt!D9", PERIOD, "10", "cached", AXIS),
        ]
    )
    data.links.extend(
        link("Debt!D5", "=C9", opening, PERIOD, ("Debt!C9",))
        + link("Debt!E5", "=D9", opening, NEXT, ("Debt!D9",))
    )
    result = _run(data, (CARRY, "rollforward_break"))
    assert any(
        item.locations[0].cell_id == "Debt!E5"
        and item.params["reason"] == "value_differs"
        for item in _codes(result, "rollforward_break")
    )
    [finding] = _codes(result, CARRY)
    assert finding.params["inputs"] == {"closing": "Debt!D8", "opening": "Debt!E5"}
    assert finding.params["expected"] == "20"
    assert finding.params["published"] == "99"
    assert finding.params["delta"] == "-79"


def test_same_parent_on_two_sheets_keeps_two_breaks():
    """Один parent_label на двух листах — два графика, не одна неоднозначная строка."""

    data = AuditInput(periods=_periods(PERIOD))
    for sheet, closing in (("Debt", "140"), ("Model", "150")):
        _line(
            data,
            "opening_balance",
            "100",
            5,
            "Остаток на начало",
            parent=PARENT,
            sheet=sheet,
        )
        _line(
            data,
            "financing_inflows",
            "50",
            6,
            "Привлечение",
            parent=PARENT,
            sheet=sheet,
        )
        _line(data, "principal", "20", 7, "Погашение", parent=PARENT, sheet=sheet)
        _line(
            data,
            "closing_balance",
            closing,
            8,
            "Остаток на конец",
            parent=PARENT,
            sheet=sheet,
        )
    result = _run(data)
    assert _codes(result, UNCHECKED) == []
    assert sorted(item.params["delta"] for item in _codes(result, BREAK)) == [
        "-10",
        "-20",
    ]


def test_shared_alt_does_not_merge_blocks():
    """Общий сценарий alt не склеивает два блока с одним родителем."""

    data = AuditInput(periods=_periods(PERIOD))
    for block, number, closing in (("block-a", 5, "140"), ("block-b", 15, "150")):
        _line(
            data,
            "opening_balance",
            "100",
            number,
            "Остаток на начало",
            parent=PARENT,
            block_id=block,
            scenario="alt",
        )
        _line(
            data,
            "financing_inflows",
            "50",
            number + 1,
            "Привлечение",
            parent=PARENT,
            block_id=block,
            scenario="alt",
        )
        _line(
            data,
            "principal",
            "20",
            number + 2,
            "Погашение",
            parent=PARENT,
            block_id=block,
            scenario="alt",
        )
        _line(
            data,
            "closing_balance",
            closing,
            number + 3,
            "Остаток на конец",
            parent=PARENT,
            block_id=block,
            scenario="alt",
        )
    result = _run(data)
    assert _codes(result, UNCHECKED) == []
    assert sorted(item.params["delta"] for item in _codes(result, BREAK)) == [
        "-10",
        "-20",
    ]


def test_balanced_schedule_on_a_shared_block_cites_only_its_four_cells():
    """Сходящийся график на общем календаре даёт нулевую дельту ровно по своим четырём адресам."""

    data = AuditInput(periods=_periods(PERIOD))

    def add(parent, number, opening, draw, repayment, closing):
        for concept, offset, label, value in (
            ("opening_balance", 0, "Остаток на начало", opening),
            ("financing_inflows", 1, "Привлечение", draw),
            ("principal", 2, "Погашение", repayment),
            ("closing_balance", 3, "Остаток на конец", closing),
        ):
            _line(
                data,
                concept,
                value,
                number + offset,
                label,
                parent=parent,
                block_id="calendar",
                scenario="alt",
            )

    add(PARENT, 5, "100", "50", "20", "130")
    add(OTHER, 10, "10", "5", "1", "99")
    add("Проценты", 16, "1", "1", "1", "1")
    result = _run(data)
    own = {"Debt!C5", "Debt!C6", "Debt!C7", "Debt!C8"}
    [evidence] = [
        item
        for item in result.calculation_evidence
        if {use.cell_id for use in item.fact_uses} == own
    ]
    step = evidence.period_results[0].steps[0]
    assert step.parameters["delta"] == "0"
    assert step.output_value == 0
    other = {"Debt!C10", "Debt!C11", "Debt!C12", "Debt!C13"}
    interest = {"Debt!C16", "Debt!C17", "Debt!C18", "Debt!C19"}
    cited = [
        {item.cell_id for item in finding.locations} for finding in result.findings
    ]
    assert own not in cited
    assert all(cells in (other, interest) or cells.isdisjoint(own) for cells in cited)
    assert other in cited
    assert interest not in cited or interest.isdisjoint(own)


def test_two_incomplete_tranches_do_not_reconcile_when_the_parts_sum():
    """100 и 20 из первого транша с 200 и 280 из второго не дают успешную сверку."""

    data = AuditInput(periods=_periods(PERIOD))
    _line(
        data,
        "opening_balance",
        "100",
        5,
        "Остаток на начало",
        parent=PARENT,
        block_id="calendar",
        scenario="alt",
    )
    _line(
        data,
        "principal",
        "20",
        7,
        "Погашение",
        parent=PARENT,
        block_id="calendar",
        scenario="alt",
    )
    _line(
        data,
        "financing_inflows",
        "200",
        15,
        "Привлечение",
        parent=OTHER,
        block_id="calendar",
        scenario="alt",
    )
    _line(
        data,
        "closing_balance",
        "280",
        17,
        "Остаток на конец",
        parent=OTHER,
        block_id="calendar",
        scenario="alt",
    )
    result = _run(data)
    assert _codes(result, BREAK) == []
    assert result.calculation_evidence == ()
    cited = [
        {item.cell_id for item in finding.locations}
        for finding in _codes(result, UNCHECKED)
    ]
    assert {"Debt!C5", "Debt!C7"} in cited
    assert {"Debt!C15", "Debt!C17"} in cited


def test_shared_calendar_block_does_not_merge_different_parents():
    """Один календарный блок и общий alt не складывают разные родительские графики."""

    data = AuditInput(periods=_periods(PERIOD))
    _line(
        data,
        "opening_balance",
        "100",
        5,
        "Остаток на начало",
        parent=PARENT,
        block_id="calendar",
        scenario="alt",
    )
    _line(
        data,
        "principal",
        "20",
        7,
        "Погашение",
        parent=PARENT,
        block_id="calendar",
        scenario="alt",
    )
    _line(
        data,
        "financing_inflows",
        "200",
        15,
        "Привлечение",
        parent=OTHER,
        block_id="calendar",
        scenario="alt",
    )
    _line(
        data,
        "closing_balance",
        "300",
        17,
        "Остаток на конец",
        parent=OTHER,
        block_id="calendar",
        scenario="alt",
    )
    result = _run(data)
    assert _codes(result, BREAK) == []
    assert result.calculation_evidence == ()
    findings = _codes(result, UNCHECKED)
    assert len(findings) == 2
    cited = [{item.cell_id for item in finding.locations} for finding in findings]
    assert {"Debt!C5", "Debt!C7"} in cited
    assert {"Debt!C15", "Debt!C17"} in cited
    assert all(
        "ambiguous_row" not in {item["reason"] for item in finding.params["issues"]}
        for finding in findings
    )


def test_shared_parent_keeps_different_block_paths_separate():
    """Общий заголовок листа не склеивает графики с разным путём блока."""

    data = AuditInput(periods=_periods(PERIOD))
    for path, number, closing in (
        (("Секция 1",), 5, "140"),
        (("Секция 2",), 15, "150"),
    ):
        for concept, offset, label, value in (
            ("opening_balance", 0, "Остаток на начало", "100"),
            ("financing_inflows", 1, "Привлечение", "50"),
            ("principal", 2, "Погашение", "20"),
            ("closing_balance", 3, "Остаток на конец", closing),
        ):
            _line(
                data,
                concept,
                value,
                number + offset,
                label,
                parent=PARENT,
                block_id="calendar",
                scenario="alt",
            )
            data.rows[-1]["label_path"] = list(path)
    result = _run(data)
    assert _codes(result, UNCHECKED) == []
    assert sorted(item.params["delta"] for item in _codes(result, BREAK)) == [
        "-10",
        "-20",
    ]


def test_own_movement_does_not_cite_another_subschedule_opening():
    """Свои привлечение, погашение и конец не берут открытие другого подграфика."""

    data = AuditInput(periods=_periods(PERIOD))
    _line(
        data,
        "financing_inflows",
        "50",
        6,
        "Привлечение",
        parent=PARENT,
        block_id="calendar",
    )
    _line(data, "principal", "20", 7, "Погашение", parent=PARENT, block_id="calendar")
    _line(
        data,
        "closing_balance",
        "70",
        8,
        "Остаток на конец",
        parent=PARENT,
        block_id="calendar",
    )
    _line(
        data,
        "opening_balance",
        "100",
        15,
        "Остаток на начало",
        parent="Секция",
        block_id="calendar",
    )
    _line(
        data,
        "financing_inflows",
        "10",
        16,
        "Привлечение",
        parent="Секция",
        block_id="calendar",
    )
    _line(data, "principal", "5", 17, "Погашение", parent="Секция", block_id="calendar")
    result = _run(data)
    own = {"Debt!C6", "Debt!C7", "Debt!C8"}
    [finding] = [
        item
        for item in _codes(result, UNCHECKED)
        if {loc.cell_id for loc in item.locations} & own
    ]
    assert {item.cell_id for item in finding.locations} == own
    assert {"role": "opening", "reason": "missing_row"} in finding.params["issues"]
    assert "instrument_mismatch" not in {
        item["reason"] for item in finding.params["issues"]
    }
    assert "Debt!C15" not in {item.cell_id for item in finding.locations}
    assert _codes(result, BREAK) == []
    assert result.calculation_evidence == ()


def test_missing_opening_stays_on_its_own_block():
    """Нет открытия у блока — пропуск этого блока, не чужие строки."""

    data = AuditInput(periods=_periods(PERIOD))
    for number in (6, 16):
        _line(
            data,
            "financing_inflows",
            "50",
            number,
            "Привлечение",
            parent=PARENT,
            block_id="calendar",
            scenario="alt",
        )
        _line(
            data,
            "principal",
            "20",
            number + 1,
            "Погашение",
            parent=PARENT,
            block_id="calendar",
            scenario="alt",
        )
        _line(
            data,
            "closing_balance",
            "70",
            number + 2,
            "Остаток на конец",
            parent=PARENT,
            block_id="calendar",
            scenario="alt",
        )
    result = _run(data)
    assert _codes(result, BREAK) == []
    findings = _codes(result, UNCHECKED)
    assert len(findings) == 2
    cited = [{item.cell_id for item in finding.locations} for finding in findings]
    assert {"Debt!C6", "Debt!C7", "Debt!C8"} in cited
    assert {"Debt!C16", "Debt!C17", "Debt!C18"} in cited
    for finding in findings:
        assert {"role": "opening", "reason": "missing_row"} in finding.params["issues"]
        assert "ambiguous_row" not in {
            item["reason"] for item in finding.params["issues"]
        }


def test_ambiguous_carry_cites_every_conflicting_balance():
    """Неоднозначный перенос называет все конфликтующие остатки."""

    data = AuditInput(periods=_periods(PERIOD, NEXT))
    opening = _line(data, "opening_balance", "100", 5, "Остаток на начало")
    _line(data, "closing_balance", "130", 8, "Остаток на конец", cell="Debt!C8")
    _line(data, "closing_balance", "120", 9, "Остаток на конец", cell="Debt!C9")
    data.facts.append(fact(opening, "Debt!D5", NEXT, "140", "cached", AXIS))
    result = _run(data)
    assert _codes(result, CARRY) == []
    gaps = [
        item
        for item in _codes(result, UNCHECKED)
        if item.params.get("gap") == "carry_forward"
    ]
    [finding] = gaps
    assert {"role": "opening", "reason": "ambiguous_row"} in finding.params["issues"]
    assert {"Debt!C8", "Debt!C9", "Debt!D5"} <= {
        item.cell_id for item in finding.locations
    }
    assert result.calculation_evidence == ()


def test_same_year_plan_is_not_the_next_opening():
    """2025 факт и 2025 план — один календарный период, не перенос."""

    periods = [
        {
            "axis_id": AXIS,
            "period_id": "2025",
            "period_index": 0,
            "grain": "year",
            "marker_class": "actual",
            "period_start": "2025-01-01",
            "period_end": "2025-12-31",
        },
        {
            "axis_id": AXIS,
            "period_id": "2025@план",
            "period_index": 1,
            "grain": "year",
            "marker_class": "plan",
            "period_start": "2025-01-01",
            "period_end": "2025-12-31",
        },
    ]
    data = AuditInput(periods=periods)
    opening = _line(
        data, "opening_balance", "20", 5, "Остаток на начало", period="2025"
    )
    _line(
        data,
        "closing_balance",
        "20",
        8,
        "Остаток на конец",
        period="2025",
        cell="Debt!D8",
    )
    data.facts.append(fact(opening, "Debt!E5", "2025@план", "99", "cached", AXIS))
    result = _run(data)
    assert _codes(result, CARRY) == []


def test_skipped_year_is_a_gap_not_a_numeric_carry():
    """2024 и 2026 без 2025 не дают числовой разрыв переноса."""

    periods = [
        {
            "axis_id": AXIS,
            "period_id": "2024",
            "period_index": 0,
            "grain": "year",
            "period_start": "2024-01-01",
            "period_end": "2024-12-31",
        },
        {
            "axis_id": AXIS,
            "period_id": "2026",
            "period_index": 1,
            "grain": "year",
            "period_start": "2026-01-01",
            "period_end": "2026-12-31",
        },
    ]
    data = AuditInput(periods=periods)
    opening = _line(
        data,
        "opening_balance",
        "10",
        5,
        "Остаток на начало",
        period="2024",
        cell="Debt!C5",
    )
    _line(
        data,
        "closing_balance",
        "20",
        8,
        "Остаток на конец",
        period="2024",
        cell="Debt!D8",
    )
    data.facts.append(fact(opening, "Debt!E5", "2026", "99", "cached", AXIS))
    result = _run(data)
    assert _codes(result, CARRY) == []
    gaps = [
        item
        for item in _codes(result, UNCHECKED)
        if item.params.get("gap") == "carry_forward"
    ]
    [finding] = gaps
    assert {"role": "opening", "reason": "period_gap"} in finding.params["issues"]
    assert "delta" not in finding.params
    assert {item.cell_id for item in finding.locations} == {"Debt!D8", "Debt!E5"}


def test_opening_and_draw_without_the_other_rows_are_unchecked():
    """Начало и привлечение без погашения и конца — пропуск, не молчание и не разрыв."""

    data = AuditInput(periods=_periods(PERIOD))
    _line(data, "opening_balance", "100", 5, "Остаток на начало")
    _line(data, "financing_inflows", "50", 6, "Привлечение")
    result = _run(data)
    assert _codes(result, BREAK) == []
    [finding] = _codes(result, UNCHECKED)
    assert {"role": "repayment", "reason": "missing_row"} in finding.params["issues"]
    assert {"role": "closing", "reason": "missing_row"} in finding.params["issues"]
    assert "delta" not in finding.params
    assert {item.cell_id for item in finding.locations} == {"Debt!C5", "Debt!C6"}


def test_two_repayments_are_both_cited_when_the_row_is_ambiguous():
    """Два погашения остаются в адресах пропуска, а не только первое."""

    data = _schedule()
    _line(data, "principal", "30", 9, "Погашение")
    result = _run(data)
    assert _codes(result, BREAK) == []
    [finding] = _codes(result, UNCHECKED)
    assert {"role": "repayment", "reason": "ambiguous_row"} in finding.params["issues"]
    assert {"Debt!C7", "Debt!C9"} <= {item.cell_id for item in finding.locations}
    assert result.calculation_evidence == ()


def test_direct_link_carry_is_visible_when_only_the_new_rule_is_selected():
    """Только новое правило публикует перенос 130 → 140 по прямой ссылке."""

    periods = [
        {"axis_id": "S!r2", "period_id": name, "period_index": index}
        for index, name in enumerate(("2024", "2025", "2026"))
    ]
    data = AuditInput(periods=periods)
    opening, closing = "S|5|S!r2", "S|8|S!r2"
    for key, _number, label, concept in (
        (opening, 5, "Остаток на начало", "opening_balance"),
        (closing, 8, "Остаток на конец", "closing_balance"),
    ):
        data.rows.append(
            row(
                key,
                label=label,
                parent_label=PARENT,
                currency="RUB",
                scale_factor=1,
                unit="money",
                has_formula=False,
                formula=None,
            )
        )
        data.bindings.append(
            {
                "row_key": key,
                "binding_key": data.rows[-1]["binding_key"],
                "effective_concept": concept,
                "is_primary": True,
                "status": "bound",
                "source": "confirmed",
            }
        )
    data.facts.extend(
        [
            fact(opening, "S!C5", "2024", "0"),
            fact(opening, "S!D5", "2025", "100"),
            fact(opening, "S!E5", "2026", "140"),
            fact(closing, "S!C8", "2024", "100"),
            fact(closing, "S!D8", "2025", "130"),
            fact(closing, "S!E8", "2026", "140"),
        ]
    )
    data.links.extend(
        link("S!D5", "=C8", opening, "2025", ("S!C8",))
        + link("S!E5", "=D8", opening, "2026", ("S!D8",))
    )
    alone = _run(data, (CARRY,))
    [finding] = _codes(alone, CARRY)
    assert finding.params["expected"] == "130"
    assert finding.params["published"] == "140"
    assert finding.params["delta"] == "-10"
    assert finding.params["inputs"]["closing"] == "S!D8"
    assert finding.params["inputs"]["opening"] == "S!E5"
    both = _run(data, (CARRY, "rollforward_break"))
    assert _codes(both, CARRY) == []
    published = _codes(both, "rollforward_break")
    assert [
        (item.locations[0].cell_id, item.params["reason"]) for item in published
    ] == [("S!E5", "value_differs")]


def test_plan_column_between_actuals_does_not_hide_the_carry():
    """Пустой 2025 план между фактами не прячет перенос 2025 → 2026."""

    periods = [
        {
            "axis_id": AXIS,
            "period_id": "2025",
            "period_index": 0,
            "grain": "year",
            "marker_class": "actual",
            "period_start": "2025-01-01",
            "period_end": "2025-12-31",
        },
        {
            "axis_id": AXIS,
            "period_id": "2025@plan",
            "period_index": 1,
            "grain": "year",
            "marker_class": "plan",
            "period_start": "2025-01-01",
            "period_end": "2025-12-31",
        },
        {
            "axis_id": AXIS,
            "period_id": "2026",
            "period_index": 2,
            "grain": "year",
            "marker_class": "actual",
            "period_start": "2026-01-01",
            "period_end": "2026-12-31",
        },
    ]
    data = AuditInput(periods=periods)
    opening = _line(
        data, "opening_balance", "100", 5, "Остаток на начало", period="2025"
    )
    _line(data, "financing_inflows", "50", 6, "Привлечение", period="2025")
    _line(data, "principal", "20", 7, "Погашение", period="2025")
    _line(
        data,
        "closing_balance",
        "130",
        8,
        "Остаток на конец",
        period="2025",
        cell="Debt!D8",
    )
    data.facts.append(fact(opening, "Debt!E5", "2026", "140", "cached", AXIS))
    result = _run(data)
    [finding] = _codes(result, CARRY)
    assert finding.params["expected"] == "130"
    assert finding.params["published"] == "140"
    assert finding.params["delta"] == "-10"
    assert finding.params["periods"] == ["2026"]
    assert finding.params["inputs"]["closing"] == "Debt!D8"
    assert finding.params["inputs"]["opening"] == "Debt!E5"
    assert "2025@plan" not in {item.period_id for item in finding.locations}


def test_year_column_does_not_hide_the_quarter_carry():
    """Годовой столбец между 2025Q1 и 2025Q2 не прячет перенос 130 → 100."""

    periods = [
        {"axis_id": AXIS, "period_id": "2025Q1", "period_index": 0, "grain": "quarter"},
        {"axis_id": AXIS, "period_id": "2025", "period_index": 1, "grain": "year"},
        {"axis_id": AXIS, "period_id": "2025Q2", "period_index": 2, "grain": "quarter"},
        {"axis_id": AXIS, "period_id": "2025Q3", "period_index": 3, "grain": "quarter"},
        {"axis_id": AXIS, "period_id": "2025Q4", "period_index": 4, "grain": "quarter"},
    ]
    data = AuditInput(periods=periods)
    opening = _line(
        data, "opening_balance", "100", 5, "Остаток на начало", period="2025Q1"
    )
    _line(data, "financing_inflows", "50", 6, "Привлечение", period="2025Q1")
    _line(data, "principal", "20", 7, "Погашение", period="2025Q1")
    _line(
        data,
        "closing_balance",
        "130",
        8,
        "Остаток на конец",
        period="2025Q1",
        cell="Debt!D8",
    )
    data.facts.append(fact(opening, "Debt!E5", "2025Q2", "100", "cached", AXIS))
    result = _run(data)
    [finding] = _codes(result, CARRY)
    assert finding.params["expected"] == "130"
    assert finding.params["published"] == "100"
    assert finding.params["delta"] == "30"
    assert finding.params["periods"] == ["2025Q2"]
    assert "2025" not in {item.period_id for item in finding.locations}


@pytest.mark.parametrize("marker", ["actual", None])
def test_actual_year_carries_to_the_next_plan_year(marker):
    """Конец 2025 и начало 2026 плана — перенос, даже если у 2025 нет класса маркера."""

    prior = {
        "axis_id": AXIS,
        "period_id": "2025",
        "period_index": 0,
        "grain": "year",
        "period_start": "2025-01-01",
        "period_end": "2025-12-31",
    }
    if marker is not None:
        prior["marker_class"] = marker
    periods = [
        prior,
        {
            "axis_id": AXIS,
            "period_id": "2026@план",
            "period_index": 1,
            "grain": "year",
            "marker_class": "plan",
            "period_start": "2026-01-01",
            "period_end": "2026-12-31",
        },
    ]
    data = AuditInput(periods=periods)
    _line(data, "opening_balance", "100", 5, "Остаток на начало", period="2025")
    _line(data, "financing_inflows", "50", 6, "Привлечение", period="2025")
    _line(data, "principal", "20", 7, "Погашение", period="2025")
    _line(
        data,
        "closing_balance",
        "130",
        8,
        "Остаток на конец",
        period="2025",
        cell="Debt!D8",
    )
    opening = data.rows[0]["row_key"]
    data.facts.append(fact(opening, "Debt!E5", "2026@план", "100", "cached", AXIS))
    result = _run(data)
    [finding] = _codes(result, CARRY)
    assert finding.params["expected"] == "130"
    assert finding.params["published"] == "100"
    assert finding.params["delta"] == "30"
    assert finding.params["inputs"]["closing"] == "Debt!D8"
    assert finding.params["inputs"]["opening"] == "Debt!E5"


@pytest.mark.parametrize(
    "order",
    [
        ("closing_balance", "opening_balance", "financing_inflows", "principal"),
        ("opening_balance", "closing_balance", "financing_inflows", "principal"),
    ],
)
def test_balances_before_movement_stay_one_break(order):
    """Остатки перед движением — один график и разрыв −10, не два пропуска."""

    labels = {
        "opening_balance": ("100", "Остаток на начало"),
        "financing_inflows": ("50", "Привлечение"),
        "principal": ("20", "Погашение"),
        "closing_balance": ("140", "Остаток на конец"),
    }
    data = AuditInput(periods=_periods(PERIOD))
    for offset, concept in enumerate(order):
        value, label = labels[concept]
        _line(data, concept, value, 5 + offset, label)
    result = _run(data)
    assert _codes(result, UNCHECKED) == []
    [finding] = _codes(result, BREAK)
    assert finding.params["delta"] == "-10"
    assert {item.cell_id for item in finding.locations} == {
        "Debt!C5",
        "Debt!C6",
        "Debt!C7",
        "Debt!C8",
    }


@pytest.mark.parametrize(
    ("opening_label", "closing_label"),
    [
        (
            "Остаток основного долга по беспроцентному займу на начало периода",
            "Остаток основного долга по беспроцентному займу на конец периода",
        ),
        (
            "Остаток основного долга по займу с плавающей процентной ставкой на начало периода",
            "Остаток основного долга по займу с плавающей процентной ставкой на конец периода",
        ),
    ],
)
def test_interest_word_in_a_principal_balance_keeps_the_break(
    opening_label, closing_label
):
    """Характеристика займа со словом «процент» не отменяет разрыв тела."""

    data = AuditInput(periods=_periods(PERIOD))
    _line(data, "opening_balance", "100", 5, opening_label)
    _line(data, "financing_inflows", "50", 6, "Привлечение")
    _line(data, "principal", "20", 7, "Погашение")
    _line(data, "closing_balance", "140", 8, closing_label)
    result = _run(data)
    [finding] = _codes(result, BREAK)
    assert finding.params["delta"] == "-10"
    assert {item.cell_id for item in finding.locations} == {
        "Debt!C5",
        "Debt!C6",
        "Debt!C7",
        "Debt!C8",
    }


def test_exclusively_accrued_interest_is_not_a_principal_check():
    """«Исключительно начисленные проценты» — график процентов, не пропуск тела."""

    data = AuditInput(periods=_periods(PERIOD))
    _line(
        data,
        "opening_balance",
        "10",
        10,
        "Остаток исключительно начисленных процентов на начало периода",
    )
    _line(
        data,
        "closing_balance",
        "6",
        13,
        "Остаток исключительно начисленных процентов на конец периода",
    )
    result = _run(data)
    assert not result.findings
    assert result.calculation_evidence == ()


def test_principal_balance_excluding_accrued_interest_keeps_the_break():
    """«Без начисленных процентов» оставляет остаток тела в сверке."""

    data = AuditInput(periods=_periods(PERIOD))
    _line(
        data,
        "opening_balance",
        "100",
        5,
        "Остаток основного долга без начисленных процентов на начало периода",
    )
    _line(data, "financing_inflows", "50", 6, "Привлечение")
    _line(data, "principal", "20", 7, "Погашение")
    _line(
        data,
        "closing_balance",
        "140",
        8,
        "Остаток основного долга без начисленных процентов на конец периода",
    )
    result = _run(data)
    [finding] = _codes(result, BREAK)
    assert finding.params["delta"] == "-10"
    assert {item.cell_id for item in finding.locations} == {
        "Debt!C5",
        "Debt!C6",
        "Debt!C7",
        "Debt!C8",
    }


def test_interest_schedule_is_not_a_principal_check():
    """Остатки начисленных процентов не дают сверку и не дают пропуск тела."""

    data = AuditInput(periods=_periods(PERIOD))
    _line(data, "opening_balance", "100", 5, "Остаток на начало")
    _line(data, "financing_inflows", "50", 6, "Привлечение")
    _line(data, "principal", "20", 7, "Погашение")
    _line(data, "closing_balance", "130", 8, "Остаток на конец")
    _line(
        data,
        "opening_balance",
        "10",
        10,
        "Остаток начисленных процентов на начало периода",
    )
    _line(data, "principal", "4", 12, "Погашение")
    _line(
        data,
        "closing_balance",
        "6",
        13,
        "Остаток начисленных процентов на конец периода",
    )
    result = _run(data)
    assert not result.findings
    [evidence] = result.calculation_evidence
    assert {item.cell_id for item in evidence.fact_uses} == {
        "Debt!C5",
        "Debt!C6",
        "Debt!C7",
        "Debt!C8",
    }


def test_interest_schedule_alone_publishes_nothing():
    """График только из процентных остатков молчит."""

    data = AuditInput(periods=_periods(PERIOD))
    _line(
        data,
        "opening_balance",
        "10",
        10,
        "Остаток начисленных процентов на начало периода",
    )
    _line(data, "principal", "4", 12, "Погашение")
    _line(
        data,
        "closing_balance",
        "6",
        13,
        "Остаток начисленных процентов на конец периода",
    )
    result = _run(data)
    assert not result.findings
    assert result.calculation_evidence == ()


def test_the_same_named_scenario_carries():
    """Два года одного имени дают разрыв, даже если класс маркера общий."""

    periods = [
        {
            "axis_id": AXIS,
            "period_id": "2025",
            "period_index": 0,
            "grain": "year",
            "marker_class": "other",
            "period_marker": "оптимистичный",
            "period_start": "2025-01-01",
            "period_end": "2025-12-31",
        },
        {
            "axis_id": AXIS,
            "period_id": "2026",
            "period_index": 1,
            "grain": "year",
            "marker_class": "other",
            "period_marker": "Оптимистичный",
            "period_start": "2026-01-01",
            "period_end": "2026-12-31",
        },
    ]
    data = AuditInput(periods=periods)
    opening = _line(
        data, "opening_balance", "100", 5, "Остаток на начало", period="2025"
    )
    _line(data, "financing_inflows", "50", 6, "Привлечение", period="2025")
    _line(data, "principal", "20", 7, "Погашение", period="2025")
    _line(
        data,
        "closing_balance",
        "130",
        8,
        "Остаток на конец",
        period="2025",
        cell="Debt!D8",
    )
    data.facts.append(fact(opening, "Debt!E5", "2026", "90", "cached", AXIS))
    result = _run(data)
    [finding] = _codes(result, CARRY)
    assert finding.params["delta"] == "40"


def test_different_named_scenarios_do_not_carry():
    """Общий класс other не склеивает оптимистичный и пессимистичный сценарии."""

    periods = [
        {
            "axis_id": AXIS,
            "period_id": "2025",
            "period_index": 0,
            "grain": "year",
            "marker_class": "other",
            "period_marker": "оптимистичный",
            "period_start": "2025-01-01",
            "period_end": "2025-12-31",
        },
        {
            "axis_id": AXIS,
            "period_id": "2026",
            "period_index": 1,
            "grain": "year",
            "marker_class": "other",
            "period_marker": "пессимистичный",
            "period_start": "2026-01-01",
            "period_end": "2026-12-31",
        },
    ]
    data = AuditInput(periods=periods)
    opening = _line(
        data, "opening_balance", "100", 5, "Остаток на начало", period="2025"
    )
    _line(data, "financing_inflows", "50", 6, "Привлечение", period="2025")
    _line(data, "principal", "20", 7, "Погашение", period="2025")
    _line(
        data,
        "closing_balance",
        "130",
        8,
        "Остаток на конец",
        period="2025",
        cell="Debt!D8",
    )
    data.facts.append(fact(opening, "Debt!E5", "2026", "90", "cached", AXIS))
    result = _run(data)
    assert _codes(result, CARRY) == []


def test_plan_carries_to_the_next_plan():
    """План 130 и следующий план 90 дают разрыв 40."""

    periods = [
        {
            "axis_id": AXIS,
            "period_id": "2025",
            "period_index": 0,
            "grain": "year",
            "marker_class": "plan",
            "period_start": "2025-01-01",
            "period_end": "2025-12-31",
        },
        {
            "axis_id": AXIS,
            "period_id": "2026",
            "period_index": 1,
            "grain": "year",
            "marker_class": "plan",
            "period_start": "2026-01-01",
            "period_end": "2026-12-31",
        },
    ]
    data = AuditInput(periods=periods)
    opening = _line(
        data, "opening_balance", "100", 5, "Остаток на начало", period="2025"
    )
    _line(data, "financing_inflows", "50", 6, "Привлечение", period="2025")
    _line(data, "principal", "20", 7, "Погашение", period="2025")
    _line(
        data,
        "closing_balance",
        "130",
        8,
        "Остаток на конец",
        period="2025",
        cell="Debt!D8",
    )
    data.facts.append(fact(opening, "Debt!E5", "2026", "90", "cached", AXIS))
    result = _run(data)
    [finding] = _codes(result, CARRY)
    assert finding.params["delta"] == "40"


@pytest.mark.parametrize("marker", ["actual", "other", None])
def test_plan_does_not_carry_into_another_variant(marker):
    """План не даёт числовой разрыв в факт, другой сценарий или колонку без маркера."""

    nxt = {
        "axis_id": AXIS,
        "period_id": "2026",
        "period_index": 1,
        "grain": "year",
        "period_start": "2026-01-01",
        "period_end": "2026-12-31",
    }
    if marker is not None:
        nxt["marker_class"] = marker
    periods = [
        {
            "axis_id": AXIS,
            "period_id": "2025",
            "period_index": 0,
            "grain": "year",
            "marker_class": "plan",
            "period_start": "2025-01-01",
            "period_end": "2025-12-31",
        },
        nxt,
    ]
    data = AuditInput(periods=periods)
    opening = _line(
        data, "opening_balance", "100", 5, "Остаток на начало", period="2025"
    )
    _line(data, "financing_inflows", "50", 6, "Привлечение", period="2025")
    _line(data, "principal", "20", 7, "Погашение", period="2025")
    _line(
        data,
        "closing_balance",
        "130",
        8,
        "Остаток на конец",
        period="2025",
        cell="Debt!D8",
    )
    data.facts.append(fact(opening, "Debt!E5", "2026", "90", "cached", AXIS))
    result = _run(data)
    assert _codes(result, CARRY) == []


def test_schedule_without_a_bound_repayment_is_not_dropped():
    """Родитель не инструмент, погашение без роли: группа даёт пропуск, а не молчание."""

    data = AuditInput(periods=_periods(PERIOD))
    parent = "График 1"
    _line(data, "opening_balance", "100", 5, "Остаток на начало", parent=parent)
    _line(data, "financing_inflows", "50", 6, "Привлечение", parent=parent)
    _line(data, "closing_balance", "130", 8, "Остаток на конец", parent=parent)
    result = _run(data)
    [finding] = _codes(result, UNCHECKED)
    assert {"role": "repayment", "reason": "missing_row"} in finding.params["issues"]
    assert "delta" not in finding.params
    assert {item.cell_id for item in finding.locations} == {
        "Debt!C5",
        "Debt!C6",
        "Debt!C8",
    }
    assert _codes(result, BREAK) == []


def test_fixed_asset_balances_are_not_a_debt_check():
    """Остатки основных средств не дают сверку долга и не дают пропуск."""

    data = AuditInput(periods=_periods(PERIOD))
    parent = "ОСНОВНЫЕ СРЕДСТВА"
    _line(
        data,
        "opening_balance",
        "100",
        399,
        "Остаток на начало периода",
        parent=parent,
        sheet="Предпосылки",
    )
    _line(
        data,
        "closing_balance",
        "80",
        404,
        "Остаток на конец периода",
        parent=parent,
        sheet="Предпосылки",
    )
    for item in data.rows:
        item["unit"] = None
    result = _run(data)
    assert not result.findings
    assert result.calculation_evidence == ()


def test_fixed_assets_with_a_money_unit_are_not_a_debt_check():
    """Денежная единица не превращает основные средства в график долга."""

    data = AuditInput(periods=_periods(PERIOD))
    _line(
        data,
        "opening_balance",
        "100",
        5,
        "Остаток на начало периода",
        parent="Fixed assets",
        sheet="Баланс",
    )
    _line(
        data,
        "closing_balance",
        "80",
        8,
        "Остаток на конец периода",
        parent="Fixed assets",
        sheet="Баланс",
    )
    result = _run(data)
    assert not result.findings


def test_fixed_asset_path_without_that_parent_is_not_a_debt_check():
    """Раздел в пути строки снимает сверку, даже если родитель называется иначе."""

    data = AuditInput(periods=_periods(PERIOD))
    _line(
        data,
        "opening_balance",
        "100",
        399,
        "Остаток на начало периода",
        parent="Шапка",
        sheet="Предпосылки",
    )
    _line(
        data,
        "closing_balance",
        "80",
        404,
        "Остаток на конец периода",
        parent="Шапка",
        sheet="Предпосылки",
    )
    for item in data.rows:
        item["label_path_json"] = '["ОСНОВНЫЕ СРЕДСТВА"]'
    result = _run(data)
    assert not result.findings


def test_a_debt_repayment_that_mentions_fixed_assets_stays_in_the_check():
    """Упоминание основных средств в подписи погашения график долга не снимает."""

    data = AuditInput(periods=_periods(PERIOD))
    parent = "Кредит 1"
    _line(data, "opening_balance", "100", 5, "Остаток на начало периода", parent=parent)
    _line(
        data,
        "principal",
        "20",
        6,
        "Погашение кредита на приобретение основных средств",
        parent=parent,
    )
    _line(data, "closing_balance", "80", 7, "Остаток на конец периода", parent=parent)
    result = _run(data)
    assert result.findings


def test_blank_unit_outside_a_debt_schedule_is_not_a_debt_check():
    """Пустая единица у неденежных остатков вне долга не даёт пропуск."""

    data = AuditInput(periods=_periods(PERIOD))
    parent = "Запасы"
    _line(
        data,
        "opening_balance",
        "100",
        5,
        "Остаток на начало периода",
        parent=parent,
        sheet="Баланс",
    )
    _line(
        data,
        "closing_balance",
        "80",
        8,
        "Остаток на конец периода",
        parent=parent,
        sheet="Баланс",
    )
    for item in data.rows:
        item["unit"] = None
    result = _run(data)
    assert not result.findings
    assert result.calculation_evidence == ()


def test_blank_unit_on_a_debt_path_stays_in_the_check():
    """Пустая единица графика, который долг только по пути, сверку не снимает."""

    data = AuditInput(periods=_periods(PERIOD))
    _line(
        data,
        "opening_balance",
        "100",
        5,
        "Остаток на начало периода",
        parent="Шапка",
        sheet="Предпосылки",
    )
    _line(
        data,
        "closing_balance",
        "80",
        8,
        "Остаток на конец периода",
        parent="Шапка",
        sheet="Предпосылки",
    )
    for item in data.rows:
        item["unit"] = None
        item["label_path_json"] = '["Кредит 1"]'
    result = _run(data)
    [finding] = _codes(result, UNCHECKED)
    assert {"role": "draw", "reason": "missing_row"} in finding.params["issues"]
    assert "delta" not in finding.params


def test_blank_unit_on_a_debt_movement_schedule_stays_unit_mismatch():
    """Пустая единица настоящего графика долга остаётся несовпадением единицы."""

    data = AuditInput(periods=_periods(PERIOD))
    parent = "Блок"
    _line(
        data,
        "opening_balance",
        "100",
        5,
        "Остаток на начало периода",
        parent=parent,
        sheet="Предпосылки",
    )
    _line(
        data,
        "financing_inflows",
        "50",
        6,
        "Получено займов и кредитов",
        parent=parent,
        sheet="Предпосылки",
    )
    _line(
        data,
        "principal",
        "20",
        7,
        "Погашено займов и кредитов",
        parent=parent,
        sheet="Предпосылки",
    )
    _line(
        data,
        "closing_balance",
        "130",
        8,
        "Остаток на конец периода",
        parent=parent,
        sheet="Предпосылки",
    )
    for item in data.rows:
        item["unit"] = None
    result = _run(data)
    [finding] = _codes(result, UNCHECKED)
    assert {"role": "opening", "reason": "unit_mismatch"} in finding.params["issues"]
    assert "delta" not in finding.params
    assert _codes(result, BREAK) == []


def test_empty_unit_on_a_plain_parent_is_still_unit_mismatch():
    """Однозначная группа без money доходит до проверки единицы и на обычном родителе."""

    data = AuditInput(periods=_periods(PERIOD))
    parent = "График 1"
    _line(data, "opening_balance", "100", 5, "Остаток на начало", parent=parent)
    _line(data, "financing_inflows", "50", 6, "Привлечение", parent=parent)
    _line(data, "principal", "20", 7, "Погашение", parent=parent)
    _line(data, "closing_balance", "130", 8, "Остаток на конец", parent=parent)
    for item in data.rows:
        item["unit"] = None
    result = _run(data)
    [finding] = _codes(result, UNCHECKED)
    assert {"role": "opening", "reason": "unit_mismatch"} in finding.params["issues"]
    assert "delta" not in finding.params
    assert _codes(result, BREAK) == []


def test_linked_carry_stays_with_the_existing_rollforward_rule():
    """Голая ссылка на прошлый конец уже покрыта rollforward_break."""

    periods = [
        {"axis_id": "S!r2", "period_id": name, "period_index": index}
        for index, name in enumerate(("2024", "2025", "2026"))
    ]
    data = AuditInput(periods=periods)
    opening, closing = "S|5|S!r2", "S|6|S!r2"
    for key, _number, label, concept in (
        (opening, 5, "Остаток на начало", "opening_balance"),
        (closing, 6, "Остаток на конец", "closing_balance"),
    ):
        data.rows.append(
            row(
                key,
                label=label,
                parent_label=PARENT,
                currency="RUB",
                scale_factor=1,
                unit="money",
                has_formula=False,
                formula=None,
            )
        )
        data.bindings.append(
            {
                "row_key": key,
                "binding_key": data.rows[-1]["binding_key"],
                "effective_concept": concept,
                "is_primary": True,
                "status": "bound",
                "source": "confirmed",
            }
        )
    data.facts.extend(
        [
            fact(opening, "S!C5", "2024", "0"),
            fact(opening, "S!D5", "2025", "10"),
            fact(opening, "S!E5", "2026", "99"),
            fact(closing, "S!C6", "2024", "10"),
            fact(closing, "S!D6", "2025", "20"),
            fact(closing, "S!E6", "2026", "30"),
        ]
    )
    data.links.extend(
        link("S!D5", "=C6", opening, "2025", ("S!C6",))
        + link("S!E5", "=D6", opening, "2026", ("S!D6",))
    )
    result = _run(data, (CARRY, "rollforward_break"))
    assert _codes(result, CARRY) == []
    found = _codes(result, "rollforward_break")
    assert [(item.locations[0].cell_id, item.params["reason"]) for item in found] == [
        ("S!E5", "value_differs")
    ]


@pytest.mark.parametrize(
    ("sheet", "parent"),
    [
        ("Основные средства и кредиты", "Кредит 1"),
        ("Долг", "Кредиты на приобретение основных средств"),
    ],
)
def test_a_credit_named_beside_fixed_assets_keeps_the_break(sheet, parent):
    """Имя листа или назначение кредита не снимает разрыв тела."""

    data = AuditInput(periods=_periods(PERIOD))
    _line(
        data,
        "opening_balance",
        "100",
        5,
        "Остаток на начало",
        parent=parent,
        sheet=sheet,
    )
    _line(data, "financing_inflows", "50", 6, "Привлечение", parent=parent, sheet=sheet)
    _line(data, "principal", "20", 7, "Погашение", parent=parent, sheet=sheet)
    _line(
        data,
        "closing_balance",
        "140",
        8,
        "Остаток на конец",
        parent=parent,
        sheet=sheet,
    )
    result = _run(data)
    [finding] = _codes(result, BREAK)
    assert finding.params["expected"] == "130"
    assert finding.params["delta"] == "-10"
    assert {item.cell_id for item in finding.locations} == {
        f"{sheet}!C{number}" for number in (5, 6, 7, 8)
    }


def test_principal_excepting_accrued_interest_keeps_the_break():
    """«За исключением начисленных процентов» оставляет остаток тела в сверке."""

    data = AuditInput(periods=_periods(PERIOD))
    _line(
        data,
        "opening_balance",
        "100",
        5,
        "Остаток основного долга на начало периода за исключением начисленных процентов",
    )
    _line(data, "financing_inflows", "50", 6, "Привлечение")
    _line(data, "principal", "20", 7, "Погашение")
    _line(
        data,
        "closing_balance",
        "140",
        8,
        "Остаток основного долга на конец периода за исключением начисленных процентов",
    )
    result = _run(data)
    [finding] = _codes(result, BREAK)
    assert finding.params["expected"] == "130"
    assert finding.params["delta"] == "-10"
    assert {item.cell_id for item in finding.locations} == {
        "Debt!C5",
        "Debt!C6",
        "Debt!C7",
        "Debt!C8",
    }


def test_a_lease_section_is_not_a_principal_check():
    """Лизинг вне сверки тела. Пустая единица тут ни при чём: единица денежная."""

    data = AuditInput(periods=_periods(PERIOD))
    parent = "Обязательства по лизинговым платежам"
    _line(
        data,
        "opening_balance",
        "100",
        5,
        "Остаток на начало",
        parent=parent,
        sheet="Предпосылки",
    )
    _line(
        data,
        "financing_inflows",
        "50",
        6,
        "Привлечение",
        parent=parent,
        sheet="Предпосылки",
    )
    _line(data, "principal", "20", 7, "Погашение", parent=parent, sheet="Предпосылки")
    _line(
        data,
        "closing_balance",
        "140",
        8,
        "Остаток на конец",
        parent=parent,
        sheet="Предпосылки",
    )
    result = _run(data)
    assert not result.findings
    assert result.calculation_evidence == ()


def test_issued_debt_with_a_blank_unit_stays_a_diagnostic_skip():
    """Выпущенный долг с пустой единицей даёт пропуск переноса, не число и не молчание."""

    data = AuditInput(periods=_periods(PERIOD, NEXT))
    parent = "Выпущенные торгуемые долговые инструменты"
    sheet = "Предпосылки"
    opening = _line(
        data,
        "opening_balance",
        "100",
        490,
        "Остаток на начало периода",
        parent=parent,
        sheet=sheet,
    )
    _line(
        data,
        "closing_balance",
        "100",
        494,
        "Остаток на конец периода",
        parent=parent,
        sheet=sheet,
    )
    data.facts.append(fact(opening, f"{sheet}!D490", NEXT, "100", "cached", AXIS))
    for item in data.rows:
        item["unit"] = None
    result = _run(data)
    carry = [
        item
        for item in _codes(result, UNCHECKED)
        if item.params.get("gap") == "carry_forward"
    ]
    [finding] = carry
    assert {"role": "opening", "reason": "unit_mismatch"} in finding.params["issues"]
    assert {"role": "closing", "reason": "unit_mismatch"} in finding.params["issues"]
    assert "delta" not in finding.params
    assert _codes(result, BREAK) == []
    assert _codes(result, CARRY) == []


def test_a_bank_credit_on_a_lease_sheet_keeps_the_break():
    """Лист лизинга не прячет банковский кредит. Чистый лизинг остаётся вне сверки."""

    data = AuditInput(periods=_periods(PERIOD))
    sheet = "Лизинговый портфель"
    credit = "Банковский кредит на финансирование портфеля"
    lease = "Обязательства по лизингу"
    _line(
        data,
        "opening_balance",
        "100",
        5,
        "Остаток на начало",
        parent=credit,
        sheet=sheet,
    )
    _line(data, "financing_inflows", "50", 6, "Привлечение", parent=credit, sheet=sheet)
    _line(data, "principal", "20", 7, "Погашение", parent=credit, sheet=sheet)
    _line(
        data,
        "closing_balance",
        "140",
        8,
        "Остаток на конец",
        parent=credit,
        sheet=sheet,
    )
    _line(
        data,
        "opening_balance",
        "30",
        15,
        "Остаток на начало",
        parent=lease,
        sheet=sheet,
    )
    _line(data, "financing_inflows", "10", 16, "Платёж", parent=lease, sheet=sheet)
    _line(data, "principal", "5", 17, "Платёж тела", parent=lease, sheet=sheet)
    _line(
        data, "closing_balance", "20", 18, "Остаток на конец", parent=lease, sheet=sheet
    )
    result = _run(data)
    [finding] = _codes(result, BREAK)
    assert finding.params["expected"] == "130"
    assert finding.params["delta"] == "-10"
    assert {item.cell_id for item in finding.locations} == {
        f"{sheet}!C{number}" for number in (5, 6, 7, 8)
    }
    assert result.calculation_evidence[0].fact_uses
    assert {item.cell_id for item in result.calculation_evidence[0].fact_uses} == {
        f"{sheet}!C{number}" for number in (5, 6, 7, 8)
    }


def test_a_lease_sheet_without_a_subsection_is_not_a_debt_check():
    """Чистый лист лизинга без своего подраздела в сверку тела не входит."""

    data = AuditInput(periods=_periods(PERIOD))
    sheet = "Лизинговые обязательства"
    _line(
        data,
        "opening_balance",
        "100",
        5,
        "Остаток на начало",
        parent="График",
        sheet=sheet,
    )
    _line(
        data,
        "closing_balance",
        "80",
        8,
        "Остаток на конец",
        parent="График",
        sheet=sheet,
    )
    result = _run(data)
    assert not result.findings
    assert result.calculation_evidence == ()


def test_fixed_assets_under_a_credit_portfolio_are_not_a_debt_check():
    """Старший «Кредитный портфель» не делает раздел основных средств графиком долга."""

    data = AuditInput(periods=_periods(PERIOD))
    parent = "Основные средства"
    sheet = "Долг и активы"
    _line(
        data,
        "opening_balance",
        "100",
        5,
        "Остаток на начало периода",
        parent=parent,
        sheet=sheet,
    )
    _line(
        data,
        "closing_balance",
        "80",
        8,
        "Остаток на конец периода",
        parent=parent,
        sheet=sheet,
    )
    for item in data.rows:
        item["label_path_json"] = '["Кредитный портфель", "Основные средства"]'
    result = _run(data)
    assert not result.findings
    assert result.calculation_evidence == ()


def test_fixed_assets_on_a_debt_named_sheet_are_not_a_debt_check():
    """Название листа со словом «долг» не делает раздел основных средств графиком долга."""

    data = AuditInput(periods=_periods(PERIOD))
    parent = "Основные средства"
    sheet = "Долг и активы"
    _line(
        data,
        "opening_balance",
        "100",
        5,
        "Остаток на начало периода",
        parent=parent,
        sheet=sheet,
    )
    _line(
        data,
        "closing_balance",
        "80",
        8,
        "Остаток на конец периода",
        parent=parent,
        sheet=sheet,
    )
    result = _run(data)
    assert not result.findings
    assert result.calculation_evidence == ()


def test_blank_unit_financial_investments_are_not_a_debt_check():
    """Финансовые вложения с пустой единицей в сверку тела не возвращаются."""

    data = AuditInput(periods=_periods(PERIOD))
    parent = "Долгосрочные финансовые вложения"
    _line(
        data,
        "opening_balance",
        "100",
        500,
        "Остаток на начало периода",
        parent=parent,
        sheet="Предпосылки",
    )
    _line(
        data,
        "closing_balance",
        "80",
        503,
        "Остаток на конец периода",
        parent=parent,
        sheet="Предпосылки",
    )
    for item in data.rows:
        item["unit"] = None
    result = _run(data)
    assert not result.findings
    assert result.calculation_evidence == ()
