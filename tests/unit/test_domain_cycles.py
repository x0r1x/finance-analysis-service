"""Компоненты взаимной достижимости внутри domain.

grimp не строит граф пакета, у которого родитель — обычный модуль.
Граф собирается по ``finance_analysis``, в тест входят только модули
``finance_analysis.domain`` и рёбра между ними.

Ленивая бочка для grimp невидима: ``__getattr__`` не импорт.
У каждого пакета под ``domain``, в чьём ``__init__.py`` есть ``_EXPORTS``,
имена из импорта бочки дописываются ребром к модулю ``_EXPORTS[X]``.
Имя, которого нет в словаре, роняет тест. Иначе ребро бочки calculation
на ``measure`` не видно: тождества берут ``metadata_factor`` через бочку.
"""

from __future__ import annotations

import ast
from pathlib import Path

import grimp

_ROOT = Path(__file__).resolve().parents[2]
_SRC = _ROOT / "src"
_DOMAIN = _SRC / "finance_analysis" / "domain"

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


def _exports_map(tree: ast.AST, barrel: str) -> dict[str, str] | None:
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(target, ast.Name) and target.id == "_EXPORTS" for target in node.targets):
            continue
        assert isinstance(node.value, ast.Dict), f"{barrel}: _EXPORTS не словарь"
        found: dict[str, str] = {}
        for key, value in zip(node.value.keys, node.value.values, strict=True):
            assert isinstance(key, ast.Constant) and isinstance(key.value, str), (
                f"{barrel}: ключ _EXPORTS не строка"
            )
            assert isinstance(value, ast.Constant) and isinstance(value.value, str), (
                f"{barrel}: имя не разрешается"
            )
            found[key.value] = value.value
        return found
    return None


def _barrels() -> list[tuple[str, dict[str, str]]]:
    found: list[tuple[str, dict[str, str]]] = []
    for path in sorted(_DOMAIN.rglob("__init__.py")):
        barrel = _module_name(path)
        exports = _exports_map(ast.parse(path.read_text(encoding="utf-8")), barrel)
        if exports is not None:
            found.append((barrel, exports))
    return found


def _barrel_names(tree: ast.AST, barrel: str) -> set[str]:
    """Имена, которые модуль берёт из этой бочки."""

    names: set[str] = set()
    aliases: set[str] = set()
    short = barrel.removeprefix("finance_analysis.domain.")
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or node.level != 0:
            continue
        if node.module == barrel:
            for alias in node.names:
                if alias.name == "*":
                    raise AssertionError(f"звёздный импорт бочки {barrel} не раскрыть по именам")
                names.add(alias.name)
        elif node.module == "finance_analysis.domain" and "." not in short:
            for alias in node.names:
                if alias.name == short:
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
    barrels = _barrels()
    for path in sorted(_DOMAIN.rglob("*.py")):
        importer = _module_name(path)
        if importer not in domain:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for barrel, exports in barrels:
            for name in _barrel_names(tree, barrel):
                relative = exports.get(name)
                if relative is None:
                    raise AssertionError(f"{importer}: {name} нет в _EXPORTS {barrel}")
                target = f"{barrel}.{relative}"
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
    for layer in ("calculation", "identities"):
        barrel = f"finance_analysis.domain.{layer}"
        for path in sorted((_DOMAIN / layer).rglob("*.py")):
            package = _package(path)
            hits: list[str] = []
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Import):
                    hits.extend(
                        f"import {alias.name}" for alias in node.names if alias.name == barrel
                    )
                elif isinstance(node, ast.ImportFrom) and _import_base(package, node) == barrel:
                    names = ", ".join(alias.name for alias in node.names)
                    hits.append(f"from {barrel} import {names}")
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
    banned = (
        "finance_analysis.domain.audit",
        "finance_analysis.domain.identities",
        "finance_analysis.domain.calculation",
    )
    hits: list[str] = []
    for path in sorted((_DOMAIN / "findings").rglob("*.py")):
        rel = path.relative_to(_DOMAIN / "findings")
        package = "finance_analysis.domain.findings"
        if rel.name != "__init__.py":
            package = ".".join([package, *rel.with_suffix("").parts])
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            modules: list[str] = []
            if isinstance(node, ast.Import):
                modules.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = _import_base(package, node)
                modules.append(base)
                modules.extend(
                    f"{base}.{alias.name}" for alias in node.names if alias.name != "*"
                )
            for module in modules:
                if any(module == name or module.startswith(f"{name}.") for name in banned):
                    hits.append(module)
    assert hits == []
