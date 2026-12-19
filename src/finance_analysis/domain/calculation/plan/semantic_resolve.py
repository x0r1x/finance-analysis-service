"""semantic resolve."""

from __future__ import annotations

from collections.abc import (
    Mapping,
    Sequence,
)
from typing import Any

from finance_analysis.domain.calculation.plan.formula_choice import (
    interest_slot as _interest_slot,
)
from finance_analysis.domain.mapping import (
    HUMAN_SOURCES,
    declared_concept,
)

# ADSCR и сводки наследуют housing, как housing_cover._FAMILY.
_HOUSING = frozenset({"adscr", "dscr_min", "dscr_avg"})






def _implied_variant(metric: str, dscr_variant: str | None) -> str | None:
    if not dscr_variant:
        return None
    if metric == "dscr":
        return dscr_variant
    if metric in _HOUSING and dscr_variant == "housing":
        return "housing"
    return None


interest_slot = _interest_slot


















def _visible(
    bindings: Sequence[Mapping[str, Any]], absent: frozenset[str]
) -> list[Mapping[str, Any]]:
    if not absent:
        return list(bindings)
    kept: list[Mapping[str, Any]] = []
    for row in bindings:
        concept = declared_concept(row)
        if concept in absent and row.get("source") not in HUMAN_SOURCES:
            continue
        kept.append(row)
    return kept


HOUSING = _HOUSING


implied_variant = _implied_variant


visible = _visible


__all__ = [
    "HOUSING",
    "implied_variant",
    "interest_slot",
    "visible",
]
