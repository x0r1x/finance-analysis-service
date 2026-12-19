"""Ковенантный DSCR, гибрид и покрытие эскроу (срез 2). Синтетические строки, без книг клиентов."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from finance_analysis.domain.calculation import (
    dscr_definition_error,
    ratio_cells,
)
from finance_analysis.domain.calculation.coverage.covenant.profile import (
    DEFAULT_DEFINITION_TEXT,
)
from finance_analysis.domain.calculation.coverage.covenant.reported import covenant_dscr
from finance_analysis.domain.calculation.coverage.covenant.selection import select_ratio
from finance_analysis.domain.model_types import (
    Effective,
    applicability,
    confirmed_variants,
    infer,
)

_MONEY = frozenset(
    {
        "ebitda",
        "cash_taxes",
        "capex",
        "interest",
        "principal",
        "net_debt",
        "escrow_balance",
        "debt_outstanding",
        "operating_cash_flow",
    }
)
_CONCEPTS = _MONEY | {"dscr", "dscr_covenant", "icr"}


def _catalog():
    from finance_analysis.application.model_types import load_model_types

    return load_model_types()


def _bind(concept: str, row: str) -> dict:
    return {
        "effective_concept": concept,
        "row_key": row,
        "is_primary": True,
        "status": "bound",
        "source": "inferred",
    }


def _fact(row: str, period: str, value: str, *, cell: str | None = None) -> dict:
    item = {
        "row_key": row,
        "axis_id": "a",
        "period_id": period,
        "normalized_value": value,
    }
    if cell:
        item["cell_id"] = cell
    return item


def _year(period: str = "Y1") -> dict:
    return {
        "axis_id": "a",
        "period_id": period,
        "period_index": 1,
        "grain": "year",
        "timeline_id": "t",
    }


def test_default_covenant_on_a_year_marks_that_it_is_not_from_a_contract():
    catalog = _catalog()
    formula = catalog.composed["dscr.corporate_covenant"]
    assert formula.window == "LTM"
    assert formula.numerator.plus == ("ebitda",)
    assert formula.numerator.minus == ("cash_taxes", "capex")
    assert formula.denominator.plus == ("interest", "principal")
    got = covenant_dscr(
        facts=[
            _fact("e", "Y1", "100", cell="ОПиУ!B2"),
            _fact("t", "Y1", "10", cell="ДДС!B3"),
            _fact("c", "Y1", "20"),
            _fact("i", "Y1", "15"),
            _fact("p", "Y1", "5"),
        ],
        bindings=[
            _bind("ebitda", "e"),
            _bind("cash_taxes", "t"),
            _bind("capex", "c"),
            _bind("interest", "i"),
            _bind("principal", "p"),
        ],
        periods=[_year()],
        default=formula,
        concepts=_CONCEPTS,
        money=_MONEY,
    )
    assert got["definition_source"] == "default"
    assert got["definition_ref"] is None
    assert got["warnings"][0] == {
        "code": "dscr_default_definition",
        "params": {"text": DEFAULT_DEFINITION_TEXT},
    }
    assert DEFAULT_DEFINITION_TEXT == "определение по умолчанию, не из договора"
    assert got["rows"][0]["value"] == Decimal("3.5000000000")
    cited = ratio_cells(
        got["rows"][0],
        [
            _fact("e", "Y1", "100", cell="ОПиУ!B2"),
            _fact("t", "Y1", "10", cell="ДДС!B3"),
            _fact("c", "Y1", "20"),
            _fact("i", "Y1", "15"),
            _fact("p", "Y1", "5"),
        ],
        [
            _bind("ebitda", "e"),
            _bind("cash_taxes", "t"),
            _bind("capex", "c"),
            _bind("interest", "i"),
            _bind("principal", "p"),
        ],
        [_year()],
        frozenset(),
    )
    assert {item["cell_id"] for item in cited} == {"ОПиУ!B2", "ДДС!B3"}


def test_profile_definition_overrides_structure_without_numbers():
    catalog = _catalog()
    raw = {
        "numerator": {"plus": ["ebitda"], "minus": []},
        "denominator": {"plus": ["interest"]},
        "window": "period",
        "basis_ref": "кредитный договор, п. 4.2",
    }
    assert dscr_definition_error(raw, concepts=_CONCEPTS, money=_MONEY) is None
    got = covenant_dscr(
        facts=[
            _fact("e", "Y1", "100"),
            _fact("t", "Y1", "10"),
            _fact("c", "Y1", "20"),
            _fact("i", "Y1", "15"),
            _fact("p", "Y1", "5"),
        ],
        bindings=[
            _bind("ebitda", "e"),
            _bind("cash_taxes", "t"),
            _bind("capex", "c"),
            _bind("interest", "i"),
            _bind("principal", "p"),
        ],
        periods=[_year()],
        profile={"dscr_definition": raw},
        profile_ref="desk@p-3",
        default=catalog.composed["dscr.corporate_covenant"],
        concepts=_CONCEPTS,
        money=_MONEY,
    )
    assert got["definition_source"] == "profile"
    assert got["definition_ref"] == {
        "profile_id": "desk",
        "profile_version": "desk@p-3",
        "basis_ref": "кредитный договор, п. 4.2",
    }
    assert all(item["code"] != "dscr_default_definition" for item in got["warnings"])
    assert got["rows"][0]["value"] == Decimal("6.6666666667")


def test_profile_definition_rejects_numbers_unknown_terms_and_a_cycle():
    numbered = {
        "numerator": {"plus": ["ebitda"], "minus": ["cash_taxes"]},
        "denominator": {"plus": ["interest"]},
        "window": "LTM",
        "threshold": 1.2,
    }
    assert dscr_definition_error(numbered, concepts=_CONCEPTS, money=_MONEY)
    cycle = {
        "numerator": {"plus": ["dscr"]},
        "denominator": {"plus": ["interest"]},
        "window": "LTM",
    }
    assert dscr_definition_error(cycle, concepts=_CONCEPTS, money=_MONEY)
    foreign = {
        "numerator": {"plus": ["ebitda"]},
        "denominator": {"plus": ["not_a_concept"]},
        "window": "year",
    }
    assert dscr_definition_error(foreign, concepts=_CONCEPTS, money=_MONEY)
    empty = {
        "numerator": {"plus": ["ebitda"]},
        "denominator": {"plus": []},
        "window": "LTM",
    }
    assert dscr_definition_error(empty, concepts=_CONCEPTS, money=_MONEY)
    mixed = {"variant": "ocf_covenant", "numerator": {"plus": ["ebitda"]}}
    assert "либо имя варианта, либо состав" in dscr_definition_error(
        mixed, concepts=_CONCEPTS, money=_MONEY, variants=frozenset({"ocf_covenant"})
    )
    assert "неизвестный вариант" in dscr_definition_error(
        {"variant": "missing"},
        concepts=_CONCEPTS,
        money=_MONEY,
        variants=frozenset({"ocf_covenant"}),
    )


def test_ltm_sums_four_quarters_and_period_window_does_not():
    catalog = _catalog()
    periods = [
        _quarter(1, date(2024, 1, 1), date(2024, 3, 31)),
        _quarter(2, date(2024, 4, 1), date(2024, 6, 30)),
        _quarter(3, date(2024, 7, 1), date(2024, 9, 30)),
        _quarter(4, date(2024, 10, 1), date(2024, 12, 31)),
    ]
    facts = []
    for index, ebitda in ((1, "10"), (2, "10"), (3, "10"), (4, "70")):
        period = f"Q{index}"
        facts.extend(
            [
                _fact("e", period, ebitda),
                _fact("t", period, "0"),
                _fact("c", period, "0"),
                _fact("i", period, "5"),
                _fact("p", period, "0"),
            ]
        )
    bindings = [
        _bind("ebitda", "e"),
        _bind("cash_taxes", "t"),
        _bind("capex", "c"),
        _bind("interest", "i"),
        _bind("principal", "p"),
    ]
    default = covenant_dscr(
        facts=facts,
        bindings=bindings,
        periods=periods,
        default=catalog.composed["dscr.corporate_covenant"],
        concepts=_CONCEPTS,
        money=_MONEY,
    )
    by_period = {row["period_id"]: row for row in default["rows"]}
    assert by_period["Q1"]["status"] == "not_computed"
    assert by_period["Q4"]["value"] == Decimal("5.0000000000")
    period_only = {
        "numerator": {"plus": ["ebitda"], "minus": ["cash_taxes", "capex"]},
        "denominator": {"plus": ["interest", "principal"]},
        "window": "period",
    }
    scoped = covenant_dscr(
        facts=facts,
        bindings=bindings,
        periods=periods,
        profile={"dscr_definition": period_only},
        profile_ref="desk@p-1",
        default=catalog.composed["dscr.corporate_covenant"],
        concepts=_CONCEPTS,
        money=_MONEY,
    )
    last = {row["period_id"]: row for row in scoped["rows"]}["Q4"]
    assert last["value"] == Decimal("14.0000000000")


def test_a_hole_inside_the_ltm_window_keeps_a_missing_input_row():
    catalog = _catalog()
    periods = [
        _quarter(1, date(2024, 1, 1), date(2024, 3, 31)),
        _quarter(2, date(2024, 4, 1), date(2024, 6, 30)),
        _quarter(3, date(2024, 7, 1), date(2024, 9, 30)),
        _quarter(4, date(2024, 10, 1), date(2024, 12, 31)),
    ]
    facts = []
    for index in range(1, 5):
        period = f"Q{index}"
        facts.extend(
            [
                _fact("e", period, "10"),
                _fact("t", period, "0"),
                _fact("i", period, "5"),
                _fact("p", period, "0"),
            ]
        )
        if index != 2:
            facts.append(_fact("c", period, "0"))
    got = covenant_dscr(
        facts=facts,
        bindings=[
            _bind("ebitda", "e"),
            _bind("cash_taxes", "t"),
            _bind("capex", "c"),
            _bind("interest", "i"),
            _bind("principal", "p"),
        ],
        periods=periods,
        default=catalog.composed["dscr.corporate_covenant"],
        concepts=_CONCEPTS,
        money=_MONEY,
    )
    by_period = {row["period_id"]: row for row in got["rows"]}
    assert by_period["Q1"]["reason"] == "partial_window"
    assert by_period["Q4"]["status"] == "missing_input"
    assert by_period["Q4"]["reason"] == "no_binding"
    assert got["status"] == "succeeded"


def test_default_definition_mismatch_with_the_book_row_is_not_a_model_error():
    catalog = _catalog()
    common = {
        "facts": [
            _fact("e", "Y1", "100"),
            _fact("t", "Y1", "10"),
            _fact("c", "Y1", "20"),
            _fact("i", "Y1", "15"),
            _fact("p", "Y1", "5"),
            _fact("k", "Y1", "1.10"),
        ],
        "bindings": [
            _bind("ebitda", "e"),
            _bind("cash_taxes", "t"),
            _bind("capex", "c"),
            _bind("interest", "i"),
            _bind("principal", "p"),
            _bind("dscr_covenant", "k"),
        ],
        "periods": [_year()],
        "default": catalog.composed["dscr.corporate_covenant"],
        "concepts": _CONCEPTS,
        "money": _MONEY,
    }
    got = covenant_dscr(**common)
    assert got["rows"][0]["value"] == Decimal("3.5000000000")
    assert any(
        item["code"] == "covenant_definition_mismatch" for item in got["warnings"]
    )
    same = covenant_dscr(
        **{
            **common,
            "facts": [item for item in common["facts"] if item["row_key"] != "k"]
            + [_fact("k", "Y1", "3.5")],
        }
    )
    assert all(
        item["code"] != "covenant_definition_mismatch" for item in same["warnings"]
    )


def test_unresolved_tie_keeps_the_base_dscr_formula():
    catalog = _catalog()
    unresolved = Effective(
        ("corporate", "project_finance"),
        "corporate",
        "unresolved",
        "gap",
        None,
        None,
        1.0,
        {"corporate": 1.0, "project_finance": 1.0},
        (),
    )
    assert confirmed_variants(catalog, unresolved) == {}
    confirmed = Effective(
        ("corporate",),
        "corporate",
        "inferred",
        None,
        None,
        None,
        1.0,
        {"corporate": 1.0},
        (),
    )
    assert confirmed_variants(catalog, confirmed)["dscr"] == "corporate_covenant"
    common = {
        "facts": [
            _fact("e", "Y1", "100"),
            _fact("t", "Y1", "10"),
            _fact("c", "Y1", "20"),
            _fact("i", "Y1", "15"),
            _fact("p", "Y1", "5"),
            _fact("f", "Y1", "10"),
            _fact("d", "Y1", "4"),
        ],
        "bindings": [
            _bind("ebitda", "e"),
            _bind("cash_taxes", "t"),
            _bind("capex", "c"),
            _bind("interest", "i"),
            _bind("principal", "p"),
            _bind("cfads", "f"),
            _bind("debt_service", "d"),
        ],
        "periods": [_year()],
        "period_phase": {},
        "explicit_phases": False,
        "sign_convention": "outflow_negative",
        "marker_class": None,
        "absent": frozenset(),
    }
    base = select_ratio(
        "dscr",
        None,
        common,
        profile={},
        profile_ref=None,
        composed=catalog.composed,
        concepts=catalog.concepts,
        money=_MONEY,
    )
    covenant = select_ratio(
        "dscr",
        "corporate_covenant",
        common,
        profile={},
        profile_ref=None,
        composed=catalog.composed,
        concepts=catalog.concepts,
        money=_MONEY,
    )
    assert base["rows"][0]["value"] == Decimal("2.5000000000")
    assert covenant["rows"][0]["value"] == Decimal("3.5000000000")
    assert covenant["definition_source"] == "default"


def test_hybrid_of_escrow_and_project_finance_keeps_both_labels():
    catalog = _catalog()
    got = infer(
        catalog,
        bound=frozenset({"cfads", "debt_service", "escrow_balance"}),
        sheets=frozenset({"Debt"}),
        accept=0.6,
        gap=0.15,
    )
    assert got.confident is True
    assert got.labels == ("development_escrow", "project_finance")
    assert got.primary == "development_escrow"
    assert applicability(catalog, got.labels, "dscr") == "required"
    assert applicability(catalog, got.labels, "escrow_coverage") == "required"
    assert catalog.types["development_escrow"].variants["dscr"] == "housing"
    assert catalog.types["corporate"].variants["dscr"] == "corporate_covenant"


def test_ltm_ebitda_is_one_cell_and_cites_the_net_debt_cell():
    import json

    from finance_analysis.domain.calculation.composed_ratio import composed_ratio

    catalog = _catalog()
    periods = [
        _quarter(1, date(2024, 1, 1), date(2024, 3, 31)),
        _quarter(2, date(2024, 4, 1), date(2024, 6, 30)),
        _quarter(3, date(2024, 7, 1), date(2024, 9, 30)),
        _quarter(4, date(2024, 10, 1), date(2024, 12, 31)),
    ]
    debt_periods = [
        {**period, "axis_id": "debt", "timeline_id": "debt", "period_id": f"D{index}"}
        for index, period in enumerate(periods, start=1)
    ]
    facts = []
    for index, ebitda in ((1, "10"), (2, "10"), (3, "10"), (4, "40")):
        facts.append(_fact("e", f"Q{index}", ebitda, cell=f"E{index}"))
        facts.append(
            {**_fact("n", f"D{index}", "100", cell=f"N{index}"), "axis_id": "debt"}
        )
    ebitda = _bind("ebitda", "e")
    ebitda["evidence_json"] = json.dumps(
        {"period_basis": "ltm", "period_basis_source": "header"}
    )
    got = composed_ratio(
        "net_debt_ebitda",
        catalog.composed["net_debt_ebitda"],
        facts=facts,
        bindings=[_bind("net_debt", "n"), ebitda],
        periods=[*periods, *debt_periods],
    )
    by_period = {row["period_id"]: row for row in got["rows"]}
    assert by_period["Q1"]["status"] == "computed"
    assert by_period["Q1"]["value"] == Decimal("10.0000000000")
    assert by_period["Q4"]["status"] == "computed"
    assert by_period["Q4"]["value"] == Decimal("2.5000000000")
    assert by_period["Q4"]["window"] == ["Q4"]
    cited = ratio_cells(
        by_period["Q4"],
        facts,
        [_bind("net_debt", "n"), ebitda],
        [*periods, *debt_periods],
        frozenset(),
    )
    assert {item["cell_id"] for item in cited} == {"N4", "E4"}


def test_net_debt_ebitda_uses_the_ending_stock_and_raw_ebitda():
    from finance_analysis.domain.calculation.composed_ratio import composed_ratio

    catalog = _catalog()
    formula = catalog.composed["net_debt_ebitda"]
    periods = [
        _quarter(1, date(2024, 1, 1), date(2024, 3, 31)),
        _quarter(2, date(2024, 4, 1), date(2024, 6, 30)),
        _quarter(3, date(2024, 7, 1), date(2024, 9, 30)),
        _quarter(4, date(2024, 10, 1), date(2024, 12, 31)),
    ]
    facts = []
    for index in range(1, 5):
        facts.extend([_fact("n", f"Q{index}", "100"), _fact("e", f"Q{index}", "10")])
    got = composed_ratio(
        "net_debt_ebitda",
        formula,
        facts=facts,
        bindings=[_bind("net_debt", "n"), _bind("ebitda", "e")],
        periods=periods,
    )
    by_period = {row["period_id"]: row for row in got["rows"]}
    assert by_period["Q1"]["status"] == "not_computed"
    assert by_period["Q4"]["value"] == Decimal("2.5000000000")
    year = composed_ratio(
        "net_debt_ebitda",
        formula,
        facts=[_fact("n", "Y1", "100"), _fact("e", "Y1", "-40")],
        bindings=[_bind("net_debt", "n"), _bind("ebitda", "e")],
        periods=[_year()],
    )
    assert year["rows"][0]["value"] == Decimal("-2.5000000000")


def test_net_debt_with_one_scale_divides_the_sheet_figures():
    from finance_analysis.domain.calculation.composed_ratio import composed_ratio
    from finance_analysis.domain.mapping import SCALE_ASSUMED

    catalog = _catalog()
    periods = [
        _quarter(1, date(2024, 1, 1), date(2024, 3, 31)),
        _quarter(2, date(2024, 4, 1), date(2024, 6, 30)),
        _quarter(3, date(2024, 7, 1), date(2024, 9, 30)),
        _quarter(4, date(2024, 10, 1), date(2024, 12, 31)),
    ]
    facts = []
    for index in range(1, 5):
        facts.append({**_fact("n", f"Q{index}", "100"), "value_dec": Decimal(100)})
        facts.append(
            {
                **_fact("e", f"Q{index}", "10000"),
                "value_dec": Decimal(10),
                "scale_factor": 1000,
            }
        )
    got = composed_ratio(
        "net_debt_ebitda",
        catalog.composed["net_debt_ebitda"],
        facts=facts,
        bindings=[_bind("net_debt", "n"), _bind("ebitda", "e")],
        periods=periods,
    )
    assert got["rows"][-1]["value"] == Decimal("2.5000000000")
    assert got["warnings"] == [
        {"code": "scale_assumed", "params": {"message": SCALE_ASSUMED}}
    ]


def test_net_debt_ebitda_reports_when_net_debt_is_off_the_ratio_axis():
    from finance_analysis.domain.calculation.composed_ratio import composed_ratio

    catalog = _catalog()
    periods = [
        _quarter(1, date(2024, 1, 1), date(2024, 3, 31)),
        _quarter(2, date(2024, 4, 1), date(2024, 6, 30)),
        _quarter(3, date(2024, 7, 1), date(2024, 9, 30)),
        _quarter(4, date(2024, 10, 1), date(2024, 12, 31)),
    ]
    facts = []
    for index in range(1, 5):
        facts.append(_fact("e", f"Q{index}", "10"))
        facts.append({**_fact("n", f"Q{index}", "100"), "axis_id": "debt"})
    got = composed_ratio(
        "net_debt_ebitda",
        catalog.composed["net_debt_ebitda"],
        facts=facts,
        bindings=[_bind("net_debt", "n"), _bind("ebitda", "e")],
        periods=periods,
    )
    assert got["status"] == "input_absent"
    assert got["message"] == (
        "Чистый долг не содержит значений на оси, по которой считается отношение к EBITDA. "
        "Коэффициент не рассчитан."
    )
    final = next(row for row in got["rows"] if row["period_id"] == "Q4")
    assert final["status"] == "input_absent"
    assert final["message"] == got["message"]
    assert not any(row["status"] == "computed" for row in got["rows"])


def test_net_debt_on_another_axis_is_read_at_the_same_period_end():
    from finance_analysis.domain.calculation.composed_ratio import composed_ratio

    catalog = _catalog()
    periods = [
        _quarter(1, date(2024, 1, 1), date(2024, 3, 31)),
        _quarter(2, date(2024, 4, 1), date(2024, 6, 30)),
        _quarter(3, date(2024, 7, 1), date(2024, 9, 30)),
        _quarter(4, date(2024, 10, 1), date(2024, 12, 31)),
    ]
    debt_periods = [
        {**period, "axis_id": "debt", "timeline_id": "debt", "period_id": f"D{index}"}
        for index, period in enumerate(periods, start=1)
    ]
    facts = []
    for index in range(1, 5):
        facts.append(_fact("e", f"Q{index}", "10"))
        facts.append({**_fact("n", f"D{index}", "100"), "axis_id": "debt"})
    got = composed_ratio(
        "net_debt_ebitda",
        catalog.composed["net_debt_ebitda"],
        facts=facts,
        bindings=[_bind("net_debt", "n"), _bind("ebitda", "e")],
        periods=[*periods, *debt_periods],
    )
    final = next(row for row in got["rows"] if row["period_id"] == "Q4")
    assert final["status"] == "computed"
    assert final["value"] == Decimal("2.5000000000")


def test_two_stocks_with_one_period_end_follow_grain_not_list_order():
    from finance_analysis.domain.calculation.composed_ratio import composed_ratio

    catalog = _catalog()
    quarters = [
        _quarter(1, date(2024, 1, 1), date(2024, 3, 31)),
        _quarter(2, date(2024, 4, 1), date(2024, 6, 30)),
        _quarter(3, date(2024, 7, 1), date(2024, 9, 30)),
        _quarter(4, date(2024, 10, 1), date(2024, 12, 31)),
    ]
    debt = [
        {**period, "axis_id": "debt", "timeline_id": "debt", "period_id": f"D{index}"}
        for index, period in enumerate(quarters, start=1)
    ]
    annual = {
        "axis_id": "year",
        "timeline_id": "year",
        "period_id": "Y",
        "period_index": 1,
        "grain": "year",
        "period_start": date(2024, 1, 1),
        "period_end": date(2024, 12, 31),
    }
    facts = [_fact("e", f"Q{index}", "10") for index in range(1, 5)]
    facts += [
        {**_fact("n", f"D{index}", "100"), "axis_id": "debt"} for index in range(1, 5)
    ]
    facts.append({**_fact("n", "Y", "400"), "axis_id": "year"})
    bindings = [_bind("net_debt", "n"), _bind("ebitda", "e")]
    for periods in (
        [*quarters, *debt, annual],
        [annual, *reversed(debt), *reversed(quarters)],
    ):
        got = composed_ratio(
            "net_debt_ebitda",
            catalog.composed["net_debt_ebitda"],
            facts=facts,
            bindings=bindings,
            periods=list(periods),
        )
        final = next(row for row in got["rows"] if row["period_id"] == "Q4")
        assert final["status"] == "computed"
        assert final["value"] == Decimal("2.5000000000")
    other = [
        {**period, "axis_id": "other", "timeline_id": "other", "period_id": f"O{index}"}
        for index, period in enumerate(quarters, start=1)
    ]
    mixed = facts + [
        {**_fact("n", f"O{index}", "250"), "axis_id": "other"} for index in range(1, 5)
    ]
    ambiguous = composed_ratio(
        "net_debt_ebitda",
        catalog.composed["net_debt_ebitda"],
        facts=mixed,
        bindings=bindings,
        periods=[*quarters, *debt, *other],
    )
    final = next(row for row in ambiguous["rows"] if row["period_id"] == "Q4")
    assert final["status"] == "not_computed"
    assert final["value"] is None
    assert final["message"] == (
        "На одну дату конца периода приходится несколько остатков одной зернистости. "
        "Остаток не выбран, коэффициент не рассчитан."
    )


def test_net_debt_off_the_ratio_axis_is_reported_before_the_window_is_full():
    from finance_analysis.domain.calculation.composed_ratio import composed_ratio

    catalog = _catalog()
    periods = [
        _quarter(1, date(2024, 1, 1), date(2024, 3, 31)),
        _quarter(2, date(2024, 4, 1), date(2024, 6, 30)),
        _quarter(3, date(2024, 7, 1), date(2024, 9, 30)),
    ]
    facts = []
    for index in range(1, 4):
        facts.append(_fact("e", f"Q{index}", "10"))
        facts.append({**_fact("n", f"Q{index}", "100"), "axis_id": "debt"})
    got = composed_ratio(
        "net_debt_ebitda",
        catalog.composed["net_debt_ebitda"],
        facts=facts,
        bindings=[_bind("net_debt", "n"), _bind("ebitda", "e")],
        periods=periods,
    )
    assert got["status"] == "input_absent"
    assert got["message"].startswith("Чистый долг не содержит значений")
    assert got["rows"]
    assert {row["status"] for row in got["rows"]} == {"input_absent"}


def test_escrow_coverage_is_balance_over_outstanding():
    from finance_analysis.domain.calculation.composed_ratio import composed_ratio

    catalog = _catalog()
    got = composed_ratio(
        "escrow_coverage",
        catalog.composed["escrow_coverage"],
        facts=[_fact("s", "Y1", "200"), _fact("d", "Y1", "100")],
        bindings=[_bind("escrow_balance", "s"), _bind("debt_outstanding", "d")],
        periods=[_year()],
    )
    assert got["rows"][0]["value"] == Decimal("2.0000000000")
    assert got["status"] == "succeeded"
    assert got["warnings"] == []


def _coverage(facts, bindings=None):
    from finance_analysis.domain.calculation.composed_ratio import composed_ratio

    catalog = _catalog()
    return composed_ratio(
        "escrow_coverage",
        catalog.composed["escrow_coverage"],
        facts=facts,
        bindings=bindings
        or [
            _bind("escrow_balance", "s"),
            _bind("debt_outstanding", "d"),
            _bind("escrow_coverage", "m"),
        ],
        periods=[_year()],
    )


def _coverage_fact(value, *, status="cached", normalized=None):
    item = {
        "row_key": "m",
        "axis_id": "a",
        "period_id": "Y1",
        "value_status": status,
        "cell_id": "Модель!M2",
    }
    if value is not None:
        item["value_dec"] = value
    else:
        item["value_dec"] = None
    if normalized is not None:
        item["normalized_value"] = normalized
    return item


def test_escrow_coverage_warns_when_the_book_row_is_outside_tolerance():
    agreed = _coverage(
        [_fact("s", "Y1", "200"), _fact("d", "Y1", "100"), _coverage_fact("2.005")]
    )
    assert agreed["warnings"] == []
    got = _coverage(
        [_fact("s", "Y1", "200"), _fact("d", "Y1", "100"), _coverage_fact("2.006")]
    )
    assert [item["code"] for item in got["warnings"]] == [
        "escrow_coverage_book_mismatch"
    ]
    assert got["warnings"][0]["params"]["period_id"] == "Y1"
    assert got["warnings"][0]["params"]["fas"] == "2.0000000000"
    assert got["warnings"][0]["params"]["model"] == "2.006"
    assert got["rows"][0]["inputs"] == ["escrow_balance", "debt_outstanding"]


def test_coverage_on_the_other_axis_of_the_same_period_warns():
    """Остаток на Model и долг на Debt — один период шкалы. Покрытие 9 лежит на Model."""

    from finance_analysis.domain.calculation.composed_ratio import composed_ratio

    catalog = _catalog()
    common = {
        "axis_id": None,
        "period_index": 1,
        "timeline_id": "t",
        "grain": "month",
    }
    got = composed_ratio(
        "escrow_coverage",
        catalog.composed["escrow_coverage"],
        facts=[
            {**_fact("s", "2024-01", "200"), "axis_id": "Model"},
            {**_fact("d", "M1", "100"), "axis_id": "Debt"},
            {
                "row_key": "m",
                "axis_id": "Model",
                "period_id": "2024-01",
                "value_dec": "9",
                "normalized_value": "9",
                "value_status": "cached",
            },
        ],
        bindings=[
            _bind("escrow_balance", "s"),
            _bind("debt_outstanding", "d"),
            _bind("escrow_coverage", "m"),
        ],
        periods=[
            {**common, "axis_id": "Model", "period_id": "2024-01"},
            {**common, "axis_id": "Debt", "period_id": "M1"},
        ],
    )
    assert got["rows"][0]["axis_id"] == "Debt"
    assert got["rows"][0]["value"] == Decimal("2.0000000000")
    assert [item["code"] for item in got["warnings"]] == [
        "escrow_coverage_book_mismatch"
    ]
    assert got["warnings"][0]["params"]["fas"] == "2.0000000000"
    assert got["warnings"][0]["params"]["model"] == "9"


def test_blank_escrow_coverage_matches_zero_denominator_and_is_not_zero():
    blank = _coverage(
        [
            _fact("s", "Y1", "0"),
            _fact("d", "Y1", "0"),
            _coverage_fact(None, status="empty", normalized="0"),
            _fact("rate", "Y1", "0.99"),
        ],
        [
            _bind("escrow_balance", "s"),
            _bind("debt_outstanding", "d"),
            _bind("escrow_coverage", "m"),
            _bind("effective_rate", "rate"),
        ],
    )
    assert blank["rows"][0]["reason"] == "zero_denominator"
    assert blank["warnings"] == []
    assert "effective_rate" not in blank["rows"][0]["inputs"]
    explicit = _coverage(
        [_fact("s", "Y1", "0"), _fact("d", "Y1", "0"), _coverage_fact("0")]
    )
    assert [item["code"] for item in explicit["warnings"]] == [
        "escrow_coverage_book_mismatch"
    ]
    assert explicit["warnings"][0]["params"]["model"] == "0"
    assert explicit["warnings"][0]["params"]["fas"] is None
    number_against_blank = _coverage(
        [
            _fact("s", "Y1", "200"),
            _fact("d", "Y1", "100"),
            _coverage_fact(None, status="cached", normalized="0"),
        ]
    )
    assert number_against_blank["rows"][0]["value"] == Decimal("2.0000000000")
    assert [item["code"] for item in number_against_blank["warnings"]] == [
        "escrow_coverage_book_mismatch"
    ]
    assert number_against_blank["warnings"][0]["params"]["model"] is None
    assert number_against_blank["warnings"][0]["params"]["fas"] == "2.0000000000"


def test_blank_coverage_does_not_warn_again_when_zero_denominator_already_warned():
    from finance_analysis.domain.calculation.composed_ratio import escrow_coverage_book

    row = {
        "axis_id": "a",
        "period_id": "Y1",
        "value": None,
        "reason": "zero_denominator",
        "status": "missing_input",
    }
    warnings = [
        {
            "code": "zero_denominator",
            "params": {"period_id": "Y1", "reason": "zero_denominator"},
        }
    ]
    extra = escrow_coverage_book(
        [row],
        [_coverage_fact(None, status="empty", normalized="0")],
        [_bind("escrow_coverage", "m")],
        [],
        frozenset(),
        warnings,
    )
    assert extra == []


def test_interest_order_is_read_from_coverage_config():
    catalog = _catalog()
    order = catalog.interest_order
    assert order["icr"] == ("interest", "interest_paid")
    assert order["icr_ebit"] == ("interest", "interest_paid")
    assert order["corporate_covenant"] == ("interest", "interest_paid")
    assert order["pf"] == ("interest_paid", "interest")
    assert "interest_paid" in catalog.concepts
    assert "interest_paid" not in catalog.row_fallbacks


def test_icr_uses_accrued_interest_before_paid_interest():
    from finance_analysis.domain.calculation.coverage.engine.metrics import (
        INTEREST_BASIS_FALLBACK,
        coverage_ratio,
    )

    catalog = _catalog()
    order = catalog.interest_order
    fallbacks = catalog.row_fallbacks
    periods = [_year()]
    both = coverage_ratio(
        metric="icr",
        facts=[_fact("e", "Y1", "40"), _fact("i", "Y1", "-10"), _fact("p", "Y1", "-4")],
        bindings=[
            _bind("ebitda", "e"),
            _bind("interest", "i"),
            _bind("interest_paid", "p"),
        ],
        periods=periods,
        period_phase={},
        explicit_phases=False,
        interest_order=order,
        row_fallbacks=fallbacks,
    )
    assert both["rows"][0]["value"] == Decimal("4.0000000000")
    assert not any(
        item["code"] == "interest_basis_fallback" for item in both["warnings"]
    )
    paid = coverage_ratio(
        metric="icr",
        facts=[_fact("e", "Y1", "40"), _fact("p", "Y1", "-8")],
        bindings=[_bind("ebitda", "e"), _bind("interest_paid", "p")],
        periods=periods,
        period_phase={},
        explicit_phases=False,
        interest_order=order,
        row_fallbacks=fallbacks,
    )
    assert paid["rows"][0]["value"] == Decimal("5.0000000000")
    assert paid["warnings"][-1]["params"]["message"] == INTEREST_BASIS_FALLBACK
    assert paid["warnings"][-1]["params"]["canonical"] == "interest"


def test_corporate_dscr_names_each_missing_input():
    from finance_analysis.application.analyses.definitions import absent_params
    from finance_analysis.domain.calculation.composed_ratio import composed_ratio

    catalog = _catalog()
    got = composed_ratio(
        "dscr",
        catalog.composed["dscr.corporate_covenant"],
        facts=[_fact("e", "Y1", "100"), _fact("i", "Y1", "-10"), _fact("p", "Y1", "5")],
        bindings=[
            _bind("ebitda", "e"),
            _bind("interest", "i"),
            _bind("principal", "p"),
        ],
        periods=[_year()],
    )
    params = absent_params("dscr", got)
    assert params["inputs"] == ["cash_taxes", "capex"]
    assert (
        params["message"] == "Для расчёта DSCR не хватает понятий: cash_taxes, capex."
    )
    quiet = absent_params("llcr", {"needs_input": [{"subject": "cfads"}]})
    assert quiet == {"metric": "llcr"}


def test_pf_dscr_without_debt_service_names_the_missing_input():
    from finance_analysis.domain.calculation.coverage.engine.metrics import (
        coverage_ratio,
    )

    catalog = _catalog()
    common = {
        "periods": [_year()],
        "period_phase": {},
        "explicit_phases": False,
        "interest_order": catalog.interest_order,
        "row_fallbacks": catalog.row_fallbacks,
    }
    no_cfads = coverage_ratio(
        metric="dscr",
        facts=[_fact("i", "Y1", "-10"), _fact("d", "Y1", "100")],
        bindings=[_bind("interest", "i"), _bind("debt_outstanding", "d")],
        **common,
    )
    assert no_cfads["status"] == "missing_input"
    assert no_cfads["needs_input"][0]["subject"] == "cfads"
    from finance_analysis.application.analyses.definitions import absent_params

    assert (
        absent_params("dscr", no_cfads)["message"]
        == "Для расчёта DSCR не хватает понятий: cfads."
    )
    no_principal = coverage_ratio(
        metric="dscr",
        facts=[
            _fact("c", "Y1", "40"),
            _fact("i", "Y1", "-10"),
            _fact("d", "Y1", "100"),
        ],
        bindings=[
            _bind("cfads", "c"),
            _bind("interest", "i"),
            _bind("debt_outstanding", "d"),
        ],
        **common,
    )
    assert no_principal["needs_input"][0]["subject"] == "principal"
    summed = coverage_ratio(
        metric="dscr",
        facts=[_fact("c", "Y1", "40"), _fact("i", "Y1", "-6"), _fact("p", "Y1", "-4")],
        bindings=[_bind("cfads", "c"), _bind("interest", "i"), _bind("principal", "p")],
        **common,
    )
    assert summed["rows"][0]["value"] == Decimal("4.0000000000")
    assert "principal" in summed["rows"][0]["components"]


def test_interest_and_principal_of_opposite_signs_are_paid_apart():
    from finance_analysis.domain.calculation.coverage.engine.metrics import (
        coverage_ratio,
    )

    catalog = _catalog()
    got = coverage_ratio(
        metric="dscr",
        facts=[_fact("c", "Y1", "40"), _fact("i", "Y1", "10"), _fact("p", "Y1", "-40")],
        bindings=[_bind("cfads", "c"), _bind("interest", "i"), _bind("principal", "p")],
        periods=[_year()],
        period_phase={},
        explicit_phases=False,
        interest_order=catalog.interest_order,
        row_fallbacks=catalog.row_fallbacks,
    )
    assert got["rows"][0]["status"] == "computed"
    assert got["rows"][0]["value"] == Decimal("0.8000000000")


def test_debt_service_still_beats_the_interest_fallback():
    from finance_analysis.domain.calculation.coverage.engine.metrics import (
        coverage_ratio,
    )

    catalog = _catalog()
    got = coverage_ratio(
        metric="dscr",
        facts=[
            _fact("c", "Y1", "40"),
            _fact("s", "Y1", "-10"),
            _fact("i", "Y1", "-1"),
            _fact("p", "Y1", "-1"),
        ],
        bindings=[
            _bind("cfads", "c"),
            _bind("debt_service", "s"),
            _bind("interest", "i"),
            _bind("principal", "p"),
        ],
        periods=[_year()],
        period_phase={},
        explicit_phases=False,
        interest_order=catalog.interest_order,
        row_fallbacks=catalog.row_fallbacks,
    )
    assert got["rows"][0]["value"] == Decimal("4.0000000000")
    assert "principal" not in got["rows"][0]["components"]


def test_corporate_dscr_falls_back_to_paid_interest():
    from finance_analysis.domain.calculation.coverage.engine.metrics import (
        INTEREST_BASIS_FALLBACK,
    )

    catalog = _catalog()
    got = covenant_dscr(
        facts=[
            _fact("e", "Y1", "100"),
            _fact("t", "Y1", "10"),
            _fact("c", "Y1", "20"),
            _fact("p", "Y1", "30"),
            _fact("r", "Y1", "10"),
        ],
        bindings=[
            _bind("ebitda", "e"),
            _bind("cash_taxes", "t"),
            _bind("capex", "c"),
            _bind("interest_paid", "p"),
            _bind("principal", "r"),
        ],
        periods=[_year()],
        default=catalog.composed["dscr.corporate_covenant"],
        concepts=_CONCEPTS,
        money=_MONEY,
        interest_order=catalog.interest_order,
        row_fallbacks=catalog.row_fallbacks,
    )
    assert got["rows"][0]["value"] == Decimal("1.7500000000")
    assert got["warnings"][-1]["params"]["message"] == INTEREST_BASIS_FALLBACK
    assert got["warnings"][-1]["params"]["canonical"] == "interest"


def _quarter(index: int, start: date, end: date) -> dict:
    return {
        "axis_id": "a",
        "period_id": f"Q{index}",
        "period_index": index,
        "grain": "quarter",
        "timeline_id": "t",
        "period_start": start,
        "period_end": end,
    }


def test_corporate_default_still_needs_cash_taxes():
    catalog = _catalog()
    got = covenant_dscr(
        facts=[],
        bindings=[
            _bind(name, name) for name in ("ebitda", "capex", "interest", "principal")
        ],
        periods=[],
        default=catalog.composed["dscr.corporate_covenant"],
        concepts=_CONCEPTS | {"operating_cash_flow"},
        money=_MONEY,
        profile=None,
        interest_order=catalog.interest_order,
        row_fallbacks=catalog.row_fallbacks,
    )
    assert got["status"] == "missing_input"
    assert "cash_taxes" in got["missing_inputs"]
    assert got["definition_source"] == "default"


def test_profile_names_ocf_covenant_and_ignores_cash_taxes():
    catalog = _catalog()
    # Зерно year: LTM — этот же период. Процент отрицательный:
    # add-back обязан прибавить 20, а не вычесть сырое значение.
    got = covenant_dscr(
        facts=[
            _fact("o", "Y1", "100"),
            _fact("i", "Y1", "-20"),
            _fact("c", "Y1", "-10"),
            _fact("p", "Y1", "-30"),
        ],
        bindings=[
            _bind("operating_cash_flow", "o"),
            _bind("interest", "i"),
            _bind("capex", "c"),
            _bind("principal", "p"),
        ],
        periods=[_year()],
        default=catalog.composed["dscr.corporate_covenant"],
        concepts=_CONCEPTS | {"operating_cash_flow"},
        money=_MONEY,
        profile={
            "dscr_definition": {"variant": "ocf_covenant", "basis_ref": "Формулы!B53"}
        },
        profile_ref="auchan@1",
        interest_order=catalog.interest_order,
        row_fallbacks=catalog.row_fallbacks,
        composed=catalog.composed,
    )
    assert got["definition_source"] == "profile"
    assert got["rows"][0]["status"] == "computed"
    # (100 + 20 - 10) / (20 + 30) = 2.2, квант как у соседнего теста (10 знаков).
    assert got["rows"][0]["value"] == Decimal("2.2000000000")
    assert "cash_taxes" not in got.get("missing_inputs", [])


def test_ocf_label_does_not_bind_a_tax_row():
    from finance_analysis.application.catalog import load_catalog
    from finance_analysis.domain.mapping import assign_rows
    from tests.unit.test_mapping_ml import _row

    glossary = load_catalog()
    rows = assign_rows(
        [
            _row(
                "taxmix",
                "Налоговые обязательства, отложеннные налоговые обязательства, налог на прибыль",
                unit="money",
            ),
            _row("ocf", "ИТОГО - Операционный денежный поток", unit="money"),
        ],
        [],
        glossary,
    )
    assert rows["taxmix"].status == "unknown"
    assert rows["taxmix"].concept is None
    assert rows["ocf"].concept == "operating_cash_flow"
    assert rows["ocf"].status == "bound"


def test_total_debt_ebitda_uses_the_ending_stock_not_the_sum_of_quarters():
    from finance_analysis.application.model_types import load_metric_inputs
    from finance_analysis.domain.calculation.cashflow.graphs import metric_formula_edges
    from finance_analysis.domain.calculation.composed_ratio import composed_ratio

    catalog = _catalog()
    periods = _four_quarters()
    facts = []
    for index in range(1, 5):
        facts.extend([_fact("d", f"Q{index}", "100"), _fact("e", f"Q{index}", "10")])
    bindings = [_bind("total_debt", "d"), _bind("ebitda", "e")]
    gross = composed_ratio(
        "total_debt_ebitda",
        catalog.composed["total_debt_ebitda"],
        facts=facts,
        bindings=bindings,
        periods=periods,
    )
    assert next(row for row in gross["rows"] if row["period_id"] == "Q4")[
        "value"
    ] == Decimal("2.5000000000")
    year = composed_ratio(
        "total_debt_ebitda",
        catalog.composed["total_debt_ebitda"],
        facts=[_fact("d", "Y1", "100"), _fact("e", "Y1", "40")],
        bindings=[_bind("total_debt", "d"), _bind("ebitda", "e")],
        periods=[_year()],
    )
    assert year["rows"][0]["value"] == Decimal("2.5000000000")
    assert year["rows"][0]["window"] == ["Y1"]
    inputs = load_metric_inputs()
    assert inputs["total_debt_ebitda"].all_of == frozenset({"total_debt", "ebitda"})
    assert metric_formula_edges(
        "debt_off_balance_ebitda",
        all_of=sorted(inputs["debt_off_balance_ebitda"].all_of),
    ) == [
        "metric:in:debt_off_balance_ebitda:all_of:ebitda",
        "metric:in:debt_off_balance_ebitda:all_of:off_balance_obligations",
        "metric:in:debt_off_balance_ebitda:all_of:total_debt",
    ]


def test_off_balance_debt_is_one_stock_and_absent_without_its_row():
    from finance_analysis.domain.calculation.composed_ratio import composed_ratio

    catalog = _catalog()
    periods = _four_quarters()
    facts = []
    for index in range(1, 5):
        facts.extend(
            [
                _fact("d", f"Q{index}", "100"),
                _fact("o", f"Q{index}", "30"),
                _fact("e", f"Q{index}", "10"),
            ]
        )
    full = composed_ratio(
        "debt_off_balance_ebitda",
        catalog.composed["debt_off_balance_ebitda"],
        facts=facts,
        bindings=[
            _bind("total_debt", "d"),
            _bind("off_balance_obligations", "o"),
            _bind("ebitda", "e"),
        ],
        periods=periods,
    )
    assert next(row for row in full["rows"] if row["period_id"] == "Q4")[
        "value"
    ] == Decimal("3.2500000000")
    missing = composed_ratio(
        "debt_off_balance_ebitda",
        catalog.composed["debt_off_balance_ebitda"],
        facts=facts,
        bindings=[_bind("total_debt", "d"), _bind("ebitda", "e")],
        periods=periods,
    )
    assert missing["status"] == "input_absent"
    assert not any(row["status"] == "computed" for row in missing["rows"])
    gross = composed_ratio(
        "total_debt_ebitda",
        catalog.composed["total_debt_ebitda"],
        facts=facts,
        bindings=[_bind("total_debt", "d"), _bind("ebitda", "e")],
        periods=periods,
    )
    assert next(row for row in gross["rows"] if row["period_id"] == "Q4")[
        "value"
    ] == Decimal("2.5000000000")
    no_debt = composed_ratio(
        "debt_off_balance_ebitda",
        catalog.composed["debt_off_balance_ebitda"],
        facts=facts,
        bindings=[_bind("ebitda", "e")],
        periods=periods,
    )
    assert no_debt["status"] == "missing_input"


def test_ytd_ebitda_is_restated_before_the_four_quarter_sum():
    import json

    from finance_analysis.domain.calculation.composed_ratio import composed_ratio

    catalog = _catalog()
    periods = _four_quarters()
    facts = []
    for index, ebitda in enumerate(("10", "20", "30", "40"), start=1):
        facts.extend([_fact("d", f"Q{index}", "100"), _fact("e", f"Q{index}", ebitda)])
    ebitda = _bind("ebitda", "e")
    ebitda["evidence_json"] = json.dumps(
        {"period_basis": "ytd", "period_basis_source": "header"}
    )
    got = composed_ratio(
        "total_debt_ebitda",
        catalog.composed["total_debt_ebitda"],
        facts=facts,
        bindings=[_bind("total_debt", "d"), ebitda],
        periods=periods,
    )
    by_period = {row["period_id"]: row for row in got["rows"]}
    assert by_period["Q1"]["status"] == "not_computed"
    assert by_period["Q4"]["value"] == Decimal("2.5000000000")


def _four_quarters() -> list[dict]:
    return [
        _quarter(1, date(2024, 1, 1), date(2024, 3, 31)),
        _quarter(2, date(2024, 4, 1), date(2024, 6, 30)),
        _quarter(3, date(2024, 7, 1), date(2024, 9, 30)),
        _quarter(4, date(2024, 10, 1), date(2024, 12, 31)),
    ]


def _cash_common(facts, bindings, periods, *, absent=frozenset()):
    return {
        "facts": facts,
        "bindings": bindings,
        "periods": periods,
        "sign_convention": "outflow_negative",
        "marker_class": None,
        "absent": absent,
    }


def _cash_bindings(
    *, other: bool = True, debt_service: bool = False, capitalized: bool = False
):
    rows = [
        _bind("operating_cash_flow", "o"),
        _bind("interest_paid", "i"),
        _bind("capex", "c"),
        _bind("principal", "p"),
    ]
    if other:
        rows.append(_bind("other_financial_debt_service", "f"))
    if debt_service:
        rows.append(_bind("debt_service", "s"))
    if capitalized:
        rows.append(
            {
                **_bind("capex", "z"),
                "label": "Проценты в стоимости инвестиционного актива (4224)",
                "is_primary": False,
            }
        )
    return rows


def _cash_facts(
    period: str,
    *,
    ocf: str = "100",
    interest: str = "-20",
    capex: str = "-30",
    principal: str = "-40",
    other: str = "-10",
    debt: str | None = None,
    capitalized: str | None = None,
):
    facts = [
        _fact("o", period, ocf, cell=f"ДДС!{period}O"),
        _fact("i", period, interest, cell=f"ДДС!{period}I"),
        _fact("c", period, capex, cell=f"ДДС!{period}C"),
        _fact("p", period, principal, cell=f"ДДС!{period}P"),
        _fact("f", period, other, cell=f"ДДС!{period}F"),
    ]
    if debt is not None:
        facts.append(_fact("s", period, debt, cell=f"ДДС!{period}S"))
    if capitalized is not None:
        facts.append(_fact("z", period, capitalized, cell=f"ДДС!{period}Z"))
    return facts


def _cash_ratio(facts, bindings, periods, *, absent=frozenset(), profile=None):
    from finance_analysis.domain.calculation.coverage.engine.metrics import (
        quantize_ratio,
    )

    catalog = _catalog()
    got = select_ratio(
        "dscr",
        "cash_covenant",
        _cash_common(facts, bindings, periods, absent=absent),
        profile=profile,
        profile_ref="desk@p-1" if profile else None,
        composed=catalog.composed,
        concepts=_CONCEPTS
        | {
            "operating_cash_flow",
            "interest_paid",
            "other_financial_debt_service",
            "debt_service",
        },
        money=_MONEY
        | {
            "operating_cash_flow",
            "interest_paid",
            "other_financial_debt_service",
            "debt_service",
        },
    )
    return got, quantize_ratio


def test_cash_covenant_adds_paid_interest_back_once():
    got, quantize = _cash_ratio(
        _cash_facts("Y1"),
        _cash_bindings(),
        [_year()],
        profile={
            "dscr_definition": {
                "numerator": {"plus": ["ebitda"]},
                "denominator": {"plus": ["interest"]},
                "window": "period",
            }
        },
    )
    assert got["rows"][0]["value"] == quantize(Decimal(90) / Decimal(70))
    assert got["rows"][0]["variant"] == "cash_covenant"
    assert not any(
        item["code"] in {"interest_basis_fallback", "dscr_default_definition"}
        for item in got["warnings"]
    )
    cited = ratio_cells(
        got["rows"][0], _cash_facts("Y1"), _cash_bindings(), [_year()], frozenset()
    )
    assert {item["cell_id"] for item in cited} == {
        "ДДС!Y1O",
        "ДДС!Y1I",
        "ДДС!Y1C",
        "ДДС!Y1P",
        "ДДС!Y1F",
    }


def test_negative_operating_cash_flow_shrinks_the_cash_covenant():
    got, quantize = _cash_ratio(
        _cash_facts("Y1", ocf="-50"), _cash_bindings(), [_year()]
    )
    assert got["rows"][0]["value"] == quantize(Decimal(-60) / Decimal(70))


def _assert_cash_term_blocks_the_ratio(got: dict) -> None:
    assert got["status"] == "missing_input"
    assert not any(row.get("status") == "computed" for row in got["rows"])
    assert "other_financial_debt_service" in got["missing_inputs"]
    assert not any(item.get("code") == "undisclosed_input" for item in got["warnings"])


def test_missing_other_financial_debt_is_not_filled_with_zero():
    facts = [item for item in _cash_facts("Y1") if item["row_key"] != "f"]
    got, _quantize = _cash_ratio(facts, _cash_bindings(other=False), [_year()])
    _assert_cash_term_blocks_the_ratio(got)


def test_absent_other_financial_debt_is_not_proof_the_term_is_optional():
    """concept.absent не доказывает, что слагаемого в ковенанте нет."""

    facts = [item for item in _cash_facts("Y1") if item["row_key"] != "f"]
    got, _quantize = _cash_ratio(
        facts,
        _cash_bindings(other=False),
        [_year()],
        absent=frozenset({"other_financial_debt_service"}),
    )
    _assert_cash_term_blocks_the_ratio(got)


def test_ambiguous_other_financial_debt_is_missing_input():
    facts = _cash_facts("Y1")
    bindings = [
        *_cash_bindings(other=False),
        _bind("other_financial_debt_service", "f"),
        _bind("other_financial_debt_service", "g"),
    ]
    got, _quantize = _cash_ratio(facts, bindings, [_year()])
    _assert_cash_term_blocks_the_ratio(got)


def test_dropped_optional_stays_on_the_metric_trace():
    from finance_analysis.domain.calculation import trace_metric
    from finance_analysis.domain.model_types import MetricExpression

    trace = trace_metric(
        "dscr",
        inputs=None,
        bindings=_cash_bindings(other=False),
        expressions={
            "dscr.cash_covenant": MetricExpression(
                numerator_plus=("operating_cash_flow", "interest_paid"),
                numerator_minus=("capex",),
                denominator_plus=(
                    "principal",
                    "interest_paid",
                    "other_financial_debt_service",
                ),
            )
        },
        variant="cash_covenant",
        absent=frozenset({"other_financial_debt_service"}),
        facts_available=True,
        rows_available=True,
    )
    step = next(
        item for item in trace.steps if item.concept == "other_financial_debt_service"
    )
    assert step.missing_trace == "no_primary_binding"
    assert step.binding_key is None


def test_debt_service_does_not_double_the_cash_denominator():
    got, quantize = _cash_ratio(
        _cash_facts("Y1", debt="-999"),
        _cash_bindings(debt_service=True),
        [_year()],
    )
    assert got["rows"][0]["value"] == quantize(Decimal(90) / Decimal(70))


def test_capitalized_interest_line_stays_out_of_the_add_back():
    got, quantize = _cash_ratio(
        _cash_facts("Y1", capitalized="-100"),
        _cash_bindings(capitalized=True),
        [_year()],
    )
    assert got["rows"][0]["value"] == quantize(Decimal(90) / Decimal(70))
    assert got["warnings"][0]["code"] == "capitalized_interest"
    assert got["warnings"][0]["params"]["code"] == "4224"


def test_four_quarters_make_one_cash_year_and_three_do_not():
    full = []
    for index in range(1, 5):
        full.extend(
            _cash_facts(
                f"Q{index}",
                ocf="25",
                interest="-5",
                capex="-7.5",
                principal="-10",
                other="-2.5",
            )
        )
    bounds = [
        (date(2024, 1, 1), date(2024, 3, 31)),
        (date(2024, 4, 1), date(2024, 6, 30)),
        (date(2024, 7, 1), date(2024, 9, 30)),
        (date(2024, 10, 1), date(2024, 12, 31)),
    ]
    periods = [
        _quarter(index, start, end)
        for index, (start, end) in enumerate(bounds, start=1)
    ]
    got, quantize = _cash_ratio(full, _cash_bindings(), periods)
    assert [row["period_id"] for row in got["rows"] if row["status"] == "computed"] == [
        "Q4"
    ]
    assert got["rows"][-1]["value"] == quantize(Decimal(90) / Decimal(70))
    assert got["rows"][-1]["window"] == ["Q1", "Q2", "Q3", "Q4"]
    short = [item for item in full if item["period_id"] != "Q4"]
    missed, _quantize = _cash_ratio(short, _cash_bindings(), periods[:3])
    assert missed["status"] == "partial_window"
    assert missed["rows"][0]["status"] == "not_computed"
    assert missed["rows"][0]["value"] is None


def test_profile_names_cash_covenant_and_leaves_the_type_default():
    from finance_analysis.application.analyses.definitions import dscr_variant
    from finance_analysis.domain.model_types import Effective

    catalog = _catalog()
    corporate = Effective(
        ("corporate",), "corporate", "confirmed", None, 1, None, 1.0, {}, ()
    )
    project = Effective(
        ("project_finance",), "project_finance", "confirmed", None, 1, None, 1.0, {}, ()
    )
    assert dscr_variant(catalog, corporate) == "corporate_covenant"
    assert dscr_variant(catalog, project) == "pf"
    assert (
        dscr_variant(catalog, corporate, {"dscr_variant": "cash_covenant"})
        == "cash_covenant"
    )


def test_select_ratio_uses_named_profile_variant_for_any_book():
    catalog = _catalog()
    common = {
        "facts": [
            _fact("o", "Y1", "100"),
            _fact("i", "Y1", "-20"),
            _fact("c", "Y1", "-10"),
            _fact("p", "Y1", "-30"),
        ],
        "bindings": [
            _bind("operating_cash_flow", "o"),
            _bind("interest", "i"),
            _bind("capex", "c"),
            _bind("principal", "p"),
        ],
        "periods": [_year()],
        "period_phase": {},
        "explicit_phases": False,
        "sign_convention": "outflow_negative",
        "marker_class": None,
        "absent": frozenset(),
    }
    profile = {
        "dscr_definition": {"variant": "ocf_covenant", "basis_ref": "Формулы!B53"}
    }
    kwargs = {
        "profile_ref": "auchan@1",
        "composed": catalog.composed,
        "concepts": _CONCEPTS | {"operating_cash_flow"},
        "money": _MONEY,
        "interest_order": catalog.interest_order,
        "row_fallbacks": catalog.row_fallbacks,
    }
    # corporate_covenant + профиль: снятие composed= внутри select_ratio
    # возвращает корпоративный дефолт и не даёт 2.2.
    for book_variant in ("corporate_covenant", "pf", None):
        got = select_ratio("dscr", book_variant, common, profile=profile, **kwargs)
        assert got["definition_source"] == "profile", book_variant
        assert got["rows"][0]["value"] == Decimal("2.2000000000"), book_variant
        assert "cash_taxes" not in got.get("missing_inputs", [])
    plain = select_ratio("dscr", "pf", common, profile=None, **kwargs)
    assert plain.get("definition_source") != "profile"
    assert all(row.get("value") != Decimal("2.2000000000") for row in plain["rows"])


def test_ocf_covenant_uses_the_catalog_formula_without_a_profile(monkeypatch):
    """OCF не равен CFADS: без профиля считается состав каталога, не coverage_ratio."""

    from finance_analysis.domain.calculation.coverage.covenant import selection
    from finance_analysis.domain.calculation.coverage.engine.metrics import (
        coverage_ratio,
        quantize_ratio,
    )

    called: list[str] = []

    def watch(name, real):
        def wrapped(*args, **kwargs):
            called.append(name)
            return real(*args, **kwargs)

        return wrapped

    monkeypatch.setattr(
        selection,
        "cash_covenant_dscr",
        watch("cash_covenant_dscr", selection.cash_covenant_dscr),
    )
    monkeypatch.setattr(
        selection, "covenant_dscr", watch("covenant_dscr", selection.covenant_dscr)
    )
    monkeypatch.setattr(
        selection,
        "dscr_ocf_covenant",
        watch("dscr_ocf_covenant", selection.dscr_ocf_covenant),
    )
    monkeypatch.setattr(
        selection, "coverage_ratio", watch("coverage_ratio", coverage_ratio)
    )
    monkeypatch.setattr(selection, "dscr_pf", watch("dscr_pf", selection.dscr_pf))

    catalog = _catalog()
    route = {
        "profile_ref": None,
        "composed": catalog.composed,
        "concepts": _CONCEPTS
        | {"operating_cash_flow", "cfads", "debt_service", "interest_paid"},
        "money": _MONEY | {"cfads", "debt_service", "interest_paid"},
        "interest_order": catalog.interest_order,
        "row_fallbacks": catalog.row_fallbacks,
    }
    base = {
        "facts": [_fact("cf", "Y1", "100"), _fact("ds", "Y1", "40")],
        "bindings": [_bind("cfads", "cf"), _bind("debt_service", "ds")],
        "periods": [_year()],
        "period_phase": {},
        "explicit_phases": False,
        "sign_convention": "outflow_negative",
        "marker_class": None,
        "absent": frozenset(),
    }
    profile_book = {
        "facts": [
            _fact("o", "Y1", "100"),
            _fact("i", "Y1", "-20"),
            _fact("c", "Y1", "-10"),
            _fact("p", "Y1", "-30"),
        ],
        "bindings": [
            _bind("operating_cash_flow", "o"),
            _bind("interest", "i"),
            _bind("capex", "c"),
            _bind("principal", "p"),
        ],
        "periods": [_year()],
        "period_phase": {},
        "explicit_phases": False,
        "sign_convention": "outflow_negative",
        "marker_class": None,
        "absent": frozenset(),
    }
    called.clear()
    plain = select_ratio("dscr", "ocf_covenant", profile_book, profile=None, **route)
    assert called[0] == "dscr_ocf_covenant"
    assert "coverage_ratio" not in called
    assert plain["rows"][0]["value"] == Decimal("2.2000000000")

    called.clear()
    missing = select_ratio("dscr", "ocf_covenant", base, profile=None, **route)
    assert "coverage_ratio" not in called
    assert missing["status"] == "missing_input"
    assert missing["needs_input"][0]["subject"] == "operating_cash_flow"
    assert "cfads" not in missing.get("missing_inputs", [])
    assert all(row.get("value") != Decimal("2.5000000000") for row in missing["rows"])

    called.clear()
    named = select_ratio(
        "dscr",
        "ocf_covenant",
        profile_book,
        profile={"dscr_definition": {"variant": "ocf_covenant"}},
        **route,
    )
    assert called[0] == "dscr_ocf_covenant"
    assert "coverage_ratio" not in called
    assert named["definition_source"] == "profile"
    assert named["rows"][0]["value"] == Decimal("2.2000000000")

    called.clear()
    cash = select_ratio(
        "dscr",
        "cash_covenant",
        _cash_common(_cash_facts("Y1"), _cash_bindings(), [_year()]),
        profile=None,
        **route,
    )
    assert called == ["cash_covenant_dscr"]
    assert cash["rows"][0]["variant"] == "cash_covenant"
    assert cash["rows"][0]["value"] == quantize_ratio(Decimal(90) / Decimal(70))


def test_ocf_covenant_falls_back_to_interest_paid():
    """interest_paid — запасной вход порядка, не синоним interest."""

    catalog = _catalog()
    route = {
        "profile_ref": None,
        "composed": catalog.composed,
        "concepts": _CONCEPTS | {"operating_cash_flow", "interest_paid"},
        "money": _MONEY | {"interest_paid"},
        "interest_order": catalog.interest_order,
        "row_fallbacks": catalog.row_fallbacks,
    }
    paid = {
        "facts": [
            _fact("o", "Y1", "100"),
            _fact("paid", "Y1", "-20"),
            _fact("c", "Y1", "-10"),
            _fact("p", "Y1", "-30"),
        ],
        "bindings": [
            _bind("operating_cash_flow", "o"),
            _bind("interest_paid", "paid"),
            _bind("capex", "c"),
            _bind("principal", "p"),
        ],
        "periods": [_year()],
        "period_phase": {},
        "explicit_phases": False,
        "sign_convention": "outflow_negative",
        "marker_class": None,
        "absent": frozenset(),
    }
    got = select_ratio("dscr", "ocf_covenant", paid, profile=None, **route)
    assert got["rows"][0]["value"] == Decimal("2.2000000000")
    assert "interest_paid" in got["rows"][0]["inputs"]
    assert "interest" not in got["rows"][0]["inputs"]
    fallback = next(
        item for item in got["warnings"] if item["code"] == "interest_basis_fallback"
    )
    assert fallback["params"]["concept"] == "interest_paid"

    neither = {
        **paid,
        "facts": [
            _fact("o", "Y1", "100"),
            _fact("c", "Y1", "-10"),
            _fact("p", "Y1", "-30"),
        ],
        "bindings": [
            _bind("operating_cash_flow", "o"),
            _bind("capex", "c"),
            _bind("principal", "p"),
        ],
    }
    missing = select_ratio("dscr", "ocf_covenant", neither, profile=None, **route)
    assert missing["status"] == "missing_input"
    assert missing["needs_input"][0]["subject"] == "interest"
    assert all(row.get("value") is None for row in missing["rows"])


async def test_window_fold_follows_concept_aggregation(monkeypatch):
    from pathlib import Path

    from finance_analysis.domain.calculation.composed_ratio import composed_ratio
    from finance_analysis.domain.model_types import Composed, Side

    periods = [
        _quarter(1, date(2024, 1, 1), date(2024, 3, 31)),
        _quarter(2, date(2024, 4, 1), date(2024, 6, 30)),
        _quarter(3, date(2024, 7, 1), date(2024, 9, 30)),
        _quarter(4, date(2024, 10, 1), date(2024, 12, 31)),
    ]
    stock = Composed(
        Side(("installed_capacity",), ()),
        Side(("energy_generation",), ()),
        "LTM",
    )
    facts = []
    for index, capacity in ((1, "10"), (2, "20"), (3, "30"), (4, "40")):
        facts.append(_fact("cap", f"Q{index}", capacity))
        facts.append(_fact("gen", f"Q{index}", "1"))
    bindings = [
        _bind("installed_capacity", "cap"),
        _bind("energy_generation", "gen"),
    ]
    got = composed_ratio(
        "capacity_yield",
        stock,
        facts=facts,
        bindings=bindings,
        periods=periods,
        aggregations={"installed_capacity": "last", "energy_generation": "sum"},
    )
    final = next(row for row in got["rows"] if row["period_id"] == "Q4")
    assert final["status"] == "computed"
    assert final["value"] == Decimal("10.0000000000")
    bare = composed_ratio(
        "capacity_yield",
        stock,
        facts=facts,
        bindings=bindings,
        periods=periods,
    )
    bare_final = next(row for row in bare["rows"] if row["period_id"] == "Q4")
    assert bare_final["value"] == Decimal("25.0000000000")
    flows = Composed(Side(("ebitda",), ()), Side(("interest",), ()), "LTM")
    flow_facts = []
    for index in range(1, 5):
        flow_facts.append(_fact("e", f"Q{index}", "10"))
        flow_facts.append(_fact("i", f"Q{index}", "1"))
    summed = composed_ratio(
        "flow_cover",
        flows,
        facts=flow_facts,
        bindings=[_bind("ebitda", "e"), _bind("interest", "i")],
        periods=periods,
        aggregations={"ebitda": "sum", "interest": "sum"},
    )
    summed_final = next(row for row in summed["rows"] if row["period_id"] == "Q4")
    assert summed_final["value"] == Decimal("10.0000000000")
    rate = Composed(
        Side(("discount_rate",), ()), Side(("energy_generation",), ()), "LTM"
    )
    rate_facts = []
    for index, quote in ((1, "0.10"), (2, "0.10"), (3, "0.10"), (4, "0.20")):
        rate_facts.append(_fact("rate", f"Q{index}", quote))
        rate_facts.append(_fact("gen", f"Q{index}", "1"))
    rate_bindings = [_bind("discount_rate", "rate"), _bind("energy_generation", "gen")]
    refused = composed_ratio(
        "rate_cover",
        rate,
        facts=rate_facts,
        bindings=rate_bindings,
        periods=periods,
        aggregations={"discount_rate": "none", "energy_generation": "sum"},
    )
    refused_final = next(row for row in refused["rows"] if row["period_id"] == "Q4")
    assert refused["status"] == "not_computed"
    assert refused_final["status"] == "not_computed"
    assert refused_final["reason"] == "not_folded"
    assert refused_final["value"] is None
    averaged = composed_ratio(
        "rate_cover",
        rate,
        facts=rate_facts,
        bindings=rate_bindings,
        periods=periods,
        aggregations={"discount_rate": "average", "energy_generation": "sum"},
    )
    averaged_final = next(row for row in averaged["rows"] if row["period_id"] == "Q4")
    assert averaged_final["reason"] == "not_folded"
    assert averaged_final["value"] is None
    from dataclasses import replace

    import finance_analysis.application.analyses.execution as analyses_mod
    from finance_analysis.application.analyses import Analyses, Target
    from finance_analysis.application.catalog import load_catalog
    from finance_analysis.application.model_types import load_model_types
    from finance_analysis.domain.book import Head
    from finance_analysis.domain.kernel import NotFound
    from finance_analysis.domain.model_types import Effective

    catalog = load_catalog()
    assert catalog.concepts["installed_capacity"].effective_aggregation == "last"
    assert catalog.concepts["energy_generation"].effective_aggregation == "sum"
    types = load_model_types()
    composed = dict(types.composed)
    composed["capacity_yield"] = Composed(
        Side(("installed_capacity",), ()),
        Side(("energy_generation",), ()),
        "LTM",
    )
    original = analyses_mod.applicability

    def allow(model_catalog, labels, metric):
        if metric == "capacity_yield":
            return "required"
        return original(model_catalog, labels, metric)

    monkeypatch.setattr(analyses_mod, "applicability", allow)

    class _Guard:
        async def read_all(self, _job_id):
            return []

    class _Service:
        async def dataset_rows(self, _job_id, _head, dataset):
            if dataset == "bindings":
                return [
                    _bind("installed_capacity", "cap"),
                    _bind("energy_generation", "gen"),
                ]
            if dataset == "fact_observation":
                rows = []
                for index, capacity in ((1, "10"), (2, "20"), (3, "30"), (4, "40")):
                    rows.append(_fact("cap", f"Q{index}", capacity))
                    rows.append(_fact("gen", f"Q{index}", "1"))
                return rows
            if dataset == "dim_period":
                return periods
            if dataset in {"dim_row", "period_semantics", "graph_links"}:
                return []
            raise NotFound(dataset)

        async def resolve_model_type(self, _job_id, _head):
            return Effective(
                ("corporate",),
                "corporate",
                "confirmed",
                None,
                1,
                None,
                1.0,
                {"corporate": 1.0},
                (),
            )

    head = Head(build_key="build", state_seq=1, derive_key="derive", versions={})
    target = Target(head=head, build="build", manifest={}, fresh=True)
    service = _Service()
    service.model_types = replace(types, composed=composed)
    service.catalog = catalog
    service.guard = _Guard()
    got_metrics = await Analyses(service, service).compute_metrics(
        "job", target, ["capacity_yield"]
    )
    final_metric = next(row for row in got_metrics["rows"] if row["period_id"] == "Q4")
    assert final_metric["status"] == "computed"
    assert final_metric["value"] == Decimal("10.0000000000")
    text = (Path(__file__).resolve().parents[2] / "docs" / "dimensions.md").read_text(
        encoding="utf-8"
    )
    assert (
        "Окно метрики читает `effective_aggregation`; `average` само не считается."
        in text
    )


def test_named_average_is_not_last_when_the_row_is_ltm():
    from finance_analysis.domain.calculation.composed_ratio import composed_ratio
    from finance_analysis.domain.model_types import Composed, Side

    periods = [
        _quarter(1, date(2024, 1, 1), date(2024, 3, 31)),
        _quarter(2, date(2024, 4, 1), date(2024, 6, 30)),
        _quarter(3, date(2024, 7, 1), date(2024, 9, 30)),
        _quarter(4, date(2024, 10, 1), date(2024, 12, 31)),
    ]
    formula = Composed(
        Side(("avg_balance",), ()),
        Side(("energy_generation",), ()),
        "LTM",
    )
    facts = []
    for index, balance in ((1, "10"), (2, "20"), (3, "30"), (4, "40")):
        facts.append(_fact("bal", f"Q{index}", balance))
        facts.append(_fact("gen", f"Q{index}", "1"))
    opening = _bind("avg_balance", "bal")
    opening["evidence"] = {"period_basis": "ltm", "period_basis_source": "header"}
    got = composed_ratio(
        "average_cover",
        formula,
        facts=facts,
        bindings=[opening, _bind("energy_generation", "gen")],
        periods=periods,
        aggregations={"avg_balance": "average", "energy_generation": "sum"},
    )
    final = next(row for row in got["rows"] if row["period_id"] == "Q4")
    assert got["status"] == "not_computed"
    assert final["status"] == "not_computed"
    assert final["reason"] == "not_folded"
    assert final["value"] is None
