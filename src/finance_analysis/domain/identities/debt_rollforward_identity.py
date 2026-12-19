"""Сверка остатка долга с привлечением и погашением.

Проверяемая формула одного графика, периода и сценария:
начало + привлечение − погашение = конец. График — лист и блок или
родительская группа: одного parent_label мало. Валюта и масштаб строк
совпадают, числа не переводятся. Капитализированные проценты, переоценка и
другое подтверждённое движение в формулу не входят: сверка пропускается и
показывает, что формула их не покрывает. Перенос берёт конец периода t и
начало следующего календарного периода. Пропуск периода — не числовой разрыв.
Голую ссылку на прошлый конец по-прежнему ведёт rollforward_break.
"""

from __future__ import annotations

from finance_analysis.domain.findings import AuditInput

from .debt_carry import group_checks as _group_checks
from .debt_lines import (
    TOLERANCE,
    DebtCheck,
    DebtInput,
)
from .debt_lines import groups as _groups
from .debt_lines import lines as _lines


def check_debt_rollforward(data: AuditInput) -> list[DebtCheck]:
    lines = _lines(data)
    groups = _groups(lines)
    busy = {line.key for group in groups for line in group}
    checks: list[DebtCheck] = []
    for group in groups:
        checks.extend(_group_checks(data, lines, group, busy))
    return checks


__all__ = [
    "TOLERANCE",
    "DebtCheck",
    "DebtInput",
    "check_debt_rollforward",
]
