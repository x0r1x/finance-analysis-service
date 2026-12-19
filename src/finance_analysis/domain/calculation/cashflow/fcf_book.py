"""fcf book."""

from __future__ import annotations

from decimal import (
    Decimal,
    InvalidOperation,
)

from finance_analysis.domain.mapping import (
    HUMAN_SOURCES,
    declared_concept,
)
from finance_analysis.domain.mapping.rows.fact_reading import close as _close

from .fcf_rows import BOUND as _BOUND
from .fcf_rows import money as _money

_NO_ANNUAL = "Годовой FCFF не посчитан. Число книги не вход калькулятора."


_DIFFERS = "Годовой FCFF не совпал с числом книги."


_GUARDED = ("operating_cash_flow", "capex")


def _book_mismatch(
    rows: list[dict], periods: list[dict], book: list[dict]
) -> list[dict]:
    """Год сверки — сумма кварталов calendar_year. Нет годового числа — так и пишем."""

    if not book:
        return []
    notes = []
    for item in book:
        if not isinstance(item, dict):
            continue
        book_value = _book_figure(item.get("value"))
        if book_value is None:
            continue
        year = _year(item.get("calendar_year"))
        fas = _fas_for_year(rows, periods, year) if year is not None else None
        if fas is not None and _close(fas, book_value):
            continue
        cell = item.get("cell_id") or item.get("cell")
        notes.append(
            {
                "code": "fcff_book_mismatch",
                "params": {
                    "cell": None if cell is None else str(cell),
                    "book": book_value,
                    "fas": fas,
                    "calendar_year": year,
                    "message": _NO_ANNUAL if fas is None else _DIFFERS,
                },
            }
        )
    return notes


def _fas_for_year(rows: list[dict], periods: list[dict], year: int) -> Decimal | None:
    """Одна ось и одно зерно. Нет периода этой оси — годового числа нет."""

    period_of = {
        (period.get("axis_id"), period.get("period_id")): period for period in periods
    }
    located: list[tuple[dict, dict]] = []
    for row in rows:
        period = period_of.get((row.get("axis_id"), row.get("period_id")))
        if period is None or _year(period.get("calendar_year")) != year:
            continue
        located.append((period, row))
    scopes = {(period.get("axis_id"), period.get("grain")) for period, _row in located}
    if len(scopes) != 1:
        return None
    axis_id, grain = next(iter(scopes))
    needed: set[tuple] = set()
    for period in periods:
        if period.get("axis_id") != axis_id or period.get("grain") != grain:
            continue
        if _year(period.get("calendar_year")) != year:
            continue
        needed.add((axis_id, period.get("period_id")))
    got = {(period.get("axis_id"), period.get("period_id")) for period, _row in located}
    if got != needed or not needed:
        return None
    values: list[Decimal] = []
    for _period, row in located:
        value = row.get("value")
        if row.get("status") != "computed" or not isinstance(value, Decimal):
            return None
        values.append(value)
    if len(values) != len(needed):
        return None
    return _money(sum(values, Decimal(0)))


def _year(value) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def _book_figure(value) -> Decimal | None:
    if isinstance(value, bool) or value is None or isinstance(value, float):
        return None
    if isinstance(value, Decimal):
        number = value
    elif isinstance(value, (int, str)):
        try:
            number = Decimal(value)
        except InvalidOperation:
            return None
    else:
        return None
    return _money(number)


def _ambiguous_primary(bindings: list[dict], absent: frozenset[str]) -> str | None:
    """Имя OCF или capex, если основных строк больше одной."""

    counts = {name: 0 for name in _GUARDED}
    for row in bindings:
        concept = declared_concept(row)
        if concept not in counts:
            continue
        if not (row.get("is_primary") and row.get("status") in _BOUND):
            continue
        if concept in absent and row.get("source") not in HUMAN_SOURCES:
            continue
        counts[concept] += 1
    for name in _GUARDED:
        if counts[name] > 1:
            return name
    return None


DIFFERS = _DIFFERS


GUARDED = _GUARDED


NO_ANNUAL = _NO_ANNUAL


ambiguous_primary = _ambiguous_primary


book_figure = _book_figure


book_mismatch = _book_mismatch


fas_for_year = _fas_for_year


year = _year

__all__ = [
    "DIFFERS",
    "GUARDED",
    "NO_ANNUAL",
    "ambiguous_primary",
    "book_figure",
    "book_mismatch",
    "fas_for_year",
    "year",
]
