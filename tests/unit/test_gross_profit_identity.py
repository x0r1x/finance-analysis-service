"""Сверка валовой прибыли: маршрут аудита, знак расхода и пропуски."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from finance_analysis.application.analyses import Analyses, Target
from finance_analysis.application.model_types import load_model_types
from finance_analysis.application.rule_engine import (
    execute_rules,
    load_rules,
    requirements,
    select_rules,
)
from finance_analysis.domain.book import Head
from finance_analysis.domain.calculation import ratio_cells, signed_refs
from finance_analysis.domain.calculation.composed_ratio import composed_ratio
from finance_analysis.domain.findings import AuditInput
from finance_analysis.domain.model_types import Composed, Effective, Side
from tests.unit.rule_inputs import fact, link, row

BREAK = "gross_profit_identity_break"
UNCHECKED = "gross_profit_identity_unchecked"
AXIS = "S!r2"
PERIOD = "2015Q3"
STATEMENT = "Фин отчетность РСБУ"
STATEMENT_AXIS = f"{STATEMENT}!r24"
QUARTER_BLOCK = f"{STATEMENT}!r127"
QUARTER_PATH = f"{STATEMENT} › Изменения OПиУ за кв."
OUTPUTS = "Outputs"
OUTPUTS_AXIS = f"{OUTPUTS}!r67"


def _input(values=("100", "65", "35")) -> AuditInput:
    data = AuditInput(
        periods=[{"axis_id": AXIS, "period_id": PERIOD, "grain": "quarter"}]
    )
    for number, (concept, value) in enumerate(
        zip(("revenue", "cogs", "gross_profit"), values, strict=True), start=3
    ):
        _append(data, concept, value, number)
    return data


def _append(
    data,
    concept,
    value,
    number,
    *,
    axis=AXIS,
    block=AXIS,
    parent="Statement",
    sheet="S",
    period=PERIOD,
    cell=None,
    evidence=None,
    **extra,
):
    key = f"{sheet}|{number}|{block}"
    data.rows.append(
        row(
            key,
            label=concept,
            block_id=block,
            label_path_text=f"{parent} › {concept}",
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
            "source": "inferred",
            "evidence": evidence or {},
            **extra,
        }
    )
    data.facts.append(
        fact(
            key,
            cell or f"{sheet}!B{number}",
            period,
            value,
            "empty" if value is None else "cached",
            axis,
        )
    )
    return key


def _run(data, codes=(BREAK, UNCHECKED)):
    selected = None if codes is None else list(codes)
    return execute_rules(select_rules(load_rules(), selected), data)


def _unchecked(data, role, reason):
    result = _run(data)
    [finding] = [item for item in result.findings if item.code == UNCHECKED]
    assert finding.finding_kind == "warning"
    assert finding.params["periods"] == [PERIOD]
    assert {"role": role, "reason": reason} in finding.params["issues"]
    assert result.calculation_evidence == ()
    assert not any(item.code == BREAK for item in result.findings)


def test_break_comes_through_the_audit_route_with_delta_and_three_addresses():
    """100 − 65 при опубликованных 40: дельта расчёт минус публикация равна −5."""

    data = _input(("100", "65", "40"))
    result = _run(data, None)
    findings = [item for item in result.findings if item.code == BREAK]
    [finding] = findings
    assert finding.params["expected"] == "35"
    assert finding.params["published"] == "40"
    assert finding.params["delta"] == "-5"
    assert finding.params["periods"] == [PERIOD]
    assert finding.params["inputs"] == {
        "revenue": "S!B3",
        "cogs": "S!B4",
        "gross_profit": "S!B5",
    }
    assert {item.cell_id for item in finding.locations} == {"S!B3", "S!B4", "S!B5"}
    [evidence] = [
        item
        for item in result.calculation_evidence
        if item.metric == "gross_profit_identity"
    ]
    assert evidence.period_results[0].value == Decimal(-5)
    assert {item.cell_id for item in evidence.fact_uses} == {"S!B3", "S!B4", "S!B5"}


def test_positive_expense_is_subtracted_and_negative_expense_is_added():
    positive = _run(_input(("100", "65", "35")))
    assert not any(item.code == BREAK for item in positive.findings)
    assert (
        positive.calculation_evidence[0]
        .period_results[0]
        .steps[0]
        .parameters["cogs_sign"]
        == "subtract"
    )
    assert positive.calculation_evidence[0].period_results[0].value == 0
    negative = _run(_input(("103957", "-60000", "43957")))
    assert not any(item.code == BREAK for item in negative.findings)
    step = negative.calculation_evidence[0].period_results[0].steps[0]
    assert step.parameters["cogs_sign"] == "add"
    assert step.parameters["formula"] == "revenue + cogs"
    assert step.output_value == 0


def test_sign_is_not_chosen_by_the_smaller_residual():
    """Плюс в формуле и положительный расход не превращаются в вычитание, даже если оно сходится."""

    for published in ("35", "165"):
        data = _input(("100", "65", published))
        data.links.extend(
            link("S!B5", "=B3+B4", data.rows[2]["row_key"], PERIOD, ("S!B3", "S!B4"))
        )
        _unchecked(data, "cogs", "sign_evidence_conflict")


def test_an_inflow_label_on_the_cost_row_is_not_resolved_arithmetically():
    data = _input()
    data.semantics.append({"row_key": data.rows[1]["row_key"], "sign": "inflow"})
    _unchecked(data, "cogs", "sign_evidence_conflict")


@pytest.mark.parametrize("operator", ["+", "-"])
def test_zero_cost_accepts_either_proven_formula_sign(operator):
    data = _input(("100", "0", "100"))
    data.links.extend(
        link(
            "S!B5",
            f"=B3{operator}B4",
            data.rows[2]["row_key"],
            PERIOD,
            ("S!B3", "S!B4"),
        )
    )
    result = _run(data)
    assert not result.findings
    (evidence,) = result.calculation_evidence
    (step,) = evidence.period_results[0].steps
    assert step.parameters["formula"] == f"revenue {operator} cogs"
    assert step.output_value == 0


@pytest.mark.parametrize("codes", [(BREAK,), (UNCHECKED,), (BREAK, UNCHECKED)])
async def test_filtered_audit_loads_sign_semantics(codes):
    data = _input(("100", "65", "40"))
    row_semantics = [{"row_key": data.rows[1]["row_key"], "sign": "inflow"}]
    tables = {
        "dim_row": data.rows,
        "dim_period": data.periods,
        "fact_observation": data.facts,
    }
    derived = {
        "bindings": data.bindings,
        "period_semantics": [],
        "row_semantics": row_semantics,
    }
    service = SimpleNamespace(
        store=SimpleNamespace(get=AsyncMock(side_effect=lambda key: key)),
        parquet=SimpleNamespace(
            read=AsyncMock(side_effect=lambda key: tables[key.rsplit("/", 1)[-1][:-8]])
        ),
        glossary=SimpleNamespace(
            concept_price_facts=AsyncMock(return_value=({}, {})),
            composed_of=AsyncMock(return_value={}),
            concept_dimensions=AsyncMock(return_value={}),
        ),
        guard=SimpleNamespace(read_all=AsyncMock(return_value=[])),
        model_types=load_model_types(),
        dataset_rows=AsyncMock(side_effect=lambda _job, _head, name: derived[name]),
        resolve_model_type=AsyncMock(
            return_value=Effective(
                (), None, "unresolved", None, None, None, None, {}, ()
            )
        ),
    )
    analyses = Analyses(service, service)
    rules = select_rules(analyses.rules, list(codes))
    head = Head(build_key="build", state_seq=1, derive_key="derived", versions={})
    target = Target(
        head,
        "build",
        {"files": [f"projection/{table}.parquet" for table in tables]},
        False,
    )
    loaded = await analyses.input("job", target, requirements(rules) | {"links"})
    assert loaded.semantics == row_semantics
    result = execute_rules(rules, loaded)
    assert [finding.code for finding in result.findings] == (
        [UNCHECKED] if UNCHECKED in codes else []
    )
    assert not result.calculation_evidence


@pytest.mark.parametrize(
    ("published", "broken"),
    [("34.995", False), ("35.005", False), ("34.9949", True), ("35.0051", True)],
)
def test_tolerance_is_half_a_hundredth_in_the_published_scale(published, broken):
    result = _run(_input(("100", "65", published)))
    assert [item.code for item in result.findings] == ([BREAK] if broken else [])
    assert (
        result.calculation_evidence[0]
        .period_results[0]
        .steps[0]
        .parameters["tolerance"]
        == "0.005"
    )


def test_scale_is_converted_to_the_published_profit_before_the_subtraction():
    data = _input(("100", "0.065", "35"))
    data.rows[1]["scale_factor"] = 1_000_000
    result = _run(data)
    assert not result.findings
    cogs = result.calculation_evidence[0].fact_uses[1]
    assert cogs.raw_value == Decimal("0.065")
    assert cogs.effective_value == Decimal(65)
    assert cogs.scale_applied


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("currency", "USD", "currency_mismatch"),
        ("scale_factor", None, "scale_unknown"),
        ("unit", "rate", "unit_mismatch"),
    ],
)
def test_incompatible_measure_is_a_skip(field, value, reason):
    data = _input()
    data.rows[1][field] = value
    _unchecked(data, "cogs", reason)


def test_missing_cost_neighbouring_scenario_and_ytd_are_skips():
    missing = _input()
    missing.bindings.pop(1)
    missing.rows.pop(1)
    missing.facts.pop(1)
    _unchecked(missing, "cogs", "missing_row")

    scenario = _input()
    scenario.bindings[1]["evidence"] = {"scenario": "alt"}
    _unchecked(scenario, "cogs", "scenario_mismatch")

    ytd = _input(("100", "65", "35"))
    ytd.bindings[1]["evidence"] = {
        "period_basis": "ytd",
        "period_basis_source": "header",
    }
    _unchecked(ytd, "cogs", "period_basis_mismatch")


def test_a_component_line_does_not_replace_the_cost_total():
    data = _input(("100", "65", "35"))
    _append(data, "cogs", "60", 9, evidence={"role": "component"})
    result = _run(data)
    assert not any(item.code == BREAK for item in result.findings)
    assert {item.cell_id for item in result.calculation_evidence[0].fact_uses} == {
        "S!B3",
        "S!B4",
        "S!B5",
    }


def _other_sheet(
    *, grain="quarter", dates=None, formula=False, period=PERIOD
) -> AuditInput:
    data = _input(("100", "65", "35"))
    data.rows[1]["row_key"] = "Other|4|Other!r8"
    data.rows[1]["label_path_text"] = "Other statement › cogs"
    data.bindings[1]["row_key"] = data.rows[1]["row_key"]
    data.facts[1]["row_key"] = data.rows[1]["row_key"]
    data.facts[1]["cell_id"] = "Other!B4"
    data.facts[1]["axis_id"] = "Other!r8"
    data.facts[1]["period_id"] = period
    data.periods.append(
        {"axis_id": "Other!r8", "period_id": period, "grain": grain, **(dates or {})}
    )
    if formula:
        data.links.extend(
            link(
                "S!B5",
                "=B3-Other!B4",
                data.rows[2]["row_key"],
                PERIOD,
                ("S!B3", "Other!B4"),
            )
        )
    return data


def test_another_sheet_needs_a_formula_link_and_the_same_window():
    _unchecked(_other_sheet(), "cogs", "report_scope_mismatch")
    _unchecked(
        _other_sheet(grain="year", formula=True), "cogs", "formula_operand_mismatch"
    )
    quarter = {"period_start": date(2015, 7, 1), "period_end": date(2015, 9, 30)}
    data = _other_sheet(dates=quarter, formula=True, period="other-quarter")
    data.periods[0].update(quarter)
    result = _run(data)
    assert not result.findings
    assert {item.cell_id for item in result.calculation_evidence[0].fact_uses} == {
        "S!B3",
        "Other!B4",
        "S!B5",
    }
    (cogs,) = (
        item
        for item in result.calculation_evidence[0].fact_uses
        if item.operand == "cogs"
    )
    assert (cogs.axis_id, cogs.period_id) == ("Other!r8", "other-quarter")
    assert (cogs.result_axis_id, cogs.result_period_id) == (AXIS, PERIOD)
    assert (
        result.calculation_evidence[0]
        .period_results[0]
        .steps[0]
        .parameters["composition"]
        == "formula"
    )


@pytest.mark.parametrize("boundary", [None, "period_start", "period_end"])
def test_link_does_not_match_distinct_physical_periods_without_both_dates(boundary):
    quarter = {boundary: date(2015, 9, 30)} if boundary else {}
    for other_period in ("2015Q4", PERIOD):
        data = _other_sheet(dates=quarter, formula=True, period=other_period)
        data.periods[0].update(quarter)
        data.facts[1]["value_raw"] = "60"
        _unchecked(data, "cogs", "formula_operand_mismatch")


def test_link_does_not_match_conflicting_markers_on_same_dates():
    quarter = {"period_start": date(2015, 7, 1), "period_end": date(2015, 9, 30)}
    data = _other_sheet(dates=quarter | {"period_marker": "forecast"}, formula=True)
    data.periods[0].update(quarter | {"period_marker": "actual"})
    _unchecked(data, "cogs", "formula_operand_mismatch")


@pytest.mark.parametrize(
    ("category", "target_marker", "source_marker", "matches"),
    [
        ("other", "Base", "Downside", False),
        ("other", None, None, False),
        ("other", "Base", "Base", True),
        ("actual", "Факт", "Actual", True),
    ],
)
def test_link_uses_raw_identity_only_for_unclassified_markers(
    category, target_marker, source_marker, matches
):
    quarter = {
        "period_start": date(2015, 7, 1),
        "period_end": date(2015, 9, 30),
        "marker_class": category,
    }
    data = _other_sheet(
        dates=quarter | {"period_marker": source_marker},
        formula=True,
        period="other-quarter",
    )
    data.periods[0].update(quarter | {"period_marker": target_marker})
    if not matches:
        _unchecked(data, "cogs", "formula_operand_mismatch")
        return
    result = _run(data)
    assert not result.findings
    (evidence,) = result.calculation_evidence
    assert evidence.period_results[0].value == 0


def test_incompatible_formula_operand_cannot_be_replaced_by_local_row():
    data = _other_sheet(formula=True, period="2015Q4")
    _append(data, "cogs", "60", 9)
    _unchecked(data, "cogs", "formula_operand_mismatch")


@pytest.mark.parametrize(
    ("codes", "case", "operand"),
    [
        *(
            (codes, case, "cogs")
            for codes in (None, (BREAK, UNCHECKED), (BREAK,), (UNCHECKED,))
            for case in (
                "truncated",
                "graph_unavailable",
                "missing_link",
                "blank_formula",
            )
        ),
        (None, "truncated", "selling_expenses"),
    ],
)
def test_incomplete_formula_evidence_cannot_publish_a_structural_pass(
    codes, case, operand
):
    data = _input()
    _append(
        data,
        operand,
        "5",
        7,
        sheet="Costs",
        block="Costs!r8",
        axis="Costs!r8",
        period="2015Q4",
    )
    data.rows[2].update(has_formula=True, formula="=RC[-2]-Costs!R7C2")
    if case != "missing_link":
        data.links[:] = link(
            "S!B5",
            None if case == "blank_formula" else "=B3-Costs!B7",
            data.rows[2]["row_key"],
            PERIOD,
            ("S!B3",),
        )
    if case == "truncated":
        data.links[0]["truncated"] = True
    if case == "graph_unavailable":
        data.graph_links_available = False
    result = _run(data, codes)
    assert not any(
        item.metric == "gross_profit_identity" for item in result.calculation_evidence
    )
    assert not any(item.code == BREAK for item in result.findings)
    findings = [item for item in result.findings if item.code == UNCHECKED]
    if codes is None or UNCHECKED in codes:
        [finding] = findings
        assert {
            "role": "gross_profit",
            "reason": "formula_evidence_unavailable",
        } in finding.params["issues"]
        assert "delta" not in finding.params
    else:
        assert not findings


@pytest.mark.parametrize(
    "metadata",
    [
        {"has_formula": None},
        {"has_formula": False, "formula_exceptions": ["S!B5"]},
        {"has_formula": False, "formula_exceptions_truncated": True},
    ],
)
def test_absent_link_does_not_make_unknown_origin_a_published_literal(metadata):
    data = _input()
    data.rows[2].update(metadata)
    _unchecked(data, "gross_profit", "formula_evidence_unavailable")


@pytest.mark.parametrize("graph_available", [False, True])
def test_evidenced_nonformula_can_be_checked_without_a_graph(graph_available):
    data = _input()
    data.graph_links_available = graph_available
    result = _run(data)
    (evidence,) = result.calculation_evidence
    assert evidence.period_results[0].value == 0
    assert (
        evidence.period_results[0].steps[0].parameters["composition"]
        == "report_structure"
    )


def test_row_metadata_from_one_series_does_not_prove_a_second_series_literal():
    data = _input()
    data.facts.extend(
        fact(it["row_key"], f"S!C{n}", PERIOD, it["value_raw"], axis="S!r8")
        for n, it in enumerate(data.facts[:3], start=3)
    )
    result = _run(data)
    assert not result.calculation_evidence
    assert [f.params["issues"] for f in result.findings] == [
        [{"role": "gross_profit", "reason": "formula_evidence_unavailable"}],
        [{"role": "gross_profit", "reason": "formula_evidence_unavailable"}],
    ]


@pytest.mark.parametrize("formula", ["=B3-B4-B4", "=B3+B3-B4", "=B3-SUM(B4,B4)"])
def test_repeated_exact_operand_cannot_pass_a_two_operand_identity(formula):
    data = _input()
    data.links[:] = link(
        "S!B5", formula, data.rows[2]["row_key"], PERIOD, ("S!B3", "S!B4")
    )
    _unchecked(data, "gross_profit", "repeated_formula_operand")


@pytest.mark.parametrize("formula", ['=IF(B4>0,B3-65,"missing")', "=B3-B4*2"])
def test_direct_formula_claim_requires_both_additive_operands(formula):
    data = _input()
    data.links[:] = link(
        "S!B5", formula, data.rows[2]["row_key"], PERIOD, ("S!B3", "S!B4")
    )
    _unchecked(data, "gross_profit", "formula_operands_unconfirmed")


def test_unbound_third_addend_cannot_be_reported_as_a_formula_match():
    data = _input()
    data.links[:] = link(
        "S!B5",
        "=B3-B4-B7",
        data.rows[2]["row_key"],
        PERIOD,
        ("S!B3", "S!B4", "S!B7"),
    )
    _unchecked(data, "gross_profit", "formula_operands_unconfirmed")


def test_condition_only_cell_is_not_an_addend_in_a_complete_graph():
    data = _input()
    data.links[:] = link(
        "S!B5",
        '=IF(B7>0,B3-B4,"")',
        data.rows[2]["row_key"],
        PERIOD,
        ("S!B3", "S!B4", "S!B7"),
    )
    result = _run(data)
    (evidence,) = result.calculation_evidence
    assert evidence.period_results[0].value == 0
    assert evidence.period_results[0].steps[0].parameters["composition"] == "formula"


@pytest.mark.parametrize(
    "wrapper", ["IF(FALSE,B3-B4,{fallback})", "IFERROR(B3-B4,{fallback})"]
)
@pytest.mark.parametrize("fallback", ['"35"', '" 35,0 "', '"3.5E1"', '"3 5"'])
def test_numeric_text_branch_can_explain_the_cache_without_the_operands(
    wrapper, fallback
):
    data = _input()
    data.facts[2]["value_raw"] = fallback[1:-1]
    data.links[:] = link(
        "S!B5",
        "=" + wrapper.format(fallback=fallback),
        data.rows[2]["row_key"],
        PERIOD,
        ("S!B3", "S!B4"),
    )
    _unchecked(data, "gross_profit", "formula_operands_unconfirmed")


@pytest.mark.parametrize(
    "wrapper", ["IF(TRUE,B3-B4,{fallback})", "IFERROR(B3-B4,{fallback})"]
)
@pytest.mark.parametrize("fallback", ['""', '"не применимо"'])
def test_nonnumeric_text_guard_cannot_explain_a_numeric_cache(wrapper, fallback):
    data = _input()
    data.links[:] = link(
        "S!B5",
        "=" + wrapper.format(fallback=fallback),
        data.rows[2]["row_key"],
        PERIOD,
        ("S!B3", "S!B4"),
    )
    result = _run(data)
    assert not result.findings
    (evidence,) = result.calculation_evidence
    assert evidence.period_results[0].value == 0


def test_nonstrict_signed_refs_keeps_its_previous_text_guard_behavior():
    assert signed_refs('=IF(FALSE,B3-B4,"35")', "S!B5", {"S!B3", "S!B4"}) == (
        ("S!B3", 1),
        ("S!B4", -1),
    )


@pytest.mark.parametrize(
    ("attribution", "wrong"), [("period_id", "2015Q4"), ("row_key", "S|2|S!r2")]
)
def test_formula_link_attributed_to_a_different_fact_is_not_evidence(
    attribution, wrong
):
    data = _input()
    data.links[:] = link(
        "S!B5", "=B3-B4", data.rows[2]["row_key"], PERIOD, ("S!B3", "S!B4")
    )
    for edge in data.links:
        edge[attribution] = wrong
    _unchecked(data, "gross_profit", "formula_evidence_unavailable")


def test_formula_operand_is_used_even_with_an_unlinked_local_row():
    quarter = {"period_start": date(2015, 7, 1), "period_end": date(2015, 9, 30)}
    data = _other_sheet(dates=quarter, formula=True, period="other-quarter")
    data.periods[0].update(quarter)
    _append(data, "cogs", "60", 9)
    result = _run(data)
    assert not result.findings
    (evidence,) = result.calculation_evidence
    assert {item.cell_id for item in evidence.fact_uses} == {"S!B3", "Other!B4", "S!B5"}


def test_one_compatible_formula_operand_cannot_hide_a_second_incompatible_one():
    data = _other_sheet(formula=True, period="2015Q4")
    _append(data, "cogs", "60", 9)
    data.links[:] = link(
        "S!B5",
        "=B3-B9-Other!B4",
        data.rows[2]["row_key"],
        PERIOD,
        ("S!B3", "S!B9", "Other!B4"),
    )
    _unchecked(data, "cogs", "formula_operand_mismatch")


@pytest.mark.parametrize(
    ("formula", "refs"),
    [
        ("=B3-65", ("S!B3",)),
        ("=B3-Costs!D7", ("S!B3", "Costs!D7")),
        ("=B3-B4+5", ("S!B3", "S!B4")),
        ("=B3-B4-Costs!D7", ("S!B3", "S!B4")),
        ("=B3-SUM(B4:B6)", ("S!B3", "S!B4")),
        ('=IF(B7>0,B3-B4+5,"")', ("S!B3", "S!B4", "S!B7")),
    ],
)
def test_partial_proof_cannot_replace_the_rest_of_a_formula_with_local_rows(
    formula, refs
):
    data = _input()
    data.links[:] = link("S!B5", formula, data.rows[2]["row_key"], PERIOD, refs)
    _unchecked(data, "gross_profit", "formula_operands_unconfirmed")


def test_link_matches_same_physical_period_without_dates():
    data = _other_sheet(formula=True)
    data.facts[1]["axis_id"] = AXIS
    data.periods.pop()
    result = _run(data)
    assert not result.findings
    (evidence,) = result.calculation_evidence
    assert evidence.period_results[0].value == 0


def test_other_confirmed_components_mark_the_simplified_formula_boundary():
    data = _input(("100", "65", "35"))
    key = _append(data, "selling_expenses", "5", 8)
    data.links.extend(
        link(
            "S!B5",
            "=B3-B4-B8",
            data.rows[2]["row_key"],
            PERIOD,
            ("S!B3", "S!B4", "S!B8"),
        )
    )
    result = _run(data)
    [finding] = result.findings
    assert finding.code == UNCHECKED
    issue = next(
        item
        for item in finding.params["issues"]
        if item["reason"] == "simplified_formula_boundary"
    )
    assert issue["components"] == ["selling_expenses"]
    assert finding.params["applicability"] == "simplified_formula_does_not_apply"
    assert result.calculation_evidence == ()
    assert key


@pytest.mark.parametrize("markers", [False, True])
def test_linked_extra_component_outside_confirmed_window_keeps_formula_unchecked(
    markers,
):
    data = _input(("100", "65", "30"))
    if markers:
        quarter = {
            "period_start": date(2015, 7, 1),
            "period_end": date(2015, 9, 30),
            "grain": "quarter",
        }
        data.periods[0].update(
            quarter | {"period_marker": "Факт", "marker_class": "actual"}
        )
        data.periods.append(
            quarter
            | {
                "axis_id": "Other!r8",
                "period_id": "unknown",
                "period_marker": "План",
                "marker_class": "plan",
            }
        )
    _append(
        data,
        "selling_expenses",
        "5",
        8,
        sheet="Other",
        axis="Other!r8",
        period="unknown",
        block="Other!r8",
    )
    data.links.extend(
        link(
            "S!B5",
            "=B3-B4-Other!B8",
            data.rows[2]["row_key"],
            PERIOD,
            ("S!B3", "S!B4", "Other!B8"),
        )
    )
    result = _run(data)
    (finding,) = result.findings
    assert finding.code == UNCHECKED
    assert finding.params["issues"][0]["components"] == ["selling_expenses"]
    assert not result.calculation_evidence


def test_catalog_composition_also_limits_the_simplified_formula():
    data = _input(("100", "65", "35"))
    data.composed_of = {"gross_profit": ("revenue", "cogs", "other_expense")}
    result = _run(data)
    [finding] = result.findings
    assert finding.params["issues"][0]["components"] == ["other_expense"]
    assert result.calculation_evidence == ()


def _margin(numerator="gross_profit"):
    return Composed(Side((numerator,), ()), Side(("revenue",), ()), "period")


def _bound(
    concept, sheet, number, block, path, label, *, primary=False, basis="period"
):
    key = f"{sheet}|{number}|{block}"
    return {
        "effective_concept": concept,
        "row_key": key,
        "binding_key": key,
        "is_primary": primary,
        "status": "bound",
        "source": "inferred",
        "sheet": sheet,
        "label": label,
        "label_path_text": f"{path} › {label}",
        "currency": "RUB",
        "scale_factor": 1000,
        "unit": "money",
        "has_formula": False,
        "formula": None,
        "check_row": False,
        "evidence": {
            "period_basis": basis,
            "period_basis_source": "header",
            "scenario": "base",
        },
    }


def _published(binding, axis, period, value, cell):
    return {
        "row_key": binding["row_key"],
        "axis_id": axis,
        "period_id": period,
        "cell_id": cell,
        "value_raw": value,
        "value_dec": Decimal(value),
        "normalized_value": Decimal(value),
        "value_status": "cached",
    }


def _identity_delta(bindings, facts, periods, period_id):
    result = _run(
        AuditInput(
            rows=list(bindings),
            bindings=list(bindings),
            facts=list(facts),
            periods=list(periods),
        )
    )
    computed = [
        item
        for item in result.calculation_evidence
        for period in item.period_results
        if period.period_id == period_id and period.value == 0
    ]
    return result, computed


def test_auchan_2015q3_matches_and_gross_margin_keeps_its_inputs():
    quarter = {
        "axis_id": STATEMENT_AXIS,
        "period_id": "2015Q3",
        "period_index": 3,
        "grain": "quarter",
        "timeline_id": STATEMENT_AXIS,
        "period_start": date(2015, 7, 1),
        "period_end": date(2015, 9, 30),
    }
    forecast = {
        "axis_id": "Денежные потоки!r31",
        "period_id": "2017Q1",
        "period_index": 1,
        "grain": "quarter",
        "timeline_id": "Денежные потоки!r31",
        "period_start": date(2017, 1, 1),
        "period_end": date(2017, 3, 31),
    }
    gross = _bound(
        "gross_profit",
        STATEMENT,
        130,
        QUARTER_BLOCK,
        QUARTER_PATH,
        "Валовая прибыль",
        primary=True,
    )
    revenue = _bound("revenue", STATEMENT, 128, QUARTER_BLOCK, QUARTER_PATH, "Выручка")
    cost = _bound("cogs", STATEMENT, 129, QUARTER_BLOCK, QUARTER_PATH, "Себестоимость")
    forecast_revenue = _bound(
        "revenue",
        "Денежные потоки",
        32,
        "Денежные потоки!r31",
        "Денежные потоки",
        "Выручка",
        primary=True,
    )
    bindings = [gross, revenue, cost, forecast_revenue]
    facts = [
        _published(gross, STATEMENT_AXIS, "2015Q3", "19300030", f"{STATEMENT}!J130"),
        _published(revenue, STATEMENT_AXIS, "2015Q3", "81579323", f"{STATEMENT}!J128"),
        _published(cost, STATEMENT_AXIS, "2015Q3", "62279293", f"{STATEMENT}!J129"),
        _published(
            forecast_revenue,
            "Денежные потоки!r31",
            "2017Q1",
            "1000",
            "Денежные потоки!J32",
        ),
    ]
    periods = [quarter, forecast]
    margin = composed_ratio(
        "gross_margin", _margin(), facts=facts, bindings=bindings, periods=periods
    )
    (row,) = [item for item in margin["rows"] if item["status"] == "computed"]
    assert row["value"] == Decimal("0.2365799236")
    assert {
        item["cell_id"]
        for item in ratio_cells(row, facts, bindings, periods, frozenset())
    } == {
        f"{STATEMENT}!J130",
        f"{STATEMENT}!J128",
    }
    result, computed = _identity_delta(bindings, facts, periods, "2015Q3")
    assert computed
    [use_cells] = [
        {item.cell_id for item in evidence.fact_uses}
        for evidence in result.calculation_evidence
    ]
    assert use_cells == {f"{STATEMENT}!J128", f"{STATEMENT}!J129", f"{STATEMENT}!J130"}
    assert not any(item.code == BREAK for item in result.findings)


def test_veb_2019_adds_the_negative_cost_and_keeps_gross_margin():
    year = {
        "axis_id": OUTPUTS_AXIS,
        "period_id": "2019",
        "period_index": 1,
        "grain": "year",
        "timeline_id": OUTPUTS_AXIS,
        "period_start": date(2019, 1, 1),
        "period_end": date(2019, 12, 31),
    }
    other_axis = "BS_PL_DCF!r2"
    gross = _bound(
        "gross_profit",
        OUTPUTS,
        73,
        OUTPUTS_AXIS,
        OUTPUTS,
        "Валовая прибыль",
        primary=True,
    )
    revenue = _bound(
        "revenue", OUTPUTS, 70, OUTPUTS_AXIS, OUTPUTS, "Выручка", primary=True
    )
    cost = _bound(
        "cogs", OUTPUTS, 72, OUTPUTS_AXIS, OUTPUTS, "Себестоимость", primary=True
    )
    other_gross = _bound(
        "gross_profit",
        "BS_PL_DCF",
        31,
        "BS_PL_DCF!r28",
        "Отчет о прибылях и убытках",
        "Валовая прибыль",
    )
    other_revenue = _bound(
        "revenue",
        "BS_PL_DCF",
        29,
        "BS_PL_DCF!r28",
        "Отчет о прибылях и убытках",
        "Выручка",
    )
    bindings = [gross, revenue, cost, other_gross, other_revenue]
    facts = [
        _published(gross, OUTPUTS_AXIS, "2019", "43957", f"{OUTPUTS}!J73"),
        _published(revenue, OUTPUTS_AXIS, "2019", "103957", f"{OUTPUTS}!J70"),
        _published(cost, OUTPUTS_AXIS, "2019", "-60000", f"{OUTPUTS}!J72"),
        _published(other_gross, other_axis, "2019", "1", "BS_PL_DCF!G31"),
        _published(other_revenue, other_axis, "2019", "1", "BS_PL_DCF!G29"),
    ]
    periods = [year, {**year, "axis_id": other_axis, "timeline_id": other_axis}]
    margin = composed_ratio(
        "gross_margin", _margin(), facts=facts, bindings=bindings, periods=periods
    )
    (row,) = [item for item in margin["rows"] if item["status"] == "computed"]
    assert row["value"] == Decimal("0.4228382889")
    assert {
        item["cell_id"]
        for item in ratio_cells(row, facts, bindings, [year], frozenset())
    } == {
        f"{OUTPUTS}!J73",
        f"{OUTPUTS}!J70",
    }
    result, computed = _identity_delta(bindings, facts, periods, "2019")
    assert computed
    outputs = next(
        evidence
        for evidence in result.calculation_evidence
        if {item.cell_id for item in evidence.fact_uses}
        == {f"{OUTPUTS}!J70", f"{OUTPUTS}!J72", f"{OUTPUTS}!J73"}
    )
    assert outputs.period_results[0].steps[0].parameters["cogs_sign"] == "add"
    assert outputs.period_results[0].value == 0
    [skip] = [item for item in result.findings if item.code == UNCHECKED]
    assert {"role": "cogs", "reason": "report_scope_mismatch"} in skip.params["issues"]
    assert skip.params["periods"] == ["2019"]


@pytest.mark.parametrize("reversed_order", [False, True])
@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("expense_addend", [False, True])
def test_bound_condition_is_not_an_arithmetic_component(
    reversed_order, nested, expense_addend
):
    data = _input(("100", "65", "34"))
    _append(data, "selling_expenses", "7", 7)
    condition = "B7>0"
    calc = "B3-B4-B7" if expense_addend else "B3-B4"
    formula = f'=IF({condition},{calc},"")'
    if nested:
        formula = f'=IF(B4>0,{formula[1:]},"")'
    refs = ("S!B3", "S!B4", "S!B7")
    if reversed_order:
        for item, address in zip(
            data.facts,
            ("Отчёт!K31", "Отчёт!K42", "Отчёт!K70", "Отчёт!K99"),
            strict=True,
        ):
            item["cell_id"] = address
        for old, new in (("B3", "K31"), ("B4", "K42"), ("B7", "K99")):
            formula = formula.replace(old, new)
        refs = ("Отчёт!K99", "Отчёт!K42", "Отчёт!K31")
        data.rows.reverse()
        data.bindings.reverse()
        data.facts.reverse()
    profit = next(item for item in data.facts if item["value_raw"] == "34")
    data.links[:] = link(profit["cell_id"], formula, profit["row_key"], PERIOD, refs)
    result = _run(data, None)
    if expense_addend:
        [finding] = [item for item in result.findings if item.code == UNCHECKED]
        assert {
            "role": "gross_profit",
            "reason": "simplified_formula_boundary",
            "components": ["selling_expenses"],
        } in finding.params["issues"]
        assert not any(
            item.metric == "gross_profit_identity"
            for item in result.calculation_evidence
        )
    else:
        [finding] = [item for item in result.findings if item.code == BREAK]
        assert (finding.params["expected"], finding.params["delta"]) == ("35", "1")
        [evidence] = [
            item
            for item in result.calculation_evidence
            if item.metric == "gross_profit_identity"
        ]
        expense_cell = refs[0] if reversed_order else refs[-1]
        assert {item.cell_id for item in evidence.fact_uses} == {
            profit["cell_id"],
            *refs,
        } - {expense_cell}


@pytest.mark.parametrize("role", ["revenue", "cogs"])
def test_second_bound_operand_in_condition_does_not_compete_with_value_operand(role):
    data = _input(("100", "65", "34"))
    _append(data, role, "1", 7)
    data.links[:] = link(
        "S!B5",
        '=IF(B7>0,B3-B4,"")',
        data.rows[2]["row_key"],
        PERIOD,
        ("S!B7", "S!B3", "S!B4"),
    )
    result = _run(data, None)
    [finding] = [item for item in result.findings if item.code == BREAK]
    assert finding.params["inputs"] == {
        "revenue": "S!B3",
        "cogs": "S!B4",
        "gross_profit": "S!B5",
    }
