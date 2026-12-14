"""Компоненты взаимной достижимости внутри domain.

grimp не строит граф пакета, у которого родитель — обычный модуль.
Граф собирается по ``finance_analysis``, в тест входят только модули
``finance_analysis.domain`` и рёбра между ними.
"""

from __future__ import annotations

import grimp

_SIX = frozenset(
    {
        "finance_analysis.domain.calculation.coverage.engine.cover_metrics",
        "finance_analysis.domain.calculation.plan.execution_branches",
        "finance_analysis.domain.calculation.plan.execution_contract",
        "finance_analysis.domain.calculation.cashflow.free_cash_flow",
        "finance_analysis.domain.calculation.coverage.engine.metrics",
        "finance_analysis.domain.calculation.plan.semantic_input",
    }
)
# measure импортирует audit, но в компоненту не входит: снаружи слоя
# metadata_factor читают из бочки, а grimp не раскрывает __getattr__.
_AUDIT = frozenset(
    {
        "finance_analysis.domain.audit",
        "finance_analysis.domain.cash_section_identity",
        "finance_analysis.domain.cfo_bridge",
        "finance_analysis.domain.gross_profit_identity",
        "finance_analysis.domain.debt_rollforward_identity",
    }
)
_MEASURE = "finance_analysis.domain.calculation.evidence.measure"


def _domain_graph() -> grimp.ImportGraph:
    full = grimp.build_graph("finance_analysis")
    graph = grimp.ImportGraph()
    domain = {
        module
        for module in full.modules
        if module == "finance_analysis.domain" or module.startswith("finance_analysis.domain.")
    }
    for module in domain:
        graph.add_module(module)
    for module in domain:
        for imported in full.find_modules_directly_imported_by(module):
            if imported in domain:
                graph.add_import(importer=module, imported=imported)
    return graph


def _component(graph: grimp.ImportGraph, module: str) -> frozenset[str]:
    upstream = set(graph.find_upstream_modules(module)) | {module}
    downstream = set(graph.find_downstream_modules(module)) | {module}
    return frozenset(upstream & downstream)


def test_metrics_cycle_is_the_six() -> None:
    graph = _domain_graph()
    module = "finance_analysis.domain.calculation.coverage.engine.metrics"
    assert _component(graph, module) == _SIX


def test_larger_components_are_the_six_or_the_audit_cycle() -> None:
    graph = _domain_graph()
    seen: set[frozenset[str]] = set()
    for module in graph.modules:
        component = _component(graph, module)
        if len(component) == 1 or component in seen:
            continue
        seen.add(component)
        assert component in {_SIX, _AUDIT}, sorted(component)
    assert seen == {_SIX, _AUDIT}
    measure = _component(graph, _MEASURE)
    assert measure == {_MEASURE}
    assert "finance_analysis.domain.audit" in graph.find_modules_directly_imported_by(_MEASURE)
