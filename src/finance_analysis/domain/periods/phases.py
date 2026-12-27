"""Словарь фаз периода (§5.4, §5.12).

Имена флагов таймлайна сюда не входят и не толкуются.
"""

from __future__ import annotations

from collections.abc import Iterable

from finance_analysis.domain.periods.verdict import Verdict

# Порядок словаря: строительство, затем эксплуатация.
PHASES = ("construction", "operation")


def phase_target(axis_id: str, period_key_base: str) -> str:
    return f"{axis_id}+{period_key_base}"


def phase_targets(
    periods: list[dict], events: Iterable[dict] = ()
) -> dict[str, tuple[str, str]]:
    """Index unambiguous time coordinates. Both components can contain '+'."""
    found: dict[str, tuple[str, str]] = {}
    ambiguous: set[str] = set()
    for period in periods:
        axis = period.get("axis_id")
        base = period.get("period_key_base") or period.get("period_id")
        if period.get("axis_kind") != "time" or not axis or not base:
            continue
        target = phase_target(axis, base)
        pair = (axis, base)
        # Repeated markers of one base represent the same decision.
        if found.setdefault(target, pair) != pair:
            ambiguous.add(target)
    for target in ambiguous:
        del found[target]
    # A new catalogue may contain only the *other* interpretation of an
    # accepted key. Older events have no coordinate and require uniqueness.
    assigned = {
        str(event.get("target") or ""): (event.get("evidence") or {}).get(
            "phase_coordinate"
        )
        for event in events
        if event.get("type") == "phase.set"
    }
    for target, coordinate in assigned.items():
        if coordinate is not None and coordinate != list(found.get(target, ())):
            found.pop(target, None)
    return found


def split_phase_target(target: str) -> tuple[str, str] | None:
    """Only valid for simple keys without a calendar. Resolve decisions via phase_targets."""
    axis_id, sep, base = target.partition("+")
    if not sep or not axis_id or not base or "+" in base:
        return None
    return axis_id, base


def check_phase_value(value: object) -> Verdict:
    if not isinstance(value, str) or value not in PHASES:
        return Verdict(False, "schema_invalid", "фаза вне словаря")
    return Verdict(True)


def check_phase_order(assignments: list[tuple[int, str]]) -> Verdict:
    """По index фаза оси не возвращается назад: construction → operation."""

    rank = {name: index for index, name in enumerate(PHASES)}
    last = -1
    for _index, phase in sorted(assignments, key=lambda item: item[0]):
        if phase not in rank:
            return Verdict(False, "schema_invalid", "фаза вне словаря")
        current = rank[phase]
        if current < last:
            return Verdict(False, "schema_invalid", "порядок фаз оси нарушен")
        last = current
    return Verdict(True)
