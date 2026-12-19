"""Составной коэффициент и след его расчёта."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from finance_analysis.domain.model_types import Composed

from .composed_evaluate import evaluate_composed
from .composed_guard import WINDOWS, composed_stop, definition_formula
from .composed_messages import AVERAGE_STOCK_METRICS, POSITIVE_DENOMINATOR_METRICS
from .composed_prepare import prepare_composed
from .composed_trace import open_trace as _open_trace
from .composed_trace import publish_composed as _publish_composed
from .composed_trace import trace_ready

_WINDOWS = WINDOWS


def composed_ratio(
    metric: str,
    formula: Composed,
    *,
    facts: list[dict],
    bindings: list[dict],
    periods: list[dict],
    sign_convention: str = "outflow_negative",
    marker_class: str | None = None,
    absent: frozenset[str] = frozenset(),
    profile: dict | None = None,
    aggregations: Mapping[str, str] | None = None,
    plan: Any | None = None,
    definition: Any | None = None,
    collect: list | None = None,
    outflows: frozenset[str] | None = None,
    slots: tuple | None = None,
) -> dict:
    book = _open_trace(metric, definition, collect, sign_convention, plan, marker_class)

    def finish(result: dict) -> dict:
        return _publish_composed(
            result, definition, collect, sign_convention, plan, book, marker_class
        )

    prepared = prepare_composed(
        metric,
        formula,
        facts=facts,
        bindings=bindings,
        periods=periods,
        sign_convention=sign_convention,
        marker_class=marker_class,
        absent=absent,
        profile=profile,
        aggregations=aggregations,
        plan=plan,
        definition=definition,
        outflows=outflows,
        slots=slots,
        book=book,
    )
    if "stop" in prepared:
        return finish(prepared["stop"])
    return finish(evaluate_composed(prepared["ready"]))


__all__ = [
    "AVERAGE_STOCK_METRICS",
    "POSITIVE_DENOMINATOR_METRICS",
    "WINDOWS",
    "composed_ratio",
    "composed_stop",
    "definition_formula",
    "trace_ready",
]
