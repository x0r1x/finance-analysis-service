"""housing names."""

from __future__ import annotations

from finance_analysis.domain.calculation.coverage.engine.housing_dscr import (
    SERVICE_NOTE,
)

_FAMILY = frozenset({"adscr", "dscr_min", "dscr_avg"})


_NOMINAL = frozenset({"cbr590", "domrf"})


_CASH = ("cfo_statement", "cfi_statement", "financing_inflows", "interest_addback")


# Белый список llcr совпадает с variants в configs/metrics/coverage.yaml. interest_addback в нём нет.
_LLCR_FLOWS = ("cfo_statement", "cfi_statement", "financing_inflows")


_SUMMARY = (
    "Сводка варианта housing, не универсальный DSCR. "
    "Считается по уже посчитанным интервалам housing. "
    "Интервал без числа блокирует сводку. Интервал без обслуживания долга в минимум и среднее не входит."
    + SERVICE_NOTE
)


CASH = _CASH


FAMILY = _FAMILY


LLCR_FLOWS = _LLCR_FLOWS


NOMINAL = _NOMINAL


SUMMARY = _SUMMARY

__all__ = [
    "CASH",
    "FAMILY",
    "LLCR_FLOWS",
    "NOMINAL",
    "SUMMARY",
]
