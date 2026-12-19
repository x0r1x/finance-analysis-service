"""ratios periods."""

from __future__ import annotations

from datetime import (
    date,
    datetime,
)

from finance_analysis.domain.findings import AuditInput
from finance_analysis.domain.periods import (
    marker_class,
    split_period_key,
)

_NO_YEAR = "year"


def _text(value) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _iso_date(text: str) -> date | None:
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _period_end(period: dict) -> date | None:
    raw = period.get("period_end")
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    if isinstance(raw, str) and raw:
        return _iso_date(raw[:10])
    return None


def _order(periods: list[dict]) -> list[dict]:
    def key(period: dict) -> tuple:
        index = period.get("period_index")
        if isinstance(index, bool) or not isinstance(index, int):
            index = 10**9
        return index, str(period.get("period_id") or "")

    return sorted(periods, key=key)


def _dedupe(periods: list[dict]) -> list[dict]:
    """Одинаковый `period_id` на разных осях — разные периоды."""

    seen: set[tuple] = set()
    found = []
    for period in _order(periods):
        key = (period.get("axis_id"), period.get("period_id"))
        if key in seen:
            continue
        seen.add(key)
        found.append(period)
    return found


def _periods_through(periods: list[dict], value: str) -> tuple[list[dict], list[dict]]:
    """Периоды до границы включительно и кандидаты, если база на оси неоднозначна.

    Граница — `period_id`, `period_key_base` или дата конца. Ось без этой
    границы пропускается: `period_id` уникален только вместе с `axis_id`.
    Непустой второй список значит, что базу нельзя выбрать и окно пустое.
    """

    selected = []
    ambiguous: list[dict] = []
    by_axis: dict[str, list[dict]] = {}
    for period in periods:
        axis_id = period.get("axis_id")
        if not isinstance(axis_id, str):
            continue
        by_axis.setdefault(axis_id, []).append(period)
    named = False
    for rows in by_axis.values():
        ordered = _order(rows)
        cut, extra = _boundary_cut(ordered, value)
        if extra:
            ambiguous.extend(extra)
            continue
        if cut is None:
            continue
        named = True
        selected.extend(ordered[: cut + 1])
    if ambiguous:
        return [], _unique_axis_periods(ambiguous)
    if named:
        return _dedupe(selected), []
    boundary = _iso_date(value)
    if boundary is None:
        return [], []
    return (
        _dedupe(
            [
                period
                for period in periods
                if (end := _period_end(period)) is not None and end <= boundary
            ]
        ),
        [],
    )


def _boundary_cut(ordered: list[dict], value: str) -> tuple[int | None, list[dict]]:
    """Индекс границы на одной оси. Точный `period_id` важнее общей базы.

    Несколько периодов одной базы режутся только по единственному явному факту.
    Иначе второй элемент — все такие периоды, и границу не выбирают.
    """

    keys = [row.get("period_id") for row in ordered]
    if value in keys:
        return keys.index(value), []
    matches = [
        index
        for index, row in enumerate(ordered)
        if row.get("period_key_base") == value
    ]
    if not matches:
        return None, []
    if len(matches) == 1:
        return matches[0], []
    actual = [index for index in matches if _clearly_actual(ordered[index])]
    if len(actual) == 1:
        return actual[0], []
    return None, [ordered[index] for index in matches]


_PLAN_CLASSES = frozenset({"plan", "estimate"})


def _marker_signals(period: dict) -> list[str]:
    """Класс, маркер и суффикс `period_id`, как их читает словарь маркеров."""

    seen = []
    klass = period.get("marker_class")
    if isinstance(klass, str) and klass.strip():
        seen.append(klass.strip())
    marker = period.get("period_marker")
    if isinstance(marker, str) and marker.strip():
        seen.append(marker_class(marker) or "other")
    suffix = _period_suffix(period.get("period_id"))
    if suffix:
        seen.append(marker_class(suffix) or "other")
    return seen


def _clearly_actual(period: dict) -> bool:
    """Класс `actual`, явный маркер факта или суффикс `period_id`. Противоречие — не факт."""

    seen = _marker_signals(period)
    return bool(seen) and set(seen) == {"actual"}


def _clearly_plan(period: dict) -> bool:
    """План или прогноз: достаточно одного сигнала класса `plan` или `estimate`."""

    return any(item in _PLAN_CLASSES for item in _marker_signals(period))


def _drop_plans(window: list[dict], keep_id: str | None) -> list[dict]:
    """План и прогноз из окна факта. Точный `period_id` явной границы остаётся сам."""

    return [
        period
        for period in window
        if not _clearly_plan(period)
        or (keep_id is not None and period.get("period_id") == keep_id)
    ]


def _period_suffix(period_id) -> str | None:
    if not isinstance(period_id, str):
        return None
    _base, marker = split_period_key(period_id)
    return marker


def _unique_axis_periods(periods: list[dict]) -> list[dict]:
    seen = set()
    found = []
    for period in periods:
        key = (period.get("axis_id"), period.get("period_id"))
        if key in seen:
            continue
        seen.add(key)
        found.append(period)
    return found


def _named_window(data: AuditInput, value: str, source: str) -> tuple | None:
    window, ambiguous = _periods_through(data.periods, value)
    if ambiguous:
        return ("ambiguous", ambiguous, value)
    kept = _drop_plans(window, value if source == "explicit" else None)
    if not kept:
        return None
    return ("window", kept, source, value)


NO_YEAR = _NO_YEAR


PLAN_CLASSES = _PLAN_CLASSES


boundary_cut = _boundary_cut


clearly_actual = _clearly_actual


clearly_plan = _clearly_plan


dedupe = _dedupe


drop_plans = _drop_plans


iso_date = _iso_date


marker_signals = _marker_signals


named_window = _named_window


order = _order


period_end = _period_end


period_suffix = _period_suffix


periods_through = _periods_through


text = _text


unique_axis_periods = _unique_axis_periods

__all__ = [
    "NO_YEAR",
    "PLAN_CLASSES",
    "boundary_cut",
    "clearly_actual",
    "clearly_plan",
    "dedupe",
    "drop_plans",
    "iso_date",
    "marker_signals",
    "named_window",
    "order",
    "period_end",
    "period_suffix",
    "periods_through",
    "text",
    "unique_axis_periods",
]
