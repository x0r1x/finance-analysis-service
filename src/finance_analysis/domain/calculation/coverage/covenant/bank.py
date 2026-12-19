"""Составные коэффициенты среза 2: ковенантный DSCR, чистый долг и эскроу.

Арифметика только над привязанными строками. Чисел из профиля нет: оттуда
приходят состав числителя, знаменателя и окно.
"""

from __future__ import annotations

from typing import Any

from finance_analysis.domain.calculation.coverage.covenant.profile import LEASE_MODES
from finance_analysis.domain.calculation.coverage.engine.metrics import (
    ebitda_definition,
    methodology_block,
)
from finance_analysis.domain.calculation.plan.metric_contract import (
    ConceptDependency,
    ConceptGroup,
    DynamicInputs,
    implements,
)
from finance_analysis.domain.mapping import primaries as _primaries
from finance_analysis.domain.model_types import Composed, Side

from .bank_lease import BASIS_MISMATCH as _BASIS_MISMATCH
from .bank_lease import DEP_BASIS as _DEP_BASIS
from .bank_lease import DEPRECIATION_MISSING as _DEPRECIATION_MISSING
from .bank_lease import INTERNAL_ICR_NOTE as _INTERNAL_ICR_NOTE
from .bank_lease import LEASE_DOUBLE as _LEASE_DOUBLE
from .bank_lease import ROU_MIXED as _ROU_MIXED
from .bank_lease import STATEMENT as _STATEMENT
from .bank_lease import ask as _ask
from .bank_lease import bank_formula as _bank_formula
from .bank_lease import basis_conflict as _basis_conflict
from .bank_lease import denominator as _denominator
from .bank_lease import held as _held
from .bank_lease import icr_mode as _icr_mode
from .bank_lease import lease_double_counts as _lease_double_counts
from .bank_lease import reported_grains as _reported_grains
from .bank_lease import require_interest_expense as _require_interest_expense
from .bank_lease import standard_token as _standard_token
from .bank_lease import statement_terms as _statement_terms
from .bank_lease import value_basis as _value_basis
from .bank_score import bank_scored as _bank_scored

# Числитель и знаменатель bank_icr. EBIT код не подставляет.
_BANK_DYNAMIC = DynamicInputs(
    groups=(ConceptGroup("отчёт", ("ebitda", "interest")),),
    dependencies=(
        ConceptDependency(
            "standard",
            "ras",
            ("profit_from_sales", "depreciation_notes", "depreciation_rou"),
        ),
        ConceptDependency(
            "standard",
            "ifrs",
            ("ifrs_operating_profit", "depreciation_notes", "depreciation_rou"),
        ),
        ConceptDependency(
            "profile",
            "lease_mode",
            ("lease_interest", "lease_payments", "lease_principal"),
        ),
        ConceptDependency("profile", "finance_costs_confirmed", ("finance_costs",)),
    ),
)


@implements(
    "icr",
    "icr.bank",
    mode="dynamic",
    reason="стандарт и флаг аренды меняют числитель",
    dynamic_inputs=_BANK_DYNAMIC,
    implementation_version="icr.bank@1",
)
def bank_icr(
    *,
    facts: list[dict],
    bindings: list[dict],
    periods: list[dict],
    profile: dict | None = None,
    sign_convention: str = "outflow_negative",
    marker_class: str | None = None,
    absent: frozenset[str] = frozenset(),
    plan: Any | None = None,
) -> dict:
    """Внутренний профиль icr.bank. Поле regulatory_6960u всегда ложь."""

    if plan is not None:
        from finance_analysis.domain.calculation.plan.resolved_plan import (
            bindings_for_plan,
        )

        bindings = list(bindings_for_plan(bindings, plan))
    result = _bank_icr(
        facts=facts,
        bindings=bindings,
        periods=periods,
        profile=profile,
        sign_convention=sign_convention,
        marker_class=marker_class,
        absent=absent,
    )
    return {
        **result,
        "profile": "icr.bank",
        "regulatory_6960u": False,
        "profile_note": _INTERNAL_ICR_NOTE,
    }


