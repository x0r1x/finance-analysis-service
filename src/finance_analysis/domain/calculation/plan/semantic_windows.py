"""semantic windows."""

from __future__ import annotations

from collections.abc import (
    Mapping,
    Sequence,
)
from typing import Any

from finance_analysis.domain.calculation.plan.resolved_plan import (
    ExecutionControlInput,
    ResolvedInput,
    recover_row,
)
from finance_analysis.domain.mapping import (
    HUMAN_SOURCES,
    declared_concept,
)
from finance_analysis.domain.mapping import binding_evidence as _binding_evidence

from .semantic_types import marked as _marked


def _opening_controls(metric, active, bindings, confirmed, absent, row_keys):
    """Стороны формулы называют остаток. Без выражения остаётся прежний вызов запасов."""

    if active is None:
        return inventory_window_inputs(metric, bindings, confirmed, absent, row_keys)
    expr = active[0]
    return inventory_window_inputs(
        metric,
        bindings,
        confirmed,
        absent,
        row_keys,
        numerator=tuple(expr.numerator_plus),
        denominator=tuple(expr.denominator_plus),
    )


# Метрики со средним остатком. Само понятие остатка берётся из знаменателя формулы.
AVERAGE_STOCK_METRICS = frozenset(
    {
        "asset_turnover",
        "inventory_turnover",
        "receivables_turnover",
        "payables_turnover",
        "working_capital_turnover",
    }
)


_OPENING_SCOPE = ("perimeter", "company", "forecast_version")


def inventory_window_inputs(
    metric: str,
    bindings: Sequence[Mapping[str, Any]],
    confirmed: Sequence[ResolvedInput],
    absent: frozenset[str],
    row_keys: Mapping[str, str] | None = None,
    *,
    numerator: tuple[str, ...] = (),
    denominator: tuple[str, ...] = (),
) -> tuple[ExecutionControlInput, ...]:
    """Неосновные остатки знаменателя. Основная привязка остаётся в inputs.

    Подходит строка того же понятия, единицы, сценария и периметра. Другая
    компания, версия прогноза или часть состава показателя в список не входят.
    Явный выбор основного остатка этот список не открывает.
    """

    if metric not in AVERAGE_STOCK_METRICS:
        return ()
    if not numerator and not denominator and metric == "inventory_turnover":
        numerator, denominator = ("cogs",), ("inventory",)
    if len(numerator) != 1 or len(denominator) != 1:
        return ()
    stock, flow_name = denominator[0], numerator[0]
    if stock in absent or stock == flow_name:
        return ()
    selected = {item.concept: recover_row(bindings, item) for item in confirmed}
    stock_row, flow_row = selected.get(stock), selected.get(flow_name)
    if not stock_row or not flow_row or stock_row.get("source") in HUMAN_SOURCES:
        return ()
    flow_evidence = _binding_evidence(flow_row)
    scenario = flow_evidence.get("scenario")
    primary_key = stock_row.get("row_key")
    return tuple(
        ExecutionControlInput(stock, "earlier_stock", *_row_identity(row, row_keys))
        for row in bindings
        if _opening_candidate(row, stock, scenario, flow_evidence, primary_key)
    )


def _opening_candidate(
    row: Mapping[str, Any],
    stock: str,
    scenario,
    flow_evidence: Mapping[str, Any],
    primary_key,
) -> bool:
    evidence = _binding_evidence(row)
    # Часть самого выбранного остатка не заменяет его. Часть другого итога
    # остаётся кандидатом: исторический ряд запасов так и читается.
    return bool(
        declared_concept(row) == stock
        and row.get("status") == "bound"
        and not row.get("is_primary")
        and not row.get("stale")
        and row.get("unit") in (None, "money")
        and evidence.get("role") != "reference"
        and evidence.get("component_of") != primary_key
        and evidence.get("scenario") == scenario
        and evidence.get("match_strength") in (None, "exact")
        and all(
            _marked(evidence, name) == _marked(flow_evidence, name)
            for name in _OPENING_SCOPE
        )
    )


opening_candidate = _opening_candidate


def _row_identity(
    row: Mapping[str, Any], row_keys: Mapping[str, str] | None
) -> tuple[str | None, str | None]:
    raw = row.get("binding_key")
    binding_key = str(raw) if raw else None
    row_key = (
        str(row.get("row_key") or (row_keys or {}).get(binding_key or "") or "") or None
    )
    return binding_key, row_key


row_identity = _row_identity


OPENING_SCOPE = _OPENING_SCOPE


opening_candidate = _opening_candidate


opening_controls = _opening_controls


row_identity = _row_identity

__all__ = [
    "AVERAGE_STOCK_METRICS",
    "OPENING_SCOPE",
    "opening_candidate",
    "opening_controls",
    "row_identity",
]
