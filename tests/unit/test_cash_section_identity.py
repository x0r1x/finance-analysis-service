from decimal import Decimal

import pytest

from finance_analysis.application.catalog import load_catalog
from finance_analysis.application.rule_engine import (
    execute_rules,
    load_rules,
    select_rules,
)
from finance_analysis.domain.findings import AuditInput
from tests.unit.rule_inputs import fact, link, row

BREAK = "cash_section_identity_break"
UNCHECKED = "cash_section_identity_unchecked"
AXIS = "S!r2"
PERIOD = "2025"
ROLES = ("operating_cash_flow", "investing_cash_flow", "financing_cash_flow", "ncf")


def _input(values=("100", "-30", "5", "75")) -> AuditInput:
    data = AuditInput(periods=[{"axis_id": AXIS, "period_id": PERIOD}])
    for number, (role, value) in enumerate(zip(ROLES, values, strict=True), start=3):
        _append(data, role, value, number)
    return data


def _append(
    data,
    concept,
    value,
    number,
    *,
    axis=AXIS,
    block=AXIS,
    parent="Cash flow statement",
    **extra,
):
    key = f"S|{number}|{block}"
    data.rows.append(
        row(
            key,
            label=concept,
            block_id=block,
            label_path_text=f"{parent} › {concept}",
            parent_label=parent,
            currency="RUB",
            scale_factor=1000,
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
            **extra,
        }
    )
    data.facts.append(
        fact(
            key,
            f"S!B{number}",
            PERIOD,
            value,
            "empty" if value is None else "cached",
            axis,
        )
    )


def _run(data):
    return execute_rules(select_rules(load_rules(), [BREAK, UNCHECKED]), data)


@pytest.mark.parametrize(
    ("published", "expected", "broken"),
    [
        ("75", "0", False),
        ("74.995", "0.005", False),
        ("75.005", "-0.005", False),
        ("74.9949", "0.0051", True),
        ("75.0051", "-0.0051", True),
        ("80", "-5", True),
    ],
)
def test_signed_sections_and_technical_tolerance(published, expected, broken):
    result = _run(_input(("100", "-30", "5", published)))
    assert [item.code for item in result.findings] == ([BREAK] if broken else [])
    [evidence] = result.calculation_evidence
    [period] = evidence.period_results
    assert period.value == Decimal(expected)
    assert period.status == "computed"
    assert {item.cell_id for item in evidence.fact_uses} == {
        "S!B3",
        "S!B4",
        "S!B5",
        "S!B6",
    }
    if broken:
        [finding] = result.findings
        assert finding.params["residual"] == expected
        assert finding.params["currency"] == "RUB"
        assert finding.params["scale_factor"] == "1000"
        assert {item.cell_id for item in finding.locations} == {
            "S!B3",
            "S!B4",
            "S!B5",
            "S!B6",
        }


def test_converts_the_cached_value_to_the_published_scale():
    data = _input(("0.1", "-30", "5", "75"))
    data.rows[0]["scale_factor"] = 1000000
    data.facts[0]["normalized_value"] = Decimal(100000)
    result = _run(data)
    assert result.findings == ()
    [use, *_] = result.calculation_evidence[0].fact_uses
    assert use.raw_value == Decimal("0.1")
    assert use.effective_value == Decimal(100)
    assert use.scale_applied


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("currency", "USD", "currency_mismatch"),
        ("scale_factor", None, "scale_unknown"),
        ("unit", "rate", "unit_mismatch"),
    ],
)
def test_incompatible_measure_does_not_produce_a_numeric_result(field, value, reason):
    data = _input()
    data.rows[1][field] = value
    _unchecked(data, "investing_cash_flow", reason)


def test_uses_raw_cache_precision_instead_of_decimal_projection_or_number_format():
    data = _input(("1.0000000000001", "0", "0", "0.995"))
    data.facts[0]["value_dec"] = Decimal("1.0000000000")
    data.rows[0]["number_format"] = "0.00"
    [finding] = _run(data).findings
    assert finding.params["residual"] == "0.0050000000001"


def test_separate_fx_uses_its_sign_and_requires_a_value():
    data = _input(("100", "-30", "5", "72"))
    _append(data, "fx_on_cash", "-3", 7)
    result = _run(data)
    assert not result.findings
    assert result.calculation_evidence[0].period_results[0].value == 0
    assert result.calculation_evidence[0].fact_uses[-1].cell_id == "S!B7"
    data = _input()
    _append(data, "fx_on_cash", None, 7)
    _unchecked(data, "fx_on_cash", "missing_value")


