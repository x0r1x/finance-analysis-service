"""Состав долга на дату, когда основная строка книги эту дату не покрывает.

Глобальная основная привязка не переносится. На пустую дату берутся
сопоставимые строки, в том числе с другого листа, если сумма одна.
"""

from decimal import Decimal
from types import SimpleNamespace

import pytest

from finance_analysis.application.analyses import Analyses, Target
from finance_analysis.application.analyses.citations import ratio_rows
from finance_analysis.application.catalog import load_catalog
from finance_analysis.application.model_types import load_model_types
from finance_analysis.domain.book import Head
from finance_analysis.domain.calculation import resolve_metric_plan
from finance_analysis.domain.calculation.debt.total_debt import total_debt_result
from finance_analysis.domain.calculation.plan.resolved_plan import (
    ResolvedInput,
    bindings_for_plan,
)
from finance_analysis.domain.mapping import assign_rows
from finance_analysis.domain.model_types import Effective

END_OLD = "2015-12-31"
END_NEW = "2016-12-31"


def _bind(concept, row, label, **extra):
    item = {
        "effective_concept": concept,
        "concept": concept,
        "row_key": row,
        "is_primary": extra.pop("is_primary", False),
        "status": "bound",
        "source": extra.pop("source", "inferred"),
        "label": label,
        "label_path_text": extra.pop("label_path_text", label),
        "unit": "money",
    }
    item.update(extra)
    return item


def _fact(row, period, value, cell, axis, **extra):
    item = {
        "row_key": row,
        "axis_id": axis,
        "period_id": period,
        "normalized_value": value,
        "cell_id": cell,
    }
    item.update(extra)
    return item


def _period(axis, period, end, index=1):
    return {
        "axis_id": axis,
        "period_id": period,
        "period_index": index,
        "grain": "quarter",
        "timeline_id": axis,
        "period_end": end,
    }


def _plan(rows):
    return SimpleNamespace(
        inputs=tuple(
            ResolvedInput(
                row["effective_concept"],
                "input",
                row.get("source") or "inferred",
                None,
                row["row_key"],
                confirmed=row.get("source") in {"confirmed", "profile"},
            )
            for row in rows
            if row.get("is_primary")
        ),
        diagnostic=(),
        rejected=(),
        execution_control=(),
    )


def _debt(bindings, facts, periods, *, planned=True, profile=None):
    return total_debt_result(
        facts=facts,
        bindings=bindings,
        periods=periods,
        profile=profile,
        plan=_plan(bindings) if planned else None,
    )


def _published(row, bindings, facts, periods):
    rows, citations = ratio_rows(
        {
            "facts": facts,
            "bindings": bindings,
            "periods": periods,
            "period_phase": {},
            "explicit_phases": False,
            "sign_convention": "outflow_negative",
            "marker_class": None,
            "absent": frozenset(),
            "rows": [row],
        }
    )
    return rows[0], [item["cell_id"] for item in citations]


def _book(
    prefix,
    *,
    later_alias=None,
    alt=False,
    blank_short=False,
    dash_short=False,
    explicit_short=False,
):
    """Основной ряд без истории и два листа с одной суммой на старую дату."""

    model, ledger, notes, cash = (
        f"{prefix}-{name}" for name in ("model", "ledger", "notes", "cash")
    )
    bindings = [
        _bind(
            "borrowings_lt",
            f"{model}-lt",
            "Займы и кредиты",
            is_primary=True,
            sheet=model,
        ),
        _bind(
            "borrowings_st",
            f"{model}-st",
            "Займы и кредиты",
            is_primary=True,
            sheet=model,
        ),
        _bind(
            "lease_liability",
            f"{cash}-lease",
            "Аренда",
            is_primary=True,
            sheet=cash,
            currency="RUB",
        ),
        _bind(
            "borrowings_lt",
            f"{ledger}-lt",
            "Займы и кредиты",
            sheet=ledger,
            evidence={"scenario": "base", "period_basis": "period", "line_code": "510"},
        ),
        _bind(
            "borrowings_st",
            f"{ledger}-st",
            "Займы и кредиты",
            sheet=ledger,
            evidence={"scenario": "base", "period_basis": "period", "line_code": "610"},
        ),
        _bind(
            "borrowings_lt",
            f"{notes}-lt",
            "Займы и кредиты",
            sheet=notes,
            evidence={"scenario": "base", "period_basis": "period"},
        ),
        _bind(
            "borrowings_st",
            f"{notes}-st",
            "Займы и кредиты",
            sheet=notes,
            evidence={"scenario": "base", "period_basis": "period"},
        ),
    ]
    if alt:
        bindings.extend(
            [
                _bind(
                    "borrowings_lt",
                    f"{prefix}-alt-lt",
                    "Займы и кредиты",
                    sheet=prefix,
                    evidence={"scenario": "alt", "period_basis": "period"},
                ),
                _bind(
                    "borrowings_st",
                    f"{prefix}-alt-st",
                    "Займы и кредиты",
                    sheet=prefix,
                    evidence={"scenario": "alt", "period_basis": "period"},
                ),
            ]
        )
    short_old = "0" if explicit_short else None
    facts = [
        _fact(f"{model}-lt", "2016Q4", "10", f"{model}!D34", model),
        _fact(f"{model}-st", "2016Q4", "5", f"{model}!D40", model),
        _fact(f"{cash}-lease", "2016Q4", "1", f"{cash}!I118", cash),
        _fact(
            f"{cash}-lease",
            "2015Q4",
            "0",
            f"{cash}!E118",
            cash,
            value_status="zero_explicit",
        ),
        _fact(f"{ledger}-lt", "2015Q4", "6000000", f"{ledger}!K92", ledger),
        _fact(f"{notes}-lt", "2015Q4", "6000000", f"{notes}!C580", notes),
        _fact(
            f"{ledger}-st",
            "2015Q4",
            short_old if not dash_short else None,
            f"{ledger}!K97",
            ledger,
            display="—" if dash_short else None,
            value_status="zero_explicit" if explicit_short else None,
        ),
        _fact(
            f"{notes}-st",
            "2015Q4",
            short_old if not dash_short else None,
            f"{notes}!C586",
            notes,
            value_status="zero_explicit" if explicit_short else None,
        ),
    ]
    if not blank_short and not dash_short and not explicit_short:
        facts = [
            item
            for item in facts
            if item["cell_id"] not in {f"{ledger}!K97", f"{notes}!C586"}
        ]
        facts.extend(
            [
                _fact(f"{ledger}-st", "2015Q4", "16472794", f"{ledger}!K97", ledger),
                _fact(f"{notes}-st", "2015Q4", "16472794", f"{notes}!C586", notes),
            ]
        )
    if later_alias:
        facts.extend(
            [
                _fact(f"{ledger}-lt", "2016Q4", later_alias, f"{ledger}!Z92", ledger),
                _fact(f"{ledger}-st", "2016Q4", later_alias, f"{ledger}!Z97", ledger),
            ]
        )
    if alt:
        facts.extend(
            [
                _fact(f"{prefix}-alt-lt", "2015Q4", "1", f"{prefix}!A1", prefix),
                _fact(f"{prefix}-alt-st", "2015Q4", "2", f"{prefix}!A2", prefix),
            ]
        )
    periods = [
        _period(model, "2016Q4", END_NEW, 2),
        _period(ledger, "2015Q4", END_OLD, 1),
        _period(ledger, "2016Q4", END_NEW, 2),
        _period(notes, "2015Q4", END_OLD, 1),
        _period(cash, "2015Q4", END_OLD, 1),
        _period(cash, "2016Q4", END_NEW, 2),
        _period(prefix, "2015Q4", END_OLD, 1),
    ]
    return bindings, facts, periods


def _row(result, period):
    return next(
        item
        for item in result["rows"]
        if item["period_id"] == period and item["axis_id"].endswith("ledger")
    )


def test_historical_date_uses_matching_rows_from_other_sheets():
    bindings, facts, periods = _book("ledger")
    primaries = [row["row_key"] for row in bindings if row["is_primary"]]
    result = _debt(bindings, facts, periods)
    old = _row(result, "2015Q4")
    new = next(
        item
        for item in result["rows"]
        if item["period_id"] == "2016Q4" and item["axis_id"] == "ledger-model"
    )

    assert old["status"] == "computed"
    assert old["value"] == Decimal(22472794)
    assert {item["role"] for item in old["components"]} == {
        "borrowings_lt",
        "borrowings_st",
        "lease_liability",
    }
    by_role = {item["role"]: item for item in old["components"]}
    assert by_role["borrowings_lt"]["value"] == "6000000"
    assert sorted(by_role["borrowings_lt"]["cells"]) == [
        "ledger-ledger!K92",
        "ledger-notes!C580",
    ]
    assert by_role["borrowings_st"]["value"] == "16472794"
    assert sorted(by_role["borrowings_st"]["cells"]) == [
        "ledger-ledger!K97",
        "ledger-notes!C586",
    ]
    assert by_role["lease_liability"]["value"] == "0"
    assert by_role["lease_liability"]["cells"] == ["ledger-cash!E118"]
    published, citations = _published(old, bindings, facts, periods)
    assert (
        published["cell_ids"]
        == citations
        == [
            "ledger-cash!E118",
            "ledger-ledger!K92",
            "ledger-ledger!K97",
            "ledger-notes!C580",
            "ledger-notes!C586",
        ]
    )
    assert new["value"] == Decimal(16)
    published_new, _citations = _published(new, bindings, facts, periods)
    assert published_new["cell_ids"] == [
        "ledger-cash!I118",
        "ledger-model!D34",
        "ledger-model!D40",
    ]
    assert [row["row_key"] for row in bindings if row["is_primary"]] == primaries


def test_primary_date_ignores_another_complete_set():
    bindings, facts, periods = _book("keep", later_alias="100")
    result = _debt(bindings, facts, periods)
    later = next(item for item in result["rows"] if item["axis_id"] == "keep-model")
    published, _citations = _published(later, bindings, facts, periods)
    assert later["value"] == Decimal(16)
    assert published["cell_ids"] == [
        "keep-cash!I118",
        "keep-model!D34",
        "keep-model!D40",
    ]


@pytest.mark.parametrize(
    "case",
    [
        "proved",
        "proved_same_scope",
        "old_export",
        "other_branch",
        "wrong_date",
        "unknown_perimeter",
        "currency_conflict",
        "scale_conflict",
        "different_cache",
    ],
)
def test_only_a_confirmed_source_bridges_an_unknown_disclosure_scale(case):
    bindings, facts, periods = _book("disclosure")
    for row in bindings:
        if row["sheet"] == "disclosure-ledger":
            row.update(currency="RUB", scale_factor="1000")
            if case in {"proved_same_scope", "unknown_perimeter"}:
                row["perimeter"] = "consolidated"
        if row["sheet"] == "disclosure-notes" and case == "proved_same_scope":
            row["perimeter"] = "consolidated"
        if row["sheet"] == "disclosure-notes" and case == "currency_conflict":
            row["currency"] = "USD"
        if row["sheet"] == "disclosure-notes" and case == "scale_conflict":
            row["scale_factor"] = "1000000"
    for fact in facts:
        if fact["period_id"] != "2015Q4":
            continue
        fact["value_dec"] = fact["normalized_value"]
        if fact["axis_id"] == "disclosure-ledger":
            fact["normalized_value"] = str(Decimal(fact["value_dec"]) * 1000)
        if fact["axis_id"] == "disclosure-notes" and case != "old_export":
            source = "K92" if fact["cell_id"].endswith("C580") else "K97"
            fact["value_source_cell"] = (
                "Alternate!B2"
                if case == "other_branch"
                else f"disclosure-ledger!{source}"
            )
            if case == "different_cache":
                fact.update(value_dec="1", normalized_value="1")
    if case == "wrong_date":
        next(period for period in periods if period["axis_id"] == "disclosure-notes")[
            "period_end"
        ] = END_NEW
        axis, date = "disclosure-model", "2016Q4"
    else:
        axis, date = "disclosure-ledger", "2015Q4"
    result = _debt(bindings, facts, periods)
    actual = next(
        row
        for row in result["rows"]
        if (row["axis_id"], row["period_id"]) == (axis, date)
    )
    if case in {"proved", "proved_same_scope"}:
        assert actual["value"] == Decimal(22472794000)
        published, citations = _published(actual, bindings, facts, periods)
        assert (
            published["cell_ids"]
            == citations
            == [
                "disclosure-cash!E118",
                "disclosure-ledger!K92",
                "disclosure-ledger!K97",
                "disclosure-notes!C580",
                "disclosure-notes!C586",
            ]
        )
    elif case == "wrong_date":
        assert actual["value"] == Decimal(16)
    else:
        assert actual["status"] == "not_computed"
        expected = (
            "unit_unknown" if case.endswith("_conflict") else "ambiguous_composition"
        )
        assert actual["reason"] == expected


def test_sheet_names_and_row_order_do_not_change_the_date():
    first = _debt(*_book("alpha"))
    bindings, facts, periods = _book("omega")
    second = _debt(
        list(reversed(bindings)), list(reversed(facts)), list(reversed(periods))
    )
    assert (
        _row(first, "2015Q4")["value"]
        == _row(second, "2015Q4")["value"]
        == Decimal(22472794)
    )
    assert {item["role"] for item in _row(second, "2015Q4")["components"]} == {
        "borrowings_lt",
        "borrowings_st",
        "lease_liability",
    }


def test_alt_scenario_does_not_enter_the_base_debt():
    bindings, facts, periods = _book("base", alt=True)
    result = _debt(bindings, facts, periods)
    old = _row(result, "2015Q4")
    published, _citations = _published(old, bindings, facts, periods)
    assert old["value"] == Decimal(22472794)
    assert "base!A1" not in published["cell_ids"]
    assert "base!A2" not in published["cell_ids"]


def test_component_parts_are_not_added_to_the_total_line():
    bindings = [
        _bind("borrowings_lt", "model-lt", "Займы", is_primary=True, sheet="Model"),
        _bind("borrowings_st", "model-st", "Займы", is_primary=True, sheet="Model"),
        _bind("lease_liability", "lease", "Аренда", is_primary=True, sheet="Cash"),
        _bind(
            "borrowings_lt",
            "line",
            "Займы и кредиты",
            sheet="Form",
            evidence={"role": "total", "scenario": "base", "period_basis": "period"},
        ),
        _bind(
            "borrowings_lt",
            "part-a",
            "Кредит А",
            sheet="Form",
            evidence={
                "role": "component",
                "scenario": "base",
                "period_basis": "period",
                "component_of": "line",
            },
        ),
        _bind(
            "borrowings_lt",
            "part-b",
            "Кредит Б",
            sheet="Form",
            evidence={
                "role": "component",
                "scenario": "base",
                "period_basis": "period",
                "component_of": "line",
            },
        ),
        _bind("borrowings_st", "short", "Краткосрочные", sheet="Form"),
        _bind("borrowings_total", "sum", "Итого заемные средства", sheet="Form"),
    ]
    facts = [
        _fact("lease", "2015Q4", "0", "Cash!E1", "cash", value_status="zero_explicit"),
        _fact("line", "2015Q4", "100", "Form!A1", "form"),
        _fact("part-a", "2015Q4", "60", "Form!A2", "form"),
        _fact("part-b", "2015Q4", "40", "Form!A3", "form"),
        _fact("short", "2015Q4", "5", "Form!A4", "form"),
        _fact("sum", "2015Q4", "999", "Form!A5", "form"),
    ]
    periods = [_period("form", "2015Q4", END_OLD), _period("cash", "2015Q4", END_OLD)]
    result = _debt(bindings, facts, periods)
    row = next(item for item in result["rows"] if item["axis_id"] == "form")
    published, citations = _published(row, bindings, facts, periods)
    assert row["value"] == Decimal(105)
    assert published["cell_ids"] == citations == ["Cash!E1", "Form!A1", "Form!A4"]
    assert "borrowings_total" not in {item["role"] for item in row["components"]}


def test_missing_value_is_not_zero_and_a_dash_is_not_a_borrowing():
    missing_bindings, missing_facts, periods = _book("gap", blank_short=True)
    missing = _debt(missing_bindings, missing_facts, periods)
    gap = _row(missing, "2015Q4")
    assert gap["value"] is None
    assert gap["status"] == "not_computed"
    assert gap["reason"] == "missing_component"
    assert "borrowings_st" in gap["missing_inputs"]

    dash_bindings, dash_facts, dash_periods = _book("dash", dash_short=True)
    dash = _row(_debt(dash_bindings, dash_facts, dash_periods), "2015Q4")
    assert dash["value"] is None
    assert dash["reason"] == "missing_component"

    zero_bindings, zero_facts, zero_periods = _book("zero", explicit_short=True)
    zero = _row(_debt(zero_bindings, zero_facts, zero_periods), "2015Q4")
    assert zero["status"] == "computed"
    assert zero["value"] == Decimal(6000000)


def test_two_equivalent_sets_are_refused_in_either_order():
    def build(left, right):
        bindings = [
            _bind("borrowings_lt", "model-lt", "Займы", is_primary=True, sheet="Model"),
            _bind("borrowings_st", "model-st", "Займы", is_primary=True, sheet="Model"),
            _bind(
                "lease_liability",
                "lease",
                "Аренда",
                is_primary=True,
                sheet="Cash",
                currency="RUB",
            ),
            _bind(
                "borrowings_lt",
                f"{left}-lt",
                "Займы",
                sheet=left,
                label_path_text=f"{left} › блок",
            ),
            _bind(
                "borrowings_st",
                f"{left}-st",
                "Займы",
                sheet=left,
                label_path_text=f"{left} › блок",
            ),
            _bind(
                "borrowings_lt",
                f"{right}-lt",
                "Займы",
                sheet=right,
                label_path_text=f"{right} › другой",
            ),
            _bind(
                "borrowings_st",
                f"{right}-st",
                "Займы",
                sheet=right,
                label_path_text=f"{right} › другой",
            ),
        ]
        facts = [
            _fact(
                "lease", "2015Q4", "0", "Cash!E1", "cash", value_status="zero_explicit"
            ),
            _fact(f"{left}-lt", "2015Q4", "100", f"{left}!A1", left),
            _fact(f"{left}-st", "2015Q4", "40", f"{left}!A2", left),
            _fact(f"{right}-lt", "2015Q4", "70", f"{right}!B1", right),
            _fact(f"{right}-st", "2015Q4", "30", f"{right}!B2", right),
        ]
        periods = [
            _period(left, "2015Q4", END_OLD),
            _period(right, "2015Q4", END_OLD),
            _period("cash", "2015Q4", END_OLD),
        ]
        return bindings, facts, periods

    for names in (("east", "west"), ("west", "east"), ("north", "south")):
        bindings, facts, periods = build(*names)
        result = _debt(
            list(reversed(bindings)), list(reversed(facts)), list(reversed(periods))
        )
        row = next(item for item in result["rows"] if item["axis_id"] == names[0])
        assert row["value"] is None
        assert row["status"] == "not_computed"
        assert row["reason"] == "ambiguous_composition"
        assert "равноцен" in row["message"]


def test_other_currency_does_not_join_a_confirmed_calculation():
    bindings = [
        _bind("borrowings_lt", "model-lt", "Займы", is_primary=True, sheet="Model"),
        _bind("borrowings_st", "model-st", "Займы", is_primary=True, sheet="Model"),
        _bind(
            "lease_liability",
            "lease",
            "Аренда",
            is_primary=True,
            sheet="Cash",
            currency="RUB",
        ),
        _bind("borrowings_lt", "rub-lt", "Займы", sheet="Rub", currency="RUB"),
        _bind("borrowings_st", "rub-st", "Займы", sheet="Rub", currency="RUB"),
        _bind("borrowings_lt", "usd-lt", "Займы", sheet="Usd", currency="USD"),
        _bind("borrowings_st", "usd-st", "Займы", sheet="Usd", currency="USD"),
    ]
    facts = [
        _fact("lease", "2015Q4", "0", "Cash!E1", "cash", value_status="zero_explicit"),
        _fact("rub-lt", "2015Q4", "100", "Rub!A1", "rub"),
        _fact("rub-st", "2015Q4", "40", "Rub!A2", "rub"),
        _fact("usd-lt", "2015Q4", "1", "Usd!A1", "usd"),
        _fact("usd-st", "2015Q4", "2", "Usd!A2", "usd"),
    ]
    periods = [
        _period("rub", "2015Q4", END_OLD),
        _period("cash", "2015Q4", END_OLD),
        _period("usd", "2015Q4", END_OLD),
    ]
    result = _debt(bindings, facts, periods)
    row = next(item for item in result["rows"] if item["axis_id"] == "rub")
    published, _citations = _published(row, bindings, facts, periods)
    assert row["value"] == Decimal(140)
    assert published["cell_ids"] == ["Cash!E1", "Rub!A1", "Rub!A2"]


def test_only_a_foreign_currency_is_refused():
    bindings = [
        _bind(
            "borrowings_lt",
            "model-lt",
            "Займы",
            is_primary=True,
            sheet="Model",
            currency="RUB",
        ),
        _bind(
            "borrowings_st",
            "model-st",
            "Займы",
            is_primary=True,
            sheet="Model",
            currency="RUB",
        ),
        _bind(
            "lease_liability",
            "lease",
            "Аренда",
            is_primary=True,
            sheet="Cash",
            currency="RUB",
        ),
        _bind("borrowings_lt", "usd-lt", "Займы", sheet="Usd", currency="USD"),
        _bind("borrowings_st", "usd-st", "Займы", sheet="Usd", currency="USD"),
    ]
    facts = [
        _fact("lease", "2015Q4", "0", "Cash!E1", "cash", value_status="zero_explicit"),
        _fact("usd-lt", "2015Q4", "1", "Usd!A1", "usd"),
        _fact("usd-st", "2015Q4", "2", "Usd!A2", "usd"),
    ]
    periods = [_period("usd", "2015Q4", END_OLD), _period("cash", "2015Q4", END_OLD)]
    result = _debt(bindings, facts, periods)
    row = result["rows"][0]
    assert row["value"] is None
    assert row["reason"] == "unit_unknown"


@pytest.mark.parametrize("source", ["confirmed", "profile"])
def test_confirmed_primary_is_not_replaced_when_the_date_is_empty(source):
    bindings, facts, periods = _book("pin")
    for row in bindings:
        if row["is_primary"] and row["effective_concept"].startswith("borrowings"):
            row["source"] = source
    result = _debt(bindings, facts, periods)
    old = _row(result, "2015Q4")
    assert old["value"] is None
    assert old["reason"] == "missing_component"
    assert all(
        row["is_primary"] for row in bindings if row["row_key"].startswith("pin-model")
    )


