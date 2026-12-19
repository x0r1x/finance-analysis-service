"""Ветви долга, доходности и денежного потока."""

from __future__ import annotations

from typing import Any

from finance_analysis.domain.calculation.cashflow.cash_flow import (
    net_cash_flow as period_net_cash_flow,
)
from finance_analysis.domain.calculation.cashflow.free_cash_flow import free_cash_flow
from finance_analysis.domain.calculation.cashflow.net_cash_flow import net_cash_flow
from finance_analysis.domain.calculation.returns import fcf_identity, project_return

from .selection_refuse import refuse_branch


def select_flow(
    metric: str,
    variant: str | None,
    common: dict,
    *,
    profile: dict | None,
    links: list[dict] | None,
    statement_sheets: frozenset[str] | None,
    plan: Any | None,
    definition: Any | None,
    composed: dict | None,
) -> dict | None:
    """Долг, NPV, IRR и денежный поток. Другая метрика сюда не входит."""

    if metric == "total_debt":
        from finance_analysis.domain.calculation.debt.total_debt import (
            total_debt_result,
        )

        return total_debt_result(
            facts=common["facts"],
            bindings=common["bindings"],
            periods=common["periods"],
            profile=profile,
            marker_class=common["marker_class"],
            plan=plan,
        )
    if metric == "debt_incl_off_balance":
        from finance_analysis.domain.calculation.debt.debt_incl_off_balance import (
            debt_incl_off_balance,
        )

        formula = None if composed is None else composed.get(metric)
        plus = formula.numerator.plus if formula is not None else ()
        return debt_incl_off_balance(
            components=plus,
            facts=common["facts"],
            bindings=common["bindings"],
            periods=common["periods"],
            absent=common["absent"],
            plan=plan,
        )
    if metric in {"npv", "irr"}:
        refused = refuse_branch(metric, definition, plan)
        if refused is not None:
            return refused
        return project_return(
            metric,
            facts=common["facts"],
            bindings=common["bindings"],
            periods=common["periods"],
            absent=common["absent"],
            plan=plan,
        )
    if metric == "fcff":
        refused = refuse_branch(metric, definition, plan)
        if refused is not None:
            return refused
        return free_cash_flow(
            facts=common["facts"],
            bindings=common["bindings"],
            periods=common["periods"],
            sign_convention=common.get("sign_convention") or "outflow_negative",
            absent=common.get("absent") or frozenset(),
            links=common.get("graph_links") if links is None else links,
            book=common.get("book_fcff") or [],
            statement_sheets=(
                statement_sheets
                if statement_sheets is not None
                else common.get("statement_sheets") or frozenset()
            ),
            plan=plan,
        )
    if metric == "ncf":
        return net_cash_flow(
            facts=common["facts"],
            bindings=common["bindings"],
            periods=common["periods"],
            absent=common.get("absent") or frozenset(),
            book=common.get("book_ncf") or [],
            statement_sheets=(
                statement_sheets
                if statement_sheets is not None
                else common.get("statement_sheets") or frozenset()
            ),
            plan=plan,
        )
    if metric == "ncf_period":
        return period_net_cash_flow(
            facts=common["facts"],
            bindings=common["bindings"],
            periods=common["periods"],
            sign_convention=common.get("sign_convention") or "outflow_negative",
            absent=common.get("absent") or frozenset(),
            plan=plan,
        )
    if metric == "fcf_identity":
        return fcf_identity(
            variant,
            facts=common["facts"],
            bindings=common["bindings"],
            periods=common["periods"],
            absent=common.get("absent") or frozenset(),
            sign_convention=common.get("sign_convention") or "outflow_negative",
            plan=plan,
        )
    return None
