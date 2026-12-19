"""Каждое имя __all__ бочки приезжает в проверку типов.

import * для имени подмодуля зовёт __getattr__ и падает: PEP 562 отдаёт
подмодуль только когда обычный поиск уже поднял AttributeError.
"""

from __future__ import annotations

import ast
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_DOMAIN = _ROOT / "src" / "finance_analysis" / "domain"
_TYPE_CHECKING_LAYERS = ("kernel", "catalog", "periods", "model_types")
_STUB_LAYERS = ("mapping", "calculation", "identities")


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


def _type_checking_aliases(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in tree.body:
        test = getattr(node, "test", None)
        if (
            isinstance(node, ast.If)
            and isinstance(test, ast.Name)
            and test.id == "TYPE_CHECKING"
        ):
            names.update(_imported_aliases(node.body))
    return names


def test_stub_names_match_all() -> None:
    for layer in _STUB_LAYERS:
        init = _DOMAIN / layer / "__init__.py"
        stub = _DOMAIN / layer / "__init__.pyi"
        imported = _imported_aliases(ast.parse(stub.read_text(encoding="utf-8")).body)
        assert imported == _all_names(init), layer


def test_type_checking_block_covers_all() -> None:
    for layer in _TYPE_CHECKING_LAYERS:
        init = _DOMAIN / layer / "__init__.py"
        missing = _all_names(init) - _type_checking_aliases(init)
        assert missing == set(), layer
