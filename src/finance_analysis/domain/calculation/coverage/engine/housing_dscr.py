"""DSCR жилищного строительства: ряд интервалов по сальдо ОДДС и старшему долгу.

Пустая ячейка не становится нулём. Явный ноль остаётся нулём. Вариант pf этот модуль не считает.
"""

from __future__ import annotations

from decimal import (
    Decimal,
    localcontext,
)

from finance_analysis.domain.calculation.coverage.engine.metrics import quantize_ratio
from finance_analysis.domain.calculation.plan.metric_contract import (
    ConceptDependency,
    ConceptGroup,
    DynamicInputs,
    implements,
)
from finance_analysis.domain.mapping import aligned_keys

from .housing_interest import (
    amount,
    interest_addback,
    interest_addback_error,
    profile_flag_error,
)
from .housing_interest import attributed_cash as _attributed_cash
from .housing_interest import bound as _bound
from .housing_interest import cash_interest as _cash_interest
from .housing_interest import cash_interest_rows as _cash_interest_rows
from .housing_interest import compare_book as _compare_book
from .housing_interest import concept_amount as _concept_amount
from .housing_interest import draw_and_repay as _draw_and_repay
from .housing_interest import escrow_outside as _escrow_outside
from .housing_interest import is_cap as _is_cap
from .housing_interest import mixed as _mixed
from .housing_interest import named_flag as _named_flag
from .housing_interest import resolve_interest as _resolve_interest
from .housing_interest import role as _role
from .housing_interest import seniority as _seniority
from .housing_interest import sum_rows as _sum_rows

_NUMERATOR = ("cfo_statement", "cfi_statement", "financing_inflows")


_DEBT = frozenset(
    {
        "senior_principal",
        "senior_interest_paid",
        "principal",
        "interest",
        "debt_service",
    }
)


COMPOSITION = "cfo_statement + cfi_statement + financing_inflows / senior_principal + senior_interest_paid"


SERVICE_NOTE = " Реализация сервиса опубликованного определения, не воспроизведение закрытой модели банка."


DEFINITION_ID = "dscr.housing@service-v1"


METHODOLOGY = (
    "Вариант housing, не универсальный DSCR. "
    "DSCR интервала жилищного строительства: сальдо денежных потоков от текущих операций "
    "(cfo_statement) плюс сальдо от инвестиционных операций (cfi_statement) плюс поступления "
    "по финансовой деятельности (financing_inflows), делённые на погашение основного долга "
    "(senior_principal) и уплаченные проценты по несубординированным кредитам и займам "
    "(senior_interest_paid). Пустая ячейка не заменяется нулём." + SERVICE_NOTE
)


# interest_addback читает коды строк 4123 и 4224, отдельного понятия не добавляет.
# _denominator перебирает весь _DEBT, не только старшие имена формулы.
_HOUSING_DYNAMIC = DynamicInputs(
    groups=(
        ConceptGroup("оддс", _NUMERATOR),
        ConceptGroup(
            "старший долг",
            (
                "senior_principal",
                "senior_interest_paid",
                "principal",
                "interest",
                "debt_service",
            ),
        ),
    ),
    dependencies=(
        ConceptDependency("profile", "include_senior_fees", ("senior_fees",)),
        ConceptDependency("profile", "include_senior_swaps", ("senior_swaps",)),
    ),
)