def test_an_fx_effect_already_in_a_section_total_is_not_added_twice():
    data = _input()
    _append(data, "fx_on_cash", "-3", 7)
    data.links.extend(
        link("S!B3", "=B8+20", data.rows[0]["row_key"], PERIOD, ("S!B8",))
    )
    data.links.extend(link("S!B8", "=B7+83", None, PERIOD, ("S!B7",)))
    result = _run(data)
    assert not result.findings
    assert len(result.calculation_evidence[0].fact_uses) == 4


@pytest.mark.parametrize("has_fact", [True, False])
def test_the_explicit_fx_line_can_be_empty_in_the_entire_report(has_fact):
    data = _input()
    _append(data, None, None, 7, status="not_applicable")
    data.glossary = load_catalog()
    data.rows[-1]["label"] = (
        "Величина влияния изменения курса иностранной валюты по отношению к рублю"
    )
    if not has_fact:
        data.facts.pop()
    _unchecked(data, "fx_on_cash", "missing_value")


def test_fx_only_in_a_condition_is_a_separate_operand():
    data = _input(("100", "-30", "5", "72"))
    _append(data, "fx_on_cash", "-3", 7)
    data.links.extend(
        link(
            "S!B3", "=IF(B7=0,0,B9)", data.rows[0]["row_key"], PERIOD, ("S!B7", "S!B9")
        )
    )
    result = _run(data)
    assert not result.findings
    [evidence] = result.calculation_evidence
    assert evidence.period_results[0].value == 0
    assert evidence.fact_uses[-1].cell_id == "S!B7"


@pytest.mark.parametrize(
    ("formula", "refs", "reason"),
    [
        ("=B9-B7", ("S!B9", "S!B7"), "fx_inclusion_unknown"),
        ("=B9*B7", ("S!B9", "S!B7"), "fx_inclusion_unknown"),
        ("=B9+B7+B7", ("S!B9", "S!B7"), "fx_multiple_inclusions"),
        ("=B9+C7", ("S!B9", "S!C7"), "fx_inclusion_unknown"),
    ],
)
def test_fx_with_an_unconfirmed_application_is_unchecked(formula, refs, reason):
    data = _input()
    _append(data, "fx_on_cash", "-3", 7)
    data.facts.append(fact(data.rows[-1]["row_key"], "S!C7", "2026", "-5"))
    data.links.extend(link("S!B3", formula, data.rows[0]["row_key"], PERIOD, refs))
    _unchecked(data, "fx_on_cash", reason)


@pytest.mark.parametrize("other_total", ["S!B4", "S!B6"])
def test_fx_cannot_be_applied_twice(other_total):
    data = _input()
    _append(data, "fx_on_cash", "-3", 7)
    data.links.extend(
        link("S!B3", "=B9+B7", data.rows[0]["row_key"], PERIOD, ("S!B9", "S!B7"))
    )
    data.links.extend(link(other_total, "=B10+B7", None, PERIOD, ("S!B10", "S!B7")))
    _unchecked(data, "fx_on_cash", "fx_multiple_inclusions")


def test_rate_and_effect_in_an_unrelated_block_do_not_enter_the_reconciliation():
    data = _input()
    _append(data, "exchange_rate", "58.35", 7)
    _append(
        data, "fx_on_cash", "-3", 8, block="S!r8", parent="Cash flow of a subsidiary"
    )
    result = _run(data)
    assert not result.findings
    assert result.calculation_evidence[0].period_results[0].value == 0
    assert len(result.calculation_evidence[0].fact_uses) == 4


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("axis", "axis_mismatch"),
        ("scenario", "scenario_mismatch"),
        ("perimeter", "report_scope_mismatch"),
        ("basis", "period_basis_mismatch"),
    ],
)
def test_does_not_replace_a_missing_total_from_another_report_or_axis(change, reason):
    data = _input()
    if change == "axis":
        data.facts[1]["axis_id"] = "S!r10"
    elif change == "scenario":
        data.bindings[1]["evidence"] = {"scenario": "alt"}
    elif change == "perimeter":
        data.rows[1]["label_path_text"] = (
            "Cash flow statement › Subsidiary › Investing cash flow"
        )
    else:
        data.bindings[1]["evidence"] = {"period_basis": "ytd"}
    _unchecked(data, "investing_cash_flow", reason)


def test_missing_duplicate_and_irrelevant_inputs():
    data = _input()
    data.bindings.pop(1)
    _unchecked(data, "investing_cash_flow", "missing_row")
    data = _input()
    data.bindings.pop()
    _unchecked(data, "ncf", "missing_row")
    data = _input()
    _append(data, "investing_cash_flow", "-30", 8)
    _unchecked(data, "investing_cash_flow", "ambiguous_row")
    data = _input()
    del data.bindings[1:]
    assert not _run(data).findings
    assert not _run(data).calculation_evidence


