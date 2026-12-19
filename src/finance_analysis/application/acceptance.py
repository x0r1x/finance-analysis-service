"""Принятие операции и свежесть головы. Живут отдельно от фасада, чтобы читатель книги его не импортировал."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from finance_analysis.domain.book import Head


@dataclass
class Accepted:
    operation: dict
    retry_after: int = 1
    completion: asyncio.Task | None = None


@dataclass
class Freshness:
    """Текущая сборка есть или её нет. ETag не сохранялся, свежесть неизвестна."""

    head: Head | None


def _serve(ensured: Head | Freshness) -> tuple[Head | None, bool]:
    if isinstance(ensured, Freshness):
        return ensured.head, True
    return ensured, False


def _freshness_warning() -> list[dict]:
    return [{"code": "freshness_unknown", "params": {}}]


freshness_warning = _freshness_warning
serve = _serve

__all__ = (
    "Accepted",
    "Freshness",
    "freshness_warning",
    "serve",
)