@pytest.mark.parametrize(
    ("disclosures", "amount"),
    [
        ((("Обязательства по аренде", "10"), ("Обязательства по аренде", "10")), 10),
        (
            (
                ("Долгосрочные обязательства по аренде", "7"),
                ("Краткосрочные обязательства по аренде", "3"),
            ),
            10,
        ),
        (
            (
                ("Долгосрочные обязательства по аренде", "5"),
                ("Краткосрочные обязательства по аренде", "5"),
            ),
            10,
        ),
        (
            (
                ("Long-term lease liabilities", "5"),
                ("Short-term lease liabilities", "5"),
            ),
            10,
        ),
    ],
)
def test_historical_lease_counts_one_disclosure_or_distinct_maturities(
    disclosures, amount
):
    bindings, facts, periods = _book("lease")
    facts = [row for row in facts if row["cell_id"] != "lease-cash!E118"]
    leases = []
    for source, (label, value) in zip(
        ("lease-ledger", "lease-notes"), disclosures, strict=True
    ):
        row_key = f"{source}-lease"
        cell = f"{source}!E118"
        bindings.append(
            _bind("lease_liability", row_key, label, sheet=source, currency="RUB")
        )
        facts.append(_fact(row_key, "2015Q4", value, cell, source))
        leases.append(cell)

    old = _row(_debt(bindings, facts, periods), "2015Q4")
    assert old["value"] == Decimal(22472794 + amount)
    lease = next(
        item for item in old["components"] if item["role"] == "lease_liability"
    )
    assert lease["value"] == str(amount)
    assert sorted(lease["cells"]) == leases
    published, citations = _published(old, bindings, facts, periods)
    assert set(leases) <= set(published["cell_ids"]) == set(citations)


@pytest.mark.parametrize("field", ["perimeter", "company"])
def test_historical_debt_does_not_mix_explicit_reporting_scopes(field):
    bindings, facts, periods = _book("scope")
    bindings = [
        row
        for row in bindings
        if row["row_key"] not in {"scope-ledger-st", "scope-notes-lt"}
    ]
    for row in bindings:
        if row["row_key"] == "scope-ledger-lt":
            row["evidence"][field] = "group"
        if row["row_key"] == "scope-notes-st":
            row["evidence"][field] = "standalone"

    old = _row(_debt(bindings, facts, periods), "2015Q4")
    assert old["value"] is None
    assert old["reason"] == "ambiguous_composition"


def test_one_complete_historical_reporting_scope_wins_over_a_partial_one():
    bindings, facts, periods = _book("scope")
    bindings = [row for row in bindings if row["row_key"] != "scope-notes-st"]
    for row in bindings:
        if row["sheet"] in {"scope-ledger", "scope-notes"}:
            row["evidence"]["perimeter"] = (
                "group" if row["sheet"] == "scope-ledger" else "standalone"
            )
    for fact in facts:
        if fact["row_key"] == "scope-notes-lt":
            fact["normalized_value"] = "100"

    old = _row(_debt(bindings, facts, periods), "2015Q4")
    assert old["value"] == Decimal(22472794)
    published, citations = _published(old, bindings, facts, periods)
    assert (
        published["cell_ids"]
        == citations
        == ["scope-cash!E118", "scope-ledger!K92", "scope-ledger!K97"]
    )


@pytest.mark.parametrize("include", [False, True])
def test_gaap_excluded_historical_operating_lease_does_not_choose_currency(include):
    bindings, facts, periods = _book("gaap")
    for row in bindings:
        row["currency"] = "USD"
        if row["effective_concept"] == "lease_liability":
            row.update(
                effective_concept="finance_lease_liability",
                concept="finance_lease_liability",
            )
    bindings.append(
        _bind(
            "operating_lease_liability",
            "op",
            "Operating lease liability",
            sheet="gaap-ledger",
            is_primary=True,
            currency="EUR",
        )
    )
    facts.append(_fact("op", "2015Q4", "10", "gaap-ledger!K99", "gaap-ledger"))
    profile = {"debt_standard": "gaap", "include_operating_lease_liability": include}

    old = _row(_debt(bindings, facts, periods, profile=profile), "2015Q4")
    if include:
        assert old["value"] is None
        assert old["reason"] == "unit_unknown"
    else:
        assert old["value"] == Decimal(22472794)
        operating = next(
            item
            for item in old["components"]
            if item["role"] == "operating_lease_liability"
        )
        assert (operating["included"], operating["value"], operating["cells"]) == (
            False,
            "10",
            ["gaap-ledger!K99"],
        )


@pytest.mark.parametrize(
    ("currency", "unit", "evidence"),
    [
        ("RUB", "money", {"perimeter": "standalone"}),
        ("USD", "money", {}),
        ("RUB", "rate", {}),
    ],
)
def test_optional_total_does_not_override_complete_split_debt(currency, unit, evidence):
    bindings, facts, periods = _book("scope")
    for row in bindings:
        if row["effective_concept"].startswith("borrowings") and not row["is_primary"]:
            row["evidence"]["perimeter"] = "group"
            row["currency"] = "RUB"
    bindings.append(
        _bind(
            "borrowings_total",
            "standalone-total",
            "Заемные средства",
            sheet="scope-notes",
            is_primary=True,
            currency=currency,
            unit=unit,
            evidence=evidence,
        )
    )
    facts.append(
        _fact("standalone-total", "2015Q4", "100", "scope-notes!A1", "scope-notes")
    )
    old = _row(_debt(bindings, facts, periods), "2015Q4")
    assert old["value"] == Decimal(22472794)
    published, citations = _published(old, bindings, facts, periods)
    assert published["cell_ids"] == citations
    assert "scope-notes!A1" not in citations


def test_total_remains_fallback_when_no_split_value_exists():
    bindings, facts, periods = _book("fallback", blank_short=True)
    facts = [
        row
        for row in facts
        if row["row_key"] not in {"fallback-ledger-lt", "fallback-notes-lt"}
    ]
    bindings.append(
        _bind(
            "borrowings_total",
            "sum",
            "Заемные средства",
            sheet="fallback-ledger",
            is_primary=True,
            currency="RUB",
            evidence={"perimeter": "group"},
        )
    )
    facts.append(_fact("sum", "2015Q4", "100", "fallback-ledger!A1", "fallback-ledger"))

    old = _row(_debt(bindings, facts, periods), "2015Q4")
    assert old["value"] == Decimal(100)
    assert {item["role"] for item in old["components"]} == {
        "borrowings_total",
        "lease_liability",
    }


@pytest.mark.parametrize(
    ("total", "short", "expected"),
    [("11", "3", None), ("10", "3", 10), ("11", None, 11)],
)
def test_historical_lease_total_must_agree_with_complete_maturity_breakdown(
    total, short, expected
):
    bindings, facts, periods = _book("lease")
    facts = [row for row in facts if row["cell_id"] != "lease-cash!E118"]
    for key, label, value in (
        ("total", "Обязательства по аренде", total),
        ("long", "Долгосрочные обязательства по аренде", "7"),
        ("short", "Краткосрочные обязательства по аренде", short),
    ):
        if value is None:
            continue
        bindings.append(
            _bind(
                "lease_liability",
                key,
                label,
                sheet="lease-ledger",
                currency="RUB",
                evidence={"perimeter": "group"},
            )
        )
        facts.append(_fact(key, "2015Q4", value, f"lease-ledger!{key}", "lease-ledger"))

    old = _row(_debt(bindings, facts, periods), "2015Q4")
    if expected is None:
        assert old["value"] is None
        assert old["reason"] == "ambiguous_composition"
    else:
        assert old["value"] == Decimal(22472794 + expected)
        lease = next(
            item for item in old["components"] if item["role"] == "lease_liability"
        )
        assert lease["value"] == str(expected)


@pytest.mark.parametrize(
    ("group_heading", "separate_heading"),
    [
        ("Консолидированная финансовая отчётность", "Отдельная финансовая отчётность"),
        ("Consolidated financial statements", "Standalone financial statements"),
        ("Consolidated financial statements", "Non-consolidated financial statements"),
        (
            "Consolidated financial statements",
            "Non‑consolidated financial statements (audited)",
        ),
        (
            "Consolidated financial statements",
            "Non – consolidated financial statements",
        ),
        ("Consolidated financial statements", "Unconsolidated financial statements"),
        (
            "Consolidated interim financial statements",
            "Standalone financial statements",
        ),
        (
            "Condensed Consolidated Interim Financial Statements",
            "Standalone financial statements",
        ),
        (
            "Consolidated condensed interim financial statements",
            "Non-consolidated interim financial statements",
        ),
        (
            "Consolidated financial statements",
            "Standalone condensed interim financial statements",
        ),
        ("Consolidated financial statements", "Separate financial statements"),
        (
            "Консолидированная финансовая отчётность",
            "Отдельная бухгалтерская (финансовая) отчётность",
        ),
        (
            "Консолидированная финансовая отчётность",
            "Неконсолидированная финансовая отчётность",
        ),
        (
            "Консолидированная промежуточная финансовая отчётность",
            "Отдельная финансовая отчётность",
        ),
        (
            "Сокращённая консолидированная промежуточная финансовая отчётность",
            "Отдельная сокращённая финансовая отчётность",
        ),
    ],
)
def test_known_perimeter_headings_are_not_treated_as_unnamed_scope(
    group_heading, separate_heading
):
    bindings, facts, periods = _book("scope")
    bindings = [
        row
        for row in bindings
        if row["row_key"] not in {"scope-ledger-st", "scope-notes-lt"}
    ]
    for row in bindings:
        if row["row_key"] == "scope-ledger-lt":
            row["label_path_text"] = f"{group_heading} › Займы и кредиты"
        if row["row_key"] == "scope-notes-st":
            row["label_path_text"] = f"{separate_heading} › Займы и кредиты"

    old = _row(_debt(bindings, facts, periods), "2015Q4")
    assert old["value"] is None
    assert old["reason"] == "ambiguous_composition"


@pytest.mark.parametrize(
    ("source", "short", "expected"),
    [
        ("inferred", "3", 10),
        ("inferred", None, None),
        ("confirmed", "3", 7),
    ],
)
def test_primary_lease_maturity_is_not_the_whole_debt_without_a_manual_choice(
    source, short, expected
):
    bindings, facts, periods = _book("lease")
    primary = next(row for row in bindings if row["row_key"] == "lease-cash-lease")
    primary.update(label="Долгосрочные обязательства по аренде", source=source)
    for row in facts:
        if row["cell_id"] == "lease-cash!E118":
            row.update(normalized_value="7", value_status="cached")
    if short is not None:
        bindings.append(
            _bind(
                "lease_liability",
                "short",
                "Краткосрочные обязательства по аренде",
                sheet="lease-ledger",
                currency="RUB",
            )
        )
        facts.append(
            _fact("short", "2015Q4", short, "lease-ledger!E118", "lease-ledger")
        )

    old = _row(_debt(bindings, facts, periods), "2015Q4")
    if expected is None:
        assert old["value"] is None
        assert old["reason"] == "ambiguous_composition"
    else:
        assert old["value"] == Decimal(22472794 + expected)
        lease = next(
            item for item in old["components"] if item["role"] == "lease_liability"
        )
        assert set(lease["cells"]) == (
            {"lease-cash!E118", "lease-ledger!E118"}
            if source == "inferred"
            else {"lease-cash!E118"}
        )


def test_arbitrary_row_labels_do_not_create_reporting_perimeters():
    bindings, facts, periods = _book("scope")
    for row in bindings:
        if row["row_key"] == "scope-ledger-lt":
            row["label_path_text"] = "Loans › Non-consolidated collateral"
        if row["row_key"] == "scope-ledger-st":
            row["label_path_text"] = "Loans › Consolidated financing facility"

    old = _row(_debt(bindings, facts, periods), "2015Q4")
    assert old["value"] == Decimal(22472794)
    published, citations = _published(old, bindings, facts, periods)
    assert published["cell_ids"] == citations
    assert {"scope-ledger!K92", "scope-ledger!K97"} <= set(citations)


@pytest.mark.parametrize(
    ("group_heading", "separate_heading"),
    [
        (
            "Consolidated unaudited financial statements",
            "Standalone financial statements",
        ),
        (
            "Консолидированная неаудированная финансовая отчётность",
            "Отдельная финансовая отчётность",
        ),
        (
            "Консолидированная аудированная финансовая отчётность",
            "Отдельная финансовая отчётность",
        ),
        (
            "Консолидированная (неаудированная) финансовая отчётность",
            "Отдельная финансовая отчётность",
        ),
        (
            "Консолидированная промежуточная (аудированная) финансовая отчётность",
            "Отдельная финансовая отчётность",
        ),
        (
            "Консолидированный бухгалтерский баланс",
            "Не-консолидированная неаудированная отчётность",
        ),
        (
            "Consolidated financial statements",
            "Не-консолидированная финансовая отчётность",
        ),
        (
            "Consolidated condensed unaudited interim financial statements",
            "Separate accounts",
        ),
        (
            "Consolidated financial statements",
            "Не ‑ консолидированная финансовая отчётность",
        ),
    ],
)
def test_review_report_headings_keep_incomplete_perimeters_apart(
    group_heading, separate_heading
):
    bindings, facts, periods = _book("review")
    bindings = [
        row
        for row in bindings
        if row["row_key"] not in {"review-ledger-st", "review-notes-lt"}
    ]
    for row in bindings:
        if row["row_key"] == "review-ledger-lt":
            row["label_path_text"] = f"{group_heading} › Займы и кредиты"
        if row["row_key"] == "review-notes-st":
            row["label_path_text"] = f"{separate_heading} › Займы и кредиты"

    result = _row(_debt(bindings, facts, periods), "2015Q4")
    assert result["value"] is None
    assert result["reason"] == "ambiguous_composition"


@pytest.mark.parametrize(
    "caption",
    [
        "консолидированный баланс",
        "Consolidated accounts",
        "Consolidated accounts › Borrowings",
    ],
)
@pytest.mark.parametrize("structured", [False, True])
def test_review_row_caption_does_not_override_the_report_header(caption, structured):
    bindings, facts, periods = _book("review")
    bindings = [
        row
        for row in bindings
        if row["row_key"] not in {"review-notes-st", "review-notes-lt"}
    ]
    for row in bindings:
        if row["row_key"] == "review-ledger-lt":
            row.update(
                label=caption,
                label_path_text=f"Отдельная финансовая отчётность › {caption}",
            )
        if row["row_key"] == "review-ledger-st":
            row["label_path_text"] = "Отдельная финансовая отчётность › Займы и кредиты"
        if structured and row["row_key"] in {"review-ledger-lt", "review-ledger-st"}:
            row["label_path_json"] = '["Standalone financial statements"]'

    result = _row(_debt(bindings, facts, periods), "2015Q4")
    assert result["value"] == Decimal(22472794)
    assert result["status"] == "computed"


@pytest.mark.parametrize(
    ("amount", "currency", "perimeter", "source", "expected"),
    [
        ("11", "RUB", "group", "inferred", None),
        ("10", "RUB", "group", "inferred", 10),
        ("11", "USD", "group", "inferred", 11),
        ("11", "RUB", "standalone", "inferred", 11),
        ("11", "RUB", "group", "confirmed", 11),
    ],
)
@pytest.mark.parametrize("projected", [False, True])
def test_review_planned_total_lease_checks_only_comparable_breakdowns(
    amount,
    currency,
    perimeter,
    source,
    expected,
    projected,
):
    bindings, facts, periods = _book("review")
    primary = next(row for row in bindings if row["row_key"] == "review-cash-lease")
    primary.update(
        label="Обязательства по аренде", source=source, evidence={"perimeter": "group"}
    )
    for fact in facts:
        if fact["cell_id"] == "review-cash!E118":
            fact.update(normalized_value=amount, value_status="cached")
    for key, label, value in (
        ("long", "Долгосрочные обязательства по аренде", "7"),
        ("short", "Краткосрочные обязательства по аренде", "3"),
    ):
        bindings.append(
            _bind(
                "lease_liability",
                key,
                label,
                sheet="review-ledger",
                currency=currency,
                evidence={"perimeter": perimeter},
            )
        )
        facts.append(
            _fact(key, "2015Q4", value, f"review-ledger!{key}", "review-ledger")
        )
    if projected:
        for row in (primary, *bindings[-2:]):
            row["debt_row_metadata"] = {
                "currency": row.pop("currency"),
                "unit": row.pop("unit"),
                "scale_factor": 1,
                "sheet": row["sheet"],
            }

    result = _row(_debt(bindings, facts, periods), "2015Q4")
    if expected is None:
        assert result["value"] is None
        assert result["reason"] == "ambiguous_composition"
    else:
        assert result["value"] == Decimal(22472794 + expected)
        lease = next(
            item for item in result["components"] if item["role"] == "lease_liability"
        )
        assert lease["cells"] == ["review-cash!E118"]


@pytest.mark.parametrize(
    ("source", "alt_value", "alt_currency", "alt_perimeter", "expected"),
    [
        ("inferred", "11", "RUB", "group", 11),
        ("inferred", "0", "RUB", "group", 0),
        ("inferred", None, "RUB", "group", None),
        ("inferred", "11", "USD", "group", None),
        ("inferred", "11", "RUB", "standalone", None),
        ("confirmed", "11", "RUB", "group", None),
        ("profile", "11", "RUB", "group", None),
    ],
)
def test_review_only_a_real_comparable_value_can_replace_a_planned_lease_dash(
    source,
    alt_value,
    alt_currency,
    alt_perimeter,
    expected,
):
    bindings, facts, periods = _book("review")
    for row in bindings:
        row["unit"] = "руб."
    primary = next(row for row in bindings if row["row_key"] == "review-cash-lease")
    primary.update(
        label="Обязательства по аренде", source=source, evidence={"perimeter": "group"}
    )
    for fact in facts:
        if fact["cell_id"] == "review-cash!E118":
            fact.update(normalized_value=None, display="—", value_status="empty")
    bindings.append(
        _bind(
            "lease_liability",
            "disclosure",
            "Обязательства по аренде",
            sheet="review-ledger",
            unit="руб.",
            currency=alt_currency,
            evidence={"perimeter": alt_perimeter},
        )
    )
    facts.append(
        _fact("disclosure", "2015Q4", alt_value, "review-ledger!K118", "review-ledger")
    )

    result = _row(_debt(bindings, facts, periods), "2015Q4")
    if expected is None:
        assert result["value"] is None
        assert result["reason"] == "missing_component"
    else:
        assert result["value"] == Decimal(22472794 + expected)
        lease = next(
            item for item in result["components"] if item["role"] == "lease_liability"
        )
        assert lease["cells"] == ["review-ledger!K118"]


@pytest.mark.parametrize(
    ("scope", "currency", "unit"),
    [
        ("", "", "money"),
        ("", "RUB", "руб."),
        ("consolidated", "", "руб."),
        ("consolidated", "RUB", "money"),
    ],
)
def test_review_cross_sheet_lease_dash_requires_positive_comparability(
    scope, currency, unit
):
    bindings, facts, periods = _book("review")
    for row in bindings:
        row["unit"] = unit
    primary = next(row for row in bindings if row["row_key"] == "review-cash-lease")
    primary.update(
        label="Обязательства по аренде",
        currency=currency,
        evidence={"perimeter": scope},
    )
    for fact in facts:
        if fact["cell_id"] == "review-cash!E118":
            fact.update(normalized_value=None, display="—", value_status="empty")
    bindings.append(
        _bind(
            "lease_liability",
            "disclosure",
            "Обязательства по аренде",
            sheet="review-ledger",
            unit=unit,
            currency=currency,
            evidence={"perimeter": scope},
        )
    )
    facts.append(
        _fact("disclosure", "2015Q4", "8", "review-ledger!K118", "review-ledger")
    )

    result = _row(_debt(bindings, facts, periods), "2015Q4")
    assert result["value"] is None
    assert result["reason"] == "missing_component"


def test_review_same_sheet_lease_dash_keeps_local_numeric_disclosure():
    bindings, facts, periods = _book("review")
    primary = next(row for row in bindings if row["row_key"] == "review-cash-lease")
    primary.update(currency="")
    for fact in facts:
        if fact["cell_id"] == "review-cash!E118":
            fact.update(normalized_value=None, display="—", value_status="empty")
    bindings.append(
        _bind(
            "lease_liability",
            "disclosure",
            "Обязательства по аренде",
            sheet="review-cash",
        )
    )
    facts.append(_fact("disclosure", "2015Q4", "8", "review-cash!E119", "review-cash"))

    result = _row(_debt(bindings, facts, periods), "2015Q4")
    assert result["value"] == Decimal(22472802)
    _, citations = _published(result, bindings, facts, periods)
    assert "review-cash!E119" in citations
    assert "review-cash!E118" not in citations


async def test_review_ratios_get_authoritative_reporting_path_from_dim_row():
    bindings, facts, periods = _book("review")
    bindings = [
        row
        for row in bindings
        if row["row_key"] not in {"review-notes-st", "review-notes-lt"}
    ]
    dimensional = []
    for row in bindings:
        sheet, label = row.pop("sheet"), row.pop("label")
        if row["row_key"] in {"review-ledger-st", "review-ledger-lt"}:
            headline = "Standalone financial statements"
            if row["row_key"] == "review-ledger-lt":
                label = "Consolidated accounts › Borrowings"
            row["label_path_text"] = f"{headline} › {label}"
        else:
            headline = None
        dimensional.append(
            {
                "row_key": row["row_key"],
                "sheet": sheet,
                "label": label,
                "label_path_json": '["Standalone financial statements"]'
                if headline
                else "[]",
            }
        )
        row.pop("unit", None)
        row.pop("currency", None)

    class EmptyGuard:
        async def read_all(self, _job_id):
            return []

    class Service:
        model_types = load_model_types()
        catalog = load_catalog()
        financial_catalog = None
        guard = EmptyGuard()

        async def dataset_rows(self, _job, _head, dataset):
            return {
                "bindings": bindings,
                "fact_observation": facts,
                "dim_period": periods,
                "dim_row": dimensional,
                "period_semantics": [],
                "graph_links": [],
            }[dataset]

        async def resolve_model_type(self, _job, _head):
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
    service = Service()
    got = await Analyses(service, service).compute_metrics(
        "job",
        Target(head=head, build="build", manifest={}, fresh=True),
        ["total_debt"],
    )
    result = _row(got, "2015Q4")
    assert result["value"] == Decimal(22472794)
    assert result["status"] == "computed"
    assert all("debt_row_metadata" not in row for row in got["bindings"])


def test_review_projected_foreign_lease_cannot_be_added_to_local_borrowings():
    bindings, facts, periods = _book("review")
    primary = next(row for row in bindings if row["row_key"] == "review-cash-lease")
    primary["evidence"] = {"perimeter": "group"}
    for fact in facts:
        if fact["cell_id"] == "review-cash!E118":
            fact.update(normalized_value=None, display="—", value_status="empty")
    disclosure = _bind(
        "lease_liability",
        "disclosure",
        "Обязательства по аренде",
        sheet="review-ledger",
        evidence={"perimeter": "group"},
    )
    bindings.append(disclosure)
    facts.append(
        _fact("disclosure", "2015Q4", "8", "review-ledger!K118", "review-ledger")
    )
    for row in bindings:
        row.pop("currency", None)
        row["debt_row_metadata"] = {
            "currency": "USD" if row in (primary, disclosure) else "RUB",
            "unit": "money",
            "scale_factor": 1,
            "sheet": row["sheet"],
        }

    result = _row(_debt(bindings, facts, periods), "2015Q4")
    assert result["value"] is None
    assert result["reason"] == "unit_unknown"