@implements(
    "dscr",
    "dscr.housing",
    mode="dynamic",
    reason="флаги профиля меняют знаменатель",
    dynamic_inputs=_HOUSING_DYNAMIC,
    implementation_version="dscr.housing@1",
)
def housing_dscr(
    *,
    facts: list[dict],
    bindings: list[dict],
    periods: list[dict],
    sign_convention: str = "outflow_negative",
    absent: frozenset[str] = frozenset(),
    profile: dict | None = None,
    plan=None,
    _inside: bool = False,
) -> dict:
    flag = interest_addback(profile)
    fees = _named_flag(profile, "include_senior_fees")
    swaps = _named_flag(profile, "include_senior_swaps")
    broken = None
    if flag is None:
        broken = "interest_addback: true или false"
    elif fees is None:
        broken = "include_senior_fees: true или false"
    elif swaps is None:
        broken = "include_senior_swaps: true или false"
    if plan is not None:
        from finance_analysis.domain.calculation.plan.resolved_plan import (
            bindings_for_plan,
        )

        bindings = list(bindings_for_plan(bindings, plan))
    if broken:
        return {
            "metric": "dscr",
            "variant": "housing",
            "rows": [],
            "needs_input": [],
            "warnings": [],
            "status": "not_computed",
            "message": broken,
            "definition": DEFINITION_ID,
            "definition_source": "housing",
            "methodology": METHODOLOGY,
            "composition": COMPOSITION,
            "standard": "ОДДС",
        }
    if not _inside:
        from finance_analysis.domain.calculation.plan.execution_branches import (
            housing_branch,
            housing_values,
            run_branch,
        )

        opened = housing_branch(fees is True, swaps is True)
        return run_branch(
            opened,
            housing_values(flag is True, fees is True, swaps is True),
            facts,
            bindings,
            lambda: housing_dscr(
                facts=facts,
                bindings=bindings,
                periods=periods,
                sign_convention=sign_convention,
                absent=absent,
                profile=profile,
                plan=None,
                _inside=True,
            ),
            periods=periods,
        )
    aligned = aligned_keys(periods)
    rows = []
    warnings = []
    for period in periods:
        row, notes = _period_row(
            period,
            facts,
            bindings,
            aligned,
            sign_convention,
            absent,
            flag is True,
            fees is True,
            swaps is True,
        )
        rows.append(row)
        warnings.extend(notes)
    if any(row["status"] == "computed" for row in rows):
        status = "succeeded"
    elif rows:
        status = "not_computed"
    else:
        status = "missing_input"
    return {
        "metric": "dscr",
        "variant": "housing",
        "rows": rows,
        "needs_input": [],
        "warnings": warnings,
        "status": status,
        "definition": DEFINITION_ID,
        "definition_source": "housing",
        "methodology": METHODOLOGY,
        "composition": COMPOSITION,
    }


def collect_interval(period, facts, bindings, aligned, convention, absent) -> dict:
    """Потоки ОДДС и старшие обязательства интервала. Без возврата процентов, комиссий и свопов."""

    own = (period.get("axis_id"), period.get("period_id"))
    key = aligned.get(own, own)
    flows: dict[str, Decimal] = {}
    missing: list[str] = []
    cells: list[str] = []
    notes: list[str] = []
    from finance_analysis.domain.calculation.plan.execution_branches import claim

    for concept in _NUMERATOR:
        claim(concept)
        amount, found, hole = _concept_amount(
            _bound(bindings, concept, absent),
            facts,
            key,
            aligned,
            payment=False,
            convention=convention,
        )
        if hole or amount is None:
            missing.append(concept)
            continue
        flows[concept] = amount
        cells.extend(found)
        if concept == "financing_inflows":
            notes.append("financing_inflows_included")
    split: dict = {}
    denominator, denom_missing, denom_reason, denom_cells = _denominator(
        bindings, facts, key, aligned, convention, absent, split
    )
    missing.extend(denom_missing)
    cells.extend(denom_cells)
    return {
        "flows": flows,
        "missing": missing,
        "principal": split.get("senior_principal"),
        "interest": split.get("senior_interest_paid"),
        "denominator": denominator,
        "denom_reason": denom_reason,
        "cells": cells,
        "notes": notes,
    }


