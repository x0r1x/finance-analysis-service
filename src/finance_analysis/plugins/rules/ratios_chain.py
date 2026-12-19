"""ratios chain."""

from __future__ import annotations

from finance_analysis.domain.audit import (
    ROWS_LINKS,
    Rule,
)
from finance_analysis.domain.findings import (
    AuditInput,
    Finding,
)
from finance_analysis.domain.mapping import declared_concept

from .ratios_bind import BOUND as _BOUND


def _marker_of(data: AuditInput) -> dict[str, str]:
    period_marker = {
        (row.get("axis_id"), row.get("period_id")): row.get("marker_class")
        for row in data.periods
        if row.get("marker_class")
    }
    found = {}
    for fact in data.facts:
        cell = fact.get("cell_id")
        marker = period_marker.get((fact.get("axis_id"), fact.get("period_id")))
        if cell and marker:
            found[cell] = marker
    return found


def _parents(data: AuditInput) -> dict[str, set[str]]:
    cell_row = {
        fact.get("cell_id"): fact.get("row_key")
        for fact in data.facts
        if fact.get("cell_id")
    }
    parents: dict[str, set[str]] = {}
    for link in data.links:
        parent = link.get("row_key")
        child = cell_row.get(link.get("ref_cell"))
        if parent and child and parent != child:
            parents.setdefault(child, set()).add(parent)
    return parents


def _ancestors(parents: dict[str, set[str]], row_key: str) -> set[str]:
    seen: set[str] = set()
    stack = list(parents.get(row_key, ()))
    while stack:
        parent = stack.pop()
        if parent in seen:
            continue
        seen.add(parent)
        stack.extend(parents.get(parent, ()))
    return seen


class MarkerMix(Rule):
    def check(self, data: AuditInput) -> list[Finding]:
        markers_of = _marker_of(data)
        by_formula: dict[tuple[str, str], set[str]] = {}
        owners: dict[tuple[str, str], str] = {}
        for link in data.links:
            row_key = link.get("row_key")
            ref_cell = link.get("ref_cell")
            marker = markers_of.get(ref_cell) if isinstance(ref_cell, str) else None
            if not row_key or not marker:
                continue
            key = (row_key, str(link.get("cell") or ""))
            by_formula.setdefault(key, set()).add(marker)
            owners[key] = row_key
        return [
            self.finding(data, row_key=owners[key], params={"markers": sorted(markers)})
            for key, markers in by_formula.items()
            if len(markers) > 1
        ]


def _chain_concepts(data: AuditInput) -> set[str]:
    """Понятия цепочки только тех метрик, которые применимы к типу модели."""

    metrics = data.applicable_metrics
    watched = set()
    dscr_family = {"dscr", "adscr", "dscr_min", "dscr_avg", "llcr", "plcr"}
    if metrics is None or metrics & dscr_family:
        watched.update({"debt_service", "dscr"})
    if metrics is None or "icr" in metrics:
        watched.update({"interest", "icr"})
    return watched


class UnmappedInMetricChain(Rule):
    def check(self, data: AuditInput) -> list[Finding]:
        if not data.bindings:
            return []
        concept_of = {
            row["row_key"]: declared_concept(row)
            for row in data.bindings
            if row.get("is_primary")
            and row.get("status") in _BOUND
            and row.get("row_key")
        }
        watched = _chain_concepts(data)
        if not ({"dscr", "icr"} & watched) & set(concept_of.values()):
            return []
        parents = _parents(data)
        findings = []
        for row in data.bindings:
            if row.get("status") != "unknown" or not row.get("row_key"):
                continue
            reached = {
                concept_of[key]
                for key in _ancestors(parents, row["row_key"])
                if key in concept_of
            }
            if {"debt_service", "interest"} & reached & watched:
                severity = "high"
            elif {"dscr", "icr"} & reached & watched:
                severity = "medium"
            else:
                continue
            findings.append(
                self.finding(
                    data,
                    row_key=row["row_key"],
                    severity=severity,
                    params={"status": "unknown"},
                )
            )
        return findings


MARKER_MIX = MarkerMix(
    "marker_mix",
    "1",
    "logic",
    "medium",
    ("period marker",),
    "В одном окне смешаны маркеры",
    ROWS_LINKS,
    2,
)


UNMAPPED_IN_METRIC_CHAIN = UnmappedInMetricChain(
    "unmapped_in_metric_chain",
    "1",
    "omission",
    "medium",
    ("metric chain",),
    "В цепочке коэффициента есть непривязанная строка",
    ROWS_LINKS,
    2,
)


ancestors = _ancestors


chain_concepts = _chain_concepts


marker_of = _marker_of


parents = _parents

__all__ = [
    "MARKER_MIX",
    "UNMAPPED_IN_METRIC_CHAIN",
    "ancestors",
    "chain_concepts",
    "marker_of",
    "parents",
]