@pytest.mark.parametrize("location", ["binding", "projection"])
@pytest.mark.parametrize("concept", ["borrowings_lt", "lease_liability"])
@pytest.mark.parametrize("alternative", [False, True])
def test_debt_never_uses_a_percent_as_money(location, concept, alternative):
    bindings, facts, periods = _book("finance")
    pct = _bind(concept, "pct", "Debt as % of assets", sheet="Ratio")
    pct.update(
        {"unit": "%"}
        if location == "binding"
        else {"debt_row_metadata": {"unit": "percent"}}
    )
    if concept == "lease_liability":
        primary = next(row for row in bindings if row["effective_concept"] == concept)
        primary.update(pct, is_primary=True)
        facts = [fact for fact in facts if not fact["row_key"].endswith("-lease")]
        if alternative:
            bindings.append(_bind(concept, "cash", "Lease liability", sheet="Facts"))
            facts.append(_fact("cash", "2015Q4", "0", "Facts!Z99", "finance-ledger"))
    else:
        bindings = [
            row
            for row in bindings
            if row["effective_concept"] != concept
            or row["is_primary"]
            or (alternative and row["row_key"].endswith("notes-lt"))
        ]
        bindings.append(pct)
    facts.insert(0, _fact("pct", "2015Q4", "6", "Ratio!Z99", "finance-ledger"))
    row = _row(_debt(list(reversed(bindings)), facts, periods), "2015Q4")
    if not alternative:
        assert (row["value"], row["reason"]) == (None, "unit_unknown")
    else:
        assert row["value"] == Decimal(22472794)
        published, citations = _published(row, bindings, facts, periods)
        assert "Ratio!Z99" not in published["cell_ids"]
        assert (
            "Facts!Z99" if concept == "lease_liability" else "finance-notes!C580"
        ) in citations


@pytest.mark.parametrize("normalized", [False, True])
def test_historical_disclosures_compare_in_one_currency_base_without_double_scaling(
    normalized,
):
    bindings, facts, periods = _book("alternative")
    metadata = {
        "alternative-ledger-lt": {"unit": "thousand_rub", "scale_factor": 1000},
        "alternative-notes-lt": {"unit": "RUB"},
        "alternative-cash-lease": {"unit": "RUB"},
    }
    for row in bindings:
        row["debt_row_metadata"] = metadata.get(row["row_key"], {"unit": "RUB"})
        if row["row_key"] == "alternative-ledger-lt":
            row["unit"] = "тыс. руб."
    for fact in facts:
        if fact["cell_id"] == "alternative-ledger!K92":
            fact.update(
                value_dec="6000", normalized_value="6000000" if normalized else "6000"
            )
    row = _row(
        _debt(list(reversed(bindings)), list(reversed(facts)), periods), "2015Q4"
    )
    assert row["value"] == Decimal(22472794)
    assert set(_published(row, bindings, facts, periods)[1]) >= {
        "alternative-notes!C580",
        "alternative-ledger!K92",
    }


@pytest.mark.parametrize(
    "projection",
    [
        {"unit": "USD"},
        {"unit": "percent"},
        {"currency": "USD"},
        {"unit": "thousand_rub"},
        {"unit": "RUB", "unit_per": "year"},
    ],
)
def test_conflicting_binding_and_row_evidence_cannot_enter_debt(projection):
    bindings, facts, periods = _book("conflict")
    preferred = next(row for row in bindings if row["row_key"] == "conflict-ledger-lt")
    preferred.update(unit="RUB", debt_row_metadata=projection)
    row = _row(_debt(bindings, facts, periods), "2015Q4")
    assert row["status"] == "computed"
    cells = next(
        part["cells"] for part in row["components"] if part["role"] == "borrowings_lt"
    )
    assert cells == ["conflict-notes!C580"]


def test_explicit_zero_with_a_scale_does_not_change_unscaled_borrowings():
    bindings, facts, periods = _book("statement")
    lease = next(
        row for row in bindings if row["effective_concept"] == "lease_liability"
    )
    lease["debt_row_metadata"] = {
        "unit": "money",
        "currency": "RUB",
        "scale_factor": 1000,
    }
    for fact in facts:
        if fact["cell_id"] == "statement-cash!E118":
            fact.update(
                value_dec=Decimal("0.000000"),
                normalized_value=Decimal("0.000000"),
                scale_factor=1000,
            )
    row = _row(_debt(bindings, facts, periods), "2015Q4")
    assert row["value"] == Decimal(22472794)
    assert "statement-cash!E118" in _published(row, bindings, facts, periods)[1]


def _copied_debt(other_currency="USD", *, binding_source="confirmed", only_date=None):
    bindings = [
        _bind(
            "borrowings_lt",
            "alias",
            "Раскрытие займов",
            source=binding_source,
            is_primary=True,
        ),
        _bind(
            "borrowings_lt",
            "source",
            "Loans and borrowings",
            currency="RUB",
            scale_factor="1000",
        ),
        _bind(
            "borrowings_st",
            "short",
            "Current borrowings",
            unit=other_currency,
            is_primary=True,
        ),
        _bind(
            "lease_liability",
            "lease",
            "Lease liabilities",
            unit=other_currency,
            is_primary=True,
        ),
    ]
    facts = [
        _fact(
            "alias",
            "2015Q4",
            "2",
            "Notes!C5",
            "notes",
            value_dec="2",
            value_source_cell="Report!F8",
        ),
        _fact("source", "FY2015", "2000", "Report!F8", "report", value_dec="2"),
        _fact("short", "2015Q4", "3", "Notes!C6", "notes"),
        _fact("lease", "2015Q4", "1", "Notes!C7", "notes"),
    ]
    periods = [
        _period("notes", "2015Q4", END_OLD),
        _period("report", "FY2015", only_date or END_OLD),
    ]
    return bindings, facts, periods


@pytest.mark.parametrize("binding_source", ["confirmed", "inferred"])
@pytest.mark.parametrize("planned", [True, False])
def test_copied_currency_is_checked_against_other_debt_components(
    binding_source, planned
):
    bindings, facts, periods = _copied_debt(binding_source=binding_source)
    result = _debt(bindings, facts, periods, planned=planned)
    assert [(row["status"], row["reason"], row["value"]) for row in result["rows"]] == [
        ("not_computed", "unit_unknown", None),
        ("not_computed", "unit_unknown", None),
    ]


@pytest.mark.parametrize("binding_source", ["confirmed", "inferred"])
@pytest.mark.parametrize("alias_scaled", [False, True])
def test_same_currency_copy_normalizes_once_and_keeps_citations(
    binding_source, alias_scaled
):
    bindings, facts, periods = _copied_debt("RUB", binding_source=binding_source)
    if alias_scaled:
        facts[0]["normalized_value"] = "2000"
        facts[0]["scale_factor"] = "1000"
    row = _debt(bindings, facts, periods)["rows"][0]
    assert (row["status"], row["value"]) == ("computed", Decimal(2004))
    published, citations = _published(row, bindings, facts, periods)
    assert published["cell_ids"] == citations == ["Notes!C5", "Notes!C6", "Notes!C7"]
    assert "currency" not in bindings[0]
    assert "currency" not in facts[0]


@pytest.mark.parametrize(
    "case",
    [
        "row_currency",
        "fact_currency",
        "source_fact_currency",
        "row_scale",
        "fact_scale",
        "source_fact_scale",
        "local_scale_only",
    ],
)
def test_copied_debt_metadata_conflicts_are_not_guessed(case):
    bindings, facts, periods = _copied_debt(
        "USD" if case == "local_scale_only" else "RUB"
    )
    if case == "row_currency":
        bindings[0]["currency"] = "USD"
    elif case == "fact_currency":
        facts[0]["currency"] = "USD"
    elif case == "source_fact_currency":
        facts[1]["currency"] = "USD"
    elif case == "row_scale":
        bindings[0]["scale_factor"] = "1000000"
    elif case == "fact_scale":
        facts[0]["scale_factor"] = "1000000"
    elif case == "source_fact_scale":
        facts[1]["scale_factor"] = "1000000"
    else:
        bindings[0]["scale_factor"] = "1000"
    row = _debt(bindings, facts, periods)["rows"][0]
    assert (row["status"], row["reason"], row["value"]) == (
        "not_computed",
        "unit_unknown",
        None,
    )


@pytest.mark.parametrize(
    "case", ["date", "scenario", "perimeter", "multiple", "no_proof"]
)
def test_unconfirmed_copy_does_not_supply_a_currency_or_scale(case):
    bindings, facts, periods = _copied_debt(
        "RUB", only_date=END_NEW if case == "date" else None
    )
    if case in {"scenario", "perimeter"}:
        bindings[1]["evidence"] = {case: "alt" if case == "scenario" else "group"}
    elif case == "multiple":
        facts.append({**facts[1], "period_id": "2015Q4", "axis_id": "notes"})
    elif case == "no_proof":
        facts[0].pop("value_source_cell")
    row = _debt(bindings, facts, periods)["rows"][0]
    assert (row["status"], row["reason"], row["value"]) == (
        "not_computed",
        "unit_unknown",
        None,
    )


def test_copied_currency_is_not_applied_to_the_other_facts_of_the_row():
    bindings, facts, periods = _copied_debt("RUB")
    bindings.extend(
        [
            _bind(
                "borrowings_st",
                "later-short",
                "Краткосрочные займы",
                unit="money",
                currency="USD",
            ),
            _bind(
                "lease_liability", "later-lease", "Аренда", unit="money", currency="USD"
            ),
        ]
    )
    for binding in bindings[2:4]:
        binding.update(unit="money", currency="RUB")
    for fact in facts[2:4]:
        fact["normalized_value"] = "0"
    facts.extend(
        [
            _fact("alias", "2016Q4", "20", "Notes!D5", "notes"),
            _fact("later-short", "2016Q4", "3", "Notes!D6", "notes"),
            _fact("later-lease", "2016Q4", "1", "Notes!D7", "notes"),
        ]
    )
    periods.append(_period("notes", "2016Q4", END_NEW, index=2))
    result = _debt(bindings, facts, periods)
    old, _, new = result["rows"]
    assert old["value"] == Decimal(2000)
    assert new["value"] == Decimal(24)
    assert "currency" not in bindings[0]


@pytest.mark.parametrize("disclosed_currency", ["RUB", "USD"])
def test_historical_fallback_checks_the_copied_currency_before_filtering(
    disclosed_currency,
):
    bindings, facts, periods = _copied_debt(
        disclosed_currency, binding_source="inferred"
    )
    bindings[0]["is_primary"] = False
    bindings.append(
        _bind("borrowings_lt", "current", "Займы и кредиты", is_primary=True)
    )
    row = _debt(bindings, facts, periods)["rows"][0]
    if disclosed_currency == "RUB":
        assert (row["status"], row["value"]) == ("computed", Decimal(2004))
        published, citations = _published(row, bindings, facts, periods)
        assert (
            published["cell_ids"]
            == citations
            == ["Notes!C5", "Notes!C6", "Notes!C7", "Report!F8"]
        )
    else:
        assert (row["status"], row["reason"], row["value"]) == (
            "not_computed",
            "unit_unknown",
            None,
        )


@pytest.mark.parametrize("other_currency", ["RUB", "USD"])
@pytest.mark.parametrize("normalized_on_export", [False, True])
def test_identity_factor_proves_currency_without_turning_into_a_distinct_scale(
    other_currency, normalized_on_export
):
    bindings, facts, periods = _copied_debt(other_currency)
    bindings[1]["scale_factor"] = 1
    facts[1].update(normalized_value="2", scale_factor=1)
    if normalized_on_export:
        facts[0]["scale_factor"] = 1
    for pos in (2, 3):
        bindings[pos].update(unit="money", currency=other_currency, scale_factor=1)
        facts[pos]["scale_factor"] = 1
    row = _debt(bindings, facts, periods)["rows"][0]
    if other_currency == "RUB":
        assert (row["status"], row["reason"], row["value"]) == (
            "computed",
            None,
            Decimal(6),
        )
        published, citations = _published(row, bindings, facts, periods)
        assert (
            published["cell_ids"] == citations == ["Notes!C5", "Notes!C6", "Notes!C7"]
        )
        assert {part["scaled"] for part in row["components"]} == {False}
    else:
        assert (row["status"], row["reason"], row["value"]) == (
            "not_computed",
            "unit_unknown",
            None,
        )


def _copied_lease(
    other_currency, binding_source, local_scale, *, concept="lease_liability"
):
    bindings = [
        _bind(
            "borrowings_lt",
            "long",
            "Долгосрочные займы",
            unit=other_currency,
            is_primary=True,
        ),
        _bind(
            "borrowings_st",
            "short",
            "Краткосрочные займы",
            unit=other_currency,
            is_primary=True,
        ),
        _bind(
            concept,
            "alias",
            "Обязательства по аренде",
            source=binding_source,
            is_primary=True,
        ),
        _bind(
            concept, "source", "Lease liabilities", currency="RUB", scale_factor=1000
        ),
    ]
    facts = [
        _fact("long", "2015Q4", "1", "Ведомость!P24", "notes"),
        _fact("short", "2015Q4", "3", "Ведомость!P30", "notes"),
        _fact(
            "alias",
            "2015Q4",
            "2",
            "Ведомость!P33",
            "notes",
            value_dec="2",
            value_source_cell="Отчёт!G7",
        ),
        _fact(
            "source",
            "FY2015",
            "2000",
            "Отчёт!G7",
            "report",
            value_dec="2",
            scale_factor=1000,
        ),
    ]
    if local_scale:
        bindings[2]["scale_factor"] = local_scale
        facts[2].update(normalized_value="2000", scale_factor=local_scale)
    periods = [
        _period("notes", "2015Q4", END_OLD),
        _period("report", "FY2015", END_OLD),
    ]
    return bindings, facts, periods


@pytest.mark.parametrize("other_currency", ["RUB", "USD"])
@pytest.mark.parametrize("binding_source", ["confirmed", "inferred"])
@pytest.mark.parametrize("local_scale", [None, 1000])
def test_copied_lease_requires_local_scale_and_compares_currency(
    other_currency, binding_source, local_scale
):
    bindings, facts, periods = _copied_lease(
        other_currency, binding_source, local_scale
    )
    row = _debt(bindings, facts, periods)["rows"][0]
    if other_currency == "RUB" and local_scale:
        assert (row["status"], row["reason"], row["value"]) == (
            "computed",
            None,
            Decimal(2004),
        )
        published, citations = _published(row, bindings, facts, periods)
        assert (
            published["cell_ids"]
            == citations
            == ["Ведомость!P24", "Ведомость!P30", "Ведомость!P33"]
        )
        assert next(
            part for part in row["components"] if part["role"] == "lease_liability"
        )["scaled"]
    else:
        assert (row["status"], row["reason"], row["value"]) == (
            "not_computed",
            "unit_unknown",
            None,
        )


@pytest.mark.parametrize("local_currency", [None, "USD"])
def test_lease_copy_across_maturities_does_not_prove_measurement(local_currency):
    bindings, facts, periods = _copied_lease("USD", "confirmed", 1000)
    bindings[2]["label"] = bindings[2]["label_path_text"] = (
        "Долгосрочные обязательства по аренде"
    )
    bindings[3]["label"] = bindings[3]["label_path_text"] = (
        "Краткосрочные обязательства по аренде"
    )
    if local_currency:
        bindings[2]["currency"] = local_currency
    row = _debt(bindings, facts, periods)["rows"][0]
    if local_currency:
        assert (row["status"], row["reason"], row["value"]) == (
            "computed",
            None,
            Decimal(2004),
        )
    else:
        assert (row["status"], row["reason"], row["value"]) == (
            "not_computed",
            "unit_unknown",
            None,
        )


@pytest.mark.parametrize("include_operating", [False, True])
@pytest.mark.parametrize("other_currency", ["RUB", "USD"])
def test_gaap_only_included_copied_operating_lease_affects_total(
    other_currency, include_operating
):
    bindings, facts, periods = _copied_lease(
        other_currency, "confirmed", 1000, concept="operating_lease_liability"
    )
    bindings.append(
        _bind(
            "finance_lease_liability",
            "finance",
            "Finance lease",
            unit=other_currency,
            is_primary=True,
        )
    )
    facts.append(_fact("finance", "2015Q4", "5", "Ведомость!P41", "notes"))
    row = _debt(
        bindings,
        facts,
        periods,
        profile={
            "debt_standard": "gaap",
            "include_operating_lease_liability": include_operating,
        },
    )["rows"][0]
    if include_operating and other_currency == "USD":
        assert (row["status"], row["reason"], row["value"]) == (
            "not_computed",
            "unit_unknown",
            None,
        )
    else:
        assert (row["status"], row["reason"], row["value"]) == (
            "computed",
            None,
            Decimal(2009 if include_operating else 9),
        )


def test_copied_lease_rejects_conflicting_scale():
    bindings, facts, periods = _copied_lease("RUB", "confirmed", 1_000_000)
    row = _debt(bindings, facts, periods)["rows"][0]
    assert (row["status"], row["reason"], row["value"]) == (
        "not_computed",
        "unit_unknown",
        None,
    )


@pytest.mark.parametrize("local_currency", ["RUB", "USD"])
def test_copied_lease_at_identity_factor_does_not_change_scaling(local_currency):
    bindings, facts, periods = _copied_lease(local_currency, "confirmed", None)
    for binding, fact in zip(bindings[:2], facts[:2], strict=True):
        binding.update(unit="money", currency=local_currency, scale_factor=1)
        fact["scale_factor"] = 1
    bindings[3].update(unit="RUB", scale_factor=1)
    facts[3].update(normalized_value="2", scale_factor=1)
    row = _debt(bindings, facts, periods)["rows"][0]
    if local_currency == "RUB":
        assert (row["status"], row["reason"], row["value"]) == (
            "computed",
            None,
            Decimal(6),
        )
        assert {part["scaled"] for part in row["components"]} == {False}
    else:
        assert (row["status"], row["reason"], row["value"]) == (
            "not_computed",
            "unit_unknown",
            None,
        )


@pytest.mark.parametrize("with_maturity", [False, True])
def test_unscaled_lease_copy_does_not_open_a_false_historical_composition(
    with_maturity,
):
    bindings, facts, periods = _copied_lease("RUB", "inferred", None)
    if with_maturity:
        for pos in (0, 1):
            bindings[pos]["unit"] = "money"
        bindings[2].update(
            is_primary=False, label="Long-term lease liabilities", label_path_text=""
        )
        bindings[3].update(label="Long-term lease liabilities", label_path_text="")
        bindings.append(
            _bind(
                "lease_liability",
                "missing-total",
                "Обязательства по аренде",
                is_primary=True,
            )
        )
        bindings.append(
            _bind(
                "lease_liability",
                "short-lease",
                "Short-term lease liabilities",
                currency="RUB",
            )
        )
        facts.append(
            _fact("short-lease", "2015Q4", "3", "Ведомость!P34", "notes", value_dec="3")
        )
    else:
        bindings[3]["is_primary"] = True
    row = _debt(bindings, facts, periods)["rows"][0]
    assert (row["status"], row["reason"], row["value"]) == (
        "not_computed",
        "unit_unknown",
        None,
    )


@pytest.mark.parametrize("local_currency", ["RUB", "USD"])
def test_confirmed_zero_lease_needs_no_local_multiplier(local_currency):
    bindings, facts, periods = _copied_lease(local_currency, "confirmed", None)
    for fact in facts[2:]:
        fact.update(value_dec="0", normalized_value="0", value_status="zero_explicit")
    row = _debt(bindings, facts, periods)["rows"][0]
    if local_currency == "RUB":
        assert (row["status"], row["reason"], row["value"]) == (
            "computed",
            None,
            Decimal(4),
        )
        published, citations = _published(row, bindings, facts, periods)
        assert (
            published["cell_ids"]
            == citations
            == ["Ведомость!P24", "Ведомость!P30", "Ведомость!P33"]
        )
    else:
        assert (row["status"], row["reason"], row["value"]) == (
            "not_computed",
            "unit_unknown",
            None,
        )


def _disclosure_chain(
    other_currency="RUB", *, hops=2, binding_source="confirmed", alias_scaled=True
):
    bindings, facts, periods = _copied_debt(
        other_currency, binding_source=binding_source
    )
    if alias_scaled:
        bindings[0]["scale_factor"] = 1000
        facts[0].update(normalized_value="2000", scale_factor=1000)
    for link in range(hops - 1):
        cell = f"Раскрытия!W{18 + link}"
        target = facts[0]["value_source_cell"]
        facts[0]["value_source_cell"] = cell
        bindings.append(
            _bind("borrowings_lt", f"intermediate-{link}", "Раскрытие заемных средств")
        )
        facts.append(
            _fact(
                f"intermediate-{link}",
                "IV квартал",
                "2",
                cell,
                "справка",
                value_dec="2",
                value_source_cell=target,
            )
        )
    if hops > 1:
        periods.append(_period("справка", "IV квартал", END_OLD))
    return bindings, facts, periods


@pytest.mark.parametrize(
    ("hops", "other_currency", "binding_source"),
    [
        # 1 is a direct copy, 2 is the first extra link, 5 stays under the hop cap.
        # Hop 3 is the same branch as 5. USD refuses on the other components, so one
        # long chain per source is enough; the direct USD copy is covered elsewhere.
        *(
            (hops, "RUB", source)
            for hops in (1, 2, 5)
            for source in ("confirmed", "inferred")
        ),
        *((5, "USD", source) for source in ("confirmed", "inferred")),
    ],
)
def test_debt_copy_chain_checks_terminal_currency_and_normalizes_once(
    hops, other_currency, binding_source
):
    bindings, facts, periods = _disclosure_chain(
        other_currency, hops=hops, binding_source=binding_source
    )
    for lists in (
        (bindings, facts, periods),
        (bindings[::-1], facts[::-1], periods[::-1]),
    ):
        row = next(row for row in _debt(*lists)["rows"] if row["axis_id"] == "notes")
        if other_currency == "USD":
            assert (row["status"], row["reason"], row["value"]) == (
                "not_computed",
                "unit_unknown",
                None,
            )
            continue
        assert (row["status"], row["value"]) == ("computed", Decimal(2004))
        published, citations = _published(row, *lists)
        assert (
            published["cell_ids"] == citations == ["Notes!C5", "Notes!C6", "Notes!C7"]
        )
        assert (
            next(x for x in row["components"] if x["role"] == "borrowings_lt")["value"]
            == "2000"
        )
    assert "currency" not in bindings[0] and "currency" not in facts[0]


@pytest.mark.parametrize("other_currency", ["RUB", "USD"])
def test_debt_copy_chain_can_prove_scale_on_a_fact_without_local_scale(other_currency):
    bindings, facts, periods = _disclosure_chain(
        other_currency, hops=3, alias_scaled=False
    )
    row = _debt(bindings, facts, periods)["rows"][0]
    if other_currency == "USD":
        assert (row["status"], row["reason"], row["value"]) == (
            "not_computed",
            "unit_unknown",
            None,
        )
    else:
        assert (row["status"], row["value"]) == ("computed", Decimal(2004))


