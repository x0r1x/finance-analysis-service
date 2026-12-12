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
