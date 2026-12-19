"""Отметка прочитанной ячейки внутри ветви исполнения.

Лист: ``metrics`` пишет сюда, ``execution_branches`` держит тот же прогон.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextvars import ContextVar, Token
from typing import Any

_active: ContextVar[Any] = ContextVar("execution_branch_run", default=None)


def current_run() -> Any:
    return _active.get()


def bind_run(run: Any) -> Token[Any]:
    return _active.set(run)


def reset_run(token: Token[Any]) -> None:
    _active.reset(token)


def cell_of(fact: Mapping) -> str:
    cell = fact.get("cell_id")
    if cell:
        return str(cell)
    return f"{fact.get('row_key')}:{fact.get('axis_id')}:{fact.get('period_id')}"


def note_fact(fact) -> None:
    """Ячейка, чьё число читатель принял. Привязка, которую формула не открыла, сюда не попадает."""

    run = _active.get()
    if run is None or not isinstance(fact, Mapping):
        return
    run.cells.append(cell_of(fact))
