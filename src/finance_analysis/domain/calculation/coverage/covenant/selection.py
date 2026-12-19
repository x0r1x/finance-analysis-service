"""Выбор ветви коэффициента."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from finance_analysis.domain.calculation.composed_ratio import composed_ratio
from finance_analysis.domain.calculation.composed_ratio import (
    composed_stop as _composed_stop,
)
from finance_analysis.domain.calculation.coverage.covenant.cash import (
    cash_covenant_dscr,
)
from finance_analysis.domain.calculation.coverage.covenant.reported import (
    covenant_dscr,
    dscr_ocf_covenant,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import (
    coverage_ratio,
    dscr_pf,
)
from finance_analysis.domain.model_types import Composed

from .selection_cover import select_cover
from .selection_flow import select_flow
from .selection_refuse import refuse_branch as _refuse_branch
from .selection_refuse import refused_covenant as _refused_covenant


def select_ratio(
    metric: str,
    variant: str | None,
    common: dict,
    *,
    profile: dict | None,
    profile_ref: str | None,
    composed: dict[str, Composed] | None,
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

    if (
        definition is not None
        and plan is not None
        and (
            (getattr(plan, "semantic_model_version", None) or "")
            != (getattr(definition, "semantic_model_version", None) or "")
        )
    ):
        # Прямой вызов не обходит сверку версии. Составной путь сверяет её ещё раз.
        # https://www.w3.org/TR/skos-reference/#concepts
        return _composed_stop(metric, "semantic_mismatch")
    flowed = select_flow(
        metric,
        variant,
        common,
        profile=profile,
        links=links,
        statement_sheets=statement_sheets,
        plan=plan,
        definition=definition,
        composed=composed,
    )
    if flowed is not None:
        return flowed
    return select_cover(
        metric,
        variant,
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
        collect=collect,
        definition=definition,
        outflows=outflows,
        slots=slots,
        cash_covenant_dscr=cash_covenant_dscr,
        composed_ratio=composed_ratio,
        covenant_dscr=covenant_dscr,
        coverage_ratio=coverage_ratio,
        dscr_ocf_covenant=dscr_ocf_covenant,
        dscr_pf=dscr_pf,
    )


__all__ = [
    "_refuse_branch",
    "_refused_covenant",
    "cash_covenant_dscr",
    "composed_ratio",
    "covenant_dscr",
    "coverage_ratio",
    "dscr_ocf_covenant",
    "dscr_pf",
    "select_ratio",
]
