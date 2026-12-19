"""Сверка покрытия эскроу со строкой книги."""

from __future__ import annotations

from decimal import (
    Decimal,
    InvalidOperation,
)

from finance_analysis.domain.mapping import aligned_keys
from finance_analysis.domain.mapping import primaries as _primaries

_MISMATCH = Decimal("0.005")

MISMATCH = _MISMATCH

_NOT_A_NUMBER = frozenset({"empty", "not_applicable", "error", "missing"})


def _escrow_coverage_book(
    rows, facts, bindings, periods, absent, warnings
) -> list[dict]:
    """Сверяет покрытие эскроу со строкой книги. Допуск — 0,005.

    Ячейка ищется по ключу шкалы суммы: `timeline_id` и `period_index`.
    Строка книги не суммируется, пустая ячейка с нормализованным нулём остаётся
    пустой. На одном ключе берётся ячейка оси результата; если её нет и чужая
    ячейка ровно одна, берётся она. Пустая ячейка совпадает с нулевым
    знаменателем и вторым предупреждением не становится. Число 0 в книге — уже
    расхождение. Ставка из покрытия этого месяца не считается.
    """

    book = _primaries(bindings, absent).get("escrow_coverage")
    if book is None:
        return []
    aligned = aligned_keys(periods)
    grouped: dict[tuple, list[dict]] = {}
    for fact in facts:
        if fact.get("row_key") != book.get("row_key"):
            continue
        own = (fact.get("axis_id"), fact.get("period_id"))
        grouped.setdefault(aligned.get(own, own), []).append(fact)
    noted = _zero_denominator_periods(warnings)
    extra = []
    for row in rows:
        period = row.get("period_id")
        own = (row.get("axis_id"), period)
        chosen = _aligned_coverage(
            grouped.get(aligned.get(own, own), []), row.get("axis_id")
        )
        state, number = _coverage_state(chosen)
        if state == "blank" and (
            row.get("reason") == "zero_denominator" or period in noted
        ):
            continue
        if state != "number":
            if state == "blank" and row.get("value") is not None:
                extra.append(_coverage_warning(row, row.get("value"), None))
            continue
        fas = row.get("value")
        if fas is None:
            extra.append(_coverage_warning(row, None, number))
            continue
        if number is None or abs(Decimal(str(fas)) - number) <= _MISMATCH:
            continue
        extra.append(_coverage_warning(row, fas, number))
    return extra


def _aligned_coverage(facts: list[dict], axis) -> dict | None:
    """Ячейка оси результата. Нет её — ровно одна чужая ячейка того же ключа."""

    home = [fact for fact in facts if fact.get("axis_id") == axis]
    if len(home) == 1:
        return home[0]
    if home or len(facts) != 1:
        return None
    return facts[0]


def _zero_denominator_periods(warnings) -> set:
    found = set()
    for item in warnings:
        params = item.get("params") if isinstance(item.get("params"), dict) else {}
        if (
            item.get("code") != "zero_denominator"
            and params.get("reason") != "zero_denominator"
        ):
            continue
        period = params.get("period_id", item.get("period_id"))
        if period is not None:
            found.add(period)
    return found


def _coverage_state(fact) -> tuple[str, Decimal | None]:
    """`blank` — пустая ячейка, в том числе если рядом лежит нормализованный ноль."""

    if not isinstance(fact, dict):
        return "absent", None
    if fact.get("value_status") in _NOT_A_NUMBER:
        return "blank", None
    if "value_dec" in fact:
        number = _as_decimal(fact.get("value_dec"))
        return ("blank", None) if number is None else ("number", number)
    number = _as_decimal(fact.get("normalized_value"))
    return ("blank", None) if number is None else ("number", number)


def _as_decimal(value) -> Decimal | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _coverage_warning(row, fas, model) -> dict:
    return {
        "code": "escrow_coverage_book_mismatch",
        "params": {
            "metric": "escrow_coverage",
            "period_id": row.get("period_id"),
            "fas": None if fas is None else format(Decimal(fas), "f"),
            "model": None if model is None else format(Decimal(model), "f"),
            "message": "Покрытие эскроу расходится со строкой книги.",
        },
    }


escrow_coverage_book = _escrow_coverage_book
