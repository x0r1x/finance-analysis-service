"""Инвентарь свёртки: таблица по умолчанию, явная свёртка и подмена калькулятора.

Список — данные этого теста, не продакшен-тип. Правило
``num_default = last`` действует только когда ``aggregations is None`` и metric
в ``_EBITDA_STOCK``. На обычном пути пакета analyses карта строится из
``effective_aggregation`` понятий, и ``stock → last`` приходит через неё.
``_EBITDA_STOCK`` не единственный механизм ``last`` для этих показателей.

Тест фиксирует текущее поведение и не меняет его, чтобы стать зелёным.
https://docs.pytest.org/en/stable/how-to/assert.html
"""

from __future__ import annotations

import ast
from datetime import date
from decimal import Decimal
from pathlib import Path

from finance_analysis.domain.calculation.composed_ratio import composed_ratio
from finance_analysis.domain.model_types import Composed, Side, default_aggregation

_ROOT = Path(__file__).resolve().parents[2]

# (policy, path, marker). Номер строки в список не входит: его считает падение.
AGGREGATION_INVENTORY = (
    (
        "default_table",
        "src/finance_analysis/domain/model_types/dimensions.py",
        '_AGGREGATION = {"flow": "sum", "stock": "last", "rate": "none", "point_in_time": "last"}',
    ),
    (
        "default_aggregation",
        "src/finance_analysis/domain/model_types/dimensions.py",
        "def default_aggregation(temporal: str) -> str:",
    ),
    (
        "effective_aggregation",
        "src/finance_analysis/domain/periods/glossary_model.py",
        "def effective_aggregation(self) -> str:",
    ),
    (
        "explicit_concept_aggregation",
        "src/finance_analysis/domain/periods/glossary_model.py",
        "self.aggregation or",
    ),
    (
        "default_taken_by_effective_aggregation",
        "src/finance_analysis/domain/periods/glossary_model.py",
        "or default_aggregation(self.temporal_nature)",
    ),
    (
        "explicit_concept_field",
        "src/finance_analysis/domain/model_types/dimensions.py",
        'aggregation = body.get("aggregation")',
    ),
    (
        "explicit_term_fold",
        "src/finance_analysis/domain/calculation/composed_ratio/fold.py",
        "fold = aggregations.get(name)",
    ),
    (
        "substitute_absent_map",
        "src/finance_analysis/domain/calculation/composed_ratio/fold.py",
        "fold = None if not aggregations else aggregations.get(name)",
    ),
    (
        "substitute_term_fold_absent",
        "src/finance_analysis/domain/calculation/composed_ratio/fold.py",
        "if aggregations is None:",
    ),
    (
        "default_taken_into_calculator",
        "src/finance_analysis/application/analyses/execution_metrics.py",
        "item.effective_aggregation",
    ),
    # last только при aggregations is None и metric в _EBITDA_STOCK.
    # Обычный путь пакета analyses берёт effective_aggregation: stock → last оттуда.
    (
        "substitute_ebitda_stock_numerator",
        "src/finance_analysis/domain/calculation/composed_ratio/composed_prepare.py",
        'num_default = "last" if aggregations is None and metric in EBITDA_STOCK else "sum"',
    ),
    (
        "turnover_bounds_last_without_map",
        "src/finance_analysis/domain/calculation/composed_ratio/fold.py",
        'fold = "last" if opening_end is not None and aggregations is None else _term_fold(name, aggregations, default)',
    ),
    (
        "gross_margin_only_sum_inputs",
        "src/finance_analysis/domain/calculation/composed_ratio/composed_admit.py",
        'all(_term_fold(name, aggregations, "sum") == "sum" for name in inputs)',
    ),
    (
        "substitute_denominator_sum",
        "src/finance_analysis/domain/calculation/composed_ratio/composed_prepare.py",
        'folds.update({name: _term_fold(name, aggregations, "sum") for name in den_names})',
    ),
    (
        "substitute_denominator_fold",
        "src/finance_analysis/domain/calculation/composed_ratio/composed_fold.py",
        'default="sum"',
    ),
    (
        "substitute_ebitda_stock_metrics",
        "src/finance_analysis/domain/calculation/composed_ratio/composed_messages.py",
        'EBITDA_STOCK = frozenset({"net_debt_ebitda", "total_debt_ebitda", "debt_off_balance_ebitda"})',
    ),
)

# Правила подмены, которые AST не выражает одним вызовом. Молча не пропускаются.
_EXPLICIT_RULES = (
    '_AGGREGATION = {"flow": "sum", "stock": "last", "rate": "none", "point_in_time": "last"}',
    'num_default = "last" if aggregations is None and metric in EBITDA_STOCK else "sum"',
    'all(_term_fold(name, aggregations, "sum") == "sum" for name in inputs)',
    'folds.update({name: _term_fold(name, aggregations, "sum") for name in den_names})',
    'default="sum"',
    "if aggregations is None:",
    "fold = None if not aggregations else aggregations.get(name)",
    'EBITDA_STOCK = frozenset({"net_debt_ebitda", "total_debt_ebitda", "debt_off_balance_ebitda"})',
)