def _housing_addback(
    addback,
    bindings,
    facts,
    key,
    aligned,
    convention,
    absent,
    missing,
    components,
    cells,
    notes,
    numerator,
):
    addback_reason = None
    if addback:
        from finance_analysis.domain.calculation.plan.execution_branches import claim

        claim("interest")
        extra, extra_cells, addback_reason = _cash_interest(
            bindings, facts, key, aligned, convention, absent
        )
        if (
            addback_reason is None
            and extra is not None
            and "cfo_statement" not in missing
            and "cfi_statement" not in missing
        ):
            numerator += extra
            components["interest_addback"] = format(extra, "f")
            cells.extend(extra_cells)
    if _cash_interest_rows(bindings):
        notes.append("interest_inside_numerator")
    if addback_reason:
        notes.append(addback_reason)
    return numerator, addback_reason


def _housing_extras(
    fees,
    swaps,
    bindings,
    facts,
    key,
    aligned,
    convention,
    absent,
    missing,
    cells,
    components,
    denominator,
    denom_reason,
):
    from finance_analysis.domain.calculation.plan.execution_branches import claim

    for concept, enabled in (("senior_fees", fees), ("senior_swaps", swaps)):
        if not enabled:
            continue
        claim(concept)
        extra, problem, extra_cells = _attributed_cash(
            bindings, facts, key, aligned, convention, absent, concept
        )
        cells.extend(extra_cells)
        if problem == "missing":
            missing.append(concept)
        elif problem:
            denom_reason = denom_reason or problem
        elif extra is not None and denominator is not None:
            denominator += extra
            components[concept] = format(extra, "f")
    return denominator, denom_reason


def _housing_status(missing, addback_reason, denom_reason, denominator, numerator):
    if missing:
        return "not_computed", "missing_component", None
    if addback_reason:
        return "not_computed", addback_reason, None
    if denom_reason or denominator is None:
        return "not_computed", denom_reason or "seniority_unknown", None
    if denominator == 0:
        return "no_debt_service", "zero_denominator", None
    with localcontext() as ctx:
        ctx.prec = 38
        ctx.rounding = "ROUND_HALF_EVEN"
        value = quantize_ratio(numerator / denominator)
    return "computed", None, value


def _housing_components(components, collected, denominator, fees, swaps):
    if denominator is not None:
        components["denominator"] = format(denominator, "f")
    if collected["principal"] is not None:
        components["senior_principal"] = format(collected["principal"], "f")
    if collected["interest"] is not None:
        components["senior_interest_paid"] = format(collected["interest"], "f")


def _housing_composition(fees, swaps):
    den_names = ["senior_principal", "senior_interest_paid"]
    if fees:
        den_names.append("senior_fees")
    if swaps:
        den_names.append("senior_swaps")
    if fees or swaps:
        return "cfo_statement + cfi_statement + financing_inflows / " + " + ".join(
            den_names
        )
    return COMPOSITION