def _bank_icr(
    *,
    facts: list[dict],
    bindings: list[dict],
    periods: list[dict],
    profile: dict | None = None,
    sign_convention: str = "outflow_negative",
    marker_class: str | None = None,
    absent: frozenset[str] = frozenset(),
) -> dict:
    """Внутренний профиль icr.bank. Не ICR по 6960-У и не ковенант договора.

    EBIT не подставляется. Окно LTM, квартал — только справочная строка.
    При пометке ras числитель — прибыль от продаж плюс амортизация ОС и НМА.
    Право пользования входит только по флагу include_rou_depreciation.
    При пометке ifrs к операционной прибыли добавляется и амортизация права пользования.
    """

    prepared = _bank_icr_ready(
        facts=facts,
        bindings=bindings,
        periods=periods,
        profile=profile,
        absent=absent,
    )
    if isinstance(prepared, dict):
        return prepared
    kind, mode, formula, warnings, dep_grains, primaries, names = prepared

    def _tail():
        from finance_analysis.domain.calculation.plan.execution_branches import claim

        for name in dict.fromkeys(names):
            claim(name)
        return _bank_scored(
            formula,
            names,
            warnings,
            dep_grains,
            mode,
            profile,
            primaries,
            facts,
            periods,
            sign_convention,
            marker_class,
        )

    from finance_analysis.domain.calculation.plan.execution_branches import (
        bank_values,
        branch_for,
        run_branch,
    )

    branch = branch_for("icr", variant="bank", profile=profile)
    if branch is None:
        return _tail()
    return run_branch(
        branch,
        bank_values(profile, kind, mode),
        facts,
        bindings,
        _tail,
        periods=periods,
    )


def _bank_icr_mode(profile):
    mode = _icr_mode(profile)
    if mode == "nominal":
        return None, _ask("icr", "lease_mode", "nominal")
    if mode not in LEASE_MODES:
        return None, _ask("icr", "lease_mode", "missing")
    if _denominator(profile) is not None and _standard_token(profile) is None:
        return None, _ask("icr", "lease_standard", "unknown")
    return mode, None


def _bank_dep_grains(kind, mode, profile, formula, terms, primaries, facts, periods):
    plus, minus = terms
    formula = Composed(Side(plus, minus), formula.denominator, formula.window)
    if _basis_conflict(kind, formula.denominator.plus[0], primaries):
        return None, None, _held("statement_basis_mismatch", _BASIS_MISMATCH)
    if _lease_double_counts(mode, profile):
        return None, None, _held("lease_ebitda_double_count", _LEASE_DOUBLE)
    dep_names = [name for name in (*plus, *minus) if name.startswith("depreciation_")]
    dep_grains = []
    for name in dep_names:
        basis = _value_basis(primaries[name])
        if basis is None:
            return None, None, _held("depreciation_basis_unknown", _DEP_BASIS)
        if basis == "annual":
            dep_grains.append({12})
            continue
        grains = _reported_grains(facts, primaries[name], periods)
        if not grains:
            if name == "depreciation_rou":
                return None, None, _held("depreciation_rou_unseparated", _ROU_MIXED)
            return None, None, _held("depreciation_missing", _DEPRECIATION_MISSING)
        dep_grains.append(grains)
    return formula, dep_grains, None


def _bank_icr_ready(*, facts, bindings, periods, profile, absent):
    kind = ebitda_definition(profile)
    stated = kind in _STATEMENT
    if not stated:
        blocked = methodology_block(profile, bindings, metric="icr", names=("ebitda",))
        if blocked:
            return blocked
    mode, blocked = _bank_icr_mode(profile)
    if blocked:
        return blocked
    primaries = _primaries(bindings, absent)
    terms = None
    if stated:
        terms, blocked = _statement_terms(kind, primaries, profile)
        if blocked:
            return blocked
    elif "ebitda" not in primaries:
        return _ask("icr", "ebitda", "concept_unknown")
    formula, warnings, problem = _bank_formula(primaries, mode, profile)
    if problem:
        return problem
    assert formula is not None
    dep_grains: list[set[int]] | None = None
    if terms:
        formula, dep_grains, blocked = _bank_dep_grains(
            kind, mode, profile, formula, terms, primaries, facts, periods
        )
        if blocked:
            return blocked
    if mode == "in_interest":
        blocked_mode = _require_interest_expense(
            profile, primaries, periods, formula.denominator.plus[0]
        )
        if blocked_mode:
            return blocked_mode
    names = [
        *formula.numerator.plus,
        *formula.numerator.minus,
        *formula.denominator.plus,
        *formula.denominator.minus,
    ]
    return kind, mode, formula, warnings, dep_grains, primaries, names


__all__ = [
    "bank_icr",
]
