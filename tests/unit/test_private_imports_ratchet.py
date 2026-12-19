"""Чужой модуль не импортирует имена, начинающиеся с подчёркивания.

Импорт частного модуля (`from ._contracts import Target`) разрешён.
Импорт `_name` из другого модуля запрещён по всему src/finance_analysis.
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


def _cross_module_private_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    package = _package(path)
    current = _current_module(path)
    rel = path.relative_to(_ROOT).as_posix()
    hits: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        module = _resolved_module(package, node)
        if module != _PREFIX and not module.startswith(_PREFIX + "."):
            continue
        if module == current:
            continue
        for alias in node.names:
            if alias.name != "*" and _is_private(alias.name):
                hits.append(f"{rel}:{node.lineno} from {module} import {alias.name}")
    return hits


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
