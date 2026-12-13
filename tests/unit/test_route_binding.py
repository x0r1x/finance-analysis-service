"""Маршруты series, slice, expression и операций смотрят в соседние объекты."""

from __future__ import annotations

import ast
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_BOOKS = _ROOT / "src/finance_analysis/adapters/api/route/books.py"
_OPERATIONS = _ROOT / "src/finance_analysis/adapters/api/route/operations.py"


def _attr_chain(node: ast.AST) -> tuple[str, ...] | None:
    parts: list[str] = []
    current = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if not isinstance(current, ast.Call):
        return None
    func = current.func
    if not isinstance(func, ast.Name) or func.id != "svc" or current.args or current.keywords:
        return None
    parts.append("svc")
    return tuple(reversed(parts))


def _chains(path: Path) -> set[tuple[str, ...]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {chain for node in ast.walk(tree) if (chain := _attr_chain(node)) is not None}


def test_http_routes_bind_queries_and_ops() -> None:
    books = _chains(_BOOKS)
    assert ("svc", "queries", "series") in books
    assert ("svc", "queries", "slice") in books
    assert ("svc", "queries", "expression") in books
    operations = _chains(_OPERATIONS)
    assert ("svc", "ops", "wait_op") in operations
    assert ("svc", "ops", "get_op") in operations
    assert ("svc", "ops", "list_ops") in operations
    assert ("svc", "ops", "cancel_op") in operations
