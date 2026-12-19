"""Чужой модуль не импортирует имена, начинающиеся с подчёркивания.

Импорт частного модуля (`from ._contracts import Target`) разрешён.
Импорт `_name` из другого модуля запрещён по всему src/finance_analysis.
Доступ `alias._name` после импорта чужого модуля тоже запрещён.
"""

from __future__ import annotations

import ast
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_SRC = _ROOT / "src" / "finance_analysis"
_PREFIX = "finance_analysis"


def _is_private(name: str) -> bool:
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def _package(path: Path) -> str:
    rel = path.relative_to(_ROOT / "src")
    return ".".join(rel.parent.parts)


def _current_module(path: Path) -> str:
    rel = path.relative_to(_ROOT / "src")
    if rel.name == "__init__.py":
        return ".".join(rel.parent.parts)
    return ".".join(rel.with_suffix("").parts)


def _resolved_module(package: str, node: ast.ImportFrom) -> str:
    if node.level == 0:
        return node.module or ""
    parts = package.split(".")
    if node.level > 1:
        parts = parts[: -(node.level - 1)]
    relative = node.module.split(".") if node.module else []
    return ".".join([*parts, *relative])


def _is_fa_module(dotted: str) -> bool:
    if dotted != _PREFIX and not dotted.startswith(_PREFIX + "."):
        return False
    rel = dotted.split(".")[1:]
    base = _SRC.joinpath(*rel) if rel else _SRC
    return base.with_suffix(".py").is_file() or (base / "__init__.py").is_file()


def _module_aliases(tree: ast.AST, package: str) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name != _PREFIX and not alias.name.startswith(_PREFIX + "."):
                    continue
                if alias.asname:
                    aliases[alias.asname] = alias.name
                else:
                    aliases.setdefault(
                        alias.name.split(".", 1)[0], alias.name.split(".", 1)[0]
                    )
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
            if _is_fa_module(candidate):
                aliases[alias.asname or alias.name] = candidate
    return aliases


def _resolve_module(node: ast.AST, aliases: dict[str, str]) -> str | None:
    if isinstance(node, ast.Name):
        found = aliases.get(node.id)
        if found is not None and (found == _PREFIX or found.startswith(_PREFIX + ".")):
            return found
        return None
    if isinstance(node, ast.Attribute):
        base = _resolve_module(node.value, aliases)
        if base is None or _is_private(node.attr):
            return None
        candidate = f"{base}.{node.attr}"
        if candidate == _PREFIX or candidate.startswith(_PREFIX + "."):
            return candidate
    return None


def _cross_module_private_uses(
    source: str, *, package: str, current: str, rel: str
) -> list[str]:
    tree = ast.parse(source)
    aliases = _module_aliases(tree, package)
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = _resolved_module(package, node)
            if module != _PREFIX and not module.startswith(_PREFIX + "."):
                continue
            if module == current:
                continue
            for alias in node.names:
                if alias.name != "*" and _is_private(alias.name):
                    hits.append(
                        f"{rel}:{node.lineno} from {module} import {alias.name}"
                    )
        if isinstance(node, ast.Attribute) and _is_private(node.attr):
            module = _resolve_module(node.value, aliases)
            if module is None or module == current:
                continue
            hits.append(f"{rel}:{node.lineno} {module}.{node.attr}")
    return hits


def _cross_module_private_imports(path: Path) -> list[str]:
    return _cross_module_private_uses(
        path.read_text(encoding="utf-8"),
        package=_package(path),
        current=_current_module(path),
        rel=path.relative_to(_ROOT).as_posix(),
    )


def test_src_does_not_import_private_names_from_other_modules():
    hits: list[str] = []
    for path in sorted(_SRC.rglob("*.py")):
        hits.extend(_cross_module_private_imports(path))
    assert hits == []


def test_private_module_import_is_allowed_and_private_symbol_is_not():
    allowed = ast.parse("from ._contracts import Target\n")
    forbidden = ast.parse("from .metrics import _primaries\n")
    assert all(not _is_private(alias.name) for alias in allowed.body[0].names)
    assert any(_is_private(alias.name) for alias in forbidden.body[0].names)


def test_ratchet_catches_private_module_attribute_and_import():
    imported = _cross_module_private_uses(
        "from finance_analysis.foo import _private\n",
        package="finance_analysis.bar",
        current="finance_analysis.bar",
        rel="bar.py",
    )
    attributed = _cross_module_private_uses(
        "import finance_analysis.foo as foo\nfoo._private\n",
        package="finance_analysis.bar",
        current="finance_analysis.bar",
        rel="bar.py",
    )
    dotted = _cross_module_private_uses(
        "import finance_analysis.foo\nfinance_analysis.foo._private\n",
        package="finance_analysis.bar",
        current="finance_analysis.bar",
        rel="bar.py",
    )
    assert imported == ["bar.py:1 from finance_analysis.foo import _private"]
    assert attributed == ["bar.py:2 finance_analysis.foo._private"]
    assert dotted == ["bar.py:2 finance_analysis.foo._private"]


def test_ratchet_allows_dunder_and_public_attributes():
    hits = _cross_module_private_uses(
        "import finance_analysis.foo as foo\nfoo.__name__\nfoo.public\n",
        package="finance_analysis.bar",
        current="finance_analysis.bar",
        rel="bar.py",
    )
    assert hits == []