def _break_debt_copy_chain(case, bindings, facts, periods) -> None:
    actions = {
        "missing": lambda: facts[-1].__setitem__("value_source_cell", "Absent!G11"),
        "cycle": lambda: facts[-2].__setitem__(
            "value_source_cell", facts[0]["cell_id"]
        ),
        "self_cycle": lambda: facts[0].__setitem__(
            "value_source_cell", facts[0]["cell_id"]
        ),
        "ambiguous": lambda: facts.append(
            {**facts[1], "axis_id": "справка", "period_id": "IV квартал"}
        ),
        "wrong_date": lambda: periods[1].__setitem__("period_end", END_NEW),
        "unknown_date": lambda: periods[1].__setitem__("period_end", None),
        "wrong_component": lambda: bindings[1].update(
            concept="borrowings_st", effective_concept="borrowings_st"
        ),
        "unbound_terminal": lambda: bindings[1].__setitem__("status", "ambiguous"),
        "wrong_role": lambda: bindings[-2].update(
            evidence={"role": "component"}, source="confirmed"
        ),
        "different_scenario": lambda: bindings[1].__setitem__(
            "evidence", {"scenario": "stress"}
        ),
        "different_scope": lambda: bindings[1].__setitem__(
            "label_path",
            [
                "Консолидированная финансовая отчётность",
                bindings[1]["label"],
            ],
        ),
        "different_company": lambda: bindings[1].__setitem__(
            "evidence", {"company": "another"}
        ),
        "different_basis": lambda: bindings[1].__setitem__(
            "evidence", {"period_basis": "ytd"}
        ),
        "different_cache": lambda: facts[1].update(
            value_dec="3", normalized_value="3000"
        ),
        "hidden_currency_conflict": lambda: bindings[-2].__setitem__("currency", "EUR"),
        "hidden_scale_conflict": lambda: bindings[-2].__setitem__(
            "scale_factor", "1000000"
        ),
        "bad_normalization": lambda: facts[-2].__setitem__("normalized_value", "5000"),
        "currency_undetermined": lambda: bindings[1].pop("currency"),
    }
    action = actions.get(case)
    if action is not None:
        action()


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "cycle",
        "self_cycle",
        "limit",
        "ambiguous",
        "wrong_date",
        "unknown_date",
        "wrong_component",
        "unbound_terminal",
        "wrong_role",
        "different_scenario",
        "different_scope",
        "different_company",
        "different_basis",
        "different_cache",
        "hidden_currency_conflict",
        "hidden_scale_conflict",
        "bad_normalization",
        "currency_undetermined",
    ],
)
def test_incomplete_or_conflicting_debt_copy_chain_does_not_publish(case):
    bindings, facts, periods = _disclosure_chain(hops=33 if case == "limit" else 3)
    _break_debt_copy_chain(case, bindings, facts, periods)
    row = _debt(bindings, facts, periods)["rows"][0]
    assert (row["status"], row["reason"], row["value"]) == (
        "not_computed",
        "unit_unknown",
        None,
    )


@pytest.mark.parametrize("local_currency", ["RUB", "USD"])
def test_copy_chain_preserves_lease_zero_and_its_currency(local_currency):
    bindings, facts, periods = _copied_lease(local_currency, "confirmed", None)
    for fact in facts[2:]:
        fact.update(value_dec="0", normalized_value="0", value_status="zero_explicit")
    bindings.append(_bind("lease_liability", "middle", "Задолженность по аренде"))
    facts.append(
        _fact(
            "middle",
            "FY2015",
            "0",
            "Отчёт!C7",
            "report",
            value_dec="0",
            value_source_cell=facts[2]["value_source_cell"],
        )
    )
    facts[2]["value_source_cell"] = facts[-1]["cell_id"]
    row = _debt(bindings, facts, periods)["rows"][0]
    if local_currency == "USD":
        assert (row["status"], row["reason"], row["value"]) == (
            "not_computed",
            "unit_unknown",
            None,
        )
    else:
        assert (row["status"], row["value"]) == ("computed", Decimal(4))
        _, citations = _published(row, bindings, facts, periods)
        assert citations == ["Ведомость!P24", "Ведомость!P30", "Ведомость!P33"]


def test_copy_chain_identity_factor_does_not_make_nontrivial_multiplier():
    bindings, facts, periods = _disclosure_chain(hops=3, alias_scaled=False)
    bindings[1]["scale_factor"] = 1
    facts[1].update(normalized_value="2", scale_factor=1)
    for binding, fact in zip(bindings[2:4], facts[2:4], strict=True):
        binding.update(unit="money", currency="RUB", scale_factor=1)
        fact["scale_factor"] = 1
    row = _debt(bindings, facts, periods)["rows"][0]
    assert (row["status"], row["value"]) == ("computed", Decimal(6))
    assert {part["scaled"] for part in row["components"]} == {False}


def test_copy_chain_rejects_a_shared_inconsistent_normalized_value():
    bindings, facts, periods = _disclosure_chain(hops=3)
    for fact in (facts[0], facts[1], *facts[4:]):
        fact["normalized_value"] = "9000"
    row = _debt(bindings, facts, periods)["rows"][0]
    assert (row["status"], row["reason"], row["value"]) == (
        "not_computed",
        "unit_unknown",
        None,
    )


def test_unavailable_first_copy_source_cannot_approve_scaled_debt_without_currency():
    bindings, facts, periods = _disclosure_chain(hops=1)
    facts[0]["value_source_cell"] = "Missing worksheet!Z80"
    row = _debt(bindings, facts, periods)["rows"][0]
    assert (row["status"], row["reason"], row["value"]) == (
        "not_computed",
        "unit_unknown",
        None,
    )


def test_copy_chain_does_not_supply_a_currency_to_a_later_date_on_the_same_row():
    bindings, facts, periods = _disclosure_chain(hops=3, alias_scaled=False)
    for binding in bindings[2:4]:
        binding.update(unit="money", currency="RUB")
    for fact in facts[2:4]:
        fact["normalized_value"] = "0"
    bindings.extend(
        [
            _bind("borrowings_st", "later-short", "Current borrowings", currency="USD"),
            _bind("lease_liability", "later-lease", "Аренда", currency="USD"),
        ]
    )
    facts.extend(
        [
            _fact("alias", "2016Q4", "20", "Notes!D5", "notes"),
            _fact("later-short", "2016Q4", "3", "Notes!D6", "notes"),
            _fact("later-lease", "2016Q4", "1", "Notes!D7", "notes"),
        ]
    )
    periods.append(_period("notes", "2016Q4", END_NEW, index=2))
    rows = {
        (row["axis_id"], row["period_id"]): row
        for row in _debt(bindings, facts, periods)["rows"]
    }
    assert rows["notes", "2015Q4"]["value"] == Decimal(2000)
    assert rows["notes", "2016Q4"]["value"] == Decimal(24)


@pytest.mark.parametrize("currency", ["RUB", "USD"])
def test_historical_fallback_uses_copy_chain_as_one_component(currency):
    bindings, facts, periods = _disclosure_chain(
        currency, hops=4, binding_source="inferred"
    )
    bindings[0]["is_primary"] = False
    bindings.append(
        _bind(
            "borrowings_lt",
            "future",
            "Финансирование будущих периодов",
            is_primary=True,
        )
    )
    row = _debt(bindings[::-1], facts[::-1], periods)["rows"][0]
    if currency == "USD":
        assert (row["status"], row["reason"], row["value"]) == (
            "not_computed",
            "unit_unknown",
            None,
        )
        return
    assert (row["status"], row["value"]) == ("computed", Decimal(2004))
    published, citations = _published(row, bindings, facts, periods)
    assert len(citations) == len(set(citations)) == 7
    assert published["cell_ids"] == citations
    assert (
        next(part for part in row["components"] if part["role"] == "borrowings_lt")[
            "value"
        ]
        == "2000"
    )


@pytest.mark.parametrize(
    "case",
    ["date", "role", "unbound", "unknown_terminal_currency", "unknown_terminal_unit"],
)
@pytest.mark.parametrize("local_currency", [None, "USD"])
def test_direct_disclosure_needs_currency_proof_when_alias_only_proves_scale(
    case, local_currency
):
    bindings, facts, periods = _disclosure_chain("USD", hops=1)
    if local_currency:
        bindings[0]["currency"] = local_currency
    if case == "date":
        periods[1]["period_end"] = END_NEW
    elif case == "role":
        bindings[1].update(evidence={"role": "component"}, source="confirmed")
    elif case == "unbound":
        bindings[1]["status"] = "ambiguous"
    else:
        bindings[1].pop("currency")
        if case == "unknown_terminal_unit":
            bindings[1].pop("scale_factor")
            facts[1]["normalized_value"] = "2"
    row = _debt(bindings, facts, periods)["rows"][0]
    if local_currency:
        assert (row["status"], row["value"]) == ("computed", Decimal(2004))
    else:
        assert (row["status"], row["reason"], row["value"]) == (
            "not_computed",
            "unit_unknown",
            None,
        )


def test_scaled_legacy_observation_without_provenance_keeps_existing_behavior():
    bindings, facts, periods = _disclosure_chain("USD", hops=1)
    facts[0].pop("value_source_cell")
    row = _debt(bindings, facts, periods)["rows"][0]
    assert (row["status"], row["value"]) == ("computed", Decimal(2004))


@pytest.mark.parametrize("currency", ["USD", "RUB"])
def test_derived_reference_role_does_not_change_the_debt_component(currency):
    bindings, facts, periods = _disclosure_chain(currency, hops=32)
    # Mapping labels copies as references, not as financial components.
    by_cell = {fact["cell_id"]: fact["row_key"] for fact in facts}
    by_row = {row["row_key"]: row for row in bindings}
    for fact in facts:
        source = fact.get("value_source_cell")
        if source:
            by_row[fact["row_key"]]["evidence"] = {
                "role": "reference",
                "reference_of": by_cell[source],
            }
    row = _debt(bindings, facts, periods)["rows"][0]
    expected = (
        ("computed", None, Decimal(2004))
        if currency == "RUB"
        else ("not_computed", "unit_unknown", None)
    )
    assert (row["status"], row["reason"], row["value"]) == expected


@pytest.mark.parametrize(
    "evidence,other_currency,expected",
    [
        ("row", "RUB", ("computed", None, Decimal(2004))),
        ("fact", "RUB", ("computed", None, Decimal(2004))),
        ("fact", "USD", ("not_computed", "unit_unknown", None)),
        ("no_currency", "RUB", ("not_computed", "unit_unknown", None)),
        ("no_scale", "RUB", ("not_computed", "unit_unknown", None)),
        ("bad_amount", "RUB", ("not_computed", "unit_unknown", None)),
    ],
)
def test_unrelated_first_copy_with_own_source_does_not_override_local_debt_units(
    evidence,
    other_currency,
    expected,
):
    bindings, facts, periods = _disclosure_chain(
        other_currency, hops=3, alias_scaled=evidence != "no_scale"
    )
    immediate = next(
        fact for fact in facts if fact["cell_id"] == facts[0]["value_source_cell"]
    )
    next(row for row in bindings if row["row_key"] == immediate["row_key"]).update(
        concept="revenue",
        effective_concept="revenue",
    )
    if evidence in {"row", "bad_amount", "no_scale"}:
        bindings[0]["currency"] = "RUB"
    elif evidence == "fact":
        facts[0]["currency"] = "RUB"
    if evidence == "bad_amount":
        facts[0]["normalized_value"] = "9000"
    for inputs in (
        (bindings, facts, periods),
        (bindings[::-1], facts[::-1], periods[::-1]),
    ):
        row = next(row for row in _debt(*inputs)["rows"] if row["axis_id"] == "notes")
        assert (row["status"], row["reason"], row["value"]) == expected
        if row["status"] == "computed":
            assert _published(row, *inputs)[1] == ["Notes!C5", "Notes!C6", "Notes!C7"]


@pytest.mark.parametrize(
    "first_edge",
    ["ambiguous", "unbound", "wrong_cache", "eligible_then_unrelated", "cycle"],
)
def test_local_units_do_not_hide_an_unproved_debt_copy_chain(first_edge):
    bindings, facts, periods = _disclosure_chain(hops=3)
    bindings[0]["currency"] = "RUB"
    target = next(
        fact for fact in facts if fact["cell_id"] == facts[0]["value_source_cell"]
    )
    target_row = next(row for row in bindings if row["row_key"] == target["row_key"])
    if first_edge == "ambiguous":
        facts.append({**target, "row_key": "unrelated"})
        bindings.append(_bind("revenue", "unrelated", "Выручка"))
    elif first_edge == "unbound":
        target_row["status"] = "ambiguous"
    elif first_edge == "wrong_cache":
        target["value_dec"] = "3"
    elif first_edge == "eligible_then_unrelated":
        further = next(
            fact for fact in facts if fact["cell_id"] == target["value_source_cell"]
        )
        next(row for row in bindings if row["row_key"] == further["row_key"]).update(
            concept="revenue",
            effective_concept="revenue",
        )
    elif first_edge == "cycle":
        target["value_source_cell"] = facts[0]["cell_id"]
    row = next(
        row
        for row in _debt(bindings, facts, periods)["rows"]
        if row["axis_id"] == "notes"
    )
    assert (row["status"], row["reason"], row["value"]) == (
        "not_computed",
        "unit_unknown",
        None,
    )


@pytest.mark.parametrize(
    "axis,expected",
    [
        ("scenario", ("computed", None, Decimal(2004))),
        ("period_basis", ("computed", None, Decimal(2004))),
    ],
)
def test_effective_default_of_locally_proved_debt_is_distinct_from_first_source_variant(
    axis, expected
):
    bindings, facts, periods = _disclosure_chain(hops=3)
    bindings[0]["currency"] = "RUB"
    immediate = next(
        fact for fact in facts if fact["cell_id"] == facts[0]["value_source_cell"]
    )
    target = next(row for row in bindings if row["row_key"] == immediate["row_key"])
    target["evidence"] = {axis: {"scenario": "stress", "period_basis": "ytd"}[axis]}
    for inputs in (
        (bindings, facts, periods),
        (bindings[::-1], facts[::-1], periods[::-1]),
    ):
        row = next(
            item for item in _debt(*inputs)["rows"] if item["axis_id"] == "notes"
        )
        assert (row["status"], row["reason"], row["value"]) == expected
        assert _published(row, *inputs)[1] == ["Notes!C5", "Notes!C6", "Notes!C7"]


@pytest.mark.parametrize(
    "case,unrelated",
    [
        ("explicit_component", True),
        ("unknown_role", False),
        ("different_lease_maturity", True),
        ("unknown_lease_maturity", False),
        ("different_basis_after_first_edge", False),
    ],
)
def test_local_debt_copy_proof_requires_definite_first_identity_mismatch(
    case, unrelated
):
    from finance_analysis.domain.calculation.debt.total_debt import (
        _disclosure_measurements,
    )

    bindings, facts, periods = _disclosure_chain(hops=3)
    alias = bindings[0]
    alias["currency"] = "RUB"
    immediate = next(
        fact for fact in facts if fact["cell_id"] == facts[0]["value_source_cell"]
    )
    row = next(
        binding for binding in bindings if binding["row_key"] == immediate["row_key"]
    )
    if case in {"explicit_component", "unknown_role"}:
        row.update(evidence={"role": "component"}, source="confirmed")
        if case == "explicit_component":
            alias["evidence"] = {"role": "total"}
    elif case in {"different_lease_maturity", "unknown_lease_maturity"}:
        alias.update(
            concept="lease_liability",
            effective_concept="lease_liability",
            label="Лизинг",
        )
        row.update(
            concept="lease_liability",
            effective_concept="lease_liability",
            label="Долгосрочный лизинг",
        )
        if case == "different_lease_maturity":
            alias["label"] = "Краткосрочный лизинг"
    else:
        terminal = next(
            fact for fact in facts if fact["cell_id"] == immediate["value_source_cell"]
        )
        next(
            binding for binding in bindings if binding["row_key"] == terminal["row_key"]
        )["evidence"] = {"period_basis": "ytd"}
    ends = {(x["axis_id"], x["period_id"]): x["period_end"] for x in periods}
    measured = _disclosure_measurements(facts, bindings, ends)[0]
    assert (
        measured.get("disclosure_currency"),
        bool(measured.get("disclosure_unit_conflict")),
    ) == (("rub", False) if unrelated else (None, True))


@pytest.mark.parametrize(
    "field,value",
    [
        ("scenario", "unknown"),
        ("period_basis", "unknown"),
        ("period_basis", "ambiguous"),
        ("perimeter", "unknown"),
        ("company", "unknown"),
    ],
)
def test_unknown_identity_marker_does_not_prove_that_copy_is_unrelated(field, value):
    bindings, facts, periods = _disclosure_chain(hops=3)
    for binding in bindings:
        binding["evidence"] = {"perimeter": "standalone", "company": "Issuer"}
    bindings[0]["currency"] = "RUB"
    bindings[1]["currency"] = "USD"
    immediate = next(
        fact for fact in facts if fact["cell_id"] == facts[0]["value_source_cell"]
    )
    row = next(
        binding for binding in bindings if binding["row_key"] == immediate["row_key"]
    )
    row["evidence"] = {**bindings[0]["evidence"], field: value}
    result = next(
        item
        for item in _debt(bindings, facts, periods)["rows"]
        if item["axis_id"] == "notes"
    )
    assert (result["status"], result["reason"], result["value"]) == (
        "not_computed",
        "unit_unknown",
        None,
    )


@pytest.mark.parametrize("binding_source", ["confirmed", "inferred"])
@pytest.mark.parametrize(
    "mode",
    ["canonical", "currency_only", "book_currency", "no_currency", "usd", "bad_cache"],
)
def test_canonical_base_rubles_can_compose_with_thousand_rubles(binding_source, mode):
    bindings, facts, periods = _disclosure_chain(
        "RUB", hops=3, binding_source=binding_source
    )
    for row, fact in zip(bindings[2:4], facts[2:4], strict=True):
        row["unit"] = "money"
        row["debt_row_metadata"] = {
            "unit": "money",
            "currency": "USD" if mode == "usd" else "RUB",
            "scale": None if mode == "currency_only" else "unit",
            "scale_factor": 1,
        }
        if mode == "book_currency":
            row["debt_row_metadata"]["currency_source"] = "book_single"
        elif mode == "no_currency":
            del row["debt_row_metadata"]["currency"]
        fact["value_dec"] = fact["normalized_value"]
    if mode == "bad_cache":
        facts[2]["normalized_value"] = "3000"
    row = next(
        row
        for row in _debt(bindings, facts, periods)["rows"]
        if row["axis_id"] == "notes"
    )
    if mode == "canonical":
        assert (row["status"], row["value"]) == ("computed", Decimal(2004))
        published, citations = _published(row, bindings, facts, periods)
        assert (
            published["cell_ids"] == citations == ["Notes!C5", "Notes!C6", "Notes!C7"]
        )
    else:
        assert (row["status"], row["reason"], row["value"]) == (
            "not_computed",
            "unit_unknown",
            None,
        )


@pytest.mark.parametrize(
    ("short", "lease", "total", "anomaly"),
    [
        ("-3", "1", 1998, True),
        ("3", "0", 2003, False),
    ],
)
def test_base_unit_amount_is_not_rescaled_or_counted_twice(
    short, lease, total, anomaly
):
    bindings, facts, periods = _copied_debt("RUB")
    for idx, value in ((2, short), (3, lease)):
        bindings[idx].update(unit="money", currency="RUB", scale="unit", scale_factor=1)
        facts[idx].update(value_dec=value, normalized_value=value)
    facts.append(dict(facts[2]))
    row = _debt(bindings, facts, periods)["rows"][0]
    assert (row["status"], row["value"], row["sign_anomaly"]) == (
        "computed",
        Decimal(total),
        anomaly,
    )
    published, citations = _published(row, bindings, facts, periods)
    assert published["cell_ids"] == citations == ["Notes!C5", "Notes!C6", "Notes!C7"]


@pytest.mark.parametrize(
    ("raw", "normalized", "total"),
    [
        ("3.12345678", "3.123457", "2004.123457"),
        ("3.1234565", "3.123456", "2004.123456"),
        ("-3.1234575", "-3.123458", "1997.876542"),
        ("-3.1234575", "-3.123457", None),
        ("3.12345678", "3123.456780", None),
    ],
)
def test_base_money_allows_only_normalized_parquet_precision(raw, normalized, total):
    bindings, facts, periods = _copied_debt("RUB")
    for row in bindings[2:4]:
        row.update(unit="money", currency="RUB", scale="unit", scale_factor=1)
    facts[2].update(value_raw=raw, value_dec=raw, normalized_value=normalized)
    facts[3]["value_dec"] = "1"
    row = _debt(bindings, facts, periods)["rows"][0]
    if total is None:
        assert (row["status"], row["reason"], row["value"]) == (
            "not_computed",
            "unit_unknown",
            None,
        )
    else:
        assert (row["status"], row["value"]) == ("computed", Decimal(total))


def _review_debt_book():
    bindings, facts, periods = _book("review")
    bindings = [row for row in bindings if row["sheet"] != "review-notes"]
    facts = [
        row
        for row in facts
        if row["axis_id"] != "review-notes" and row["cell_id"] != "review-cash!E118"
    ]
    for fact in facts:
        if fact["cell_id"] in {"review-ledger!K92", "review-ledger!K97"}:
            fact["normalized_value"] = "10" if fact["row_key"].endswith("-lt") else "5"
    return bindings, facts, periods


_LEASE_DISCLOSURE_CASES = (
    (50, (), (50,), 65, ("total",)),
    (100, (60, 40), (150, 100, 30, 20), None, ()),
    (100, (60, 40), (60, 50, 5, 5), 115, ("total",)),
    (None, (60, 40), (60, 50, 5, 5), 115, ("long", "short")),
    (None, (), (60, 50, 5, 5), 115, ("1", "2", "5", "9")),
    (None, (), (50,), None, ()),
)


@pytest.mark.parametrize(
    (
        "total",
        "maturities",
        "accounts",
        "expected",
        "evidence",
        "reversed_order",
        "planned_subaccount",
    ),
    [(*case, False, False) for case in _LEASE_DISCLOSURE_CASES]
    + [
        (*_LEASE_DISCLOSURE_CASES[0], True, False),
        (*_LEASE_DISCLOSURE_CASES[0], False, True),
    ],
)
def test_review_lease_disclosures_agree_or_use_the_complete_source(
    total,
    maturities,
    accounts,
    expected,
    evidence,
    reversed_order,
    planned_subaccount,
):
    bindings, facts, periods = _review_debt_book()
    disclosures = [
        *(
            (("total", "Итого обязательства по аренде", total),)
            if total is not None
            else ()
        ),
        *(
            ("long" if i == 0 else "short", label, value)
            for i, (label, value) in enumerate(
                zip(
                    (
                        "Долгосрочные обязательства по аренде",
                        "Краткосрочные обязательства по аренде",
                    ),
                    maturities,
                    strict=False,
                )
            )
        ),
        *(
            (code, f"Расчёты по лизингу 76.07.{code}", value)
            for code, value in zip(("1", "2", "5", "9"), accounts, strict=False)
        ),
    ]
    for key, label, amount in disclosures:
        bindings.append(
            _bind(
                "lease_liability",
                key,
                label,
                currency="RUB",
                is_primary=planned_subaccount and key == "1",
            )
        )
        facts.append(
            _fact(key, "2015Q4", str(amount), f"review-ledger!{key}", "review-ledger")
        )
    if reversed_order:
        bindings.reverse()
        facts.reverse()
    result = _row(_debt(bindings, facts, periods), "2015Q4")
    assert result["value"] == expected
    if expected is None and total is not None:
        assert result["reason"] == "ambiguous_composition"
    if total is None and len(accounts) == 1:
        assert result["reason"] == "missing_subaccount"
    if expected is not None:
        lease = next(
            part for part in result["components"] if part["role"] == "lease_liability"
        )
        assert set(lease["cells"]) == {f"review-ledger!{cell}" for cell in evidence}


