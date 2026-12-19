"""debt dates."""

from __future__ import annotations

from collections import defaultdict

from finance_analysis.domain.mapping import (
    HUMAN_SOURCES,
    declared_concept,
)

from .debt_text import BOUND as _BOUND
from .debt_text import DATED_CONCEPTS as _DATED_CONCEPTS
from .debt_text import evidence as _evidence
from .debt_text import period_record as _period_record

_EXPLICIT_MARKERS = frozenset({"actual", "plan", "estimate"})


def _dated_pool(facts, bindings, ends, owned: frozenset[str]):
    """Факты строки и кандидаты понятий плана. На каждую дату список не перечитывается."""

    by_row = defaultdict(list)
    for fact in facts:
        by_row[fact.get("row_key")].append(fact)
    pools = {}
    for concept in owned & _DATED_CONCEPTS:
        pools[concept] = [
            row
            for row in bindings
            if declared_concept(row) == concept
            and row.get("status") in _BOUND
            and not row.get("stale")
            and not (
                _evidence(row).get("role") == "component"
                and row.get("source") not in HUMAN_SOURCES
            )
        ]
    return by_row, ends, pools


def _explicit_marker(period: dict | None) -> str | None:
    if not period:
        return None
    marker = str(period.get("marker_class") or "").strip().casefold()
    return marker if marker in _EXPLICIT_MARKERS else None


def _markers_compatible(left: dict | None, right: dict | None) -> bool:
    one, other = _explicit_marker(left), _explicit_marker(right)
    return one is None or other is None or one == other


def _note_source_markers(facts, ends):
    located: dict[str, set[str]] = defaultdict(set)
    for fact in facts:
        cell = fact.get("cell_id")
        marker = _explicit_marker(_period_record(ends, fact))
        if cell and marker:
            located[cell].add(marker)
    marked = []
    for fact in facts:
        markers = located.get(fact.get("value_source_cell"))
        if markers:
            marked.append({**fact, "source_markers": frozenset(markers)})
        else:
            marked.append(fact)
    return marked


def _foreign_source(fact: dict, period: dict) -> bool:
    """Формула, чей источник лежит в другой явной фазе, в этот состав не входит."""

    markers = fact.get("source_markers")
    target = _explicit_marker(period)
    if not markers or target is None:
        return False
    return any(marker != target for marker in markers)


def _foreign_phase_candidates(fact, candidates, ends) -> bool:
    own = _explicit_marker(_period_record(ends, fact))
    if own is None or not candidates:
        return False
    for source in candidates:
        marker = _explicit_marker(_period_record(ends, source))
        if marker is None or marker == own:
            return False
    return True


def _same_end(fact: dict, period: dict, ends: dict) -> bool:
    fact_period = _period_record(ends, fact)
    end = period.get("period_end")
    if end is None:
        return fact.get("axis_id") == period.get("axis_id") and fact.get(
            "period_id"
        ) == period.get("period_id")
    fact_end = None if fact_period is None else fact_period.get("period_end")
    return fact_end == end


def _input_markers(period, facts, bindings, ends, active) -> list[str]:
    """Явные фазы входов одной даты, если их больше одной, а у оси маркера нет."""

    if _explicit_marker(period) is not None:
        return []
    keys = {
        row.get("row_key")
        for row in bindings
        if declared_concept(row) in active
        and row.get("status") in _BOUND
        and not row.get("stale")
    }
    found: list[str] = []
    for fact in facts:
        if fact.get("row_key") not in keys or not _same_end(fact, period, ends):
            continue
        markers = set()
        own = _explicit_marker(_period_record(ends, fact))
        if own:
            markers.add(own)
        for marker in fact.get("source_markers") or ():
            if marker in _EXPLICIT_MARKERS:
                markers.add(marker)
        for marker in markers:
            if marker not in found:
                found.append(marker)
    return found if len(found) > 1 else []


def _on_date(fact: dict, period: dict, ends: dict) -> bool:
    """Та же дата окончания. Явные actual, plan и estimate между собой не смешиваются.

    Неизвестный маркер старого экспорта дату не делит. Ось без маркера фазу не задаёт:
    разные явные фазы её входов разбираются по отдельности.
    """

    return (
        _same_end(fact, period, ends)
        and _markers_compatible(period, _period_record(ends, fact))
        and not _foreign_source(fact, period)
    )


def _same_date(fact: dict, period: dict, periods: list[dict], end) -> bool:
    own = fact.get("axis_id") == period.get("axis_id") and fact.get(
        "period_id"
    ) == period.get("period_id")
    fact_period = None
    for item in periods:
        if item.get("axis_id") == fact.get("axis_id") and item.get(
            "period_id"
        ) == fact.get("period_id"):
            fact_period = item
            break
    if end is None:
        same = own
    elif fact_period is not None:
        same = fact_period.get("period_end") == end
    else:
        same = own
    return (
        bool(same)
        and _markers_compatible(period, fact_period)
        and not _foreign_source(fact, period)
    )


EXPLICIT_MARKERS = _EXPLICIT_MARKERS


dated_pool = _dated_pool


explicit_marker = _explicit_marker


foreign_phase_candidates = _foreign_phase_candidates


foreign_source = _foreign_source


input_markers = _input_markers


markers_compatible = _markers_compatible


note_source_markers = _note_source_markers


on_date = _on_date


same_date = _same_date


same_end = _same_end

__all__ = [
    "EXPLICIT_MARKERS",
    "dated_pool",
    "explicit_marker",
    "foreign_phase_candidates",
    "foreign_source",
    "input_markers",
    "markers_compatible",
    "note_source_markers",
    "on_date",
    "same_date",
    "same_end",
]
