"""Правила аудита (§6.1): фаза 1 — формулы, ссылки, циклы, проверки; фаза 2 — граф,
строки, единицы, периоды, корпус, знак; фаза 3 — коэффициенты."""

from finance_analysis.plugins.rules.registry import (
    MISSING_TOTAL_ROW,
    PERIOD_GRAIN_MISMATCH,
    RULES,
)

__all__ = ["MISSING_TOTAL_ROW", "PERIOD_GRAIN_MISMATCH", "RULES"]