@pytest.mark.parametrize(
    "heading",
    [
        "Долгосрочные и краткосрочные обязательства по аренде",
        "Long-term and short-term lease liabilities",
    ],
)
@pytest.mark.parametrize("with_total", [False, True])
def test_review_lease_maturity_uses_the_row_caption(heading, with_total):
    bindings, facts, periods = _review_debt_book()
    items = [
        ("Долгосрочные обязательства по аренде", 30),
        ("Short-term lease liabilities", 10),
    ]
    if with_total:
        items.append(("Итого" if heading.startswith("Д") else "Total", 40))
    for i, (label, amount) in enumerate(items, 20):
        key = f"lease-{i}"
        bindings.append(
            _bind("lease_liability", key, label, label_path_text=f"{heading} › {label}")
        )
        facts.append(
            _fact(key, "2015Q4", str(amount), f"review-ledger!K{i}", "review-ledger")
        )
    row = _row(_debt(bindings, facts, periods), "2015Q4")
    assert row["value"] == 55
    lease = next(
        part for part in row["components"] if part["role"] == "lease_liability"
    )
    assert set(lease["cells"]) == (
        {"review-ledger!K22"}
        if with_total
        else {"review-ledger!K20", "review-ledger!K21"}
    )


@pytest.mark.parametrize(
    ("unit", "factor"),
    [
        ("рублей", 1),
        ("тыс. рублей", 1_000),
        ("тысяч рублей", 1_000),
        ("млн. рублей", 1_000_000),
        ("млрд руб.", 1_000_000_000),
        ("million_rub", 1_000_000),
    ],
)
@pytest.mark.parametrize("normalized", [False, True])
def test_review_ruble_denomination(unit, factor, normalized):
    bindings, facts, periods = _review_debt_book()
    bindings.append(
        _bind("lease_liability", "lease", "Обязательства по аренде", unit=unit)
    )
    facts.append(_fact("lease", "2015Q4", "3", "review-ledger!K20", "review-ledger"))
    for row in bindings:
        if row.get("sheet") == "review-ledger":
            row["unit"] = unit
    for fact, raw in zip(
        (f for f in facts if f["axis_id"] == "review-ledger"), (1, 2, 3), strict=True
    ):
        fact.update(
            value_dec=str(raw),
            normalized_value=str(raw * (factor if normalized else 1)),
        )
    assert _row(_debt(bindings, facts, periods), "2015Q4")["value"] == 6 * factor


@pytest.mark.parametrize(
    "individual",
    ["Индивидуальная бухгалтерская отчётность", "Individual financial statements"],
)
def test_review_individual_report_scope_is_distinct_from_group(individual):
    bindings, facts, periods = _review_debt_book()
    for row in bindings:
        if row.get("sheet") == "review-ledger":
            heading = (
                individual
                if row["row_key"].endswith("-lt")
                else "Консолидированная финансовая отчётность"
            )
            row["label_path"] = [heading, "Бухгалтерский баланс"]
    bindings.append(
        _bind("lease_liability", "lease", "Обязательства по аренде", perimeter="group")
    )
    facts.append(_fact("lease", "2015Q4", "4", "review-ledger!K20", "review-ledger"))
    assert _row(_debt(bindings, facts, periods), "2015Q4")["value"] is None


@pytest.mark.parametrize(
    ("report", "other", "value"),
    [
        (
            ("Консолидированная бухгалтерская отчётность", "Бухгалтерский баланс"),
            True,
            19,
        ),
        (("Бухгалтерский баланс",), True, None),
        (("Бухгалтерский баланс",), False, 19),
    ],
)
def test_review_neutral_balance_heading_requires_positive_scope_in_a_mixed_book(
    report, other, value
):
    bindings, facts, periods = _review_debt_book()
    for row in bindings:
        if row.get("sheet") == "review-ledger":
            row["label_path"] = (
                report
                if row["row_key"].endswith("-lt")
                else ["Консолидированная отчётность"]
            )
    bindings.append(
        _bind("lease_liability", "lease", "Обязательства по аренде", perimeter="group")
    )
    facts.append(_fact("lease", "2015Q4", "4", "review-ledger!K20", "review-ledger"))
    if other:
        bindings.append(
            _bind("borrowings_st", "other-short", "Loans", perimeter="standalone")
        )
        facts.append(
            _fact("other-short", "2015Q4", "6", "review-ledger!J32", "review-ledger")
        )
    assert _row(_debt(bindings, facts, periods), "2015Q4")["value"] == value


@pytest.mark.parametrize("different", ["date", "scenario", "currency", "perimeter"])
def test_review_lease_subaccounts_do_not_challenge_a_different_disclosure(different):
    bindings, facts, periods = _review_debt_book()
    for row in bindings:
        if row.get("sheet") == "review-ledger":
            row.update(currency="RUB", perimeter="group")
    bindings.append(
        _bind(
            "lease_liability",
            "lease-total",
            "Обязательства по аренде",
            currency="RUB",
            perimeter="group",
        )
    )
    facts.append(
        _fact("lease-total", "2015Q4", "50", "review-ledger!K20", "review-ledger")
    )
    for column, (code, amount) in enumerate(
        zip(("1", "2", "5", "9"), (150, 100, 30, 20), strict=True), 21
    ):
        key = f"ledger-{code}"
        bindings.append(
            _bind(
                "lease_liability",
                key,
                f"Расчёты по лизингу 76.07.{code}",
                currency="USD" if different == "currency" else "RUB",
                perimeter="standalone" if different == "perimeter" else "group",
                evidence={"scenario": "alt" if different == "scenario" else "base"},
            )
        )
        facts.append(
            _fact(
                key,
                "2016Q4" if different == "date" else "2015Q4",
                str(amount),
                f"review-ledger!K{column}",
                "review-ledger",
            )
        )
    row = _row(_debt(bindings, facts, periods), "2015Q4")
    assert row["value"] == 65
    lease = next(
        part for part in row["components"] if part["role"] == "lease_liability"
    )
    assert lease["cells"] == ["review-ledger!K20"]


def test_formula_source_currency_is_not_proved_by_book_default():
    bindings, facts, periods = _disclosure_chain("USD", hops=1)
    bindings[1].update(currency="USD", currency_source="book_single")
    result = next(
        row
        for row in _debt(bindings, facts, periods)["rows"]
        if row["axis_id"] == "notes"
    )
    assert (result["reason"], result["value"]) == ("unit_unknown", None)


def test_formula_copy_prefers_typed_decimal_to_localized_cache():
    bindings, facts, periods = _disclosure_chain(hops=3)
    facts[0]["value_raw"] = "2,00"
    facts[1]["value_raw"] = "2,00"
    result = next(
        row
        for row in _debt(bindings, facts, periods)["rows"]
        if row["axis_id"] == "notes"
    )
    assert (result["status"], result["value"]) == ("computed", Decimal(2004))


def test_formula_copy_does_not_allow_large_relative_amount_error():
    bindings, facts, periods = _disclosure_chain(hops=3)
    for fact in (facts[0], facts[1], *facts[4:]):
        fact.update(
            value_raw="1000000", value_dec="1000000", normalized_value="1000090000"
        )
    result = next(
        row
        for row in _debt(bindings, facts, periods)["rows"]
        if row["axis_id"] == "notes"
    )
    assert (result["reason"], result["value"]) == ("unit_unknown", None)


@pytest.mark.parametrize(("long", "short"), [(20, 20), (20, 10)])
def test_maturity_comes_from_nearest_unambiguous_heading(long, short):
    bindings, facts, periods = _review_debt_book()
    label = "Обязательства по аренде"
    for key, heading, amount in (
        ("long", "Долгосрочные обязательства", long),
        ("short", "Short-term liabilities", short),
    ):
        bindings.append(
            _bind(
                "lease_liability",
                key,
                label,
                label_path=["Long-term and short-term disclosures", heading, label],
            )
        )
        facts.append(
            _fact(key, "2015Q4", str(amount), f"review-ledger!{key}", "review-ledger")
        )
    result = _row(_debt(bindings, facts, periods), "2015Q4")
    assert (result["status"], result["value"]) == (
        "computed",
        Decimal(15 + long + short),
    )


@pytest.mark.parametrize("conflicting_total", [100, 110])
def test_unscaled_fallback_lease_total_cannot_displace_complete_scaled_accounts(
    conflicting_total,
):
    bindings, facts, periods = _review_debt_book()
    for row in bindings:
        if row["sheet"] == "review-ledger":
            row.update(unit="рублей")
    bindings.append(
        _bind(
            "lease_liability",
            "lease-total",
            "Итого обязательства по аренде",
            currency="RUB",
        )
    )
    facts.append(
        _fact(
            "lease-total",
            "2015Q4",
            str(conflicting_total),
            "review-ledger!K20",
            "review-ledger",
        )
    )
    for code, value in zip(("1", "2", "5", "9"), (60, 50, 5, 5), strict=True):
        row = f"account-{code}"
        bindings.append(
            _bind(
                "lease_liability",
                row,
                f"Расчёты по лизингу 76.07.{code}",
                unit="рублей",
            )
        )
        facts.append(
            _fact(row, "2015Q4", str(value), f"review-ledger!K2{code}", "review-ledger")
        )
    result = _row(_debt(bindings, facts, periods), "2015Q4")
    assert (result["status"], result["value"]) == ("computed", Decimal(115))


@pytest.mark.parametrize(
    ("unit", "bad_norm"),
    [("рублей", "2000"), ("тыс. рублей", "2"), ("млрд руб.", "2000")],
)
def test_explicit_normalization_must_match_textual_denomination(unit, bad_norm):
    bindings, facts, periods = _review_debt_book()
    for row in bindings:
        if row["sheet"] == "review-ledger":
            row.update(unit="рублей")
    bindings.append(
        _bind(
            "lease_liability", "lease-total", "Итого обязательства по аренде", unit=unit
        )
    )
    facts.append(
        _fact(
            "lease-total",
            "2015Q4",
            bad_norm,
            "review-ledger!K20",
            "review-ledger",
            value_dec="2",
            normalized_value_supplied=True,
        )
    )
    result = _row(_debt(bindings, facts, periods), "2015Q4")
    assert (result["reason"], result["value"]) == ("unit_unknown", None)


def test_combined_explicit_lease_total_reconciles_with_both_maturities():
    bindings, facts, periods = _review_debt_book()
    for key, label, amount in (
        ("long", "Долгосрочные обязательства по аренде", "60"),
        ("short", "Краткосрочные обязательства по аренде", "40"),
        ("total", "Итого долгосрочные и краткосрочные обязательства по аренде", "101"),
    ):
        bindings.append(_bind("lease_liability", key, label))
        facts.append(
            _fact(key, "2015Q4", amount, f"review-ledger!{key}", "review-ledger")
        )
    result = _row(_debt(bindings, facts, periods), "2015Q4")
    assert (result["reason"], result["value"]) == ("ambiguous_composition", None)


def test_nearest_lease_heading_can_be_recorded_only_as_parent_label():
    bindings, facts, periods = _review_debt_book()
    label = "Обязательства по аренде"
    for key, parent in (
        ("long", "Долгосрочные обязательства"),
        ("short", "Short-term liabilities"),
    ):
        bindings.append(
            _bind(
                "lease_liability",
                key,
                label,
                debt_row_metadata={
                    "label_path_json": '["Баланс"]',
                    "parent_label": parent,
                },
            )
        )
        facts.append(
            _fact(key, "2015Q4", "20", f"review-ledger!{key}", "review-ledger")
        )
    result = _row(_debt(bindings, facts, periods), "2015Q4")
    assert (result["status"], result["value"]) == ("computed", Decimal(55))


@pytest.mark.parametrize("copy", [False, True])
@pytest.mark.parametrize("bad_normalized", [False, True])
def test_real_parquet_preserves_supported_raw_precision_at_million_scale(
    copy, bad_normalized
):
    from finance_analysis.adapters.storage.parquet_io import read_table, write_table

    raw = "2.123456789049"
    norm = "2123456.789149" if bad_normalized else "2123456.789049"
    if copy:
        bindings, facts, periods = _disclosure_chain(hops=2, alias_scaled=False)
        bindings[1].update(scale_factor=1_000_000)
        facts[1].update(value_dec=raw, value_raw=raw, normalized_value=norm)
        facts[0].update(value_dec=raw, value_raw="2,123456789049", normalized_value=raw)
        facts[-1].update(value_dec=raw, value_raw=raw, normalized_value=raw)
        expected = Decimal("2123460.789049")
    else:
        bindings, facts, periods = _review_debt_book()
        for row in bindings:
            if row["sheet"] == "review-ledger":
                row.update(unit="рублей")
        bindings.append(
            _bind(
                "lease_liability",
                "lease",
                "Итого обязательства по аренде",
                unit="млн руб.",
            )
        )
        facts.append(
            _fact(
                "lease",
                "2015Q4",
                norm,
                "review-ledger!K20",
                "review-ledger",
                value_dec=raw,
                value_raw=raw,
            )
        )
        expected = Decimal("2123471.789049")
    for fact in facts:
        number = fact.get("value_dec") or fact.get("normalized_value")
        fact.setdefault("value_raw", number)
        fact.setdefault("value_dec", number)
        fact.update(
            model_id="model",
            build_key="build",
            axis_kind="time",
            value_status="cached",
            normalized_value_supplied=True,
        )
    stored, _ = write_table("fact_observation", facts, build_key="build")
    decoded = read_table(stored)
    assert any(
        fact["value_dec"] == Decimal("2.1234567890") and fact["value_raw"] == raw
        for fact in decoded
    )
    axis = "notes" if copy else "review-ledger"
    result = next(
        row
        for row in _debt(bindings, decoded, periods)["rows"]
        if row["period_id"] == "2015Q4" and row["axis_id"] == axis
    )
    if bad_normalized:
        assert (result["reason"], result["value"]) == ("unit_unknown", None)
    else:
        assert (result["status"], result["value"]) == ("computed", expected)


def test_ifrs_current_and_noncurrent_lease_sections_are_distinct():
    bindings, facts, periods = _review_debt_book()
    for key, heading in (
        ("non-current", "Non-current liabilities"),
        ("current", "Current liabilities"),
    ):
        bindings.append(
            _bind(
                "lease_liability",
                key,
                "Lease liabilities",
                parent_label=heading,
            )
        )
        facts.append(
            _fact(key, "2015Q4", "20", f"review-ledger!{key}", "review-ledger")
        )
    result = _row(_debt(bindings, facts, periods), "2015Q4")
    assert (result["status"], result["value"]) == ("computed", Decimal(55))


@pytest.mark.parametrize("alongside", ["caption", "nested-heading"])
def test_alternate_meanings_of_current_do_not_change_lease_maturity(alongside):
    bindings, facts, periods = _review_debt_book()
    if alongside == "caption":
        long = _bind(
            "lease_liability",
            "long",
            "Long-term lease liabilities at current exchange rates",
        )
    else:
        long = _bind(
            "lease_liability",
            "long",
            "Lease liabilities",
            label_path=[
                "Long-term liabilities",
                "Current-year figures",
            ],
        )
    bindings.extend(
        [long, _bind("lease_liability", "short", "Short-term lease liabilities")]
    )
    for key in ("long", "short"):
        facts.append(
            _fact(key, "2015Q4", "20", f"review-ledger!{key}", "review-ledger")
        )
    result = _row(_debt(bindings, facts, periods), "2015Q4")
    assert (result["status"], result["value"]) == ("computed", Decimal(55))


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "short_label",
    [
        "Short-term lease liabilities (current portion of non-current lease liabilities)",
        "Current portion of non-current lease liabilities",
    ],
)
def test_current_portion_of_noncurrent_debt_is_short_term(short_label, reverse):
    bindings, facts, periods = _review_debt_book()
    for key, label in (
        (
            "long",
            "Long-term lease liabilities excluding current portion of non-current lease liabilities",
        ),
        ("short", short_label),
    ):
        bindings.append(_bind("lease_liability", key, label))
        facts.append(
            _fact(key, "2015Q4", "20", f"review-ledger!{key}", "review-ledger")
        )
    if reverse:
        bindings.reverse()
        facts.reverse()
    result = _row(_debt(bindings, facts, periods), "2015Q4")
    assert (result["status"], result["value"]) == ("computed", Decimal(55))


@pytest.mark.parametrize("divider", [" and ", "/", " & ", ", "])
def test_explicit_current_and_noncurrent_total_is_checked_against_parts(divider):
    bindings, facts, periods = _review_debt_book()
    for key, label, value in (
        ("lt", "Non-current lease liabilities", "20"),
        ("st", "Current lease liabilities", "20"),
        ("total", f"Total current{divider}non-current lease liabilities", "41"),
    ):
        bindings.append(_bind("lease_liability", key, label))
        facts.append(
            _fact(key, "2015Q4", value, f"review-ledger!{key}", "review-ledger")
        )
    result = _row(_debt(bindings, facts, periods), "2015Q4")
    assert (result["reason"], result["value"]) == ("ambiguous_composition", None)


@pytest.mark.parametrize(
    ("scale", "total", "expected", "reason"),
    [
        (None, 110, 115, None),
        ("unit", 110, None, "ambiguous_composition"),
        (None, 0, None, "ambiguous_composition"),
    ],
)
def test_fallback_lease_distinguishes_identity_placeholder_from_unit(
    scale, total, expected, reason
):
    bindings, facts, periods = _review_debt_book()
    for row in bindings:
        if row["sheet"] == "review-ledger":
            row.update(unit="рублей")
    bindings.append(
        _bind(
            "lease_liability",
            "total",
            "Итого обязательства по аренде",
            currency="RUB",
            scale_factor=1,
            scale=scale,
        )
    )
    facts.append(
        _fact("total", "2015Q4", str(total), "review-ledger!B8", "review-ledger")
    )
    for code, value in zip(("1", "2", "5", "9"), (60, 50, 5, 5), strict=True):
        row = f"account-{code}"
        bindings.append(
            _bind(
                "lease_liability",
                row,
                f"Расчёты по лизингу 76.07.{code}",
                unit="рублей",
            )
        )
        facts.append(
            _fact(row, "2015Q4", str(value), f"review-ledger!A{code}", "review-ledger")
        )
    result = _row(_debt(bindings, facts, periods), "2015Q4")
    assert (result["value"], result["reason"]) == (expected, reason)


def test_equal_raw_does_not_change_existing_copied_component_rendering():
    from finance_analysis.adapters.storage.parquet_io import read_table, write_table

    bindings, facts, periods = _disclosure_chain(hops=2, alias_scaled=False)
    for fact in facts:
        raw = fact.get("value_dec") or fact["normalized_value"]
        fact.setdefault("value_raw", raw)
        fact.setdefault("value_dec", raw)
        fact.update(
            model_id="model",
            build_key="build",
            axis_kind="time",
            value_status="cached",
            normalized_value_supplied=True,
        )
    stored, _ = write_table("fact_observation", facts, build_key="build")
    result = _debt(bindings, read_table(stored), periods)["rows"][0]
    part = next(
        part for part in result["components"] if part["role"] == "borrowings_lt"
    )
    assert part["value"] == "2000.0000000000"


def _citations(row, bindings, facts, periods):
    published, citations = _published(row, bindings, facts, periods)
    assert published["cell_ids"] == citations
    return citations


def _scope_book(group, separate, *, neighbor=False):
    bindings, facts, periods = _review_debt_book()
    headings = (group, separate)
    for row in bindings:
        if row["row_key"] == "review-ledger-lt":
            path = [group]
        elif row["row_key"] == "review-ledger-st":
            path = [separate]
        else:
            continue
        if neighbor:
            path = [*path, "Показатели соседнего блока"]
        row["label_path"] = path
        row["label_path_text"] = " › ".join([*path, row["label"]])
    bindings.append(
        _bind(
            "lease_liability",
            "lease",
            "Итого по аренде",
            label_path=[group, "Итого по аренде"],
            label_path_text=f"{group} › Итого по аренде",
        )
    )
    facts.append(_fact("lease", "2015Q4", "4", "review-ledger!K20", "review-ledger"))
    return bindings, facts, periods, headings


@pytest.mark.parametrize(
    ("group", "separate"),
    [
        (
            "Консолидированный отчёт о финансовом положении",
            "Отдельный отчет о финансовом положении",
        ),
        (
            "Бухгалтерский баланс (консолидированный)",
            "Бухгалтерский баланс (отдельный)",
        ),
        (
            "Отчёт о финансовом положении (консолидированный)",
            "Отчет о финансовом положении (отдельный)",
        ),
        (
            "Бухгалтерский баланс (индивидуальный)",
            "Консолидированный бухгалтерский баланс",
        ),
        (
            "Бухгалтерский баланс (неконсолидированный)",
            "Консолидированный отчёт о финансовом положении",
        ),
        (
            "Бухгалтерский баланс (не-консолидированный)",
            "Консолидированная финансовая отчётность",
        ),
        (
            "Consolidated statement of financial position",
            "Separate statement of financial position",
        ),
    ],
)
@pytest.mark.parametrize("neighbor", [False, True])
def test_report_qualifier_around_the_statement_name_keeps_perimeters_apart(
    group, separate, neighbor
):
    bindings, facts, periods, _headings = _scope_book(
        group, separate, neighbor=neighbor
    )
    row = _row(_debt(bindings, facts, periods), "2015Q4")
    assert (row["status"], row["reason"], row["value"]) == (
        "not_computed",
        "ambiguous_composition",
        None,
    )
    assert _citations(row, bindings, facts, periods) == []
    bindings.reverse()
    facts.reverse()
    again = _row(_debt(bindings, facts, periods), "2015Q4")
    assert (again["status"], again["reason"], again["value"]) == (
        row["status"],
        row["reason"],
        row["value"],
    )


@pytest.mark.parametrize(
    "heading",
    [
        "Консолидированный отчёт о финансовом положении",
        "Бухгалтерский баланс (консолидированный)",
        "Отчёт о финансовом положении",
        "Бухгалтерский баланс",
    ],
)
def test_one_detected_perimeter_or_a_plain_heading_still_sums_three_addresses(heading):
    bindings, facts, periods, _headings = _scope_book(heading, heading)
    row = _row(_debt(bindings, facts, periods), "2015Q4")
    assert (row["status"], row["value"]) == ("computed", Decimal(19))
    assert _citations(row, bindings, facts, periods) == [
        "review-ledger!K20",
        "review-ledger!K92",
        "review-ledger!K97",
    ]


def test_explicit_perimeter_still_wins_over_a_russian_statement_heading():
    bindings, facts, periods, _headings = _scope_book(
        "Отдельный отчет о финансовом положении",
        "Отдельный отчет о финансовом положении",
    )
    for row in bindings:
        if row["row_key"] in {"review-ledger-lt", "review-ledger-st", "lease"}:
            row["evidence"] = {"perimeter": "group"}
    row = _row(_debt(bindings, facts, periods), "2015Q4")
    assert (row["status"], row["value"]) == ("computed", Decimal(19))


@pytest.mark.parametrize(
    ("long_label", "short_label"),
    [
        (
            "Долгосрочные обязательства по аренде",
            "Краткосрочная часть долгосрочных обязательств по аренде",
        ),
        (
            "Долгосрочные обязательства по аренде за вычетом текущей части",
            "Текущая часть долгосрочных обязательств по аренде",
        ),
        (
            "Long-term lease liabilities excluding current portion",
            "Current portion of non-current lease liabilities",
        ),
    ],
)
def test_current_portion_is_short_even_when_the_underlying_debt_is_long(
    long_label, short_label
):
    bindings, facts, periods = _review_debt_book()
    for key, label, amount in (
        ("long", long_label, "60"),
        ("short", short_label, "40"),
    ):
        bindings.append(_bind("lease_liability", key, label))
        facts.append(
            _fact(key, "2015Q4", amount, f"review-ledger!{key}", "review-ledger")
        )
    bindings.reverse()
    facts.reverse()
    row = _row(_debt(bindings, facts, periods), "2015Q4")
    assert (row["status"], row["value"]) == ("computed", Decimal(115))
    lease = next(
        part for part in row["components"] if part["role"] == "lease_liability"
    )
    assert lease["value"] == "100"
    assert set(lease["cells"]) == {"review-ledger!long", "review-ledger!short"}


