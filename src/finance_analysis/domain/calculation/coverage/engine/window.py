"""Окно покрытия: двенадцать месяцев и календарный сдвиг.

Лист без импортов из цикла расчёта. ``metrics`` и ``cover_metrics`` читают его вниз.
"""

from __future__ import annotations

from datetime import date, timedelta
from itertools import pairwise

WINDOW_MONTHS = 12


def add_months(day: date, months: int) -> date:
    """Тот же день через `months` месяцев; конец месяца остаётся концом."""

    month0 = day.month - 1 + months
    year, month = day.year + month0 // 12, month0 % 12 + 1
    last = month_last(year, month)
    return date(year, month, min(day.day, last))


def month_last(year: int, month: int) -> int:
    following = date(year + month // 12, month % 12 + 1, 1)
    return (following - timedelta(days=1)).day


def dated(period: dict) -> bool:
    return (
        period.get("period_start") is not None and period.get("period_end") is not None
    )


def window(ordered: list[dict], period: dict, direction: str) -> list[dict] | None:
    if direction == "lookforward":
        start = period["period_start"]
        stop = add_months(start, WINDOW_MONTHS) - timedelta(days=1)
    else:
        stop = period["period_end"]
        start = add_months(stop + timedelta(days=1), -WINDOW_MONTHS)
    found = [
        item
        for item in ordered
        if dated(item) and item["period_start"] >= start and item["period_end"] <= stop
    ]
    if (
        not found
        or found[0]["period_start"] != start
        or found[-1]["period_end"] != stop
    ):
        return None
    for before, after in pairwise(found):
        if before["period_end"] + timedelta(days=1) != after["period_start"]:
            return None
    return found
