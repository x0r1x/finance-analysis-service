"""semantic types."""

from __future__ import annotations

from collections.abc import (
    Mapping,
    Sequence,
)
from dataclasses import (
    dataclass,
    field,
)
from typing import Any

from finance_analysis.domain.calculation.plan.formula_choice import active as _active
from finance_analysis.domain.calculation.plan.resolved_plan import (
    AppliedFallback,
    PlanWarning,
    ShieldDecision,
)
from finance_analysis.domain.mapping import declared_concept


@dataclass
class _Selection:
    """Один проход выбора. Поля плана — проекция, а не второй вызов правил."""

    warnings: list[PlanWarning] = field(default_factory=list)
    fallbacks: list[AppliedFallback] = field(default_factory=list)
    shield: ShieldDecision | None = None


@dataclass(frozen=True)
class SemanticInput:
    """Понятие, которое расчёт взял, и откуда оно взялось."""

    concept: str
    source: str
    role: str
    row_key: str | None = None
    binding_key: str | None = None
    missing: str | None = None
    ambiguous: bool = False

    def as_origin(self) -> dict[str, str | bool | None]:
        body: dict[str, str | bool | None] = {
            "concept": self.concept,
            "source": self.source,
            "row_key": self.row_key,
        }
        if self.ambiguous:
            body["ambiguous"] = True
            body["confirmed"] = False
        return body


@dataclass(frozen=True)
class LineageCompleteness:
    """Три факта. ``physical_lineage_complete`` не шире двух проверок."""

    graph_available: bool
    graph_truncation_free: bool
    physical_lineage_complete: bool
    truncated_links: int
    note: str | None


@dataclass(frozen=True)
class FormulaOrigin:
    """Пометки формул в зависимостях метрики. Прямые входы — для отчёта."""

    metric: str
    closure: int
    inputs: tuple[SemanticInput, ...]
    counts: tuple[tuple[str, str, int], ...]
    direct: tuple[dict, ...]

    def as_dict(self) -> dict:
        return {
            "metric": self.metric,
            "closure": self.closure,
            "inputs": [item.as_origin() for item in self.inputs if item.row_key],
            "counts": [
                {"code": code, "severity": severity, "count": count}
                for code, severity, count in self.counts
            ],
            "direct": list(self.direct),
        }


@dataclass(frozen=True)
class FormulaChain:
    """Как находка дошла до метрики: глубина, семя и источник семени."""

    metric: str
    code: str
    severity: str
    fingerprint: str
    depth: int
    via: str | None
    input: str | None
    source: str | None
    cells: tuple[str, ...]
    confirmed: bool = True

    def as_dict(self) -> dict:
        body = {
            "metric": self.metric,
            "code": self.code,
            "severity": self.severity,
            "fingerprint": self.fingerprint,
            "depth": self.depth,
            "via": self.via,
            "input": self.input,
            "source": self.source,
            "cells": list(self.cells),
        }
        if not self.confirmed:
            body["confirmed"] = False
            body["ambiguous"] = True
        return body


def lineage_completeness(
    *, graph_links_available: bool, truncated_links: int
) -> LineageCompleteness:
    """Две проверки и их соединение.

    ``graph_available`` — файл ``graph_links`` загружен, в том числе пустой.
    ``graph_truncation_free`` — файл загружен и у этой сборки нет обрезанной
    ссылки. Нет файла — флаг ложен: обрезание не проверялось.
    ``physical_lineage_complete`` истинен только когда оба флага истинны.
    Это не доказательство, что разбор нашёл каждую зависимость Excel.
    """

    available = bool(graph_links_available)
    free = available and truncated_links == 0
    if not available:
        note = "физическая трассировка недоступна: graph_links не загружен"
    elif not free:
        note = f"цепь может быть неполной: обрезано ссылок {truncated_links}"
    else:
        note = None
    return LineageCompleteness(
        graph_available=available,
        graph_truncation_free=free,
        physical_lineage_complete=available and free,
        truncated_links=truncated_links,
        note=note,
    )


_PAID_BASES = frozenset({"interest_included", "candidate"})


def _marked(evidence: Mapping[str, Any], name: str):
    value = evidence.get(name)
    return None if value in (None, "") else value


marked = _marked


def _plan_warning(item: dict) -> PlanWarning:
    params = item.get("params") or {}
    pairs = tuple(sorted((str(key), str(value)) for key, value in params.items()))
    return PlanWarning(str(item["code"]), pairs)


def _fresh(
    bindings: Sequence[Mapping[str, Any]], concept: str
) -> list[Mapping[str, Any]]:
    return [
        row
        for row in bindings
        if row.get("is_primary")
        and row.get("status") in {"bound", "bound_with_warning"}
        and not row.get("stale")
        and declared_concept(row) == concept
    ]


active = _active


active_semantic_input = _active


PAID_BASES = _PAID_BASES


Selection = _Selection


fresh = _fresh


marked = _marked


plan_warning = _plan_warning

__all__ = [
    "PAID_BASES",
    "Selection",
    "active",
    "active_semantic_input",
    "fresh",
    "marked",
    "plan_warning",
]
