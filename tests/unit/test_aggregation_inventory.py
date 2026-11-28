"""Инвентарь свёртки: таблица по умолчанию, явная свёртка и подмена калькулятора.

Список — данные этого теста, не продакшен-тип. Строка числителя `_EBITDA_STOCK`
в `covenant.py` — characterization: её не меняют, чтобы тест стал зелёным.
"""

from __future__ import annotations

from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]

# Политика → фрагмент строки на месте из инвентаря. Префикс: default_, explicit_, substitute_.
_MARKERS = {
    "default_table": "_AGGREGATION = ",
    "default_aggregation": "def default_aggregation",
    "default_taken_by_effective_aggregation": "default_aggregation(",
    "explicit_concept_aggregation": "self.aggregation or",
    "explicit_concept_field": 'body.get("aggregation")',
    "explicit_term_fold": "aggregations.get(name)",
    "default_taken_into_calculator": "effective_aggregation",
    "substitute_ebitda_stock_numerator": (
        'num_default = "last" if aggregations is None and metric in _EBITDA_STOCK else "sum"'
    ),
    "substitute_denominator_sum": 'aggregations, "sum"',
    "substitute_ebitda_stock_metrics": (
        '_EBITDA_STOCK = frozenset({"net_debt_ebitda", "total_debt_ebitda", "debt_off_balance_ebitda"})'
    ),
    "substitute_absent_map": "fold = None if not aggregations",
}
_EBITDA_STOCK_LINE = f"    {_MARKERS['substitute_ebitda_stock_numerator']}"

# Имя политики и место. Продакшен-типа нет: это запись текущего поведения.
AGGREGATION_INVENTORY = (
    ("default_table", "src/finance_analysis/domain/dimensions.py:60"),
    ("default_aggregation", "src/finance_analysis/domain/dimensions.py:392"),
    ("default_taken_by_effective_aggregation", "src/finance_analysis/domain/glossary.py:364"),
    ("explicit_concept_aggregation", "src/finance_analysis/domain/glossary.py:364"),
    ("explicit_concept_field", "src/finance_analysis/domain/dimensions.py:475"),
    ("explicit_term_fold", "src/finance_analysis/domain/covenant.py:968"),
    ("default_taken_into_calculator", "src/finance_analysis/application/analyses.py:1172"),
    ("substitute_ebitda_stock_numerator", "src/finance_analysis/domain/covenant.py:806"),
    ("substitute_denominator_sum", "src/finance_analysis/domain/covenant.py:809"),
    ("substitute_ebitda_stock_metrics", "src/finance_analysis/domain/covenant.py:3175"),
    ("substitute_absent_map", "src/finance_analysis/domain/covenant.py:3065"),
)


def test_aggregation_inventory_names_default_and_ebitda_stock():
    inventory = globals().get("AGGREGATION_INVENTORY")
    assert inventory, "списка-инвентаря ещё нет"
    places = dict(inventory)
    assert set(places) == set(_MARKERS)
    table = places["default_table"]
    assert table.startswith("src/finance_analysis/domain/dimensions.py:")
    assert _at(table).startswith("_AGGREGATION = ")
    rule = places["substitute_ebitda_stock_numerator"]
    assert rule.startswith("src/finance_analysis/domain/covenant.py:")
    assert _at(rule) == _EBITDA_STOCK_LINE
    assert places["substitute_ebitda_stock_metrics"].startswith("src/finance_analysis/domain/covenant.py:")
    kinds = {policy.split("_", 1)[0] for policy in places}
    assert {"default", "explicit", "substitute"} <= kinds
    for policy, marker in _MARKERS.items():
        assert marker in _at(places[policy])


def _at(place: str) -> str:
    path, _, line = place.rpartition(":")
    return (_ROOT / path).read_text(encoding="utf-8").splitlines()[int(line) - 1]
