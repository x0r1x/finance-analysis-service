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


_JOURNAL = frozenset({"create_op", "finish_op", "get_op", "wait_op", "cancel_op", "list_ops"})
_SERVICE = _ROOT / "src/finance_analysis/application/service.py"

_BARE_SAMPLE = """
class Facade:
    async def create_op(self):
        return await self.ops.create_op()

    async def work(self):
        await self.create_op(
            "book.load",
        )
        self.finish_op("id", "failed")
        getattr(self, "get_op")
        await self.ops.wait_op("id", 1)
        getattr(self.ops, "list_ops")
"""


def _facade() -> ast.ClassDef:
    for node in ast.parse(_SERVICE.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.ClassDef) and node.name == "FasService":
            return node
    raise AssertionError("FasService")


def _class_named(source: str, name: str) -> ast.ClassDef:
    for node in ast.parse(source).body:
        if isinstance(node, ast.ClassDef) and node.name == name:
            return node
    raise AssertionError(name)


def _journal_methods(cls: ast.ClassDef) -> set[str]:
    return {
        item.name
        for item in cls.body
        if isinstance(item, ast.AsyncFunctionDef | ast.FunctionDef) and item.name in _JOURNAL
    }


def _bare_journal_uses(cls: ast.ClassDef) -> list[tuple[int, str]]:
    """Голый self.<имя>(...) и getattr(self, "<имя>"), в том числе без await и на нескольких строках."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(cls):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id == "self"
            and func.attr in _JOURNAL
        ):
            found.append((node.lineno, func.attr))
            continue
        if (
            isinstance(func, ast.Name)
            and func.id == "getattr"
            and len(node.args) >= 2
            and isinstance(node.args[0], ast.Name)
            and node.args[0].id == "self"
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value in _JOURNAL
        ):
            found.append((node.lineno, str(node.args[1].value)))
    return found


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


def test_journal_gate_sees_multiline_bare_call_and_getattr() -> None:
    uses = _bare_journal_uses(_class_named(_BARE_SAMPLE, "Facade"))
    assert {name for _, name in uses} == {"create_op", "finish_op", "get_op"}
    assert len(uses) == 3


def test_facade_journal_calls_go_through_ops() -> None:
    cls = _facade()
    assert _bare_journal_uses(cls) == []
    assert _journal_methods(cls) == set(_JOURNAL)
