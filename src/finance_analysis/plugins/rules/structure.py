"""Правила фазы 2 (§6.1): граф, строки, единицы, периоды, корпус, знак.

Понятия им не нужны (кроме знака строки из `row_semantics`), поэтому они
выполняются на любой книге (§5.10.5). Входы — проекция сборки: `dim_row`,
`dim_period`, `fact_observation`, `graph_links`. Где правило опирается на
текст формулы, разбор — только токены (§6.1), без полного парсера Excel.
"""

from __future__ import annotations

from finance_analysis.domain.audit import (
    ROWS,
    ROWS_LINKS,
    ROWS_SEMANTICS,
)

from .structure_cells import (
    CELLS_SHOWN,
    TOLERANCE,
    CellRule,
    DaisyChain,
    DuplicateLabel,
    HardcodedValueInFormulaRow,
    HiddenUsedInCalc,
    MissingUnit,
    PartialRangeReference,
    RowTotalInLogic,
)
from .structure_price import PricingBasisMismatch
from .structure_time import (
    CrossSheetInconsistency,
    FormulaClassMismatch,
    PeriodGap,
    RollforwardBreak,
    SignAnomaly,
    SignConventionMixed,
)
from .structure_units import (
    DimensionMismatch,
    ScaleMismatch,
    UnitMismatch,
    UnitRule,
)

DAISY_CHAIN = DaisyChain(
    "daisy_chain",
    "1",
    "qualitative",
    "info",
    ("FAST 3.06-02", "ICAEW"),
    "Ссылка на ссылку",
    ROWS_LINKS,
    2,
    finding_kind="methodology",
)


PARTIAL_RANGE_REFERENCE = PartialRangeReference(
    "partial_range_reference",
    "1",
    "logic",
    "high",
    ("FAST 3.02-03",),
    "SUM по части оси",
    ROWS_LINKS,
    2,
)


ROW_TOTAL_IN_LOGIC = RowTotalInLogic(
    "row_total_in_logic",
    "1",
    "logic",
    "medium",
    ("FAST 3.01-04",),
    "Расчёт ссылается на колонку итога",
    ROWS_LINKS,
    2,
)


HIDDEN_USED_IN_CALC = HiddenUsedInCalc(
    "hidden_used_in_calc",
    "1",
    "qualitative",
    "low",
    ("ICAEW «don't hide things»", "FAST 2.01-08"),
    "Расчёт берёт скрытую строку или период",
    ROWS_LINKS,
    2,
)


DUPLICATE_LABEL = DuplicateLabel(
    "duplicate_label",
    "1",
    "qualitative",
    "info",
    ("FAST 3.05-03",),
    "Повтор метки",
    ROWS,
    2,
)


MISSING_UNIT = MissingUnit(
    "missing_unit",
    "1",
    "qualitative",
    "low",
    ("FAST 3.05-04", "ICAEW «clear units»"),
    "Нет единицы",
    ROWS,
    2,
)


HARDCODED_VALUE_IN_FORMULA_ROW = HardcodedValueInFormulaRow(
    "hardcoded_value_in_formula_row",
    "1",
    "logic",
    "medium",
    ("ICAEW «avoid hardcoding»",),
    "Формула без ссылок в строке расчёта",
    ROWS_LINKS,
    2,
)


SCALE_MISMATCH = ScaleMismatch(
    "scale_mismatch",
    "1",
    "logic",
    "high",
    ("ICAEW «clear units»",),
    "Сложение строк разного масштаба",
    ROWS_LINKS,
    2,
)


UNIT_MISMATCH = UnitMismatch(
    "unit_mismatch",
    "1",
    "logic",
    "high",
    ("ICAEW «clear units»",),
    "Сложение строк разной единицы",
    ROWS_LINKS,
    2,
)


DIMENSION_MISMATCH = DimensionMismatch(
    "dimension_mismatch",
    "1",
    "logic",
    "high",
    ("ICAEW «clear units»",),
    "Размерности в формуле не сходятся",
    ROWS_LINKS,
    2,
)


PRICING_BASIS_MISMATCH = PricingBasisMismatch(
    "pricing_basis_mismatch",
    "1",
    "logic",
    "medium",
    ("ICAEW «clear units»",),
    "Тарифная основа или валюта цены не сходятся",
    ROWS_LINKS,
    2,
)


PERIOD_GAP = PeriodGap(
    "period_gap",
    "1",
    "logic",
    "medium",
    ("ICAEW",),
    "Дыра или нахлёст периодов",
    ROWS,
    2,
)


ROLLFORWARD_BREAK = RollforwardBreak(
    "rollforward_break",
    "1",
    "logic",
    "high",
    ("FAST 2.02-05",),
    "Корпус не сходится",
    ROWS_LINKS,
    2,
)


SIGN_ANOMALY = SignAnomaly(
    "sign_anomaly",
    "1",
    "logic",
    "medium",
    ("ICAEW «clear sign convention»",),
    "Поток с обоими знаками",
    ROWS_SEMANTICS,
    2,
)


SIGN_CONVENTION_MIXED = SignConventionMixed(
    "sign_convention_mixed",
    "1",
    "qualitative",
    "low",
    ("ICAEW «clear sign convention»", "FAST 3.04-04"),
    "Оттоки записаны с разным знаком",
    ROWS_SEMANTICS,
    2,
)


CROSS_SHEET_INCONSISTENCY = CrossSheetInconsistency(
    "cross_sheet_inconsistency",
    "1",
    "logic",
    "medium",
    ("graph",),
    "Одна величина на двух листах расходится",
    ROWS_LINKS,
    2,
)


FORMULA_CLASS_MISMATCH = FormulaClassMismatch(
    "formula_class_mismatch",
    "1",
    "logic",
    "medium",
    ("graph",),
    "Класс формулы выбивается из серии",
    ROWS_LINKS,
    2,
)


__all__ = [
    "CELLS_SHOWN",
    "CROSS_SHEET_INCONSISTENCY",
    "DAISY_CHAIN",
    "DIMENSION_MISMATCH",
    "DUPLICATE_LABEL",
    "FORMULA_CLASS_MISMATCH",
    "HARDCODED_VALUE_IN_FORMULA_ROW",
    "HIDDEN_USED_IN_CALC",
    "MISSING_UNIT",
    "PARTIAL_RANGE_REFERENCE",
    "PERIOD_GAP",
    "PRICING_BASIS_MISMATCH",
    "ROLLFORWARD_BREAK",
    "ROW_TOTAL_IN_LOGIC",
    "SCALE_MISMATCH",
    "SIGN_ANOMALY",
    "SIGN_CONVENTION_MIXED",
    "TOLERANCE",
    "UNIT_MISMATCH",
    "CellRule",
    "CrossSheetInconsistency",
    "DaisyChain",
    "DimensionMismatch",
    "DuplicateLabel",
    "FormulaClassMismatch",
    "HardcodedValueInFormulaRow",
    "HiddenUsedInCalc",
    "MissingUnit",
    "PartialRangeReference",
    "PeriodGap",
    "PricingBasisMismatch",
    "RollforwardBreak",
    "RowTotalInLogic",
    "ScaleMismatch",
    "SignAnomaly",
    "SignConventionMixed",
    "UnitMismatch",
    "UnitRule",
]
