"""Ветви DSCR, ICR и составного коэффициента."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from finance_analysis.domain.calculation.coverage.covenant.profile import named_variant
from finance_analysis.domain.model_types import Composed

from .selection_named import (
    cover_bank,
    cover_cash,
    cover_catalog,
    cover_composed,
    cover_corporate,
    cover_housing,
    cover_lease,
    cover_ocf,
    cover_pf,
)


def select_cover(
    metric: str,
    variant: str | None,
    common: dict,
    *,
    profile: dict | None,
    profile_ref: str | None,
    composed: dict[str, Composed] | None,
    concepts: frozenset[str],
    money: frozenset[str],
    interest_order: dict | None,
    row_fallbacks: dict | None,
    aggregations: Mapping[str, str] | None,
    plan: Any | None,
    collect: list | None,
    definition: Any | None,
    outflows: frozenset[str] | None,
    slots: tuple | None,
    cash_covenant_dscr,
    composed_ratio,
    covenant_dscr,
    coverage_ratio,
    dscr_ocf_covenant,
    dscr_pf,
) -> dict:
    """Покрытие, арендный ICR и составная формула после ветвей потока."""

    if metric == "icr_lease":
        return cover_lease(metric, common, plan=plan, definition=definition)
    if metric == "dscr" and variant == "cash_covenant":
        return cover_cash(
            metric,
            common,
            plan=plan,
            definition=definition,
            cash_covenant_dscr=cash_covenant_dscr,
        )
    named = named_variant(profile)
    if metric == "dscr" and (named or variant) == "housing":
        return cover_housing(
            metric, common, profile=profile, plan=plan, definition=definition
        )
    if metric == "dscr" and (variant == "ocf_covenant" or named == "ocf_covenant"):
        return cover_ocf(
            common,
            profile=profile,
            profile_ref=profile_ref,
            composed=composed,
            concepts=concepts,
            money=money,
            interest_order=interest_order,
            row_fallbacks=row_fallbacks,
            aggregations=aggregations,
            plan=plan,
            outflows=outflows,
            slots=slots,
            dscr_ocf_covenant=dscr_ocf_covenant,
        )
    if metric == "dscr" and (
        variant == "corporate_covenant"
        or (named and composed is not None and f"dscr.{named}" in composed)
    ):
        return cover_corporate(
            common,
            named=named,
            variant=variant,
            profile=profile,
            profile_ref=profile_ref,
            composed=composed,
            concepts=concepts,
            money=money,
            interest_order=interest_order,
            row_fallbacks=row_fallbacks,
            aggregations=aggregations,
            plan=plan,
            collect=collect,
            outflows=outflows,
            slots=slots,
            covenant_dscr=covenant_dscr,
        )
    if metric == "dscr" and variant == "pf":
        return cover_pf(
            common,
            profile=profile,
            interest_order=interest_order,
            row_fallbacks=row_fallbacks,
            plan=plan,
            collect=collect,
            definition=definition,
            slots=slots,
            dscr_pf=dscr_pf,
        )
    banked = cover_bank(
        metric, variant, common, profile=profile, plan=plan, definition=definition
    )
    if banked is not None:
        return banked
    formula = None if composed is None else composed.get(metric)
    if formula is not None:
        return cover_composed(
            metric,
            common,
            formula=formula,
            profile=profile,
            aggregations=aggregations,
            plan=plan,
            definition=definition,
            collect=collect,
            outflows=outflows,
            slots=slots,
            composed_ratio=composed_ratio,
        )
    return cover_catalog(
        metric,
        variant,
        common,
        profile=profile,
        interest_order=interest_order,
        row_fallbacks=row_fallbacks,
        plan=plan,
        collect=collect,
        definition=definition,
        slots=slots,
        coverage_ratio=coverage_ratio,
    )


__all__ = ["select_cover"]
