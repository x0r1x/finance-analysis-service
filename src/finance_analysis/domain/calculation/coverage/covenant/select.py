"""Выбор ветви коэффициента."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from finance_analysis.domain.calculation.cashflow.cash_flow import (
    net_cash_flow as period_net_cash_flow,
)
from finance_analysis.domain.calculation.cashflow.free_cash_flow import free_cash_flow
from finance_analysis.domain.calculation.cashflow.net_cash_flow import net_cash_flow
from finance_analysis.domain.calculation.composed_ratio import (
    composed_ratio,
)
from finance_analysis.domain.calculation.composed_ratio import (
    composed_stop as _composed_stop,
)
from finance_analysis.domain.calculation.coverage.covenant.bank import bank_icr
from finance_analysis.domain.calculation.coverage.covenant.cash import (
    cash_covenant_dscr,
)
from finance_analysis.domain.calculation.coverage.covenant.profile import (
    bank_requested,
    named_variant,
)
from finance_analysis.domain.calculation.coverage.covenant.reported import (
    covenant_dscr,
    dscr_ocf_covenant,
    reported_book_dscr,
)
from finance_analysis.domain.calculation.coverage.engine.icr_lease import (
    lease_interest_coverage,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import (
    calculate_coverage,
    calculate_dscr_pf,
    coverage_ratio,
    dscr_pf,
    remembered,
)
from finance_analysis.domain.calculation.evidence.calculation_evidence import (
    EvidenceBook,
    PeriodResult,
)
from finance_analysis.domain.calculation.returns import fcf_identity, project_return
from finance_analysis.domain.model_types import Composed


def _refused_covenant(
    plan: Any,
    periods: list[dict],
    *,
    sign_convention: str,
    marker_class: str | None,
    explicit_phases: bool,
):
    """Отказ плана без прохода формулы. Основание — статус и недостающие понятия.

    Число не считается: в следе нет шага. Происхождение отказа — план, который
    уже решил, что вход отсутствует (https://www.w3.org/TR/prov-dm/).
    """

    from finance_analysis.domain.calculation.plan.metric_contract import REGISTRY

    needs = tuple(getattr(plan, "needs_input", ()) or ())
    subjects = tuple(str(item.subject) for item in needs if getattr(item, "subject", None))
    reasons = tuple(dict.fromkeys(str(item.reason) for item in needs if getattr(item, "reason", None)))
    reason = reasons[0] if len(reasons) == 1 else None
    status = str(plan.status)
    recorded = []
    for period in list(periods) or [None]:
        period_id = None if period is None else period.get("period_id")
        axis_id = None if period is None else period.get("axis_id")
        label = "" if period_id is None else str(period_id)
        recorded.append(
            PeriodResult(
                axis_id=None if axis_id is None else str(axis_id),
                period_id=None if period_id is None else str(period_id),
                status=status,
                reason=reason,
                value=None,
                numerator=None,
                denominator=None,
                steps=(),
                missing_concepts=((label, subjects),) if subjects else (),
            )
        )
    book = EvidenceBook(
        metric="dscr",
        sign_convention=sign_convention,
        marker_class=marker_class,
        explicit_phases=explicit_phases,
        plan_content_sha256=getattr(plan, "content_sha256", None),
        semantic_model_version=getattr(plan, "semantic_model_version", None),
        periods=recorded,
    )
    return book.freeze("not_run", REGISTRY[("dscr", "dscr.corporate_covenant")].implementation_version)


def select_ratio(
    metric: str,
    variant: str | None,
    common: dict,
    *,
    profile: dict | None,
    profile_ref: str | None,
    composed: dict[str, Composed],
    concepts: frozenset[str],
    money: frozenset[str],
    interest_order: dict | None = None,
    row_fallbacks: dict | None = None,
    links: list[dict] | None = None,
    statement_sheets: frozenset[str] | None = None,
    aggregations: Mapping[str, str] | None = None,
    plan: Any | None = None,
    collect: list | None = None,
    definition: Any | None = None,
    outflows: frozenset[str] | None = None,
    slots: tuple | None = None,
) -> dict:
    """Именованный вариант профиля считает свою формулу на любом типе книги.

    Без имени корпоративный тип остаётся на `corporate_covenant`, остальные — на своей формуле.
    """

    if definition is not None and plan is not None and (
        (getattr(plan, "semantic_model_version", None) or "")
        != (getattr(definition, "semantic_model_version", None) or "")
    ):
        # Прямой вызов не обходит сверку версии. Составной путь сверяет её ещё раз.
        # https://www.w3.org/TR/skos-reference/#concepts
        return _composed_stop(metric, "semantic_mismatch")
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

        formula = composed.get(metric)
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
        refused = _refuse_branch(metric, definition, plan)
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
        refused = _refuse_branch(metric, definition, plan)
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
    if metric == "icr_lease":
        if definition is not None:
            from finance_analysis.domain.calculation.coverage.engine.icr_lease import (
                lease_branch_mode,
            )

            refused = _refuse_branch(
                metric,
                definition,
                plan,
                lease_mode=lease_branch_mode(common["bindings"], common["absent"], plan=plan),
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
    if metric == "dscr" and variant == "cash_covenant":
        refused = _refuse_branch(metric, definition, plan, variant="cash_covenant")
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
    named = named_variant(profile)
    if metric == "dscr" and (named or variant) == "housing":
        refused = _refuse_branch(metric, definition, plan, variant="housing", profile=profile)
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
    if metric == "dscr" and (variant == "ocf_covenant" or named == "ocf_covenant"):
        return dscr_ocf_covenant(
            facts=common["facts"],
            bindings=common["bindings"],
            periods=common["periods"],
            sign_convention=common["sign_convention"],
            marker_class=common["marker_class"],
            absent=common["absent"],
            profile=profile,
            profile_ref=profile_ref,
            default=composed["dscr.ocf_covenant"],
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
    if metric == "dscr" and (variant == "corporate_covenant" or (named and f"dscr.{named}" in composed)):
        attempt = covenant_dscr(
            facts=common["facts"],
            bindings=common["bindings"],
            periods=common["periods"],
            sign_convention=common["sign_convention"],
            marker_class=common["marker_class"],
            absent=common["absent"],
            profile=profile,
            profile_ref=profile_ref,
            default=composed["dscr.corporate_covenant"],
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
            attempt_evidence = _refused_covenant(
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
    if metric == "dscr" and variant == "pf":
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
    if metric == "icr" and bank_requested(variant, profile):
        refused = _refuse_branch(metric, definition, plan, variant="bank", profile=profile)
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
    formula = composed.get(metric)
    if formula is not None:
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


def _refuse_branch(metric, definition, plan, *, variant=None, profile=None, lease_mode=None):
    """Определение, которое ветвь не считает. Калькулятор при отказе не вызывается."""

    if definition is None:
        return None
    from finance_analysis.domain.calculation.plan.execution_branches import (
        branch_for,
        refuse_definition,
    )

    return refuse_definition(
        metric,
        branch_for(metric, variant=variant, profile=profile, lease_mode=lease_mode),
        definition,
        plan,
    )

