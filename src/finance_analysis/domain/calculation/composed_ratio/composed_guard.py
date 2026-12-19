"""Формула определения и остановка составного коэффициента."""

from __future__ import annotations

from finance_analysis.domain.model_types import Composed, Side

from .window_names import WINDOWS

_WINDOWS = WINDOWS


def _unplanned(metric: str, names: list[str]) -> dict:
    """Понятие формулы нет среди подтверждённых входов плана. Привязки не сканируются."""

    return {
        "metric": metric,
        "rows": [],
        "needs_input": [
            {"kind": "concept", "reason": "concept_unknown", "subject": names[0]}
        ],
        "missing_inputs": names,
        "warnings": [],
        "status": "missing_input",
    }


def _definition_formula(definition) -> Composed | str | None:
    """Стороны определения. Форма вне плюс/минус/окно не считается прежней формулой."""

    if definition is None:
        return None
    expr = definition.normalized_expression
    if (
        expr.one_of
        or expr.rate
        or expr.rates
        or expr.aggregate
        or expr.terminal
        or expr.compare_with
        or expr.add_back
        or expr.base
    ):
        return "unsupported_formula"
    if not (expr.numerator_plus or expr.numerator_minus):
        return "unsupported_formula"
    if not (expr.denominator_plus or expr.denominator_minus):
        return "unsupported_formula"
    if expr.window not in _WINDOWS:
        return "unsupported_formula"
    return Composed(
        Side(expr.numerator_plus, expr.numerator_minus),
        Side(expr.denominator_plus, expr.denominator_minus),
        expr.window,
    )


definition_formula = _definition_formula


def _composed_stop(metric: str, reason: str) -> dict:
    return {
        "metric": metric,
        "rows": [],
        "needs_input": [],
        "missing_inputs": [],
        "warnings": [],
        "status": "not_computed",
        "reason": reason,
        "message": reason,
    }


composed_stop = _composed_stop

unplanned = _unplanned

__all__ = [
    "WINDOWS",
    "composed_stop",
    "definition_formula",
    "unplanned",
]
