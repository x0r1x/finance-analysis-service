"""Компоненты взаимной достижимости внутри domain.

grimp не строит граф пакета, у которого родитель — обычный модуль.
Граф собирается по ``finance_analysis``, в тест входят только модули
``finance_analysis.domain`` и рёбра между ними.

Ленивая бочка ``calculation`` для grimp невидима: ``__getattr__`` не импорт.
Имена из ``from finance_analysis.domain.calculation import X`` дописываются
ребром к модулю ``_EXPORTS[X]``. Иначе ребро бочки на ``measure`` не видно:
тождества берут ``metadata_factor`` через бочку.
"""

from __future__ import annotations

import ast
from pathlib import Path

import grimp

_ROOT = Path(__file__).resolve().parents[2]
_SRC = _ROOT / "src"
_DOMAIN = _SRC / "finance_analysis" / "domain"
_BARREL = "finance_analysis.domain.calculation"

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
def _module_name(path: Path) -> str:
    parts = list(path.relative_to(_SRC).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _exports() -> dict[str, str]:
    tree = ast.parse((_DOMAIN / "calculation" / "__init__.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(target, ast.Name) and target.id == "_EXPORTS" for target in node.targets):
            continue
        if not isinstance(node.value, ast.Dict):
            break
        found = {
            key.value: value.value
            for key, value in zip(node.value.keys, node.value.values, strict=True)
        }
        assert all(isinstance(name, str) and isinstance(module, str) for name, module in found.items())
        return found
    raise AssertionError("в бочке calculation нет _EXPORTS")


def _barrel_names(tree: ast.AST) -> set[str]:
    """Имена, которые модуль берёт из бочки calculation."""

    names: set[str] = set()
    aliases: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or node.level != 0:
            continue
        if node.module == _BARREL:
            for alias in node.names:
                if alias.name == "*":
                    raise AssertionError("звёздный импорт бочки calculation не раскрыть по именам")
                names.add(alias.name)
        elif node.module == "finance_analysis.domain":
            for alias in node.names:
                if alias.name == "calculation":
                    aliases.add(alias.asname or alias.name)
    if aliases:
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id in aliases
            ):
                names.add(node.attr)
    return names


def _reveal_barrel(graph: grimp.ImportGraph, domain: set[str]) -> None:
    exports = _exports()
    for path in sorted(_DOMAIN.rglob("*.py")):
        importer = _module_name(path)
        if importer not in domain:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for name in _barrel_names(tree):
            relative = exports.get(name)
            if relative is None:
                raise AssertionError(f"{importer}: {name} нет в _EXPORTS")
            target = f"{_BARREL}.{relative}"
            if target not in domain:
                raise AssertionError(f"{importer}: {name} не разрешилось в модуль {target}")
            graph.add_import(importer=importer, imported=target)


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
    _reveal_barrel(graph, domain)
    return graph


def _component(graph: grimp.ImportGraph, module: str) -> frozenset[str]:
    upstream = set(graph.find_upstream_modules(module)) | {module}
    downstream = set(graph.find_downstream_modules(module)) | {module}
    return frozenset(upstream & downstream)


def test_metrics_cycle_is_the_six() -> None:
    graph = _domain_graph()
    module = "finance_analysis.domain.calculation.coverage.engine.metrics"
    assert _component(graph, module) == _SIX


def _package(path: Path) -> str:
    return ".".join(path.relative_to(_SRC).parent.parts)


def _import_base(package: str, node: ast.ImportFrom) -> str:
    if node.level == 0:
        return node.module or ""
    parts = package.split(".")
    if node.level > 1:
        parts = parts[: -(node.level - 1)]
    relative = node.module.split(".") if node.module else []
    return ".".join([*parts, *relative])


def test_calculation_modules_do_not_import_their_barrel() -> None:
    """Свой модуль не импортирует бочку: ребро снова стало бы невидимым для grimp."""

    offenders: list[str] = []
    for path in sorted((_DOMAIN / "calculation").rglob("*.py")):
        package = _package(path)
        hits: list[str] = []
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                hits.extend(
                    f"import {alias.name}" for alias in node.names if alias.name == _BARREL
                )
            elif isinstance(node, ast.ImportFrom) and _import_base(package, node) == _BARREL:
                names = ", ".join(alias.name for alias in node.names)
                hits.append(f"from {_BARREL} import {names}")
        if hits:
            offenders.append(f"{_module_name(path)}: {'; '.join(hits)}")
    assert offenders == []


def test_larger_components_are_only_the_six() -> None:
    graph = _domain_graph()
    seen: set[frozenset[str]] = set()
    for module in graph.modules:
        component = _component(graph, module)
        if len(component) == 1 or component in seen:
            continue
        seen.add(component)
        assert component == _SIX, sorted(component)
    assert seen == {_SIX}


def test_findings_does_not_import_audit_identities_or_calculation() -> None:
    tree = ast.parse((_DOMAIN / "findings" / "__init__.py").read_text(encoding="utf-8"))
    banned = (
        "finance_analysis.domain.audit",
        "finance_analysis.domain.identities",
        "finance_analysis.domain.calculation",
    )
    package = ["finance_analysis", "domain", "findings"]
    hits: list[str] = []
    for node in ast.walk(tree):
        modules: list[str] = []
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = package
            if node.level:
                base = package[: 1 - node.level] if node.level > 1 else package
                extra = node.module.split(".") if node.module else []
                modules.append(".".join([*base, *extra]))
            else:
                modules.append(node.module or "")
        for module in modules:
            if any(module == name or module.startswith(f"{name}.") for name in banned):
                hits.append(module)
    assert hits == []