_LEASE_DEBT_SOURCES = {
    "review-ledger!K92",
    "review-ledger!K97",
    "review-ledger!long",
    "review-ledger!short",
}


def _lease_debt_sources(row):
    return {cell for part in row["components"] for cell in part["cells"]}


@pytest.mark.parametrize("prefix", ["", "— ", "Including ", "Of which: "])
def test_english_intro_prefix_keeps_both_lease_debt_parts(prefix):
    bindings, facts, periods = _review_debt_book()
    for key, label, amount in (
        ("long", "Long-term lease debt excluding current portion", "60"),
        ("short", prefix + "Current portion of long-term lease debt", "40"),
    ):
        bindings.append(_bind("lease_liability", key, label))
        facts.append(
            _fact(key, "2015Q4", amount, f"review-ledger!{key}", "review-ledger")
        )
    bindings.reverse()
    facts.reverse()
    row = _row(_debt(bindings, facts, periods), "2015Q4")
    assert (row["status"], row["value"]) == ("computed", Decimal(115))
    assert _lease_debt_sources(row) == _LEASE_DEBT_SOURCES


def test_long_lease_debt_without_excluded_portion_keeps_both_parts():
    bindings, facts, periods = _review_debt_book()
    for key, label, amount in (
        ("long", "Long-term lease debt", "60"),
        ("short", "Current portion of long-term lease debt", "40"),
    ):
        bindings.append(_bind("lease_liability", key, label))
        facts.append(
            _fact(key, "2015Q4", amount, f"review-ledger!{key}", "review-ledger")
        )
    bindings.reverse()
    facts.reverse()
    row = _row(_debt(bindings, facts, periods), "2015Q4")
    assert (row["status"], row["value"]) == ("computed", Decimal(115))
    assert _lease_debt_sources(row) == _LEASE_DEBT_SOURCES


def test_two_short_lease_disclosures_are_not_a_long_and_short_pair():
    bindings, facts, periods = _review_debt_book()
    for key, label, amount in (
        ("portion", "Текущая часть долгосрочных обязательств по аренде", "40"),
        ("short", "Краткосрочные обязательства по аренде", "15"),
    ):
        bindings.append(_bind("lease_liability", key, label))
        facts.append(
            _fact(key, "2015Q4", amount, f"review-ledger!{key}", "review-ledger")
        )
    row = _row(_debt(bindings, facts, periods), "2015Q4")
    assert (row["status"], row["reason"], row["value"]) == (
        "not_computed",
        "ambiguous_composition",
        None,
    )
    assert _citations(row, bindings, facts, periods) == []


@pytest.mark.parametrize(
    ("total_parent", "total_value", "lease_cells"),
    [
        (
            "Total lease debt (including current portion of long-term lease debt)",
            "100",
            ["План!C10"],
        ),
        (
            "Total lease debt excluding current portion of long-term lease debt",
            "60",
            ["План!C10", "План!C12"],
        ),
    ],
)
def test_duplicate_ifrs_lease_label_does_not_add_its_current_portion(
    total_parent,
    total_value,
    lease_cells,
):
    portion = "Of which: Current portion of long-term lease debt"
    label = "IFRS 16 lease liability"
    bindings = [
        _bind(
            "borrowings_lt",
            "lt",
            "Долгосрочные займы",
            is_primary=True,
            sheet="План",
            parent_label="Долгосрочные обязательства",
        ),
        _bind(
            "borrowings_st",
            "st",
            "Краткосрочные займы",
            is_primary=True,
            sheet="План",
            parent_label="Краткосрочные обязательства",
        ),
        _bind(
            "lease_liability",
            "lease-total",
            label,
            sheet="План",
            parent_label=total_parent,
            label_path=[total_parent, label],
            label_path_text=f"{total_parent} › {label}",
        ),
        _bind(
            "lease_liability",
            "lease-part",
            label,
            sheet="План",
            parent_label=portion,
            label_path=[portion, label],
            label_path_text=f"{portion} › {label}",
        ),
    ]
    facts = [
        _fact("lt", "2015Q4", "10", "План!C5", "План"),
        _fact("st", "2015Q4", "5", "План!C6", "План"),
        _fact("lease-total", "2015Q4", total_value, "План!C10", "План"),
        _fact("lease-part", "2015Q4", "40", "План!C12", "План"),
    ]
    periods = [_period("План", "2015Q4", END_OLD)]
    bindings.reverse()
    facts.reverse()
    row = _debt(bindings, facts, periods)["rows"][0]
    assert (row["status"], row["value"]) == ("computed", Decimal(115))
    lease = next(
        part for part in row["components"] if part["role"] == "lease_liability"
    )
    assert set(lease["cells"]) == set(lease_cells)
    assert set(_citations(row, bindings, facts, periods)) == {
        "План!C5",
        "План!C6",
        *lease_cells,
    }


@pytest.mark.parametrize(
    "total_parent",
    [
        "Total lease debt excluding the current portion of long-term lease debt",
        "Total lease debt not including the current portion of long-term lease debt",
        "Total lease debt not including current portion of long-term lease debt",
    ],
)
@pytest.mark.parametrize("reverse", [False, True])
def test_explicit_exclusion_keeps_the_separate_current_portion(total_parent, reverse):
    portion = "Of which: Current portion of long-term lease debt"
    label = "IFRS 16 lease liability"
    bindings = [
        _bind(
            "borrowings_lt",
            "lt",
            "Долгосрочные займы",
            is_primary=True,
            sheet="План",
            parent_label="Долгосрочные обязательства",
        ),
        _bind(
            "borrowings_st",
            "st",
            "Краткосрочные займы",
            is_primary=True,
            sheet="План",
            parent_label="Краткосрочные обязательства",
        ),
        _bind(
            "lease_liability",
            "lease-total",
            label,
            sheet="План",
            parent_label=total_parent,
            label_path=[total_parent, label],
            label_path_text=f"{total_parent} › {label}",
        ),
        _bind(
            "lease_liability",
            "lease-part",
            label,
            sheet="План",
            parent_label=portion,
            label_path=[portion, label],
            label_path_text=f"{portion} › {label}",
        ),
    ]
    facts = [
        _fact("lt", "2015Q4", "10", "План!C5", "План"),
        _fact("st", "2015Q4", "5", "План!C6", "План"),
        _fact("lease-total", "2015Q4", "60", "План!C10", "План"),
        _fact("lease-part", "2015Q4", "40", "План!C12", "План"),
    ]
    if reverse:
        bindings.reverse()
        facts.reverse()
    row = _debt(bindings, facts, [_period("План", "2015Q4", END_OLD)])["rows"][0]
    assert (row["status"], row["value"]) == ("computed", Decimal(115))
    lease = next(
        part for part in row["components"] if part["role"] == "lease_liability"
    )
    assert set(lease["cells"]) == {"План!C10", "План!C12"}


@pytest.mark.parametrize("reverse", [False, True])
def test_one_lease_total_does_not_replace_another_objects_parts(reverse):
    label = "IFRS 16 lease liability"
    headings = (
        ("buildings", "Total lease debt for buildings", "60", "План!C10"),
        (
            "equipment-short",
            "Current portion of long-term lease debt for equipment",
            "30",
            "План!C11",
        ),
        (
            "equipment-long",
            "Long-term lease debt excluding current portion for equipment",
            "10",
            "План!C12",
        ),
    )
    bindings = [
        _bind(
            "borrowings_lt",
            "lt",
            "Долгосрочные займы",
            is_primary=True,
            sheet="План",
            parent_label="Долгосрочные обязательства",
        ),
        _bind(
            "borrowings_st",
            "st",
            "Краткосрочные займы",
            is_primary=True,
            sheet="План",
            parent_label="Краткосрочные обязательства",
        ),
    ]
    facts = [
        _fact("lt", "2015Q4", "10", "План!C5", "План"),
        _fact("st", "2015Q4", "5", "План!C6", "План"),
    ]
    for key, parent, amount, cell in headings:
        bindings.append(
            _bind(
                "lease_liability",
                key,
                label,
                sheet="План",
                parent_label=parent,
                label_path=[parent, label],
                label_path_text=f"{parent} › {label}",
            )
        )
        facts.append(_fact(key, "2015Q4", amount, cell, "План"))
    if reverse:
        bindings.reverse()
        facts.reverse()
    row = _debt(bindings, facts, [_period("План", "2015Q4", END_OLD)])["rows"][0]
    assert (row["status"], row["value"]) == ("computed", Decimal(115))
    lease = next(
        part for part in row["components"] if part["role"] == "lease_liability"
    )
    assert set(lease["cells"]) == {"План!C10", "План!C11", "План!C12"}


@pytest.mark.parametrize("total", ["100", "90"])
def test_lease_total_is_counted_once_against_the_current_portion_breakdown(total):
    bindings, facts, periods = _review_debt_book()
    for key, label, amount in (
        ("long", "Долгосрочные обязательства по аренде за вычетом текущей части", "60"),
        ("short", "Краткосрочная часть долгосрочных обязательств по аренде", "40"),
        ("total", "Итого обязательства по аренде", total),
    ):
        bindings.append(_bind("lease_liability", key, label))
        facts.append(
            _fact(key, "2015Q4", amount, f"review-ledger!{key}", "review-ledger")
        )
    row = _row(_debt(bindings, facts, periods), "2015Q4")
    if total == "100":
        assert (row["status"], row["value"]) == ("computed", Decimal(115))
        lease = next(
            part for part in row["components"] if part["role"] == "lease_liability"
        )
        assert lease["value"] == "100"
        assert lease["cells"] == ["review-ledger!total"]
    else:
        assert (row["status"], row["reason"], row["value"]) == (
            "not_computed",
            "ambiguous_composition",
            None,
        )
        assert _citations(row, bindings, facts, periods) == []


def _lane_book(
    *,
    short_scenario="base",
    short_basis="period",
    short_source="inferred",
    extra_short=None,
):
    bindings = [
        _bind(
            "borrowings_lt",
            "lt",
            "Долгосрочные займы",
            is_primary=True,
            evidence={"scenario": "base", "period_basis": "period"},
        ),
        _bind(
            "borrowings_st",
            "st",
            "Краткосрочные займы",
            is_primary=True,
            source=short_source,
            evidence={"scenario": short_scenario, "period_basis": short_basis},
        ),
        _bind(
            "lease_liability",
            "lease",
            "Итого обязательства по аренде",
            is_primary=True,
            source="confirmed",
            evidence={"scenario": "base", "period_basis": "period"},
        ),
    ]
    facts = [
        _fact("lt", "2015Q4", "10", "Actual!D3", "Actual"),
        _fact("st", "2015Q4", "5", "Actual!D6", "Actual"),
        _fact("lease", "2015Q4", "4", "Actual!D9", "Actual"),
    ]
    if extra_short is not None:
        scenario, basis, amount = extra_short
        bindings.append(
            _bind(
                "borrowings_st",
                "st-alt",
                "Краткосрочные займы",
                evidence={"scenario": scenario, "period_basis": basis},
            )
        )
        facts.append(_fact("st-alt", "2015Q4", amount, "Actual!D7", "Actual"))
    periods = [_period("Actual", "2015Q4", END_OLD)]
    return bindings, facts, periods


def test_one_scenario_and_basis_still_sums_historical_debt():
    bindings, facts, periods = _lane_book()
    row = _debt(bindings, facts, periods)["rows"][0]
    assert (row["status"], row["value"]) == ("computed", Decimal(19))
    assert _citations(row, bindings, facts, periods) == [
        "Actual!D3",
        "Actual!D6",
        "Actual!D9",
    ]


def test_mixed_primary_scenarios_do_not_publish_a_sum_or_citations():
    bindings, facts, periods = _lane_book(short_scenario="alt")
    row = _debt(bindings, facts, periods)["rows"][0]
    assert (row["status"], row["reason"], row["value"]) == (
        "not_computed",
        "missing_component",
        None,
    )
    assert _citations(row, bindings, facts, periods) == []


def test_one_complete_target_scenario_uses_the_matching_alternative_row():
    bindings, facts, periods = _lane_book(
        short_scenario="alt", extra_short=("base", "period", "7")
    )
    row = _debt(bindings, facts, periods)["rows"][0]
    assert (row["status"], row["value"]) == ("computed", Decimal(21))
    assert _citations(row, bindings, facts, periods) == [
        "Actual!D3",
        "Actual!D7",
        "Actual!D9",
    ]


def test_confirmed_binding_is_kept_and_automatic_rows_match_its_scenario():
    bindings, facts, periods = _lane_book(
        short_scenario="alt",
        short_source="confirmed",
        extra_short=("base", "period", "7"),
    )
    row = _debt(bindings, facts, periods)["rows"][0]
    assert (row["status"], row["value"]) == ("computed", Decimal(21))
    cited = _citations(row, bindings, facts, periods)
    assert "Actual!D9" in cited
    assert "Actual!D6" not in cited


def test_two_complete_scenarios_stay_ambiguous():
    bindings, facts, periods = _lane_book()
    for concept, row, label, amount, cell in (
        ("borrowings_lt", "alt-lt", "Долгосрочные займы", "20", "Actual!E3"),
        ("borrowings_st", "alt-st", "Краткосрочные займы", "6", "Actual!E6"),
        (
            "lease_liability",
            "alt-lease",
            "Итого обязательства по аренде",
            "1",
            "Actual!E9",
        ),
    ):
        bindings.append(
            _bind(concept, row, label, is_primary=True, evidence={"scenario": "alt"})
        )
        facts.append(_fact(row, "2015Q4", amount, cell, "Actual"))
    row = _debt(bindings, facts, periods)["rows"][0]
    assert (row["status"], row["reason"], row["value"]) == (
        "not_computed",
        "ambiguous_composition",
        None,
    )
    assert _citations(row, bindings, facts, periods) == []


def test_period_basis_is_one_lane_for_the_whole_composition():
    bindings, facts, periods = _lane_book(short_basis="ytd")
    row = _debt(bindings, facts, periods)["rows"][0]
    assert (row["status"], row["reason"], row["value"]) == (
        "not_computed",
        "missing_component",
        None,
    )
    assert _citations(row, bindings, facts, periods) == []
    bindings, facts, periods = _lane_book(
        short_basis="ytd", extra_short=("base", "period", "7")
    )
    filled = _debt(bindings, facts, periods)["rows"][0]
    assert (filled["status"], filled["value"]) == ("computed", Decimal(21))
    assert "Actual!D6" not in _citations(filled, bindings, facts, periods)


def _lane_row(scenario, basis, concept, row, label, amount, cell, heading=None):
    path = [heading] if heading else []
    return (
        _bind(
            concept,
            row,
            label,
            is_primary=True,
            currency="RUB",
            unit="руб.",
            source="confirmed" if concept == "lease_liability" else "inferred",
            evidence={"scenario": scenario, "period_basis": basis},
            label_path=path,
            label_path_text=" › ".join([*path, label]) if path else label,
        ),
        _fact(row, "2015Q4", amount, cell, "План"),
    )


def _lane_composition(scenario, basis, heading, amounts, keys, cells):
    labels = (
        "Долгосрочные займы",
        "Краткосрочные займы",
        "Итого обязательства по аренде",
    )
    concepts = ("borrowings_lt", "borrowings_st", "lease_liability")
    bindings, facts = [], []
    for concept, label, key, amount, cell in zip(
        concepts, labels, keys, amounts, cells, strict=True
    ):
        binding, fact = _lane_row(
            scenario, basis, concept, key, label, amount, cell, heading
        )
        bindings.append(binding)
        facts.append(fact)
    return bindings, facts


def _plan_axis_book(parts):
    bindings, facts = [], []
    for part in parts:
        more_bindings, more_facts = part
        bindings.extend(more_bindings)
        facts.extend(more_facts)
    return bindings, facts, [_marked("План", "plan")]


def _assert_lane_published(bindings, facts, periods, value, cells):
    row = next(
        item
        for item in _debt(bindings, facts, periods)["rows"]
        if item["axis_id"] == "План"
    )
    published, citations = _published(row, bindings, facts, periods)
    assert (row["status"], row["value"]) == ("computed", value)
    assert set(citations) == set(cells)
    assert published["value"] == format(value, "f")
    assert published["cell_ids"] == citations
    return row


def _assert_lane_ambiguous(bindings, facts, periods):
    row = next(
        item
        for item in _debt(bindings, facts, periods)["rows"]
        if item["axis_id"] == "План"
    )
    published, citations = _published(row, bindings, facts, periods)
    assert (row["status"], row["reason"], row["value"]) == (
        "not_computed",
        "ambiguous_composition",
        None,
    )
    assert row["components"] == []
    assert (published["status"], published["reason"], published["value"]) == (
        "not_computed",
        "ambiguous_composition",
        None,
    )
    assert published["components"] == []
    assert published["cell_ids"] == citations == []


_SCENARIO_CELLS = (
    {
        "base": ("План!K92", "План!K97", "План!E118"),
        "group": ("План!C580", "План!C586", "План!C590"),
        "separate": ("План!H10", "План!H11", "План!H12"),
    },
    {
        "base": ("Ledger!B4", "Ledger!B8", "Ledger!B12"),
        "group": ("Group!N12", "Group!N18", "Group!N20"),
        "separate": ("Standalone!P3", "Standalone!P9", "Standalone!P15"),
    },
)
_GROUP_HEADING = "Консолидированный отчёт о финансовом положении"
_SEPARATE_HEADING = "Бухгалтерский баланс (отдельный)"


def _scenario_parts(cells):
    return (
        _lane_composition(
            "base",
            "period",
            None,
            ("10", "5", "4"),
            ("base-lt", "base-st", "base-lease"),
            cells["base"],
        ),
        _lane_composition(
            "alt",
            "period",
            _GROUP_HEADING,
            ("20", "6", "4"),
            ("group-lt", "group-st", "group-lease"),
            cells["group"],
        ),
        _lane_composition(
            "alt",
            "period",
            _SEPARATE_HEADING,
            ("30", "7", "4"),
            ("separate-lt", "separate-st", "separate-lease"),
            cells["separate"],
        ),
    )


def _reverse_rows(bindings, facts, periods, reversed_order, *, periods_too=False):
    if reversed_order:
        bindings.reverse()
        facts.reverse()
        if periods_too:
            periods.reverse()
    return bindings, facts, periods


@pytest.mark.parametrize(
    ("cells", "reversed_order"),
    [*((cells, False) for cells in _SCENARIO_CELLS), (_SCENARIO_CELLS[0], True)],
)
def test_one_phase_does_not_hide_an_ambiguous_scenario(cells, reversed_order):
    base, group, separate = _scenario_parts(cells)
    for part, cited, value in (
        (base, cells["base"], Decimal(19)),
        (group, cells["group"], Decimal(30)),
        (separate, cells["separate"], Decimal(41)),
    ):
        kept = _plan_axis_book([part])
        if reversed_order:
            kept[0].reverse()
            kept[1].reverse()
        _assert_lane_published(*kept, value, cited)
    alternatives = _plan_axis_book([group, separate])
    if reversed_order:
        alternatives[0].reverse()
        alternatives[1].reverse()
    _assert_lane_ambiguous(*alternatives)
    whole = _plan_axis_book([base, group, separate])
    if reversed_order:
        whole[0].reverse()
        whole[1].reverse()
    _assert_lane_ambiguous(*whole)


def test_complete_base_keeps_its_addresses_when_the_alternative_is_incomplete():
    cells = _SCENARIO_CELLS[0]
    base, _group, _separate = _scenario_parts(cells)
    binding, fact = _lane_row(
        "alt",
        "period",
        "borrowings_st",
        "alt-st",
        "Краткосрочные займы",
        "9",
        "План!C586",
        _GROUP_HEADING,
    )
    bindings, facts, periods = _plan_axis_book([base, ([binding], [fact])])
    row = _assert_lane_published(bindings, facts, periods, Decimal(19), cells["base"])
    assert "План!C586" not in _citations(row, bindings, facts, periods)


def _inferred_rows(specs):
    """Одна строка: концепт, ключ, подпись, сумма, адрес, ось, сценарий, основа, заголовок, primary."""

    bindings, facts, periods = [], [], []
    seen = set()
    markers = {}
    for (
        concept,
        key,
        label,
        amount,
        cell,
        axis,
        scenario,
        basis,
        heading,
        primary,
    ) in specs:
        path = [heading] if heading else []
        bindings.append(
            _bind(
                concept,
                key,
                label,
                is_primary=primary,
                currency="RUB",
                unit="руб.",
                source="inferred",
                evidence={"scenario": scenario, "period_basis": basis},
                label_path=path,
                label_path_text=" › ".join([*path, label]) if path else label,
            )
        )
        if amount is not None:
            facts.append(_fact(key, "2015Q4", amount, cell, axis))
        if axis not in seen:
            markers[axis] = None
            seen.add(axis)
        if axis == "Факт":
            markers[axis] = "actual"
        elif axis == "План":
            markers[axis] = "plan"
    for axis in seen:
        periods.append(_marked(axis, markers[axis]))
    return bindings, facts, periods


def _assert_axis(bindings, facts, periods, axis, value, cells):
    row = next(
        item
        for item in _debt(bindings, facts, periods)["rows"]
        if item["axis_id"] == axis
    )
    published, citations = _published(row, bindings, facts, periods)
    if value is None:
        assert (row["status"], row["reason"], row["value"]) == (
            "not_computed",
            "ambiguous_composition",
            None,
        )
        assert row["components"] == []
        assert published["components"] == []
        assert published["cell_ids"] == citations == []
        assert published["value"] is None
        return row
    assert (row["status"], row["value"]) == ("computed", value)
    assert set(citations) == set(cells)
    assert published["cell_ids"] == citations
    assert published["value"] == format(value, "f")
    return row


_CONFLICT_CELLS = (
    {
        "base_lt": "План!K92",
        "base_st": "План!K97",
        "base_lease": "План!E118",
        "alt_lt": "План!C580",
        "alt_st": "План!H11",
        "hist_lt": "План!B3",
        "hist_st": "План!B6",
        "hist_lease": "План!B9",
    },
    {
        "base_lt": "Ledger!D4",
        "base_st": "Ledger!D8",
        "base_lease": "Ledger!D12",
        "alt_lt": "Group!N3",
        "alt_st": "Standalone!P7",
        "hist_lt": "Ledger!E4",
        "hist_st": "Ledger!E8",
        "hist_lease": "Ledger!E12",
    },
)


def _base_and_split_alternative(cells, *, basis="period", alt_basis="period"):
    group = _GROUP_HEADING
    separate = _SEPARATE_HEADING
    return _inferred_rows(
        [
            (
                "borrowings_lt",
                "base-lt",
                "Долгосрочные займы",
                "10",
                cells["base_lt"],
                "План",
                "base",
                basis,
                None,
                True,
            ),
            (
                "borrowings_st",
                "base-st",
                "Краткосрочные займы",
                "5",
                cells["base_st"],
                "План",
                "base",
                basis,
                None,
                True,
            ),
            (
                "lease_liability",
                "base-lease",
                "Итого обязательства по аренде",
                "4",
                cells["base_lease"],
                "План",
                "base",
                basis,
                None,
                True,
            ),
            (
                "borrowings_lt",
                "alt-lt",
                "Долгосрочные займы",
                "20",
                cells["alt_lt"],
                "План",
                "alt",
                alt_basis,
                group,
                True,
            ),
            (
                "borrowings_st",
                "alt-st",
                "Краткосрочные займы",
                "7",
                cells["alt_st"],
                "План",
                "alt",
                alt_basis,
                separate,
                True,
            ),
        ]
    )


