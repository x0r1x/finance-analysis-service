"""Домен не импортирует частные имена друг у друга.

Храповик внизу файла замораживает частные ImportFrom из домена в application/ и plugins/.
Список можно только сужать: новый импорт тест не пропускает, удалённый надо вычеркнуть.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_DOMAIN = _ROOT / "src" / "finance_analysis" / "domain"
_PREFIX = "finance_analysis.domain"

# Восемь операторов ImportFrom. У coverage один оператор несёт два имени.
_ALLOWED_OUTSIDE = frozenset(
    {
        (
            "src/finance_analysis/application/analyses.py",
            "finance_analysis.domain.calculation.coverage.covenant.bank",
            ("_AVERAGE_STOCK_METRICS",),
        ),
        (
            "src/finance_analysis/application/analyses.py",
            "finance_analysis.domain.calculation.coverage.engine.metrics",
            ("_primaries",),
        ),
        (
            "src/finance_analysis/application/analyses.py",
            "finance_analysis.domain.calculation.coverage.covenant.bank",
            ("_variant_ids",),
        ),
        (
            "src/finance_analysis/application/compare.py",
            "finance_analysis.domain.calculation.coverage.engine.metrics",
            ("_primaries",),
        ),
        (
            "src/finance_analysis/application/runtime_matrix.py",
            "finance_analysis.domain.calculation.plan.execution_contract",
            ("_from_expression",),
        ),
        (
            "src/finance_analysis/application/runtime_matrix.py",
            "finance_analysis.domain.calculation.plan.semantic_input",
            ("_active",),
        ),
        (
            "src/finance_analysis/application/service.py",
            "finance_analysis.domain.calculation.coverage.engine.metrics",
            ("_primaries",),
        ),
        (
            "src/finance_analysis/plugins/rules/coverage.py",
            "finance_analysis.domain.calculation.coverage.engine.metrics",
            ("_groups", "_primaries"),
        ),
    }
)


def _package(path: Path) -> str:
    rel = path.relative_to(_ROOT / "src")
    return ".".join(rel.parent.parts)


def _is_private(name: str) -> bool:
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def _resolved_module(package: str, node: ast.ImportFrom) -> str:
    if node.level == 0:
        return node.module or ""
    parts = package.split(".")
    if node.level > 1:
        parts = parts[: -(node.level - 1)]
    relative = node.module.split(".") if node.module else []
    return ".".join([*parts, *relative])


def _known_domain_modules(domain: Path) -> set[str]:
    found: set[str] = set()
    for path in domain.rglob("*.py"):
        rel = path.relative_to(domain)
        parts = rel.parent.parts if rel.name == "__init__.py" else rel.with_suffix("").parts
        if not parts or parts == (".",):
            continue
        dotted = ".".join(parts)
        found.add(dotted)
        acc: list[str] = []
        for part in parts[:-1]:
            acc.append(part)
            found.add(".".join(acc))
    return found


def _is_domain_module(module: str, known: set[str]) -> bool:
    if module == _PREFIX:
        return True
    head = _PREFIX + "."
    return module.startswith(head) and module[len(head) :] in known


def _module_aliases(tree: ast.AST, package: str, known: set[str]) -> dict[str, str]:
    """Локальное имя → модуль домена. Только import и from-import существующего модуля."""

    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if not _is_domain_module(alias.name, known):
                    continue
                if alias.asname:
                    aliases[alias.asname] = alias.name
                else:
                    aliases.setdefault(alias.name.split(".", 1)[0], alias.name.split(".", 1)[0])
            continue
        if not isinstance(node, ast.ImportFrom):
            continue
        module = _resolved_module(package, node)
        if not module:
            continue
        for alias in node.names:
            if alias.name == "*":
                continue
            candidate = f"{module}.{alias.name}"
            if _is_domain_module(candidate, known):
                aliases[alias.asname or alias.name] = candidate
    return aliases


def _resolve_module(node: ast.AST, aliases: dict[str, str], known: set[str]) -> str | None:
    if isinstance(node, ast.Name):
        found = aliases.get(node.id)
        if found is not None and (_is_domain_module(found, known) or found == "finance_analysis"):
            return found
        return None
    if isinstance(node, ast.Attribute):
        base = _resolve_module(node.value, aliases, known)
        if base is None or _is_private(node.attr):
            return None
        candidate = f"{base}.{node.attr}"
        if _is_domain_module(candidate, known) or candidate == _PREFIX:
            return candidate
    return None


def _private_uses(text: str, *, package: str, known: set[str]) -> list[str]:
    tree = ast.parse(text)
    aliases = _module_aliases(tree, package, known)
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = _resolved_module(package, node)
            if module == _PREFIX or module.startswith(_PREFIX + "."):
                if any(alias.name == "*" for alias in node.names):
                    hits.append(f"{node.lineno} import *")
                for alias in node.names:
                    if _is_private(alias.name):
                        hits.append(f"{alias.lineno} {alias.name}")
                segments = module.split(".")
                if "domain" in segments:
                    domain_at = segments.index("domain")
                    for segment in segments[domain_at + 1 :]:
                        if _is_private(segment):
                            hits.append(f"{node.lineno} {module}")
                            break
        if isinstance(node, ast.Attribute) and _is_private(node.attr):
            if not isinstance(node.ctx, (ast.Load, ast.Store, ast.Del)):
                continue
            if _resolve_module(node.value, aliases, known) is None:
                continue
            hits.append(f"{node.lineno} {node.attr}")
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and isinstance(node.args[1].value, str)
            and _is_private(node.args[1].value)
            and _resolve_module(node.args[0], aliases, known) is not None
        ):
            hits.append(f"{node.lineno} getattr {node.args[1].value}")
    return hits


def _private_domain_imports(path: Path, known: set[str]) -> list[str]:
    text = path.read_text(encoding="utf-8")
    rel = path.relative_to(_ROOT).as_posix()
    return [f"{rel}:{hit}" for hit in _private_uses(text, package=_package(path), known=known)]


def test_domain_modules_do_not_import_private_names():
    known = _known_domain_modules(_DOMAIN)
    hits: list[str] = []
    for path in sorted(_DOMAIN.rglob("*.py")):
        hits.extend(_private_domain_imports(path, known))
    assert hits == []


_KNOWN = {"metrics", "mapping", "validation", "validation.catalog"}


@pytest.mark.parametrize(
    ("source", "package", "hit"),
    [
        ("import finance_analysis.domain.metrics as m\nx = m._x\n", "finance_analysis.domain", True),
        ("import finance_analysis.domain.metrics as m\nm._x = 1\n", "finance_analysis.domain", True),
        ("import finance_analysis.domain.metrics as m\ndel m._x\n", "finance_analysis.domain", True),
        (
            "from finance_analysis.domain import metrics\nx = metrics._x\n",
            "finance_analysis.domain",
            True,
        ),
        (
            "from finance_analysis.domain import metrics as m\nx = m._x\n",
            "finance_analysis.domain",
            True,
        ),
        ("from . import metrics\nx = metrics._x\n", "finance_analysis.domain", True),
        (
            "import finance_analysis.domain.metrics\nx = finance_analysis.domain.metrics._x\n",
            "finance_analysis.domain",
            True,
        ),
        (
            "import finance_analysis.domain.metrics as m\nx = getattr(m, '_x')\n",
            "finance_analysis.domain",
            True,
        ),
        ("from finance_analysis.domain.metrics import *\n", "finance_analysis.domain", True),
        (
            "import finance_analysis.domain.metrics as m\nx = m.__name__\n",
            "finance_analysis.domain",
            False,
        ),
        ("class C:\n    def f(self):\n        return self._x\n", "finance_analysis.domain", False),
        ("def f(obj):\n    return obj._x\n", "finance_analysis.domain", False),
        ("mapping = {}\nx = mapping._x\n", "finance_analysis.domain", False),
        (
            "import finance_analysis.domain.metrics as m\nname = '_x'\nx = getattr(m, name)\n",
            "finance_analysis.domain",
            False,
        ),
        (
            "from finance_analysis.domain import missing\nx = missing._x\n",
            "finance_analysis.domain",
            False,
        ),
        ("from finance_analysis.domain.metrics import _sums\n", "finance_analysis.domain", True),
        (
            "from .. import metrics\nx = metrics._x\n",
            "finance_analysis.domain.mapping",
            True,
        ),
        (
            "from ..fold import _span\n",
            "finance_analysis.domain.composed_ratio.calculation",
            True,
        ),
        (
            "from ..fold import span as _span\n",
            "finance_analysis.domain.composed_ratio.calculation",
            False,
        ),
    ],
)
def test_private_import_gate_branches(source: str, package: str, hit: bool):
    found = _private_uses(source, package=package, known=_KNOWN)
    assert bool(found) is hit


def _outside_private_imports() -> set[tuple[str, str, tuple[str, ...]]]:
    found: set[tuple[str, str, tuple[str, ...]]] = set()
    root = _ROOT / "src" / "finance_analysis"
    for layer in ("application", "plugins"):
        for path in sorted((root / layer).rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            tree = ast.parse(text)
            package = ".".join(path.relative_to(_ROOT / "src").parent.parts)
            rel = path.relative_to(_ROOT).as_posix()
            for node in ast.walk(tree):
                if not isinstance(node, ast.ImportFrom):
                    continue
                module = _resolved_module(package, node)
                if module != _PREFIX and not module.startswith(_PREFIX + "."):
                    continue
                names = tuple(sorted(alias.name for alias in node.names if _is_private(alias.name)))
                if names:
                    found.add((rel, module, names))
    return found


def test_private_domain_imports_outside_domain_do_not_grow():
    found = _outside_private_imports()
    assert found == _ALLOWED_OUTSIDE
