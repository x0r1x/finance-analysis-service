"""mapping verify."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

from finance_analysis.domain.mapping.rows.binding_evidence import (
    depreciation_evidence_error,
    stamped_depreciation_evidence,
)

from .mapping_lexical import HUMAN as _HUMAN
from .mapping_lexical import OPERATING_PROFIT_MEANING
from .mapping_types import Assignment

AGREE_SHARE = Decimal("0.8")


def verify_numeric(
    assigned: dict[str, Assignment],
    rows: list[dict],
    values: dict[str, dict[tuple[str, str], Decimal]],
) -> dict[str, Assignment]:
    """Стадия 6: арифметика книги сошлась → source verified (§5.5).

    cfads / |debt_service| ≈ dscr и |debt_service| ≈ |interest| + |principal| по ≥ 80 % периодов
    с ненулевым обслуживанием долга. Меняется только source у inferred-привязок; статус и понятие — нет.
    """

    row_of = {row["binding_key"]: row["row_key"] for row in rows}
    primary: dict[str, list[str]] = {}
    for key, item in assigned.items():
        if (
            item.is_primary
            and item.concept
            and item.status in {"bound", "bound_with_warning"}
        ):
            primary.setdefault(item.concept, []).append(key)
    one = {concept: keys[0] for concept, keys in primary.items() if len(keys) == 1}

    def series(concept: str) -> dict[tuple[str, str], Decimal]:
        return values.get(row_of.get(one.get(concept, ""), ""), {})

    checks: list[tuple[str, tuple[str, ...]]] = []
    if {"cfads", "debt_service", "dscr"} <= set(one):
        cash, service, ratio = series("cfads"), series("debt_service"), series("dscr")
        pairs = [
            (cash[p] / abs(service[p]), abs(ratio[p]))
            for p in service
            if service[p] != 0 and p in cash and p in ratio
        ]
        if _agree(pairs):
            checks.append(("dscr_identity", ("cfads", "debt_service")))
    if {"debt_service", "interest", "principal"} <= set(one):
        service, interest, principal = (
            series("debt_service"),
            series("interest"),
            series("principal"),
        )
        pairs = [
            (abs(service[p]), abs(interest[p]) + abs(principal[p]))
            for p in service
            if service[p] != 0 and p in interest and p in principal
        ]
        if _agree(pairs):
            checks.append(("ds_composition", ("debt_service", "interest", "principal")))
    out = dict(assigned)
    for reason, concepts in checks:
        for concept in concepts:
            key = one[concept]
            item = out[key]
            if item.source not in {"inferred", "verified"}:
                continue
            evidence = {
                **item.evidence,
                "verified": sorted({*item.evidence.get("verified", []), reason}),
            }
            out[key] = replace(item, source="verified", evidence=evidence)
    return out


def _agree(pairs: list[tuple[Decimal, Decimal]]) -> bool:
    if len(pairs) < 2:
        return False
    hits = sum(
        1
        for left, right in pairs
        if abs(left - right) <= max(Decimal("0.005"), abs(right) * Decimal("0.005"))
    )
    return Decimal(hits) / Decimal(len(pairs)) >= AGREE_SHARE


def absent_in_journal(events: list[dict]) -> frozenset[str]:
    """Понятия с действующей записью `concept.absent` в журнале книги (§5.10.5)."""

    return frozenset(_decisions(events)[2])


def _service_confirmation(event: dict) -> bool:
    return (
        event.get("source") == "auto_confirmed" or event.get("actor_type") == "service"
    )


def _decisions(events: list[dict]):
    from finance_analysis.domain.kernel import fold

    human: dict[str, str] = {}
    automatic: dict[str, str] = {}
    accepted: dict[str, str] = {}
    marks: dict[str, dict] = {}
    for event in sorted(events, key=lambda item: int(item["seq"])):
        kind = event.get("type")
        binding = str(event.get("binding_key") or event.get("target") or "")
        value = event.get("value")
        if kind not in _HUMAN or not isinstance(value, str) or binding == "book":
            continue
        if _service_confirmation(event):
            if binding not in human:
                automatic[binding] = value
            continue
        human[binding] = value
        automatic.pop(binding, None)
        raw = event.get("evidence")
        if isinstance(raw, dict) and depreciation_evidence_error(value, raw) is None:
            marks[binding] = stamped_depreciation_evidence(raw, event)
        else:
            marks.pop(binding, None)
        if (
            event.get("meaning") == OPERATING_PROFIT_MEANING
            and value == "operating_profit"
        ):
            accepted[binding] = OPERATING_PROFIT_MEANING
        else:
            accepted.pop(binding, None)
    ignored: set[str] = set()
    absent: set[str] = set()
    for event in sorted(fold(events).values(), key=lambda item: int(item["seq"])):
        kind = event.get("type")
        binding = str(event.get("binding_key") or event.get("target") or "")
        value = event.get("value")
        if kind == "concept.ignored":
            ignored.add(binding)
        elif kind == "concept.absent" and isinstance(value, str):
            absent.add(value)
    return human, ignored, absent, accepted, marks, automatic


agree = _agree


decisions = _decisions


service_confirmation = _service_confirmation

__all__ = [
    "AGREE_SHARE",
    "agree",
    "decisions",
    "service_confirmation",
]