def test_aggregation_inventory_names_default_and_ebitda_stock():
    policies = [item[0] for item in AGGREGATION_INVENTORY]
    assert len(AGGREGATION_INVENTORY) == len(set(policies))
    rows = []
    for item in AGGREGATION_INVENTORY:
        assert len(item) == 3, item
        policy, path, marker = item
        rows.append((policy, path, marker))
        hits = _hits(path, marker)
        line = hits[0][1] if hits else ""
        where = hits[0][0] if len(hits) == 1 else [number for number, _line in hits]
        assert len(hits) == 1, f"{policy}: {path}: {line!r} line {where}"
        assert marker.strip() in line.strip(), f"{policy}: {path}: {line!r}"
    markers = {marker for _, _, marker in rows}
    assert set(_EXPLICIT_RULES) <= markers
    for path, lineno in _aggregation_sites():
        line = _source(path)[lineno - 1]
        covered = any(
            item_path == path and marker.strip() in line.strip()
            for _, item_path, marker in rows
        )
        assert covered, f"{path}: {line!r} line {lineno}"
    assert default_aggregation("flow") == "sum"
    assert default_aggregation("stock") == "last"
    assert default_aggregation("rate") == "none"
    assert default_aggregation("point_in_time") == "last"
    # 100 на конец / 40 EBITDA = last. 400 / 40 = sum. aggregations is None.
    assert _q4("net_debt_ebitda") == Decimal("2.5000000000")
    assert _q4("cover_custom") == Decimal("10.0000000000")


def _hits(path: str, marker: str) -> list[tuple[int, str]]:
    needle = marker.strip()
    return [
        (number, line)
        for number, line in enumerate(_source(path), 1)
        if needle in line.strip()
    ]


def _source(path: str) -> list[str]:
    return (_ROOT / path).read_text(encoding="utf-8").splitlines()


def _aggregation_sites() -> list[tuple[str, int]]:
    root = _ROOT / "src" / "finance_analysis"
    found: list[tuple[str, int]] = []
    for file in sorted(root.rglob("*.py")):
        rel = file.relative_to(_ROOT).as_posix()
        tree = ast.parse(file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if _is_aggregation_site(node):
                found.append((rel, node.lineno))
    return found


def _is_aggregation_site(node: ast.AST) -> bool:
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Name) and func.id == "default_aggregation":
            return True
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "get"
            and _name_is(func.value, "aggregations")
        ):
            return True
    if isinstance(node, ast.FunctionDef) and node.name == "effective_aggregation":
        return True
    if isinstance(node, ast.Attribute) and node.attr == "effective_aggregation":
        return True
    if isinstance(node, ast.Name) and node.id == "EBITDA_STOCK":
        return True
    if isinstance(node, ast.Compare) and _name_is(node.left, "aggregations"):
        return any(isinstance(op, ast.Is) for op in node.ops) and any(
            isinstance(item, ast.Constant) and item.value is None
            for item in node.comparators
        )
    return (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, ast.Not)
        and _name_is(node.operand, "aggregations")
    )


def _name_is(node: ast.AST, name: str) -> bool:
    return isinstance(node, ast.Name) and node.id == name


def _q4(metric: str) -> Decimal | None:
    periods = []
    for index in range(1, 5):
        periods.append(
            {
                "axis_id": "a",
                "period_id": f"Q{index}",
                "period_index": index,
                "grain": "quarter",
                "timeline_id": "t",
                "period_start": date(2024, (index - 1) * 3 + 1, 1),
                "period_end": date(2024, index * 3, 30 if index < 4 else 31),
            }
        )
    periods[0]["period_end"] = date(2024, 3, 31)
    periods[1]["period_end"] = date(2024, 6, 30)
    periods[2]["period_end"] = date(2024, 9, 30)
    facts = []
    for index in range(1, 5):
        for concept, value in (("net_debt", "100"), ("ebitda", "10")):
            facts.append(
                {
                    "row_key": concept,
                    "axis_id": "a",
                    "period_id": f"Q{index}",
                    "normalized_value": value,
                }
            )
    bindings = [
        {
            "effective_concept": concept,
            "row_key": concept,
            "binding_key": concept,
            "is_primary": True,
            "status": "bound",
            "source": "inferred",
        }
        for concept in ("net_debt", "ebitda")
    ]
    got = composed_ratio(
        metric,
        Composed(Side(("net_debt",), ()), Side(("ebitda",), ()), "LTM"),
        facts=facts,
        bindings=bindings,
        periods=periods,
        aggregations=None,
    )
    return next(row["value"] for row in got["rows"] if row["period_id"] == "Q4")