def test_published_total_can_link_the_sections_in_another_block_on_the_same_axis():
    data = _input()
    data.rows[-1].update(block_id="S!r10", label_path_text="Net cash flow › NCF")
    data.bindings[-1]["evidence"] = {"role": "component", "component_of": "S|8|S!r11"}
    _append(data, "ncf", "95", 8, block="S!r11", parent="Adjusted cash flow")
    data.links.extend(
        link(
            "S!B6",
            "=B3+B4+B5",
            data.rows[3]["row_key"],
            PERIOD,
            ("S!B3", "S!B4", "S!B5"),
        )
    )
    data.links.extend(
        link("S!B8", "=B6+20", data.rows[-1]["row_key"], PERIOD, ("S!B6",))
    )
    result = _run(data)
    assert not result.findings
    [evidence] = result.calculation_evidence
    assert evidence.period_results[0].value == 0
    assert evidence.fact_uses[-1].cell_id == "S!B6"


def test_a_complete_formula_cannot_mix_two_reports_on_the_same_axis():
    data = _input()
    data.rows[1].update(
        block_id="S!r20", label_path_text="Subsidiary › Investing cash flow"
    )
    data.rows[-1].update(block_id="S!r10", label_path_text="Net cash flow › NCF")
    data.links.extend(
        link(
            "S!B6",
            "=B3+B4+B5",
            data.rows[3]["row_key"],
            PERIOD,
            ("S!B3", "S!B4", "S!B5"),
        )
    )
    _unchecked(data, "investing_cash_flow", "report_scope_mismatch")


@pytest.mark.parametrize("reference", ["B4", "C30"])
def test_report_membership_from_the_formula_is_period_specific(reference):
    data = _input()
    data.rows[-1].update(block_id="S!r10", label_path_text="Net cash flow › NCF")
    _append(data, "investing_cash_flow", "-30", 30, block="S!r20", parent="Subsidiary")
    for number, row_item in zip((3, 4, 5, 6, 30), data.rows, strict=True):
        data.facts.append(fact(row_item["row_key"], f"S!C{number}", "2026", "100"))
    data.links.extend(
        link(
            "S!B6",
            "=B3+B4+B5",
            data.rows[3]["row_key"],
            PERIOD,
            ("S!B3", "S!B4", "S!B5"),
        )
    )
    data.links.extend(
        link(
            "S!C6",
            f"=C3+{reference}+C5",
            data.rows[3]["row_key"],
            "2026",
            ("S!C3", f"S!{reference}", "S!C5"),
        )
    )
    result = _run(data)
    [finding] = result.findings
    assert finding.code == UNCHECKED
    assert finding.params["periods"] == ["2026"]
    assert {
        "role": "investing_cash_flow",
        "reason": "report_scope_mismatch",
    } in finding.params["issues"]
    [evidence] = result.calculation_evidence
    assert [(period.period_id, period.value) for period in evidence.period_results] == [
        (PERIOD, 0)
    ]


def test_subsections_of_one_report_can_supply_its_totals():
    data = _input()
    for row_item, section in zip(
        data.rows[:3], ("Operations", "Investing", "Financing"), strict=True
    ):
        row_item["label_path_text"] = f"Cash flow statement › {section} › Total"
    data.links.extend(
        link(
            "S!B6",
            "=SUM(B3:B5)",
            data.rows[3]["row_key"],
            PERIOD,
            ("S!B3", "S!B4", "S!B5"),
        )
    )
    result = _run(data)
    assert not result.findings
    [evidence] = result.calculation_evidence
    assert evidence.period_results[0].value == 0
    assert {item.cell_id for item in evidence.fact_uses} == {
        "S!B3",
        "S!B4",
        "S!B5",
        "S!B6",
    }


def _unchecked(data, role, reason):
    result = _run(data)
    [finding] = result.findings
    assert finding.code == UNCHECKED
    assert finding.finding_kind == "warning"
    assert finding.params["periods"] == [PERIOD]
    assert {"role": role, "reason": reason} in finding.params["issues"]
    assert result.calculation_evidence == ()


@pytest.mark.parametrize(
    ("label", "concept"),
    [
        ("Итого инвестиционный денежный поток", "investing_cash_flow"),
        ("ИТОГО - Инвестиционный денежный поток", "investing_cash_flow"),
        ("Итого финансовый денежный поток", "financing_cash_flow"),
        ("ИТОГО - Финансовый денежный поток", "financing_cash_flow"),
        ("ИТОГО - Чистый денежный поток", "ncf"),
        ("Итого инвестиционный денежный поток по приобретению активов", None),
        ("Итого финансовый денежный поток, проценты", None),
        ("Обменный курс USD/RUB", None),
    ],
)
def test_only_the_section_total_labels_are_aliases(label, concept):
    match = load_catalog().resolve(label)
    assert (match.concept if match else None) == concept