@pytest.mark.parametrize(
    ("cells", "reversed_order"),
    [*((cells, False) for cells in _CONFLICT_CELLS), (_CONFLICT_CELLS[0], True)],
)
def test_split_alternative_without_a_complete_set_keeps_the_base(cells, reversed_order):
    bindings, facts, periods = _reverse_rows(
        *_base_and_split_alternative(cells), reversed_order
    )
    cited = (cells["base_lt"], cells["base_st"], cells["base_lease"])
    _assert_axis(bindings, facts, periods, "План", Decimal(19), cited)
    alt_only = (
        [row for row in bindings if row["row_key"].startswith("alt-")],
        [row for row in facts if row["row_key"].startswith("alt-")],
        periods,
    )
    _assert_axis(*alt_only, "План", None, ())


@pytest.mark.parametrize(
    ("cells", "reversed_order"),
    [*((cells, False) for cells in _CONFLICT_CELLS), (_CONFLICT_CELLS[0], True)],
)
def test_split_period_basis_without_a_complete_set_keeps_the_other(
    cells, reversed_order
):
    bindings, facts, periods = _reverse_rows(
        *_base_and_split_alternative(cells, alt_basis="ytd"),
        reversed_order,
    )
    for row in bindings:
        if row["row_key"].startswith("alt-"):
            row["evidence"]["scenario"] = "base"
    cited = (cells["base_lt"], cells["base_st"], cells["base_lease"])
    _assert_axis(bindings, facts, periods, "План", Decimal(19), cited)


def test_candidate_rows_supply_the_base_when_primaries_have_no_date():
    cells = _CONFLICT_CELLS[1]
    bindings, facts, periods = _inferred_rows(
        [
            (
                "borrowings_lt",
                "primary-lt",
                "Долгосрочные займы",
                None,
                None,
                "План",
                "base",
                "period",
                None,
                True,
            ),
            (
                "borrowings_st",
                "primary-st",
                "Краткосрочные займы",
                None,
                None,
                "План",
                "base",
                "period",
                None,
                True,
            ),
            (
                "lease_liability",
                "primary-lease",
                "Итого обязательства по аренде",
                None,
                None,
                "План",
                "base",
                "period",
                None,
                True,
            ),
            (
                "borrowings_lt",
                "hist-lt",
                "Долгосрочные займы",
                "10",
                cells["hist_lt"],
                "План",
                "base",
                "period",
                None,
                False,
            ),
            (
                "borrowings_st",
                "hist-st",
                "Краткосрочные займы",
                "5",
                cells["hist_st"],
                "План",
                "base",
                "period",
                None,
                False,
            ),
            (
                "lease_liability",
                "hist-lease",
                "Итого обязательства по аренде",
                "4",
                cells["hist_lease"],
                "План",
                "base",
                "period",
                None,
                False,
            ),
            (
                "borrowings_lt",
                "alt-lt",
                "Долгосрочные займы",
                "20",
                cells["alt_lt"],
                "План",
                "alt",
                "period",
                _GROUP_HEADING,
                True,
            ),
            (
                "borrowings_st",
                "alt-st",
                "Краткосрочные займы",
                "7",
                cells["alt_st"],
                "План",
                "alt",
                "period",
                _SEPARATE_HEADING,
                True,
            ),
        ]
    )
    facts.reverse()
    bindings.reverse()
    cited = (cells["hist_lt"], cells["hist_st"], cells["hist_lease"])
    _assert_axis(bindings, facts, periods, "План", Decimal(19), cited)
    for cell in (cells["alt_lt"], cells["alt_st"]):
        assert cell not in _citations(
            next(
                row
                for row in _debt(bindings, facts, periods)["rows"]
                if row["axis_id"] == "План"
            ),
            bindings,
            facts,
            periods,
        )


_ARCHIVE_CELLS = (
    {
        "fact_lt": "Факт!K92",
        "fact_st": "Факт!K97",
        "lease": "Архив!E118",
        "plan_lt": "План!C580",
        "plan_st": "План!H11",
    },
    {
        "fact_lt": "Actual!B4",
        "fact_st": "Actual!B8",
        "lease": "Store!F2",
        "plan_lt": "Plan!N12",
        "plan_st": "Plan!P9",
    },
)


@pytest.mark.parametrize(
    ("cells", "reversed_order"),
    [*((cells, False) for cells in _ARCHIVE_CELLS), (_ARCHIVE_CELLS[0], True)],
)
def test_archive_keeps_complete_fact_when_plan_perimeters_do_not_form_a_set(
    cells, reversed_order
):
    bindings, facts, periods = _reverse_rows(
        *_inferred_rows(
            [
                (
                    "borrowings_lt",
                    "fact-lt",
                    "Долгосрочные займы",
                    "10",
                    cells["fact_lt"],
                    "Факт",
                    "base",
                    "period",
                    None,
                    True,
                ),
                (
                    "borrowings_st",
                    "fact-st",
                    "Краткосрочные займы",
                    "5",
                    cells["fact_st"],
                    "Факт",
                    "base",
                    "period",
                    None,
                    True,
                ),
                (
                    "lease_liability",
                    "lease",
                    "Итого обязательства по аренде",
                    "4",
                    cells["lease"],
                    "Архив",
                    "base",
                    "period",
                    None,
                    True,
                ),
                (
                    "borrowings_lt",
                    "plan-lt",
                    "Долгосрочные займы",
                    "20",
                    cells["plan_lt"],
                    "План",
                    "base",
                    "period",
                    _GROUP_HEADING,
                    True,
                ),
                (
                    "borrowings_st",
                    "plan-st",
                    "Краткосрочные займы",
                    "7",
                    cells["plan_st"],
                    "План",
                    "base",
                    "period",
                    _SEPARATE_HEADING,
                    True,
                ),
            ]
        ),
        reversed_order,
    )
    cited = (cells["fact_lt"], cells["fact_st"], cells["lease"])
    _assert_axis(bindings, facts, periods, "Архив", Decimal(19), cited)
    _assert_axis(bindings, facts, periods, "Факт", Decimal(19), cited)
    _assert_axis(bindings, facts, periods, "План", None, ())


def _basis_parts(cells):
    return (
        _lane_composition(
            "base",
            "period",
            None,
            ("10", "5", "4"),
            ("period-lt", "period-st", "period-lease"),
            cells["period"],
        ),
        _lane_composition(
            "base",
            "ytd",
            _GROUP_HEADING,
            ("20", "6", "4"),
            ("ytd-group-lt", "ytd-group-st", "ytd-group-lease"),
            cells["group"],
        ),
        _lane_composition(
            "base",
            "ytd",
            _SEPARATE_HEADING,
            ("30", "7", "4"),
            ("ytd-separate-lt", "ytd-separate-st", "ytd-separate-lease"),
            cells["separate"],
        ),
    )


_BASIS_CELLS = (
    {
        "period": ("План!A3", "План!A6", "План!A9"),
        "group": ("План!G3", "План!G6", "План!G9"),
        "separate": ("План!S3", "План!S6", "План!S9"),
    },
    {
        "period": ("Ledger!C4", "Ledger!C8", "Ledger!C12"),
        "group": ("Group!Q12", "Group!Q18", "Group!Q20"),
        "separate": ("Standalone!R3", "Standalone!R9", "Standalone!R15"),
    },
)


@pytest.mark.parametrize(
    ("cells", "reversed_order"),
    [*((cells, False) for cells in _BASIS_CELLS), (_BASIS_CELLS[0], True)],
)
def test_one_scenario_does_not_hide_an_ambiguous_period_basis(cells, reversed_order):
    period, group, separate = _basis_parts(cells)
    for part, cited, value in (
        (period, cells["period"], Decimal(19)),
        (group, cells["group"], Decimal(30)),
        (separate, cells["separate"], Decimal(41)),
    ):
        kept = _plan_axis_book([part])
        if reversed_order:
            kept[0].reverse()
            kept[1].reverse()
        _assert_lane_published(*kept, value, cited)
    conflicting = _plan_axis_book([group, separate])
    if reversed_order:
        conflicting[0].reverse()
        conflicting[1].reverse()
    _assert_lane_ambiguous(*conflicting)
    whole = _plan_axis_book([period, group, separate])
    if reversed_order:
        whole[0].reverse()
        whole[1].reverse()
    _assert_lane_ambiguous(*whole)


def _marked(axis, marker):
    period = _period(axis, "2015Q4", END_OLD)
    if marker is not None:
        period["marker_class"] = marker
    return period


def test_actual_and_plan_on_one_date_do_not_share_components():
    bindings, _facts, _periods = _lane_book()
    facts = [
        _fact("lt", "2015Q4", "10", "Actual!D3", "Actual"),
        _fact("st", "2015Q4", "5", "Plan!D6", "Plan"),
        _fact("lease", "2015Q4", "4", "Actual!D9", "Actual"),
    ]
    periods = [_marked("Actual", "actual"), _marked("Plan", "plan")]
    rows = _debt(bindings, facts, periods)["rows"]
    actual = next(row for row in rows if row["axis_id"] == "Actual")
    plan = next(row for row in rows if row["axis_id"] == "Plan")
    assert (actual["status"], actual["reason"], actual["value"]) == (
        "not_computed",
        "missing_component",
        None,
    )
    assert "Plan!D6" not in _citations(actual, bindings, facts, periods)
    assert (plan["status"], plan["reason"], plan["value"]) == (
        "not_computed",
        "missing_component",
        None,
    )
    plan_cells = _citations(plan, bindings, facts, periods)
    assert "Actual!D3" not in plan_cells and "Actual!D9" not in plan_cells


def test_two_actual_sheets_with_one_date_still_compose():
    bindings, _facts, _periods = _lane_book()
    bindings.append(
        _bind("borrowings_st", "st-2", "Краткосрочные займы", sheet="Ledger")
    )
    facts = [
        _fact("lt", "2015Q4", "10", "Actual!D3", "Actual"),
        _fact("st-2", "2015Q4", "5", "Ledger!D6", "Ledger"),
        _fact("lease", "2015Q4", "4", "Actual!D9", "Actual"),
    ]
    periods = [_marked("Actual", "actual"), _marked("Ledger", "actual")]
    row = next(
        item
        for item in _debt(bindings, facts, periods)["rows"]
        if item["axis_id"] == "Actual"
    )
    assert (row["status"], row["value"]) == ("computed", Decimal(19))
    assert set(_citations(row, bindings, facts, periods)) == {
        "Actual!D3",
        "Ledger!D6",
        "Actual!D9",
    }


@pytest.mark.parametrize("marker", ["other", "legacy", None])
def test_unknown_column_marker_does_not_split_an_old_export(marker):
    bindings, _facts, _periods = _lane_book()
    facts = [
        _fact("lt", "2015Q4", "10", "Actual!D3", "Actual"),
        _fact("st", "2015Q4", "5", "Legacy!D6", "Legacy"),
        _fact("lease", "2015Q4", "4", "Actual!D9", "Actual"),
    ]
    periods = [
        _marked("Actual", marker),
        _marked("Legacy", "other" if marker is None else marker),
    ]
    row = next(
        item
        for item in _debt(bindings, facts, periods)["rows"]
        if item["axis_id"] == "Actual"
    )
    assert (row["status"], row["value"]) == ("computed", Decimal(19))
    assert "Legacy!D6" in _citations(row, bindings, facts, periods)


def test_equal_actual_and_plan_amounts_are_not_glued_together():
    bindings, facts, periods = _lane_book()
    periods = [_marked("Actual", "actual"), _marked("Plan", "plan")]
    facts.append(_fact("st", "2015Q4", "5", "Plan!D6", "Plan"))
    rows = _debt(bindings, facts, periods)["rows"]
    actual = next(row for row in rows if row["axis_id"] == "Actual")
    plan = next(row for row in rows if row["axis_id"] == "Plan")
    assert (actual["status"], actual["value"]) == ("computed", Decimal(19))
    assert "Plan!D6" not in _citations(actual, bindings, facts, periods)
    assert plan["value"] != Decimal(19)
    assert "Actual!D3" not in _citations(plan, bindings, facts, periods)


def test_estimate_column_is_not_an_actual_component():
    bindings, _facts, _periods = _lane_book()
    facts = [
        _fact("lt", "2015Q4", "10", "Actual!D3", "Actual"),
        _fact("st", "2015Q4", "5", "Estimate!D6", "Estimate"),
        _fact("lease", "2015Q4", "4", "Actual!D9", "Actual"),
    ]
    periods = [_marked("Actual", "actual"), _marked("Estimate", "estimate")]
    actual = next(
        row
        for row in _debt(bindings, facts, periods)["rows"]
        if row["axis_id"] == "Actual"
    )
    assert (actual["status"], actual["reason"], actual["value"]) == (
        "not_computed",
        "missing_component",
        None,
    )
    assert "Estimate!D6" not in _citations(actual, bindings, facts, periods)


def _phased_inputs(components):
    """Строки одной даты на разных осях. marker=None — ось без явной фазы."""

    bindings = []
    facts = []
    periods = []
    seen = set()
    for row, concept, label, axis, marker, amount, cell in components:
        bindings.append(
            _bind(
                concept,
                row,
                label,
                is_primary=True,
                source="confirmed" if concept == "lease_liability" else "inferred",
            )
        )
        facts.append(_fact(row, "2015Q4", amount, cell, axis))
        if axis not in seen:
            periods.append(_marked(axis, marker))
            seen.add(axis)
    return bindings, facts, periods


@pytest.mark.parametrize(
    ("other_sheet", "other_marker"), [("План", "plan"), ("Прогноз", "estimate")]
)
def test_unmarked_axis_does_not_sum_different_explicit_phases(
    other_sheet, other_marker
):
    bindings, facts, periods = _phased_inputs(
        [
            (
                "lt",
                "borrowings_lt",
                "Долгосрочные займы",
                "Факт",
                "actual",
                "10",
                "Факт!D3",
            ),
            (
                "st",
                "borrowings_st",
                "Краткосрочные займы",
                other_sheet,
                other_marker,
                "5",
                f"{other_sheet}!D6",
            ),
            (
                "lease",
                "lease_liability",
                "Итого обязательства по аренде",
                "Архив",
                None,
                "4",
                "Архив!D9",
            ),
        ]
    )
    rows = _debt(bindings, facts, periods)["rows"]
    archive = next(row for row in rows if row["axis_id"] == "Архив")
    assert (archive["status"], archive["reason"], archive["value"]) == (
        "not_computed",
        "missing_component",
        None,
    )
    assert _citations(archive, bindings, facts, periods) == []
    for axis in ("Факт", other_sheet):
        row = next(item for item in rows if item["axis_id"] == axis)
        assert (row["status"], row["reason"], row["value"]) == (
            "not_computed",
            "missing_component",
            None,
        )
        assert _citations(row, bindings, facts, periods) == []


def test_unmarked_axis_keeps_a_single_explicit_phase():
    bindings, facts, periods = _phased_inputs(
        [
            (
                "lt",
                "borrowings_lt",
                "Долгосрочные займы",
                "Факт",
                "actual",
                "10",
                "Факт!D3",
            ),
            (
                "st",
                "borrowings_st",
                "Краткосрочные займы",
                "Факт2",
                "actual",
                "5",
                "Факт2!D6",
            ),
            (
                "lease",
                "lease_liability",
                "Итого обязательства по аренде",
                "Архив",
                None,
                "4",
                "Архив!D9",
            ),
        ]
    )
    rows = _debt(bindings, facts, periods)["rows"]
    cited = {"Факт!D3", "Факт2!D6", "Архив!D9"}
    for axis in ("Факт", "Факт2", "Архив"):
        row = next(item for item in rows if item["axis_id"] == axis)
        assert (row["status"], row["value"]) == ("computed", Decimal(19))
        assert set(_citations(row, bindings, facts, periods)) == cited


def test_unmarked_axis_uses_the_one_complete_phase_and_drops_the_other():
    bindings, facts, periods = _phased_inputs(
        [
            (
                "lt",
                "borrowings_lt",
                "Долгосрочные займы",
                "Факт",
                "actual",
                "10",
                "Факт!D3",
            ),
            (
                "st",
                "borrowings_st",
                "Краткосрочные займы",
                "Факт2",
                "actual",
                "5",
                "Факт2!D6",
            ),
            (
                "st-plan",
                "borrowings_st",
                "Краткосрочные займы",
                "План",
                "plan",
                "9",
                "План!D6",
            ),
            (
                "lease",
                "lease_liability",
                "Итого обязательства по аренде",
                "Архив",
                None,
                "4",
                "Архив!D9",
            ),
        ]
    )
    archive = next(
        row
        for row in _debt(bindings, facts, periods)["rows"]
        if row["axis_id"] == "Архив"
    )
    assert (archive["status"], archive["value"]) == ("computed", Decimal(19))
    cited = set(_citations(archive, bindings, facts, periods))
    assert cited == {"Факт!D3", "Факт2!D6", "Архив!D9"}
    assert "План!D6" not in cited


def test_unmarked_axis_does_not_pick_between_two_complete_phases():
    bindings, facts, periods = _phased_inputs(
        [
            (
                "lt",
                "borrowings_lt",
                "Долгосрочные займы",
                "Факт",
                "actual",
                "10",
                "Факт!D3",
            ),
            (
                "st",
                "borrowings_st",
                "Краткосрочные займы",
                "Факт",
                "actual",
                "5",
                "Факт!D6",
            ),
            (
                "lt-plan",
                "borrowings_lt",
                "Долгосрочные займы",
                "План",
                "plan",
                "20",
                "План!D3",
            ),
            (
                "st-plan",
                "borrowings_st",
                "Краткосрочные займы",
                "План",
                "plan",
                "6",
                "План!D6",
            ),
            (
                "lease",
                "lease_liability",
                "Итого обязательства по аренде",
                "Архив",
                None,
                "4",
                "Архив!D9",
            ),
        ]
    )
    archive = next(
        row
        for row in _debt(bindings, facts, periods)["rows"]
        if row["axis_id"] == "Архив"
    )
    assert (archive["status"], archive["reason"], archive["value"]) == (
        "not_computed",
        "ambiguous_composition",
        None,
    )
    assert _citations(archive, bindings, facts, periods) == []


def _neutral_phase_book(cells):
    """Факт и два полных плана одной даты. Аренда на «Архиве» без фазы и периметра."""

    group = "Консолидированная отчётность"
    separate = "Отдельная отчётность"
    rows = [
        (
            "fact-lt",
            "borrowings_lt",
            "Долгосрочные займы",
            None,
            "Факт",
            "actual",
            "10",
            cells["fact_lt"],
        ),
        (
            "fact-st",
            "borrowings_st",
            "Краткосрочные займы",
            None,
            "Факт",
            "actual",
            "5",
            cells["fact_st"],
        ),
        (
            "group-lt",
            "borrowings_lt",
            "Долгосрочные займы",
            group,
            "Консолидация",
            "plan",
            "20",
            cells["group_lt"],
        ),
        (
            "group-st",
            "borrowings_st",
            "Краткосрочные займы",
            group,
            "Консолидация",
            "plan",
            "6",
            cells["group_st"],
        ),
        (
            "separate-lt",
            "borrowings_lt",
            "Долгосрочные займы",
            separate,
            "Отдельный",
            "plan",
            "30",
            cells["separate_lt"],
        ),
        (
            "separate-st",
            "borrowings_st",
            "Краткосрочные займы",
            separate,
            "Отдельный",
            "plan",
            "7",
            cells["separate_st"],
        ),
        (
            "lease",
            "lease_liability",
            "Итого обязательства по аренде",
            "Архив",
            "Архив",
            None,
            "4",
            cells["lease"],
        ),
    ]
    bindings, facts, periods = [], [], []
    seen = set()
    for row, concept, label, heading, axis, marker, amount, cell in rows:
        path = [heading] if heading else []
        bindings.append(
            _bind(
                concept,
                row,
                label,
                is_primary=True,
                currency="RUB",
                unit="руб.",
                source="confirmed" if concept == "lease_liability" else "inferred",
                label_path=path,
                label_path_text=" › ".join([*path, label]) if path else label,
            )
        )
        facts.append(_fact(row, "2015Q4", amount, cell, axis))
        if axis not in seen:
            periods.append(_marked(axis, marker))
            seen.add(axis)
    return bindings, facts, periods


def _kept(bindings, facts, periods, keys, axes):
    return (
        [row for row in bindings if row["row_key"] in keys],
        [row for row in facts if row["row_key"] in keys],
        [row for row in periods if row["axis_id"] in axes],
    )


def _assert_published(bindings, facts, periods, axis, value, cells):
    row = next(
        item
        for item in _debt(bindings, facts, periods)["rows"]
        if item["axis_id"] == axis
    )
    published, citations = _published(row, bindings, facts, periods)
    assert (row["status"], row["value"]) == ("computed", value)
    assert set(_citations(row, bindings, facts, periods)) == set(cells)
    assert published["value"] == format(value, "f")
    assert published["cell_ids"] == citations
    assert set(citations) == set(cells)
    return row


_PHASE_CELLS = (
    {
        "fact_lt": "Факт!K92",
        "fact_st": "Факт!K97",
        "group_lt": "Консолидация!C580",
        "group_st": "Консолидация!C586",
        "separate_lt": "Отдельный!H10",
        "separate_st": "Отдельный!H11",
        "lease": "Архив!E118",
    },
    {
        "fact_lt": "Ledger!B4",
        "fact_st": "Ledger!B8",
        "group_lt": "Group!N12",
        "group_st": "Group!N18",
        "separate_lt": "Standalone!P3",
        "separate_st": "Standalone!P9",
        "lease": "Archive!F2",
    },
)


@pytest.mark.parametrize(
    ("cells", "reversed_order"),
    [*((cells, False) for cells in _PHASE_CELLS), (_PHASE_CELLS[0], True)],
)
def test_unmarked_axis_does_not_hide_an_ambiguous_phase(cells, reversed_order):
    bindings, facts, periods = _reverse_rows(
        *_neutral_phase_book(cells), reversed_order, periods_too=True
    )
    alone = (
        (
            "Факт",
            Decimal(19),
            ("fact-lt", "fact-st", "lease"),
            ("Факт", "Архив"),
            (cells["fact_lt"], cells["fact_st"], cells["lease"]),
        ),
        (
            "Консолидация",
            Decimal(30),
            ("group-lt", "group-st", "lease"),
            ("Консолидация", "Архив"),
            (cells["group_lt"], cells["group_st"], cells["lease"]),
        ),
        (
            "Отдельный",
            Decimal(41),
            ("separate-lt", "separate-st", "lease"),
            ("Отдельный", "Архив"),
            (cells["separate_lt"], cells["separate_st"], cells["lease"]),
        ),
    )
    for axis, value, keys, axes, cited in alone:
        kept = _kept(bindings, facts, periods, set(keys), set(axes))
        _assert_published(*kept, axis, value, cited)

    rows = _debt(bindings, facts, periods)["rows"]
    fact = next(row for row in rows if row["axis_id"] == "Факт")
    assert (fact["status"], fact["value"]) == ("computed", Decimal(19))
    fact_cells = {cells["fact_lt"], cells["fact_st"], cells["lease"]}
    assert set(_citations(fact, bindings, facts, periods)) == fact_cells
    cited_components = {
        cell for part in fact["components"] for cell in part.get("cells", [])
    }
    assert cited_components == fact_cells

    archive = next(row for row in rows if row["axis_id"] == "Архив")
    assert (archive["status"], archive["reason"], archive["value"]) == (
        "not_computed",
        "ambiguous_composition",
        None,
    )
    assert archive["components"] == []
    published, citations = _published(archive, bindings, facts, periods)
    assert (published["status"], published["reason"], published["value"]) == (
        "not_computed",
        "ambiguous_composition",
        None,
    )
    assert published["components"] == []
    assert published["cell_ids"] == citations == []
    for axis in ("Консолидация", "Отдельный"):
        plan = next(row for row in rows if row["axis_id"] == axis)
        assert (plan["status"], plan["reason"], plan["value"]) == (
            "not_computed",
            "ambiguous_composition",
            None,
        )
        assert plan["components"] == []
        assert _citations(plan, bindings, facts, periods) == []


