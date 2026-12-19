"""period dates."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import (
    date,
    datetime,
)
from typing import Any

# Длина периода по `grain` оси builder. Неизвестный grain — длина неизвестна.
GRAIN_MONTHS = {
    "year": 12,
    "model_year": 12,
    "half": 6,
    "half_year": 6,
    "quarter": 3,
    "month": 1,
}


_GRAIN_MONTHS = GRAIN_MONTHS


def basis_of(binding: Mapping[str, Any]) -> tuple[str, str]:
    """Читает способ показа из `evidence` или из `evidence_json` привязки."""

    evidence = binding.get("evidence")
    if not isinstance(evidence, dict):
        raw = binding.get("evidence_json")
        if isinstance(raw, str) and raw:
            try:
                loaded = json.loads(raw)
            except json.JSONDecodeError:
                loaded = {}
            evidence = loaded if isinstance(loaded, dict) else {}
        else:
            evidence = {}
    return str(evidence.get("period_basis") or "period"), str(
        evidence.get("period_basis_source") or ""
    )


def keys_for_basis(keys: list, binding: dict) -> list:
    """Оставляет конец окна у строки `ltm`, чтобы четыре квартала не складывались."""

    if keys and basis_of(binding)[0] == "ltm":
        return [keys[-1]]
    return list(keys)


def grain_span(grain: str | None) -> int | None:
    """Длина одного периода в месяцах. Неизвестный grain длину не имеет."""

    return _GRAIN_MONTHS.get(str(grain or "").lower())


def covered_months(series: dict, calendar: dict | None) -> tuple[str | None, int]:
    """Возвращает зерно строки и число покрытых месяцев.

    Зерно одно на все периоды, где у строки есть значение. Смешанное зерно
    или отсутствие дат дают пустое зерно: такие строки шаг покрытия не сравнивает.
    Месяц считается по `period_start` и `period_end`, включая оба конца.
    """

    if not calendar:
        return None, 0
    grains: set[str] = set()
    months: set[tuple[int, int]] = set()
    for key in series:
        meta = calendar.get(key)
        if not meta:
            continue
        grain = str(meta.get("grain") or "").lower()
        if grain:
            grains.add(grain)
        start = _as_date(meta.get("period_start"))
        end = _as_date(meta.get("period_end"))
        if start is None or end is None or end < start:
            continue
        months |= _month_span(start, end)
    if len(grains) != 1 or not months:
        return None, 0
    return next(iter(grains)), len(months)


def _sums_formula(formula: dict) -> bool:
    text = str(formula.get("formula") or "").casefold()
    kind = str(formula.get("formula_class") or "").casefold()
    return "sum" in kind or "sum" in text or "+" in text


def _year_of(period: dict) -> int | None:
    year = period.get("calendar_year")
    if isinstance(year, int):
        return year
    start = _as_date(period.get("period_start"))
    if start is not None:
        return start.year
    return None


year_of = _year_of


def _as_date(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value:
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


as_date = _as_date


def _month_span(start: date, end: date) -> set[tuple[int, int]]:
    months: set[tuple[int, int]] = set()
    year, month = start.year, start.month
    last = (end.year, end.month)
    while (year, month) <= last:
        months.add((year, month))
        month += 1
        if month == 13:
            year, month = year + 1, 1
    return months


month_span = _month_span


GRAIN_MONTHS = _GRAIN_MONTHS


as_date = _as_date


month_span = _month_span


sums_formula = _sums_formula


year_of = _year_of

__all__ = [
    "GRAIN_MONTHS",
    "as_date",
    "month_span",
    "sums_formula",
    "year_of",
]
