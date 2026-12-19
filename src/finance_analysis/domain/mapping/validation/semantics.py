"""Проверки §3.2 и §5.12. Синхронные, без ввода-вывода."""

from __future__ import annotations

import json

from finance_analysis.domain.mapping.matching.mapping import (
    is_local_binding,
    many_primaries_ok,
)
from finance_analysis.domain.mapping.rows.binding_resolution import declared_concept
from finance_analysis.domain.periods import Verdict

EVENT_TYPES = frozenset(
    {
        "concept.confirmed",
        "concept.set",
        "concept.rejected",
        "concept.ignored",
        "concept.absent",
        "phase.set",
        "actuals_end.set",
        "sign.set",
        "unit.set",
        "profile.set",
        "model_type.set",
        "mapping.remapped",
        "semantics.inferred",
        "binding.suspended",
    }
)


def check_event(
    *,
    event_type: str,
    target: str,
    concept: str | None,
    catalog: frozenset[str],
    targets: frozenset[str],
) -> Verdict:
    if event_type not in EVENT_TYPES:
        return Verdict(False, "schema_invalid", "неизвестный тип записи")
    if not target:
        return Verdict(False, "schema_invalid", "нет цели")
    if target not in targets:
        return Verdict(False, "ref_not_found", "цель не найдена в книге")
    if concept is not None and concept not in catalog:
        return Verdict(False, "concept_not_in_catalog", "понятие вне каталога")
    return Verdict(True)


def _concept(value) -> str | None:
    if value is None or value == "":
        return None
    return str(value)


def _binding_evidence(row: dict) -> dict:
    evidence = row.get("evidence") or row.get("evidence_json")
    if isinstance(evidence, str):
        try:
            evidence = json.loads(evidence)
        except json.JSONDecodeError:
            return {}
    return evidence if isinstance(evidence, dict) else {}


def check_derived(
    tables: dict, *, catalog: frozenset[str], row_keys: frozenset[str]
) -> Verdict:
    for dataset in ("bindings", "row_semantics"):
        for row in tables.get(dataset) or []:
            key = row.get("row_key")
            if key and key not in row_keys:
                return Verdict(False, "ref_not_found", "строка не найдена в книге")
    primaries: dict[str, list[dict]] = {}
    for row in tables.get("bindings") or []:
        names = [_concept(row.get("concept")), _concept(row.get("effective_concept"))]
        for name in names:
            if name is not None and name not in catalog:
                return Verdict(False, "concept_not_in_catalog", "понятие вне каталога")
        if not row.get("is_primary"):
            continue
        bound = _concept(declared_concept(row))
        if bound is None:
            continue
        if is_local_binding(bound):
            return Verdict(
                False,
                "concept_already_bound",
                "у локального понятия нет основной строки",
            )
        evidence = primaries.setdefault(bound, [])
        evidence.append(_binding_evidence(row) if bound == "financing_inflows" else {})
        if len(evidence) > 1 and not many_primaries_ok(bound, evidence):
            return Verdict(
                False, "concept_already_bound", "у понятия больше одной основной строки"
            )
    return Verdict(True)
