"""Отказ определения до вызова калькулятора ветви."""

from __future__ import annotations

from typing import Any

from finance_analysis.domain.calculation.evidence.calculation_evidence import (
    EvidenceBook,
    PeriodResult,
)


def refused_covenant(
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
    subjects = tuple(
        str(item.subject) for item in needs if getattr(item, "subject", None)
    )
    reasons = tuple(
        dict.fromkeys(
            str(item.reason) for item in needs if getattr(item, "reason", None)
        )
    )
    reason = reasons[0] if len(reasons) == 1 else None
    status = str(plan.status)
    recorded = []
    rows = list(periods)
    if not rows:
        recorded.append(
            PeriodResult(
                axis_id=None,
                period_id=None,
                status=status,
                reason=reason,
                value=None,
                numerator=None,
                denominator=None,
                steps=(),
                missing_concepts=(("", subjects),) if subjects else (),
            )
        )
    for period in rows:
        period_id = period.get("period_id")
        axis_id = period.get("axis_id")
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
    return book.freeze(
        "not_run", REGISTRY[("dscr", "dscr.corporate_covenant")].implementation_version
    )


def refuse_branch(
    metric, definition, plan, *, variant=None, profile=None, lease_mode=None
):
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
