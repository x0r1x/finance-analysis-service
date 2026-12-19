"""Способ показа периода у fact-строки (§5.5.2).

У строки, которая не `ytd` и не `ltm`, способ показа — `period`.
`ytd` ставится по заголовку или по формуле этой же строки, которая
прибавляет предыдущую ячейку и сбрасывается в начале года. Явный заголовок
сильнее формулы: формула его не отменяет. Форма ряда основанием не служит.
`unknown` здесь не ставится: это обычный исход для строки без признака,
и каскад считает его сильнее `ytd`.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from functools import cached_property
from typing import Any

from finance_analysis.domain.book import parse_decimal_text
from finance_analysis.domain.periods.glossary import normalize_label
from finance_analysis.domain.periods.periods import (
    resolve_period_dates,
    split_period_key,
)

from .period_dates import (
    GRAIN_MONTHS,
    as_date,
    basis_of,
    covered_months,
    grain_span,
    keys_for_basis,
    month_span,
    year_of,
)
from .period_dates import as_date as _as_date
from .period_dates import month_span as _month_span
from .period_dates import year_of as _year_of
from .period_formula import QUARTER_DIFFERENCE as _QUARTER_DIFFERENCE
from .period_formula import QUARTER_STATEMENT as _QUARTER_STATEMENT
from .period_formula import ltm_formula as _ltm_formula
from .period_formula import ytd_formula as _ytd_formula
from .period_labels import apply_block_titles
from .period_labels import column_headers as _column_headers
from .period_labels import columns_agree as _columns_agree
from .period_labels import header_ytd as _header_ytd
from .period_labels import label_forces_period as _label_forces_period
from .period_labels import label_ltm as _label_ltm
from .period_labels import phrase_ltm as _phrase_ltm
from .period_labels import phrase_ytd as _phrase_ytd
from .period_labels import row_header as _row_header


class PeriodBasisResolver:
    """Ссылки и координаты одного снимка; индекс строится только для проверки формул."""

    def __init__(self, links: list[dict] | None, facts: list[dict] | None) -> None:
        self._links = links or []
        self._facts = facts

    @cached_property
    def _links_by_row(self) -> dict[str, list[dict]]:
        found: dict[str, list[dict]] = {}
        for link in self._links:
            found.setdefault(str(link.get("row_key") or ""), []).append(link)
        return found

    @cached_property
    def located(self) -> dict[str, tuple[str, str]]:
        return _located(self._links, self._facts)

    def formulas(self, row_key: str) -> dict[str, list[dict]]:
        return _formulas_by_period(self._links_by_row.get(row_key, []), row_key)

    def classify(
        self,
        row: dict,
        *,
        calendar: dict | None,
        series: dict | None,
    ) -> tuple[str, str]:
        """Возвращает способ показа и источник: label, header, formula или default."""

        label = str(row.get("label") or "")
        if _label_ltm(label):
            return "ltm", "label"
        row_header = _row_header(row)
        columns = _column_headers(series, calendar)
        # Согласованные колонки LTM сильнее заголовка раздела. Заголовок сильнее формулы.
        if _columns_agree(columns, _phrase_ltm):
            return "ltm", "header"
        if _header_ytd(row) or _columns_agree(columns, _phrase_ytd):
            return "ytd", "header"
        if _phrase_ltm(row_header):
            return "ltm", "header"
        if _label_forces_period(label):
            return "period", "default"
        if self._links and _ltm_formula(row, self, calendar, series):
            return "ltm", "formula"
        if row.get("ytd_from_quarterly_series") or (
            self._links and _ytd_formula(row, self, calendar, series)
        ):
            return "ytd", "formula"
        return "period", "default"


def classify_period_basis(
    row: dict,
    *,
    calendar: dict | None,
    links: list[dict] | None,
    series: dict | None,
    facts: list[dict] | None = None,
) -> tuple[str, str]:
    """Возвращает способ показа и источник: `label`, `header`, `formula` или `default`.

    `row` — fact-строка. `calendar` сопоставляет `(axis_id, period_id)` с зерном,
    датами и текстом заголовка колонки.     `links` — рёбра графа формул. `series` — значения строки, чтобы заголовок
    колонки читался только там, где есть число. `facts` добавляет в карту
    ячейку введённого числа: у неё есть `cell_id`, но нет формулы.
    """

    return PeriodBasisResolver(links, facts).classify(
        row, calendar=calendar, series=series
    )


def accumulated_quarter_sources(
    rows: list[dict],
    by_row: dict[str | None, list[dict]] | None,
    periods: list[dict] | None,
) -> set[str]:
    """Находит накопительный ряд по формуле поквартального ряда и её кэшу."""

    if not by_row or not periods:
        return set()
    quarter_starts = {}
    for period in periods:
        start = _as_date(period.get("period_start"))
        end = _as_date(period.get("period_end"))
        if (
            period.get("grain") == "quarter"
            and start
            and end
            and start.year == end.year
            and start.day == 1
            and start.month in (1, 4, 7, 10)
            and end.month == start.month + 2
        ):
            quarter_starts[(period["axis_id"], period["period_id"])] = start
    if not quarter_starts:
        return set()
    located: dict[tuple[str, int], list[dict]] = {}
    for row in rows:
        if row.get("kind") == "fact" and isinstance(row.get("row_num"), int):
            located.setdefault((str(row.get("sheet")), row["row_num"]), []).append(row)
    accumulated = set()
    for row in rows:
        number = row.get("row_num")
        formula = row.get("formula")
        if (
            not isinstance(number, int)
            or not isinstance(formula, str)
            or not _QUARTER_STATEMENT.search(_row_header(row))
        ):
            continue
        match = _QUARTER_DIFFERENCE.fullmatch("".join(formula.upper().split()))
        if match is None:
            continue
        ref = match["source"][1:]
        source_number = number + int(ref[1:-1]) if ref.startswith("[") else int(ref)
        label = normalize_label(str(row.get("label") or ""))
        candidates = [
            source
            for source in located.get((str(row.get("sheet")), source_number), [])
            if label
            and source is not row
            and normalize_label(str(source.get("label") or "")) == label
        ]
        if len(candidates) != 1:
            continue
        source_key = candidates[0]["row_key"]
        source_values = _quarter_numbers(by_row.get(source_key, []), quarter_starts)
        own_values = _quarter_numbers(
            by_row.get(row.get("row_key"), []), quarter_starts
        )
        if _confirms_quarter_difference(source_values, own_values):
            accumulated.add(source_key)
    return accumulated


def _quarter_numbers(
    facts: list[dict], starts: dict
) -> dict[tuple[str, date], Decimal]:
    values: dict[tuple[str, date], Decimal] = {}
    for fact in facts:
        start = starts.get((fact.get("axis_id"), fact.get("period_id")))
        raw = fact.get("normalized_value")
        value = parse_decimal_text(str(raw)) if raw is not None else None
        if start is not None and value is not None and value.is_finite():
            key = (fact["axis_id"], start)
            if key in values and values[key] != value:
                return {}
            values[key] = value
    return values


def _confirms_quarter_difference(source: dict, quarterly: dict) -> bool:
    reset = False
    differences = 0
    for (axis, start), value in quarterly.items():
        current = source.get((axis, start))
        if current is None:
            continue
        previous = (
            Decimal(0)
            if start.month == 1
            else source.get((axis, start.replace(month=start.month - 3)))
        )
        if previous is None:
            continue
        expected = current - previous
        if abs(value - expected) > max(1, abs(value), abs(expected)) * Decimal("1e-10"):
            return False
        if start.month == 1 and current != 0:
            reset = True
        elif previous != 0:
            differences += 1
    return reset and differences >= 2


def restate_series(
    totals: dict[tuple, Decimal],
    binding: Mapping[str, Any],
    periods: list[dict],
    aligned: dict,
    *,
    journal: list | None = None,
    origins: dict | None = None,
) -> dict[tuple, Decimal]:
    """Переводит нарастающий итог в значение за период.

    Для подгодового периода после начала года нужен накопительный вход с
    той же оси и тем же зерном накануне его начала. Годовой период и первый
    период с 1 января уже содержат свои итоговые значения.
    """

    basis, source = basis_of(binding)
    if basis != "ytd" or source not in {"header", "formula"}:
        return totals
    result = dict(totals)
    slots = []
    ends: dict[tuple, set[tuple]] = {}
    for period in periods:
        axis = period.get("axis_id")
        own = (axis, period.get("period_id"))
        key = aligned.get(own, own)
        span = grain_span(period.get("grain"))
        start, end = _ytd_bounds(period, span)
        year = start.year if start is not None else _year_of(period)
        valid = (
            span is not None and start is not None and end is not None and start <= end
        )
        slots.append((key, axis, span, year, start, valid))
        if valid and end is not None:
            ends.setdefault((axis, span, year, end.toordinal()), set()).add(key)

    known = origins or {}
    for key, axis, span, year, start, valid in slots:
        if key not in totals or span == 12:
            continue
        if valid and start is not None and (start.month, start.day) == (1, 1):
            continue
        previous_key = None
        if valid and start is not None:
            candidates = ends.get((axis, span, year, start.toordinal() - 1), ())
            if len(candidates) == 1:
                (previous_key,) = candidates
        previous = totals.get(previous_key) if previous_key is not None else None
        current = totals[key]
        if previous is None:
            result.pop(key, None)
        else:
            result[key] = current - previous
        if journal is not None:
            reason = "previous_ytd_missing" if previous is None else None
            journal.append(
                _ytd_note(known, key, previous_key, current, previous, year, reason)
            )
    return result


def _ytd_bounds(period: dict, span: int | None) -> tuple[date | None, date | None]:
    start = _as_date(period.get("period_start"))
    end = _as_date(period.get("period_end"))
    if span in {None, 12} or (start is not None and end is not None):
        return start, end
    base, _ = split_period_key(
        str(period.get("period_key_base") or period.get("period_id") or "")
    )
    try:
        left, right, _ = resolve_period_dates(
            base,
            calendar_year=_year_of(period),
            start_date=None,
            end_date=None,
            previous_end=None,
        )
    except ValueError:
        return start, end
    if left is None or right is None or len(_month_span(left, right)) != span:
        return start, end
    if start not in (None, left) or end not in (None, right):
        return start, end
    return left, right


ytd_bounds = _ytd_bounds


def _ytd_note(
    origins: dict,
    key: tuple,
    previous_key: tuple | None,
    current: Decimal,
    previous: Decimal | None,
    year: int | None,
    reason: str | None,
) -> dict:
    current_origin = origins.get(key) or {}
    previous_origin = origins.get(previous_key) or {}
    return {
        "key": key,
        "previous_key": previous_key,
        "current_cells": tuple(current_origin.get("cells") or ()),
        "previous_cells": tuple(previous_origin.get("cells") or ()),
        "current_raw": current_origin.get("raw", current),
        "previous_raw": previous_origin.get("raw", previous),
        "current_effective": current,
        "previous_effective": previous,
        "difference": None if previous is None else current - previous,
        "year": year,
        "reset_rule": "subtract_only_within_year",
        "reason": reason,
    }


def _formulas_by_period(links: list[dict], row_key: str) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {}
    for formula in _formulas(links, row_key).values():
        grouped.setdefault(str(formula.get("period_id") or ""), []).append(formula)
    return grouped


def _formulas(links: list[dict], row_key: str) -> dict[str, dict]:
    found: dict[str, dict] = {}
    for link in links:
        if str(link.get("row_key") or "") != row_key:
            continue
        cell = str(link.get("cell") or "")
        item = found.setdefault(
            cell,
            {
                "formula": link.get("formula"),
                "formula_class": link.get("formula_class"),
                "period_id": link.get("period_id"),
                "cell": cell,
                "refs": set(),
            },
        )
        if link.get("ref_cell"):
            item["refs"].add(str(link["ref_cell"]))
    return found


def _located(
    links: list[dict] | None, facts: list[dict] | None = None
) -> dict[str, tuple[str, str]]:
    """Ячейка → строка и период. Введённое число берётся из факта, формула — из связи."""

    found: dict[str, tuple[str, str]] = {}
    for fact in facts or []:
        cell = fact.get("cell_id")
        row_key = fact.get("row_key")
        period_id = fact.get("period_id")
        if cell and row_key and period_id:
            found[str(cell)] = (str(row_key), str(period_id))
    for link in links or []:
        cell = link.get("cell")
        row_key = link.get("row_key")
        period_id = link.get("period_id")
        if cell and row_key and period_id:
            found[str(cell)] = (str(row_key), str(period_id))
    return found


__all__ = [
    "GRAIN_MONTHS",
    "PeriodBasisResolver",
    "accumulated_quarter_sources",
    "apply_block_titles",
    "as_date",
    "basis_of",
    "classify_period_basis",
    "covered_months",
    "grain_span",
    "keys_for_basis",
    "month_span",
    "restate_series",
    "year_of",
    "ytd_bounds",
]
