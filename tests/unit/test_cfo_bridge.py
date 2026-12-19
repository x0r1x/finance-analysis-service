from decimal import Decimal

import pytest

from finance_analysis.application.rule_engine import (
    execute_rules,
    load_rules,
    select_rules,
)
from finance_analysis.domain.findings import AuditInput
from tests.unit.rule_inputs import fact, link, row

BREAK = "cfo_bridge_break"
UNCHECKED = "cfo_bridge_unchecked"
ROLES = ("net_income", "depreciation", "nwc_change", "operating_cash_flow")


def _input(
    formula="=B3+B4+B5",
    refs=("S!B3", "S!B4", "S!B5"),
    values=("100", "20", "-5", "115"),
):
    data = AuditInput()
    for index, (role, value) in enumerate(zip(ROLES, values, strict=True), start=3):
        key = f"S|{index}|S!r2"
        metadata = row(
            key,
            label=role,
            block_id="S!r2",
            unit="money",
            currency="RUB",
            scale_factor=1000,
        )
        data.rows.append(metadata)
        data.bindings.append(
            {
                "row_key": key,
                "binding_key": metadata["binding_key"],
                "effective_concept": role,
                "status": "bound",
            }
        )
        data.facts.append(
            fact(
                key,
                f"S!B{index}",
                "2025",
                value,
                "cached" if value is not None else "empty",
            )
        )
    if formula is not None:
        data.links = link("S!B6", formula, data.rows[-1]["row_key"], "2025", refs)
    return data


def _run(data):
    return execute_rules(select_rules(load_rules(), [BREAK, UNCHECKED]), data)


def test_publishes_successful_explanation_and_citations():
    result = _run(_input())
    assert result.findings == ()
    [evidence] = result.calculation_evidence
    assert {u.cell_id for u in evidence.fact_uses} == {"S!B3", "S!B4", "S!B5", "S!B6"}
    [period] = evidence.period_results
    assert period.value == Decimal(0)
    assert period.steps[0].output_value == Decimal(115)


def test_guarded_formula_and_signed_capital_input():
    data = _input(
        '=IF(ISERROR(B2),"",SUM(B3:B4)-B5)',
        ("S!B2", "S!B3", "S!B4", "S!B5"),
        ("100", "20", "5", "115"),
    )
    result = _run(data)
    assert result.findings == ()
    assert result.calculation_evidence[0].period_results[0].value == Decimal(0)
    assert (
        result.calculation_evidence[0]
        .period_results[0]
        .steps[0]
        .parameters["coefficients"]["nwc_change"]
        == -1
    )


def test_missing_vs_explicit_zero():
    data = _input(values=("100", "20", None, "120"))
    check = _run(data)
    assert [item.code for item in check.findings] == [UNCHECKED]
    data = _input(values=("100", "20", "0", "120"))
    data.facts[2]["value_status"] = "zero_explicit"
    assert _run(data).findings == ()


@pytest.mark.parametrize(
    ("formula", "refs"),
    [
        ("=B3+B4+B5+1", ("S!B3", "S!B4", "S!B5")),
        ("=B3+B4+B5+B7", ("S!B3", "S!B4", "S!B5", "S!B7")),
        ("=B3+B4+B5+B3", ("S!B3", "S!B4", "S!B5")),
        ("=SUM(B2:B5)", ("S!B3", "S!B4", "S!B5")),
        ("=IF(B2,B3+B4+B5,0)", ("S!B2", "S!B3", "S!B4", "S!B5")),
        (None, ()),
    ],
)
def test_never_claims_a_complete_explanation_for_unproven_arithmetic(formula, refs):
    result = _run(_input(formula, refs))
    assert [item.code for item in result.findings] == [UNCHECKED]
    assert not result.calculation_evidence


@pytest.mark.parametrize(
    ("target", "key", "value"),
    [
        ("rows", "currency", "USD"),
        ("rows", "scale_factor", None),
        ("rows", "unit", "rate"),
        ("rows", "block_id", "Other"),
        ("rows", "parent_label", "Standalone"),
        ("facts", "axis_id", "another-axis"),
        ("facts", "period_id", "2024"),
        ("bindings", "status", "ambiguous"),
        ("bindings", "stale", True),
    ],
)
def test_does_not_mix_incompatible_or_ambiguous_rows(target, key, value):
    data = _input()
    getattr(data, target)[1][key] = value
    result = _run(data)
    assert [item.code for item in result.findings] == [UNCHECKED]
    assert not result.calculation_evidence


def test_published_residual_beyond_tolerance_is_a_finding():
    result = _run(_input(values=("100", "20", "-5", "114.9949")))
    [finding] = result.findings
    assert finding.code == BREAK
    assert finding.params["residual"] == "0.0051"
    assert {location.cell_id for location in finding.locations} == {
        "S!B3",
        "S!B4",
        "S!B5",
        "S!B6",
    }


@pytest.mark.parametrize("field", ["period_basis", "scenario"])
def test_rejects_signaled_basis_or_scenario_conflicts(field):
    data = _input()
    data.bindings[1]["evidence"] = {field: "ytd" if field == "period_basis" else "alt"}
    [finding] = _run(data).findings
    assert finding.params["issues"]["depreciation"] == "scope_or_basis_mismatch"


def test_literal_depreciation_label_is_local_and_does_not_change_the_binding():
    data = _input()
    data.rows[1]["label"] = "Амортизация за кв."
    data.bindings[1].update(effective_concept=None, status="unknown")
    [evidence] = _run(data).calculation_evidence
    [period] = evidence.period_results
    assert period.steps[0].parameters["role_sources"]["depreciation"] == "exact_label"
    assert data.bindings[1]["effective_concept"] is None


