"""Именованные ветви DSCR, арендного ICR и банковского ICR."""

from __future__ import annotations

from typing import Any

from finance_analysis.domain.calculation.coverage.covenant.bank import bank_icr
from finance_analysis.domain.calculation.coverage.covenant.profile import bank_requested
from finance_analysis.domain.calculation.coverage.covenant.reported import (
    reported_book_dscr,
)
from finance_analysis.domain.calculation.coverage.engine.icr_lease import (
    lease_interest_coverage,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import (
    calculate_coverage,
    calculate_dscr_pf,
    remembered,
)
from finance_analysis.domain.model_types import Composed

from .selection_refuse import refuse_branch, refused_covenant


def cover_lease(
    metric: str, common: dict, *, plan: Any | None, definition: Any | None
) -> dict:
    if definition is not None:
        from finance_analysis.domain.calculation.coverage.engine.icr_lease import (
            lease_branch_mode,
        )

        refused = refuse_branch(
            metric,
            definition,
            plan,
            lease_mode=lease_branch_mode(
                common["bindings"], common["absent"], plan=plan
            ),
        )
        if refused is not None:
            return refused
    return lease_interest_coverage(
        facts=common["facts"],
        bindings=common["bindings"],
        periods=common["periods"],
        sign_convention=common["sign_convention"],
        marker_class=common["marker_class"],
        absent=common["absent"],
        plan=plan,
    )


def cover_cash(
    metric: str,
    common: dict,
    *,
    plan: Any | None,
    definition: Any | None,
    cash_covenant_dscr,
) -> dict:
    refused = refuse_branch(metric, definition, plan, variant="cash_covenant")
    if refused is not None:
        return refused
    return cash_covenant_dscr(
        facts=common["facts"],
        bindings=common["bindings"],
        periods=common["periods"],
        sign_convention=common["sign_convention"],
        marker_class=common["marker_class"],
        absent=common["absent"],
        plan=plan,
    )


def cover_housing(
    metric: str,
    common: dict,
    *,
    profile: dict | None,
    plan: Any | None,
    definition: Any | None,
) -> dict:
    refused = refuse_branch(
        metric, definition, plan, variant="housing", profile=profile
    )
    if refused is not None:
        return refused
    from finance_analysis.domain.calculation.coverage.engine.housing_dscr import (
        housing_dscr,
    )

    return housing_dscr(
        facts=common["facts"],
        bindings=common["bindings"],
        periods=common["periods"],
        sign_convention=common.get("sign_convention") or "outflow_negative",
        absent=common.get("absent") or frozenset(),
        profile=profile,
        plan=plan,
    )


def cover_ocf(
    common: dict,
    *,
    profile: dict | None,
    profile_ref: str | None,
    composed: dict[str, Composed] | None,
    concepts: frozenset[str],
    money: frozenset[str],
    interest_order: dict | None,
    row_fallbacks: dict | None,
    aggregations,
    plan: Any | None,
    outflows: frozenset[str] | None,
    slots: tuple | None,
    dscr_ocf_covenant,
) -> dict:
    return dscr_ocf_covenant(
        facts=common["facts"],
        bindings=common["bindings"],
        periods=common["periods"],
        sign_convention=common["sign_convention"],
        marker_class=common["marker_class"],
        absent=common["absent"],
        profile=profile,
        profile_ref=profile_ref,
        default=(composed or {})["dscr.ocf_covenant"],
        concepts=concepts,
        money=money,
        interest_order=interest_order,
        row_fallbacks=row_fallbacks,
        composed=composed,
        aggregations=aggregations,
        plan=plan,
        outflows=outflows,
        slots=slots,
    )


def cover_corporate(
    common: dict,
    *,
    named: str | None,
    variant: str | None,
    profile: dict | None,
    profile_ref: str | None,
    composed: dict[str, Composed] | None,
    concepts: frozenset[str],
    money: frozenset[str],
    interest_order: dict | None,
    row_fallbacks: dict | None,
    aggregations,
    plan: Any | None,
    collect: list | None,
    outflows: frozenset[str] | None,
    slots: tuple | None,
    covenant_dscr,
) -> dict:
    attempt = covenant_dscr(
        facts=common["facts"],
        bindings=common["bindings"],
        periods=common["periods"],
        sign_convention=common["sign_convention"],
        marker_class=common["marker_class"],
        absent=common["absent"],
        profile=profile,
        profile_ref=profile_ref,
        default=(composed or {})["dscr.corporate_covenant"],
        concepts=concepts,
        money=money,
        interest_order=interest_order,
        row_fallbacks=row_fallbacks,
        composed=composed,
        aggregations=aggregations,
        plan=plan,
        outflows=outflows,
        slots=slots,
    )
    attempt_evidence = None
    if (
        collect is not None
        and plan is not None
        and getattr(plan, "status", None) in {"missing_input", "needs_input"}
        and attempt.get("status") in {"missing_input", "needs_input"}
    ):
        attempt_evidence = refused_covenant(
            plan,
            common["periods"],
            sign_convention=common["sign_convention"],
            marker_class=common["marker_class"],
            explicit_phases=bool(common.get("explicit_phases")),
        )
        collect.append(attempt_evidence)
    return reported_book_dscr(
        attempt,
        variant=named or variant or "corporate_covenant",
        facts=common["facts"],
        bindings=common["bindings"],
        periods=common["periods"],
        absent=common.get("absent") or frozenset(),
        plan=plan,
        collect=collect,
        attempt_evidence=attempt_evidence,
        sign_convention=common["sign_convention"],
        marker_class=common["marker_class"],
        explicit_phases=bool(common.get("explicit_phases")),
    )


def cover_pf(
    common: dict,
    *,
    profile: dict | None,
    interest_order: dict | None,
    row_fallbacks: dict | None,
    plan: Any | None,
    collect: list | None,
    definition: Any | None,
    slots: tuple | None,
    dscr_pf,
) -> dict:
    if collect is None:
        return dscr_pf(
            interest_order=interest_order,
            row_fallbacks=row_fallbacks,
            profile=profile,
            plan=plan,
            definition=definition,
            slots=slots,
            **common,
        )
    return remembered(
        calculate_dscr_pf(
            interest_order=interest_order,
            row_fallbacks=row_fallbacks,
            profile=profile,
            plan=plan,
            definition=definition,
            slots=slots,
            evidence=True,
            **common,
        ),
        collect,
    )


def cover_bank(
    metric: str,
    variant: str | None,
    common: dict,
    *,
    profile: dict | None,
    plan: Any | None,
    definition: Any | None,
) -> dict | None:
    if metric != "icr" or not bank_requested(variant, profile):
        return None
    refused = refuse_branch(metric, definition, plan, variant="bank", profile=profile)
    if refused is not None:
        return refused
    return bank_icr(
        facts=common["facts"],
        bindings=common["bindings"],
        periods=common["periods"],
        profile=profile,
        sign_convention=common["sign_convention"],
        marker_class=common["marker_class"],
        absent=common["absent"],
        plan=plan,
    )


def cover_composed(
    metric: str,
    common: dict,
    *,
    formula: Composed,
    profile: dict | None,
    aggregations,
    plan: Any | None,
    definition: Any | None,
    collect: list | None,
    outflows: frozenset[str] | None,
    slots: tuple | None,
    composed_ratio,
) -> dict:
    return composed_ratio(
        metric,
        formula,
        facts=common["facts"],
        bindings=common["bindings"],
        periods=common["periods"],
        sign_convention=common["sign_convention"],
        marker_class=common["marker_class"],
        absent=common["absent"],
        profile=profile,
        aggregations=aggregations,
        plan=plan,
        definition=definition,
        collect=collect,
        outflows=outflows,
        slots=slots,
    )


def cover_catalog(
    metric: str,
    variant: str | None,
    common: dict,
    *,
    profile: dict | None,
    interest_order: dict | None,
    row_fallbacks: dict | None,
    plan: Any | None,
    collect: list | None,
    definition: Any | None,
    slots: tuple | None,
    coverage_ratio,
) -> dict:
    attempt_evidence = None
    if collect is None:
        result = coverage_ratio(
            metric=metric,
            interest_order=interest_order,
            row_fallbacks=row_fallbacks,
            profile=profile,
            plan=plan,
            definition=definition,
            slots=slots,
            **common,
        )
    else:
        outcome = calculate_coverage(
            metric=metric,
            interest_order=interest_order,
            row_fallbacks=row_fallbacks,
            profile=profile,
            plan=plan,
            definition=definition,
            slots=slots,
            evidence=True,
            **common,
        )
        result = remembered(outcome, collect)
        attempt_evidence = outcome.evidence
    if metric != "dscr":
        return result
    return reported_book_dscr(
        result,
        variant=variant or "catalog",
        facts=common["facts"],
        bindings=common["bindings"],
        periods=common["periods"],
        absent=common.get("absent") or frozenset(),
        plan=plan,
        collect=collect,
        attempt_evidence=attempt_evidence,
        sign_convention=common["sign_convention"],
        marker_class=common["marker_class"],
        explicit_phases=bool(common.get("explicit_phases")),
    )


__all__ = [
    "cover_bank",
    "cover_cash",
    "cover_catalog",
    "cover_composed",
    "cover_corporate",
    "cover_housing",
    "cover_lease",
    "cover_ocf",
    "cover_pf",
]
