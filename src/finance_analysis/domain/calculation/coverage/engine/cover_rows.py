"""cover rows."""

from __future__ import annotations

from datetime import date
from decimal import (
    Decimal,
    localcontext,
)

from finance_analysis.domain.calculation.coverage.engine.metrics import quantize_ratio
from finance_analysis.domain.calculation.coverage.engine.window import dated as _dated
from finance_analysis.domain.calculation.coverage.engine.window import window as _window
from finance_analysis.domain.periods import GRAIN_MONTHS

DAYS_IN_YEAR = Decimal(365)


LOAN_LIFE = ("llcr", "plcr")


WINDOWED = ("adscr",)


REDUCED = ("dscr_min", "dscr_avg")


BASES = ("period_end", "period_start")


_DSCR_FAMILY = ("dscr", "adscr", "dscr_min", "dscr_avg", "llcr", "plcr")


# Понятие → метрики каталога, которым оно нужно (`needed_by` вопроса, §5.10.5).
METRIC_INPUTS = {
    "cfads": _DSCR_FAMILY,
    "debt_service": _DSCR_FAMILY,
    "interest": ("icr", "icr_ebit"),
    "ebit": ("icr_ebit",),
    "debt_outstanding": LOAN_LIFE,
    "discount_rate": LOAN_LIFE,
}


DIRECTIONS = ("lookback", "lookforward")


# `validation_range` понятия `discount_rate` в `configs/concepts/core.yaml`: доля, не проценты.
RATE_RANGE = (Decimal(0), Decimal("0.30"))


dated = _dated


window = _window


def grain_months(grain: str | None) -> int | None:
    return GRAIN_MONTHS.get(str(grain or "").lower())


def _ctx(ctx) -> None:
    ctx.prec = 38
    ctx.rounding = "ROUND_HALF_EVEN"


ctx = _ctx


def _as_date(value) -> date | None:
    if value is None or isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


as_date = _as_date


def _ordered(periods: list[dict], axis: str) -> list[dict]:
    found = [
        {
            **period,
            "period_start": _as_date(period.get("period_start")),
            "period_end": _as_date(period.get("period_end")),
        }
        for period in periods
        if period["axis_id"] == axis
    ]
    return sorted(found, key=lambda item: int(item.get("period_index") or 0))


ordered = _ordered


def _result(
    metric: str, rows: list[dict], *, needs=None, warnings=None, status="succeeded"
) -> dict:
    return {
        "metric": metric,
        "rows": rows,
        "needs_input": needs or [],
        "warnings": warnings or [],
        "status": status,
    }


def _row(
    metric: str, period: dict | None, value, status: str, reason: str | None, **extra
) -> dict:
    return {
        "metric": metric,
        "axis_id": None if period is None else period["axis_id"],
        "period_id": None if period is None else period["period_id"],
        "period_key_base": None if period is None else period.get("period_key_base"),
        "period_marker": None if period is None else period.get("period_marker"),
        "value": value,
        "status": status,
        "reason": reason,
        **extra,
    }


def _ratio(num: Decimal, den: Decimal) -> Decimal:
    with localcontext() as ctx:
        _ctx(ctx)
        return quantize_ratio(num / den)


ratio = _ratio


_DSCR_CORE = ("cfads", "debt_service")


DSCR_CORE = _DSCR_CORE


DSCR_FAMILY = _DSCR_FAMILY


as_date = _as_date


ctx = _ctx


ordered = _ordered


ratio = _ratio


result = _result


row = _row

__all__ = [
    "BASES",
    "DAYS_IN_YEAR",
    "DIRECTIONS",
    "DSCR_CORE",
    "DSCR_FAMILY",
    "LOAN_LIFE",
    "METRIC_INPUTS",
    "RATE_RANGE",
    "REDUCED",
    "WINDOWED",
    "as_date",
    "ctx",
    "dated",
    "ordered",
    "ratio",
    "result",
    "row",
    "window",
]