@pytest.mark.parametrize("prefix", ["Из них: ", "В том числе: ", "в том числе "])
def test_lease_portion_after_an_introductory_phrase_stays_short(prefix):
    bindings, facts, periods = _review_debt_book()
    short_label = prefix + "Текущая часть долгосрочных обязательств по аренде"
    for key, label, amount in (
        ("long", "Долгосрочные обязательства по аренде", "60"),
        ("short", short_label, "40"),
    ):
        bindings.append(_bind("lease_liability", key, label))
        facts.append(
            _fact(key, "2015Q4", amount, f"review-ledger!{key}", "review-ledger")
        )
    row = _row(_debt(bindings, facts, periods), "2015Q4")
    assert (row["status"], row["value"]) == ("computed", Decimal(115))
    lease = next(
        part for part in row["components"] if part["role"] == "lease_liability"
    )
    assert lease["value"] == "100"
    assert set(lease["cells"]) == {"review-ledger!long", "review-ledger!short"}


def test_introductory_phrase_inside_a_long_lease_label_does_not_drop_its_term():
    bindings, facts, periods = _review_debt_book()
    for key, label, amount in (
        (
            "long",
            "Долгосрочные обязательства по аренде (из них: текущая часть долгосрочных обязательств по аренде)",
            "60",
        ),
        ("short", "Краткосрочные обязательства по аренде", "40"),
    ):
        bindings.append(_bind("lease_liability", key, label))
        facts.append(
            _fact(key, "2015Q4", amount, f"review-ledger!{key}", "review-ledger")
        )
    row = _row(_debt(bindings, facts, periods), "2015Q4")
    assert (row["status"], row["value"]) == ("computed", Decimal(115))
    lease = next(
        part for part in row["components"] if part["role"] == "lease_liability"
    )
    assert set(lease["cells"]) == {"review-ledger!long", "review-ledger!short"}


def test_formula_sourced_from_another_phase_is_not_short_term_debt():
    bindings, _facts, _periods = _lane_book()
    facts = [
        _fact("lt", "2015Q4", "10", "Actual!D3", "Actual"),
        _fact("st", "2015Q4", "5", "Actual!D6", "Actual", value_source_cell="Plan!D6"),
        _fact("lease", "2015Q4", "4", "Actual!D9", "Actual"),
        _fact("st-plan", "2015Q4", "5", "Plan!D6", "Plan"),
    ]
    bindings.append(_bind("borrowings_st", "st-plan", "Краткосрочные займы"))
    periods = [_marked("Actual", "actual"), _marked("Plan", "plan")]
    actual = next(
        row
        for row in _debt(bindings, facts, periods)["rows"]
        if row["axis_id"] == "Actual"
    )
    assert (actual["status"], actual["reason"], actual["value"]) == (
        "not_computed",
        "missing_component",
        None,
    )
    cited = _citations(actual, bindings, facts, periods)
    assert "Plan!D6" not in cited
    assert "Actual!D6" not in cited


def _path_rows(items):
    """items: key, concept, label, amount, cell, path."""

    bindings, facts = [], []
    for key, concept, label, amount, cell, path in items:
        bindings.append(
            _bind(
                concept,
                key,
                label,
                is_primary=True,
                currency="RUB",
                unit="руб.",
                source="inferred",
                label_path=path,
                label_path_text=" › ".join([*path, label]),
            )
        )
        facts.append(_fact(key, "2015Q4", amount, cell, "План"))
    return bindings, facts, [_marked("План", "plan")]


@pytest.mark.parametrize(
    "heading",
    [
        "Консолидированная финансовая отчётность с отдельным приложением",
        "Consolidated financial statements with a separate appendix",
        "Консолидированная финансовая отчётность",
        "Consolidated financial statements",
    ],
)
def test_appendix_word_does_not_change_the_statement_perimeter(heading):
    bindings, facts, periods = _path_rows(
        [
            ("lt", "borrowings_lt", "Долгосрочные займы", "10", "План!C2", [heading]),
            ("st", "borrowings_st", "Краткосрочные займы", "5", "План!C3", [heading]),
            (
                "lease",
                "lease_liability",
                "Обязательство по аренде",
                "4",
                "План!C4",
                ["Консолидированная финансовая отчётность"],
            ),
        ]
    )
    row = next(
        item
        for item in _debt(bindings, facts, periods)["rows"]
        if item["axis_id"] == "План"
    )
    assert (row["status"], row["reason"], row["value"]) == (
        "computed",
        None,
        Decimal(19),
    )
    assert _citations(row, bindings, facts, periods) == [
        "План!C2",
        "План!C3",
        "План!C4",
    ]


@pytest.mark.parametrize(
    "heading",
    [
        "Consolidated and non-consolidated financial statements",
        "Consolidated and non\u2011consolidated financial statements",
        "Consolidated and non consolidated financial statements",
        "Консолидированная и не\u2011консолидированная финансовая отчётность",
    ],
)
def test_mixed_statement_heading_rejects_every_hyphen_and_space(heading):
    path = [heading]
    bindings, facts, periods = _path_rows(
        [
            ("lt", "borrowings_lt", "Долгосрочные займы", "10", "План!C2", path),
            ("st", "borrowings_st", "Краткосрочные займы", "5", "План!C3", path),
            (
                "lease",
                "lease_liability",
                "Обязательство по аренде",
                "4",
                "План!C4",
                path,
            ),
        ]
    )
    row = next(
        item
        for item in _debt(bindings, facts, periods)["rows"]
        if item["axis_id"] == "План"
    )
    assert (row["status"], row["reason"], row["value"]) == (
        "not_computed",
        "ambiguous_composition",
        None,
    )
    assert _citations(row, bindings, facts, periods) == []


@pytest.mark.parametrize(
    ("heading", "reversed_order"),
    [
        ("Консолидированная и отдельная финансовая отчётность", False),
        ("Consolidated and separate financial statements", False),
        ("Консолидированная и отдельная финансовая отчётность", True),
    ],
)
def test_mixed_report_heading_does_not_join_a_marked_neighbor(heading, reversed_order):
    bindings, facts, periods = _path_rows(
        [
            ("lt", "borrowings_lt", "Долгосрочные займы", "10", "План!K92", [heading]),
            ("st", "borrowings_st", "Краткосрочные займы", "5", "План!K97", [heading]),
            (
                "lease",
                "lease_liability",
                "Итого обязательства по аренде",
                "4",
                "План!E118",
                ["Консолидированный отчёт о финансовом положении"],
            ),
        ]
    )
    if reversed_order:
        bindings.reverse()
        facts.reverse()
    row = next(
        item
        for item in _debt(bindings, facts, periods)["rows"]
        if item["axis_id"] == "План"
    )
    assert row["value"] is None
    assert row["status"] == "not_computed"
    assert _citations(row, bindings, facts, periods) == []


@pytest.mark.parametrize("reversed_order", [False, True])
def test_two_mixed_headings_do_not_form_one_report(reversed_order):
    first = "Консолидированная и отдельная финансовая отчётность"
    second = "Отдельная и консолидированная финансовая отчётность"
    bindings, facts, periods = _path_rows(
        [
            ("lt", "borrowings_lt", "Долгосрочные займы", "10", "План!K92", [first]),
            (
                "lease",
                "lease_liability",
                "Итого обязательства по аренде",
                "4",
                "План!E118",
                [first],
            ),
            ("st", "borrowings_st", "Краткосрочные займы", "5", "План!K97", [second]),
        ]
    )
    if reversed_order:
        bindings.reverse()
        facts.reverse()
    row = next(
        item
        for item in _debt(bindings, facts, periods)["rows"]
        if item["axis_id"] == "План"
    )
    assert row["value"] is None
    assert row["status"] == "not_computed"
    assert row["reason"] == "ambiguous_composition"
    assert _citations(row, bindings, facts, periods) == []


def test_child_section_still_proves_perimeter_under_a_mixed_parent():
    parent = "Консолидированная и отдельная финансовая отчётность"
    child = "Консолидированный отчёт о финансовом положении"
    bindings, facts, periods = _path_rows(
        [
            (
                "lt",
                "borrowings_lt",
                "Долгосрочные займы",
                "10",
                "План!K92",
                [parent, child],
            ),
            (
                "st",
                "borrowings_st",
                "Краткосрочные займы",
                "5",
                "План!K97",
                [parent, child],
            ),
            (
                "lease",
                "lease_liability",
                "Итого обязательства по аренде",
                "4",
                "План!E118",
                [parent, child],
            ),
        ]
    )
    row = next(
        item
        for item in _debt(bindings, facts, periods)["rows"]
        if item["axis_id"] == "План"
    )
    assert (row["status"], row["value"]) == ("computed", Decimal(19))
    assert set(_citations(row, bindings, facts, periods)) == {
        "План!K92",
        "План!K97",
        "План!E118",
    }


def test_complete_report_survives_a_neighboring_incomplete_mixed_row():
    mixed = "Консолидированная и отдельная финансовая отчётность"
    group = "Консолидированный отчёт о финансовом положении"
    bindings, facts, periods = _path_rows(
        [
            ("lt", "borrowings_lt", "Долгосрочные займы", "10", "План!K92", [group]),
            ("st", "borrowings_st", "Краткосрочные займы", "5", "План!K97", [group]),
            (
                "lease",
                "lease_liability",
                "Итого обязательства по аренде",
                "4",
                "План!E118",
                [group],
            ),
            ("extra", "borrowings_st", "Краткосрочные займы", "9", "План!H11", [mixed]),
        ]
    )
    facts.reverse()
    bindings.reverse()
    row = next(
        item
        for item in _debt(bindings, facts, periods)["rows"]
        if item["axis_id"] == "План"
    )
    assert (row["status"], row["value"]) == ("computed", Decimal(19))
    assert set(_citations(row, bindings, facts, periods)) == {
        "План!K92",
        "План!K97",
        "План!E118",
    }


@pytest.mark.parametrize(
    "false_heading",
    [
        "Отдельный балансовый счёт",
        "Консолидированная балансовая стоимость",
    ],
)
def test_balance_adjective_does_not_override_the_parent_report(false_heading):
    parent = "Бухгалтерский баланс"
    bindings, facts, periods = _path_rows(
        [
            (
                "lt",
                "borrowings_lt",
                "Долгосрочные займы",
                "10",
                "План!K92",
                [parent, false_heading],
            ),
            (
                "st",
                "borrowings_st",
                "Краткосрочные займы",
                "5",
                "План!K97",
                [parent, false_heading],
            ),
            (
                "lease",
                "lease_liability",
                "Итого обязательства по аренде",
                "4",
                "План!E118",
                [parent, false_heading],
            ),
        ]
    )
    row = next(
        item
        for item in _debt(bindings, facts, periods)["rows"]
        if item["axis_id"] == "План"
    )
    assert (row["status"], row["value"]) == ("computed", Decimal(19))
    assert set(_citations(row, bindings, facts, periods)) == {
        "План!K92",
        "План!K97",
        "План!E118",
    }


_CONSOLIDATED = "Консолидированная финансовая отчётность"
_ACCOUNT_SECTION = "Бухгалтерский баланс — отдельный балансовый счёт"


def _plan_debt(bindings, facts, periods):
    return next(
        item
        for item in _debt(bindings, facts, periods)["rows"]
        if item["axis_id"] == "План"
    )


@pytest.mark.parametrize(
    ("lease_heading", "value"),
    [
        (_CONSOLIDATED, Decimal(19)),
        ("Бухгалтерский баланс (отдельный)", None),
    ],
)
def test_separate_account_section_keeps_the_parent_perimeter(lease_heading, value):
    loans = [_CONSOLIDATED, _ACCOUNT_SECTION, "Примечание 7"]
    bindings, facts, periods = _path_rows(
        [
            ("lt", "borrowings_lt", "Долгосрочные займы", "10", "План!C2", loans),
            ("st", "borrowings_st", "Краткосрочные займы", "5", "План!C3", loans),
            (
                "lease",
                "lease_liability",
                "Итого обязательства по аренде",
                "4",
                "План!C4",
                [lease_heading],
            ),
        ]
    )
    row = _plan_debt(bindings, facts, periods)
    if value is None:
        assert (row["status"], row["reason"], row["value"]) == (
            "not_computed",
            "ambiguous_composition",
            None,
        )
        assert row["components"] == []
        assert _citations(row, bindings, facts, periods) == []
        return
    assert (row["status"], row["value"]) == ("computed", value)
    assert set(_citations(row, bindings, facts, periods)) == {
        "План!C2",
        "План!C3",
        "План!C4",
    }


@pytest.mark.parametrize(
    "subsection",
    [
        "Отдельный балансовый счёт",
        "Бухгалтерский баланс — отдельное приложение",
    ],
)
def test_account_and_appendix_headings_stay_inside_the_parent_report(subsection):
    loans = [_CONSOLIDATED, subsection]
    bindings, facts, periods = _path_rows(
        [
            ("lt", "borrowings_lt", "Долгосрочные займы", "10", "План!C2", loans),
            ("st", "borrowings_st", "Краткосрочные займы", "5", "План!C3", loans),
            (
                "lease",
                "lease_liability",
                "Итого обязательства по аренде",
                "4",
                "План!C4",
                [_CONSOLIDATED],
            ),
        ]
    )
    row = _plan_debt(bindings, facts, periods)
    assert (row["status"], row["value"]) == ("computed", Decimal(19))
    assert set(_citations(row, bindings, facts, periods)) == {
        "План!C2",
        "План!C3",
        "План!C4",
    }


def test_explicit_separate_balance_still_sets_its_own_perimeter():
    bindings, facts, periods = _path_rows(
        [
            (
                "lt",
                "borrowings_lt",
                "Долгосрочные займы",
                "10",
                "План!C2",
                [_CONSOLIDATED],
            ),
            (
                "st",
                "borrowings_st",
                "Краткосрочные займы",
                "5",
                "План!C3",
                [_CONSOLIDATED],
            ),
            (
                "lease",
                "lease_liability",
                "Итого обязательства по аренде",
                "4",
                "План!C4",
                ["Бухгалтерский баланс — отдельный"],
            ),
        ]
    )
    row = _plan_debt(bindings, facts, periods)
    assert (row["status"], row["reason"], row["value"]) == (
        "not_computed",
        "ambiguous_composition",
        None,
    )
    assert row["components"] == []
    assert _citations(row, bindings, facts, periods) == []


@pytest.mark.parametrize(
    ("group", "separate"),
    [
        (
            "Бухгалтерский баланс (отдельный)",
            "Консолидированный отчёт о финансовом положении",
        ),
        (
            "Отчёт о финансовом положении (отдельный)",
            "Consolidated statement of financial position",
        ),
        ("Separate statement of financial position", "Consolidated balance sheet"),
    ],
)
def test_real_statement_names_still_keep_perimeters_apart(group, separate):
    bindings, facts, periods = _path_rows(
        [
            ("lt", "borrowings_lt", "Долгосрочные займы", "10", "План!K92", [group]),
            ("st", "borrowings_st", "Краткосрочные займы", "5", "План!K97", [separate]),
            (
                "lease",
                "lease_liability",
                "Итого обязательства по аренде",
                "4",
                "План!E118",
                [group],
            ),
        ]
    )
    row = next(
        item
        for item in _debt(bindings, facts, periods)["rows"]
        if item["axis_id"] == "План"
    )
    assert (row["status"], row["reason"], row["value"]) == (
        "not_computed",
        "ambiguous_composition",
        None,
    )
    assert _citations(row, bindings, facts, periods) == []


@pytest.mark.parametrize(
    "prefix",
    [
        "в т.ч. ",
        "в т. ч. ",
        "— ",
        "- ",
        "включая ",
        "в том числе ",
        "Из них: ",
    ],
)
def test_prefixed_current_portion_stays_short_term(prefix):
    bindings, facts, periods = _review_debt_book()
    short = prefix + "Текущая часть долгосрочных обязательств по аренде"
    for key, label, amount in (
        ("long", "Долгосрочные обязательства по аренде", "60"),
        ("short", short, "40"),
    ):
        bindings.append(_bind("lease_liability", key, label))
        facts.append(
            _fact(key, "2015Q4", amount, f"review-ledger!{key}", "review-ledger")
        )
    bindings.reverse()
    facts.reverse()
    row = _row(_debt(bindings, facts, periods), "2015Q4")
    assert (row["status"], row["value"]) == ("computed", Decimal(115))
    lease = next(
        part for part in row["components"] if part["role"] == "lease_liability"
    )
    assert lease["value"] == "100"
    assert set(lease["cells"]) == {"review-ledger!long", "review-ledger!short"}


def test_two_prefixed_short_lease_amounts_do_not_sum_with_the_long_total():
    bindings, facts, periods = _review_debt_book()
    for key, label, amount in (
        ("portion", "в т.ч. Текущая часть долгосрочных обязательств по аренде", "40"),
        ("short", "включая Краткосрочные обязательства по аренде", "15"),
    ):
        bindings.append(_bind("lease_liability", key, label))
        facts.append(
            _fact(key, "2015Q4", amount, f"review-ledger!{key}", "review-ledger")
        )
    row = _row(_debt(bindings, facts, periods), "2015Q4")
    assert row["value"] != Decimal(70)
    assert (row["status"], row["reason"], row["value"]) == (
        "not_computed",
        "ambiguous_composition",
        None,
    )


def test_excluding_current_portion_stays_long_after_intro_prefixes():
    bindings, facts, periods = _review_debt_book()
    for key, label, amount in (
        ("long", "Долгосрочные обязательства по аренде за вычетом текущей части", "60"),
        ("short", "Краткосрочные обязательства по аренде", "40"),
    ):
        bindings.append(_bind("lease_liability", key, label))
        facts.append(
            _fact(key, "2015Q4", amount, f"review-ledger!{key}", "review-ledger")
        )
    row = _row(_debt(bindings, facts, periods), "2015Q4")
    assert (row["status"], row["value"]) == ("computed", Decimal(115))
    lease = next(
        part for part in row["components"] if part["role"] == "lease_liability"
    )
    assert set(lease["cells"]) == {"review-ledger!long", "review-ledger!short"}


_DEBT_CONCEPTS = ("borrowings_lt", "borrowings_st", "lease_liability")


def _mapped_debt_book():
    """База 10+5+4, полный альтернативный 20+6+4 и лишние краткосрочные 7."""

    group = "Консолидированный отчёт о финансовом положении"
    separate = "Бухгалтерский баланс (отдельный)"
    specs = [
        (
            "base-lt",
            "Долгосрочные займы",
            "1410",
            ["Базовый сценарий"],
            "10",
            "План!K92",
        ),
        (
            "base-st",
            "Краткосрочные займы",
            "1510",
            ["Базовый сценарий"],
            "5",
            "План!K97",
        ),
        (
            "base-lease",
            "Итого обязательства по аренде",
            None,
            ["Базовый сценарий"],
            "4",
            "План!E118",
        ),
        (
            "alt-lt",
            "Долгосрочные займы",
            "1410",
            ["Оптимистичный сценарий", group],
            "20",
            "План!C20",
        ),
        (
            "alt-st",
            "Краткосрочные займы",
            "1510",
            ["Оптимистичный сценарий", group],
            "6",
            "План!C26",
        ),
        (
            "alt-lease",
            "Итого обязательства по аренде",
            None,
            ["Оптимистичный сценарий", group],
            "4",
            "План!C30",
        ),
        (
            "alt-st-sep",
            "Краткосрочные займы",
            "1510",
            ["Оптимистичный сценарий", separate],
            "7",
            "План!H11",
        ),
    ]
    rows = []
    periods = {}
    for key, label, code, path, amount, _cell in specs:
        rows.append(
            {
                "kind": "fact",
                "binding_key": key,
                "row_key": key,
                "label": label,
                "line_code": code,
                "label_path": path,
                "parent_label": path[-1],
                "sheet": "План",
                "unit": "money",
            }
        )
        periods[key] = {("План", "2015Q4"): Decimal(amount)}
    return specs, rows, periods


def test_standard_mapping_excludes_a_second_complete_debt_alternative_from_the_plan():
    """Полный состав 30 внутри альтернативы не попадает в план рядом с базой.

    `_without_parts` снимает `is_primary` со сценария alt. Для займов и аренды
    `many_primaries_ok` ложно, поэтому `_settle_remaining_primaries` не оставляет
    две основные строки одного понятия. План берёт одну строку понятия.
    """

    specs, rows, series = _mapped_debt_book()
    assigned = assign_rows(rows, [], load_catalog(), periods=series)
    primaries: dict[str, list[str]] = {name: [] for name in _DEBT_CONCEPTS}
    for row in rows:
        item = assigned[row["binding_key"]]
        if item.is_primary and item.concept in primaries:
            primaries[item.concept].append(row["binding_key"])
    for concept, keys in primaries.items():
        assert len(keys) <= 1, (concept, keys)
    for key in ("alt-lt", "alt-st", "alt-lease", "alt-st-sep"):
        item = assigned[key]
        if item.concept in _DEBT_CONCEPTS:
            assert item.evidence.get("scenario") == "alt"
            assert item.is_primary is False

    bindings = []
    for row in rows:
        item = assigned[row["binding_key"]]
        bindings.append(
            {
                **row,
                "concept": item.concept,
                "effective_concept": item.concept,
                "status": item.status,
                "is_primary": item.is_primary,
                "source": item.source,
                "evidence": dict(item.evidence),
                "label_path_text": " › ".join([*row["label_path"], row["label"]]),
            }
        )
    plan = resolve_metric_plan(
        "total_debt",
        bindings,
        None,
        inputs={"all_of": _DEBT_CONCEPTS},
    )
    assert plan is not None
    owned = [item.concept for item in plan.inputs]
    assert len(owned) == len(set(owned))
    assert "alt-lt" not in {item.row_key for item in plan.inputs}
    kept = {row["row_key"] for row in bindings_for_plan(bindings, plan)}
    assert "base-lt" not in kept or "alt-lt" not in kept
    assert not {"alt-lt", "alt-st", "alt-lease"} <= kept
    facts = [
        _fact(key, "2015Q4", amount, cell, "План")
        for key, _label, _code, _path, amount, cell in specs
        if key in kept
    ]
    result = total_debt_result(
        facts=facts,
        bindings=[row for row in bindings if row["row_key"] in kept],
        periods=[_marked("План", "plan")],
        plan=plan,
    )
    cited = {
        cell
        for row in result["rows"]
        for part in row.get("components") or []
        for cell in part.get("cells") or []
    }
    assert "План!C20" not in cited
    assert "План!C26" not in cited
    assert "План!C30" not in cited