def test_formula_cannot_choose_two_rows_of_one_bridge_role():
    data = _input(formula="=B3+B4+B5+B7", refs=("S!B3", "S!B4", "S!B5", "S!B7"))
    data.rows.append({**data.rows[1], "row_key": "S|7|S!r2", "binding_key": "bk-S-7"})
    data.bindings.append(
        {**data.bindings[1], "row_key": "S|7|S!r2", "binding_key": "bk-S-7"}
    )
    data.facts.append(fact("S|7|S!r2", "S!B7", "2025", "5"))
    [finding] = _run(data).findings
    assert finding.params["issues"]["depreciation"] == "ambiguous_operand"


def test_truncated_graph_does_not_prove_a_bridge():
    data = _input()
    data.links[-1]["truncated"] = True
    [finding] = _run(data).findings
    assert finding.params["issues"]["formula"] == "no_complete_total_formula"


def test_blank_published_cfo_with_real_inputs_is_unchecked_but_no_empty_period_noise():
    data = _input(values=("100", "20", "-5", None))
    data.facts.append(fact("S|6|S!r2", "S!C6", "2026", None, "empty"))
    result = _run(data)
    [finding] = result.findings
    assert finding.params["issues"]["operating_cash_flow"] == "missing_value"
    assert {item.cell_id for item in finding.locations} == {
        "S!B3",
        "S!B4",
        "S!B5",
        "S!B6",
    }
    assert not result.calculation_evidence


@pytest.mark.parametrize("opposite", ["operating_cash_flow", "nwc_change"])
def test_ambiguous_total_binding_is_reported_instead_of_disappearing(opposite):
    data = _input()
    binding = data.bindings[-1]
    data.bindings.extend(
        [{**binding, "effective_concept": opposite, "status": "bound"}]
    )
    result = _run(data)
    [finding] = result.findings
    assert finding.params["issues"]["operating_cash_flow"] == "ambiguous_total_binding"
    assert not result.calculation_evidence


def test_declared_absent_cfo_cannot_publish_positive_evidence():
    data = _input()
    data.absent = frozenset({"operating_cash_flow"})
    result = _run(data)
    [finding] = result.findings
    assert finding.params["issues"]["operating_cash_flow"] == "declared_absent"
    assert not result.calculation_evidence


def test_duplicate_binding_cannot_trigger_exact_label_fallback():
    data = _input()
    data.rows[1]["label"] = "Амортизация за кв."
    data.bindings[1].update(effective_concept=None, status="unknown")
    data.bindings.append(dict(data.bindings[1]))
    result = _run(data)
    assert [finding.code for finding in result.findings] == [UNCHECKED]
    assert not result.calculation_evidence


def test_duplicate_total_facts_produce_only_one_anchored_finding():
    data = _input()
    data.facts.append(fact("S|6|S!r2", "S!C6", "2025", "115"))
    result = _run(data)
    [finding] = result.findings
    assert finding.params["issues"]["operating_cash_flow"] == "ambiguous_total"
    assert {item.cell_id for item in finding.locations} == {"S!B6", "S!C6"}
    assert not result.calculation_evidence


def test_stale_total_binding_is_not_silently_omitted():
    data = _input()
    data.bindings[-1]["stale"] = True
    result = _run(data)
    [finding] = result.findings
    assert (
        finding.params["issues"]["operating_cash_flow"] == "unavailable_total_binding"
    )
    assert not result.calculation_evidence


def _bridge(formula, *, expected_value, operands=("100", "20", "-5")):
    result = execute_rules(
        list(load_rules().values()), _input(formula, values=(*operands, expected_value))
    )
    return (
        [f for f in result.findings if f.code in {BREAK, UNCHECKED}],
        [
            e
            for e in result.calculation_evidence
            if e.metric == "operating_cash_flow_bridge"
        ],
    )


@pytest.mark.parametrize(
    "formula",
    ['=IF(0,B3+B4+B5,"999")', '=IFERROR(B3+B4+B5," 999,0 ")'],
)
def test_numeric_text_fallback_cannot_prove_cfo(formula):
    findings, evidence = _bridge(formula, expected_value="999")
    assert [f.code for f in findings] == [UNCHECKED], [
        (f.code, f.params, [p.cell_id for p in f.locations]) for f in findings
    ]
    [finding] = findings
    assert finding.params["issues"]["formula"] == "unsupported_or_repeated_operand"
    assert "residual" not in finding.params and "inputs" not in finding.params
    assert {p.cell_id for p in finding.locations} == {"S!B6"}
    assert not evidence


@pytest.mark.parametrize(
    "formula",
    ['=IF(1,B3+B4-B5,"")', '=IFERROR(B3+B4-B5,"не применимо")'],
)
def test_nonnumeric_text_keeps_signed_cfo_and_cites_real_break(formula):
    findings, evidence = _bridge(
        formula, expected_value="114", operands=("100", "20", "5")
    )
    [finding] = findings
    assert finding.code == BREAK
    assert finding.params["residual"] == "1"
    assert {p.cell_id for p in finding.locations} == {"S!B3", "S!B4", "S!B5", "S!B6"}
    [period] = evidence[0].period_results
    assert period.steps[0].output_value == Decimal(115)
    assert period.steps[0].parameters["coefficients"]["nwc_change"] == -1
