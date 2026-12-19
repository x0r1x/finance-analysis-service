"""Выбор выражения и слота процентов. Без импорта плана и контракта исполнения."""

from __future__ import annotations

from collections.abc import Mapping

from finance_analysis.domain.model_types import MetricExpression


def with_profile_dscr(
    metric: str,
    expressions: Mapping[str, MetricExpression] | None,
    variant: str | None,
    dscr_expression: MetricExpression | None,
) -> Mapping[str, MetricExpression] | None:
    """Та же замена, что у ``plans_for``: неименованный состав профиля вместо каталога."""

    if metric == "dscr" and dscr_expression is not None:
        active = dict(expressions or {})
        active[f"dscr.{variant}" if variant else "dscr"] = dscr_expression
        return active
    return expressions


def active(
    metric: str,
    variant: str | None,
    expressions: Mapping[str, MetricExpression],
) -> tuple[MetricExpression, str, str] | None:
    """Выражение, источник варианта и ключ записи, из которой выражение взято."""

    if variant:
        key = f"{metric}.{variant}"
        chosen = expressions.get(key)
        if chosen is not None and not chosen.base:
            return chosen, f"variant:{variant}", key
    expr = expressions.get(metric)
    if expr is None:
        return None
    if expr.base:
        base = expressions.get(expr.base)
        if base is not None:
            return base, f"base:{expr.base}", expr.base
    return expr, "formula", metric


def interest_slot(metric: str, variant: str | None) -> str | None:
    if metric in {"icr", "icr_ebit"}:
        return metric
    if metric == "dscr" and variant in {
        None,
        "pf",
        "corporate_covenant",
        "ocf_covenant",
    }:
        return "pf" if variant in {None, "pf"} else variant
    return None
