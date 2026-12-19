"""fcf rates."""

from __future__ import annotations

from decimal import Decimal

from finance_analysis.domain.calculation.coverage.engine.metrics import (
    figure as _figure,
)
from finance_analysis.domain.mapping import (
    HUMAN_SOURCES,
    declared_concept,
)
from finance_analysis.domain.mapping import output_sheet as _output_sheet
from finance_analysis.domain.mapping.rows.fact_reading import close as _close

from .fcf_rows import BOUND as _BOUND

_PAID_BASES = frozenset({"interest_included", "candidate"})


def _interest_rows(bindings: list[dict], absent: frozenset[str]) -> list[dict]:
    found = []
    for row in bindings:
        if declared_concept(row) != "interest" or row.get("status") not in _BOUND:
            continue
        if "interest" in absent and row.get("source") not in HUMAN_SOURCES:
            continue
        if _output_sheet(row):
            continue
        found.append(row)
    return found


def _rates(
    facts: list[dict],
    binding: dict,
    aligned: dict,
    ocf_axes: set,
) -> tuple[dict, list[dict]]:
    by_key: dict = {}
    sources: list[dict] = []
    # Ключ шкалы — (timeline, index), не ось. Общую ставку даёт только факт вне оси OCF.
    rate_on_ocf = False
    for fact in facts:
        if fact.get("row_key") != binding.get("row_key"):
            continue
        number = _figure(fact)
        if number is None:
            continue
        if number < 0 or number > 1:
            number = None
        axis, pid = fact.get("axis_id"), fact.get("period_id")
        if axis in ocf_axes:
            rate_on_ocf = True
        key = aligned.get((axis, pid), (axis, pid))
        previous = by_key.get(key, number)
        if key in by_key and (
            previous is None or number is None or not _close(previous, number)
        ):
            by_key[key] = None
        else:
            by_key[key] = number
        sources.append({"axis_id": axis, "period_id": pid})
    usable = [value for value in by_key.values() if value is not None]
    if (
        not rate_on_ocf
        and usable
        and len(usable) == len(by_key)
        and all(_close(item, usable[0]) for item in usable)
    ):
        return {"*": usable[0]}, sources
    return by_key, sources


def _rate_for(table: dict, aligned: dict, period: dict) -> Decimal | None:
    if not table:
        return None
    if "*" in table:
        return table["*"]
    key = aligned.get(
        (period["axis_id"], period["period_id"]),
        (period["axis_id"], period["period_id"]),
    )
    value = table.get(key)
    return value if isinstance(value, Decimal) else None


PAID_BASES = _PAID_BASES


interest_rows = _interest_rows


rate_for = _rate_for


rates = _rates

__all__ = [
    "PAID_BASES",
    "interest_rows",
    "rate_for",
    "rates",
]
