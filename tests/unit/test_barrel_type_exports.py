"""Каждое имя __all__ бочки приезжает в проверку типов.

import * для имени подмодуля зовёт __getattr__ и падает: PEP 562 отдаёт
подмодуль только когда обычный поиск уже поднял AttributeError.
Ленивые фасады держат явный реэкспорт в companion __init__.pyi.
"""

from __future__ import annotations

import ast
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_SRC = _ROOT / "src" / "finance_analysis"


def _all_names(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "__all__":
                    return {
                        item.value
                        for item in node.value.elts
                        if isinstance(item, ast.Constant)
                    }
    raise AssertionError(f"no __all__ in {path}")


def _imported_aliases(nodes: list[ast.stmt]) -> set[str]:
    names: set[str] = set()
    for node in nodes:
        if isinstance(node, ast.ImportFrom):
            names.update(alias.asname or alias.name for alias in node.names)
    return names


def _lazy_facades() -> list[Path]:
    found: list[Path] = []
    for init in sorted(_SRC.rglob("__init__.py")):
        tree = ast.parse(init.read_text(encoding="utf-8"))
        if any(
            isinstance(node, ast.FunctionDef) and node.name == "__getattr__"
            for node in tree.body
        ):
            found.append(init.parent)
    return found


def test_stub_names_match_all() -> None:
    facades = _lazy_facades()
    assert facades, "ожидался хотя бы один ленивый фасад"
    for package in facades:
        init = package / "__init__.py"
        stub = package / "__init__.pyi"
        rel = package.relative_to(_ROOT).as_posix()
        assert stub.is_file(), rel
        imported = _imported_aliases(ast.parse(stub.read_text(encoding="utf-8")).body)
        assert imported == _all_names(init), rel
        tree = ast.parse(init.read_text(encoding="utf-8"))
        assert not any(
            isinstance(node, ast.If)
            and (
                (isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING")
                or (
                    isinstance(node.test, ast.Attribute)
                    and node.test.attr == "TYPE_CHECKING"
                )
            )
            for node in tree.body
        ), rel
