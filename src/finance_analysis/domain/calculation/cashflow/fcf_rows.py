"""fcf rows."""

from __future__ import annotations

from decimal import (
    Decimal,
    localcontext,
)

from finance_analysis.domain.calculation.coverage.engine.metrics import MONEY
from finance_analysis.domain.calculation.coverage.engine.metrics import (
    figure as _figure,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import sums as _sums
from finance_analysis.domain.periods import (
    basis_of,
    keys_for_basis,
)

_BOUND = frozenset({"bound", "bound_with_warning"})


def _ocf_periods(facts: list[dict], binding: dict, periods: list[dict]) -> list[dict]:
    have = set()
    for fact in facts:
        if fact.get("row_key") == binding.get("row_key") and _figure(fact) is not None:
            have.add((fact.get("axis_id"), fact.get("period_id")))
    ordered = []
    seen = set()
    for period in periods:
        key = (period.get("axis_id"), period.get("period_id"))
        if key in have and key not in seen:
            ordered.append(period)
            seen.add(key)
    return ordered


def _flow(facts: list[dict], binding: dict, aligned: dict, periods: list[dict]) -> dict:
    """Та же сумма, что у остальных денежных метрик: нарастающий итог уже за период.

    Строка `ltm` не складывается по кварталам: остаётся конец её окна.
    """

    series = _sums(facts, binding, aligned, periods)
    if basis_of(binding)[0] != "ltm":
        return series
    by_axis: dict[str, list] = {}
    ordered = sorted(periods, key=lambda item: item.get("period_index") or 0)
    for period in ordered:
        own = (period.get("axis_id"), period.get("period_id"))
        key = aligned.get(own, own)
        if key not in series:
            continue
        bucket = by_axis.setdefault(str(period.get("axis_id") or ""), [])
        if key not in bucket:
            bucket.append(key)
    kept: set = set()
    for keys in by_axis.values():
        kept.update(keys_for_basis(keys, binding))
    return {key: series[key] for key in kept}


def _at(series: dict, period: dict, aligned: dict) -> Decimal | None:
    wanted = aligned.get(
        (period["axis_id"], period["period_id"]),
        (period["axis_id"], period["period_id"]),
    )
    value = series.get(wanted)
    return value if isinstance(value, Decimal) else None


def _cells(facts: list[dict], binding: dict, period: dict, aligned: dict) -> list[str]:
    wanted = aligned.get(
        (period["axis_id"], period["period_id"]),
        (period["axis_id"], period["period_id"]),
    )
    found = []
    for fact in facts:
        if fact.get("row_key") != binding.get("row_key"):
            continue
        key = aligned.get(
            (fact.get("axis_id"), fact.get("period_id")),
            (fact.get("axis_id"), fact.get("period_id")),
        )
        if key != wanted:
            continue
        cell = fact.get("cell_id")
        if cell and str(cell) not in found:
            found.append(str(cell))
    return found


def _components(facts, period, aligned, ocf, capex, rate_row, paid, rate_span) -> dict:
    named = {
        "operating_cash_flow": _cells(facts, ocf, period, aligned),
        "capex": _cells(facts, capex, period, aligned),
    }
    if rate_row is not None:
        span = rate_span or [period]
        cells: list[str] = []
        for item in span:
            for cell in _cells(facts, rate_row, item, aligned):
                if cell not in cells:
                    cells.append(cell)
        named["income_tax_rate"] = cells
    if paid is not None:
        named["interest_paid"] = _cells(facts, paid, period, aligned)
    return named


def _outflow(value: Decimal, convention: str) -> tuple[Decimal, bool]:
    expected_negative = convention != "outflow_positive"
    mismatch = value != 0 and (value < 0) != expected_negative
    return abs(value), mismatch


def _once(warnings: list[dict], seen: set[str], code: str, params: dict) -> None:
    key = code if code != "sign_mismatch" else f"{code}:{params.get('concept')}"
    if key in seen:
        return
    seen.add(key)
    warnings.append({"code": code, "params": params})


def _money(value: Decimal) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 38
        ctx.rounding = "ROUND_HALF_EVEN"
        return value.quantize(MONEY)


def _blank(period: dict, reason: str | None) -> dict:
    return {
        "metric": "fcff",
        "axis_id": period["axis_id"],
        "period_id": period["period_id"],
        "period_key_base": period.get("period_key_base"),
        "period_marker": period.get("period_marker"),
        "value": None,
        "status": "not_computed",
        "reason": reason,
    }


def _missing(subject: str) -> dict:
    return {
        "metric": "fcff",
        "rows": [],
        "needs_input": [
            {"kind": "concept", "reason": "concept_unknown", "subject": subject}
        ],
        "warnings": [],
        "status": "missing_input",
    }


def _ambiguous(subject: str) -> dict:
    return {
        "metric": "fcff",
        "rows": [],
        "needs_input": [{"kind": "concept", "reason": "ambiguous", "subject": subject}],
        "missing_inputs": [subject],
        "warnings": [],
        "status": "needs_input",
    }


BOUND = _BOUND


ambiguous = _ambiguous


at = _at


blank = _blank


cells = _cells


components = _components


flow = _flow


missing = _missing


money = _money


ocf_periods = _ocf_periods


once = _once


outflow = _outflow

__all__ = [
    "BOUND",
    "ambiguous",
    "at",
    "blank",
    "cells",
    "components",
    "flow",
    "missing",
    "money",
    "ocf_periods",
    "once",
    "outflow",
]
