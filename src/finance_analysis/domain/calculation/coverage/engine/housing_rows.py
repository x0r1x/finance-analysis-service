"""housing rows."""

from __future__ import annotations

import itertools
from datetime import timedelta
from decimal import (
    Decimal,
    localcontext,
)

from finance_analysis.domain.calculation.coverage.engine.housing_dscr import COMPOSITION
from finance_analysis.domain.calculation.coverage.engine.housing_dscr import (
    amount as _amount,
)
from finance_analysis.domain.calculation.coverage.engine.housing_dscr import (
    bound as _bound,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import (
    aligned_keys,
    quantize_ratio,
)

from .housing_names import CASH as _CASH
from .housing_names import NOMINAL as _NOMINAL
from .housing_names import SUMMARY as _SUMMARY


def _stock(facts, bindings, ordered, concept, convention, absent):
    """Запас на последнем периоде оси. Разные числа на оси — stock_conflict, равные схлопываются."""

    if not ordered:
        return None, "missing"
    found = []
    for period in ordered:
        amount, missing = _at(
            facts, bindings, period, aligned_keys(ordered), concept, convention, absent
        )
        if not missing:
            found.append(amount)
    if len(set(found)) > 1:
        return None, "stock_conflict"
    amount, missing = _at(
        facts, bindings, ordered[-1], aligned_keys(ordered), concept, convention, absent
    )
    if missing or amount is None:
        return None, "missing"
    return amount, None


def _calendar_problem(ordered) -> bool:
    if len(ordered) < 2:
        return False
    dated = [
        item
        for item in ordered
        if item.get("period_start") is not None and item.get("period_end") is not None
    ]
    if not dated:
        return False
    if len(dated) != len(ordered):
        return True
    for before, after in itertools.pairwise(ordered):
        if before["period_end"] + timedelta(days=1) != after["period_start"]:
            return True
    return False


def _series_problem(ordered) -> str | None:
    if _calendar_problem(ordered):
        return "calendar_gap"
    grains = {item.get("grain") for item in ordered}
    if len(grains) > 1:
        return "mixed_grain"
    return None


def _shaped(metric, axis, reason):
    reductions = (
        ("mean_of_ratios", "ratio_of_sums") if metric == "dscr_avg" else (None,)
    )
    return [
        _metric_row(
            metric,
            axis,
            None,
            "not_computed",
            reason,
            "housing",
            _SUMMARY,
            COMPOSITION,
            reduction=reduction,
        )
        for reduction in reductions
    ]


def _at(facts, bindings, period, aligned, concept, convention, absent):
    rows = _bound(bindings, concept, absent)
    if not rows:
        return None, True
    own = (period.get("axis_id"), period.get("period_id"))
    key = aligned.get(own, own)
    amount, _cells, hole = _sum_plain(rows, facts, key, aligned)
    if hole or amount is None:
        return None, True
    del convention
    return amount, False


def _sum_plain(rows, facts, key, aligned):
    total = Decimal(0)
    cells: list[object] = []
    for row in rows:
        amount, found, hole = _amount(facts, row, key, aligned)
        if hole or amount is None:
            return None, cells, True
        total += amount
        cells.extend(found)
    return total, cells, False


def _cash_of(row) -> Decimal | None:
    if row["status"] not in {"computed", "no_debt_service"}:
        return None
    total = Decimal(0)
    seen = False
    for name in _CASH:
        if name in row["components"]:
            total += Decimal(row["components"][name])
            seen = True
    return total if seen else None


def _service(row) -> Decimal | None:
    raw = row["components"].get("denominator")
    if raw is None or row["status"] not in {"computed", "no_debt_service"}:
        return None
    return Decimal(raw)


def _sum(reader, rows):
    total = Decimal(0)
    for row in rows:
        amount = reader(row)
        if amount is None:
            return None
        total += amount
    return total


def _none_confirmed(profile) -> bool | None:
    if (
        profile is None
        or "guaranteed_funds_none" not in profile
        or profile.get("guaranteed_funds_none") is None
    ):
        return False
    raw = profile.get("guaranteed_funds_none")
    if raw is True or raw is False:
        return raw
    return None


def _divide(numerator, denominator):
    if denominator == 0:
        return None
    with localcontext() as ctx:
        ctx.prec = 38
        ctx.rounding = "ROUND_HALF_EVEN"
        return quantize_ratio(numerator / denominator)


def _horizon(ordered) -> list[str]:
    """Периоды, которые строка реально сложила. Не `over`: его забирает публичная строка."""

    return [str(period["period_id"]) for period in ordered if period.get("period_id")]


def _ratio_row(
    metric,
    axis,
    numerator,
    denominator,
    variant,
    methodology,
    composition,
    components=None,
    period=None,
    horizon=None,
):
    if numerator is None or denominator is None:
        return _metric_row(
            metric,
            axis,
            None,
            "not_computed",
            "missing_component",
            variant,
            methodology,
            composition,
            period=period,
            horizon=horizon,
        )
    if denominator == 0:
        return _metric_row(
            metric,
            axis,
            None,
            "no_debt_service",
            "zero_denominator",
            variant,
            methodology,
            composition,
            period=period,
            components=components,
            horizon=horizon,
        )
    return _metric_row(
        metric,
        axis,
        _divide(numerator, denominator),
        "computed",
        None,
        variant,
        methodology,
        composition,
        period=period,
        components=components,
        horizon=horizon,
    )


def _metric_row(
    metric,
    axis,
    value,
    status,
    reason,
    variant,
    methodology,
    composition,
    *,
    period=None,
    missing=None,
    excluded=None,
    over=None,
    reduction=None,
    warnings=None,
    components=None,
    horizon=None,
):
    row = {
        "metric": metric,
        "variant": variant,
        "axis_id": axis,
        "period_id": None if period is None else period.get("period_id"),
        "value": value,
        "status": status,
        "reason": reason,
        "missing": list(missing or []),
        "methodology": methodology,
        "composition": composition,
        "standard": "ОДДС",
        "components": components or {},
        "definition": definition_id(metric, variant),
        "warnings": list(warnings or []),
    }
    if excluded is not None:
        row["excluded_periods"] = excluded
    if over is not None:
        row["over"] = over
    if horizon is not None:
        row["_trace_periods"] = horizon
    if reduction is not None:
        row["reduction"] = reduction
    return row


def _envelope(metric, rows, status, *, variant=None, warnings=None, message=None):
    body = {
        "metric": metric,
        "rows": rows,
        "needs_input": [],
        "warnings": list(warnings or []),
        "status": status,
        "definition_source": variant or metric,
    }
    if variant:
        body["variant"] = variant
        body["definition"] = definition_id(metric, variant)
    if message:
        body["message"] = message
    return body


def _status(rows) -> str:
    if any(row["status"] == "computed" for row in rows):
        return "succeeded"
    if rows:
        return "not_computed"
    return "missing_input"


def _axes(rows, periods):
    found = []
    for source in (rows, periods):
        for item in source:
            axis = item.get("axis_id")
            if axis not in found:
                found.append(axis)
    return found


def definition_id(metric: str, variant) -> str:
    if metric == "llcr" and variant in _NOMINAL:
        return f"llcr.{variant}@service-v1"
    if metric == "escrow_blended_rate":
        return "escrow_blended_rate@service-v1"
    if variant == "housing":
        return f"{metric}.housing@service-v1"
    return f"{metric}@service-v1"


at = _at


axes = _axes


calendar_problem = _calendar_problem


cash_of = _cash_of


divide = _divide


envelope = _envelope


horizon = _horizon


metric_row = _metric_row


none_confirmed = _none_confirmed


ratio_row = _ratio_row


series_problem = _series_problem


service = _service


shaped = _shaped


status = _status


stock = _stock


sum = _sum


sum_plain = _sum_plain

__all__ = [
    "at",
    "axes",
    "calendar_problem",
    "cash_of",
    "divide",
    "envelope",
    "horizon",
    "metric_row",
    "none_confirmed",
    "ratio_row",
    "series_problem",
    "service",
    "shaped",
    "status",
    "stock",
    "sum",
    "sum_plain",
]