def _period_row(
    period,
    facts,
    bindings,
    aligned,
    convention,
    absent,
    addback: bool,
    fees: bool = False,
    swaps: bool = False,
):
    own = (period.get("axis_id"), period.get("period_id"))
    key = aligned.get(own, own)
    collected = collect_interval(period, facts, bindings, aligned, convention, absent)
    missing = list(collected["missing"])
    components: dict[str, object] = {
        name: format(amount, "f") for name, amount in collected["flows"].items()
    }
    cells = list(collected["cells"])
    notes = list(collected["notes"])
    numerator, addback_reason = _housing_addback(
        addback,
        bindings,
        facts,
        key,
        aligned,
        convention,
        absent,
        missing,
        components,
        cells,
        notes,
        sum(collected["flows"].values(), Decimal(0)),
    )
    denominator = collected["denominator"]
    denom_reason = collected["denom_reason"]
    denominator, denom_reason = _housing_extras(
        fees,
        swaps,
        bindings,
        facts,
        key,
        aligned,
        convention,
        absent,
        missing,
        cells,
        components,
        denominator,
        denom_reason,
    )
    if _draw_and_repay(bindings, facts, key, aligned, absent, denominator):
        notes.append("same_interval_draw_and_repay")
    if _escrow_outside(
        bindings, facts, key, aligned, absent, components.get("cfo_statement")
    ):
        notes.append("escrow_outside_cfads")
    numerator_ready = not any(concept in missing for concept in _NUMERATOR)
    status, reason, value = _housing_status(
        missing, addback_reason, denom_reason, denominator, numerator
    )
    _housing_components(components, collected, denominator, fees, swaps)
    composition = _housing_composition(fees, swaps)
    components["cells"] = cells
    _compare_book(
        notes,
        numerator if numerator_ready else None,
        value,
        bindings,
        facts,
        key,
        aligned,
        absent,
    )
    row = {
        "metric": "dscr",
        "variant": "housing",
        "period_id": period.get("period_id"),
        "axis_id": period.get("axis_id"),
        "value": value,
        "status": status,
        "reason": reason,
        "missing": missing,
        "definition": DEFINITION_ID,
        "methodology": METHODOLOGY,
        "composition": composition,
        "standard": "ОДДС",
        "components": components,
        "inputs": [*_NUMERATOR, "senior_principal", "senior_interest_paid"],
        "warnings": notes,
    }
    return row, [
        {"code": code, "params": {"period_id": period.get("period_id")}}
        for code in notes
    ]


def _denominator(bindings, facts, key, aligned, convention, absent, split=None):
    from finance_analysis.domain.calculation.plan.execution_branches import claim

    for concept in _DEBT:
        claim(concept)
    debt = [row for concept in _DEBT for row in _bound(bindings, concept, absent)]
    caps = [
        row
        for row in debt
        if _is_cap(row) and _seniority(row) == "senior" and not _mixed(row)
    ]
    senior = [
        row
        for row in debt
        if _seniority(row) == "senior"
        and _role(row)
        and not _is_cap(row)
        and not _mixed(row)
    ]
    mixed = [row for row in debt if _mixed(row) and _role(row) and not _is_cap(row)]
    parts = [row for row in senior if _role(row) in {"principal", "interest"}]
    totals = [row for row in senior if _role(row) == "total"]
    if parts:
        principal_rows = [row for row in parts if _role(row) == "principal"]
        interest_rows = [row for row in parts if _role(row) == "interest"]
        missing = []
        cells: list[str] = []
        principal, principal_cells, principal_hole = _sum_rows(
            principal_rows, facts, key, aligned, True, convention
        )
        cells.extend(principal_cells)
        if not principal_rows or principal_hole or principal is None:
            missing.append("senior_principal")
            principal = None
        interest, interest_cells, interest_missing = _resolve_interest(
            principal_rows, interest_rows, caps, facts, key, aligned, convention
        )
        cells.extend(interest_cells)
        if interest_missing:
            if not interest_rows and mixed and "senior_principal" not in missing:
                return None, [], "seniority_unsplit", cells
            missing.append("senior_interest_paid")
        if missing or principal is None or interest is None:
            return None, missing or ["senior_interest_paid"], None, cells
        if split is not None:
            split["senior_principal"] = principal
            split["senior_interest_paid"] = interest
        return principal + interest, [], None, cells
    if mixed and not totals:
        return None, [], "seniority_unsplit", []
    if totals:
        amount, cells, hole = _sum_rows(totals, facts, key, aligned, True, convention)
        if hole or amount is None:
            return None, ["senior_principal", "senior_interest_paid"], None, cells
        return amount, [], None, cells
    if debt:
        return None, [], "seniority_unknown", []
    return None, ["senior_principal", "senior_interest_paid"], None, []


bound = _bound


__all__ = [
    "COMPOSITION",
    "DEFINITION_ID",
    "METHODOLOGY",
    "SERVICE_NOTE",
    "amount",
    "bound",
    "collect_interval",
    "housing_dscr",
    "interest_addback",
    "interest_addback_error",
    "profile_flag_error",
]
