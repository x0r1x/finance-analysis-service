"""Расчёт строк составного коэффициента по подготовленным рядам и окну."""

from __future__ import annotations

from .composed_axes import evaluate_axes
from .composed_fold import composed_status


def evaluate_composed(ctx: dict) -> dict:
    rows, scale_assumed = evaluate_axes(ctx)
    return composed_status(
        metric=ctx["metric"],
        rows=rows,
        warnings=ctx["warnings"],
        facts=ctx["facts"],
        bindings=ctx["bindings"],
        periods=ctx["periods"],
        absent=ctx["absent"],
        numerator_stock=ctx["numerator_stock"],
        window_name=ctx["window_name"],
        absent_message=ctx["absent_message"],
        roll=ctx["roll"],
        scale_assumed=scale_assumed,
    )


__all__ = ["evaluate_composed"]
