"""windows flow."""

from __future__ import annotations

from decimal import Decimal

from finance_analysis.domain.calculation.coverage.engine.metrics import sums as _sums
from finance_analysis.domain.mapping import figure_taken as _figure_taken
from finance_analysis.domain.mapping import scale_policy as _scale_policy
from finance_analysis.domain.mapping import unconfirmed_scale
from finance_analysis.domain.periods import (
    basis_of,
    restate_series,
)

from .windows_opening import aligned_period as _aligned_period
from .windows_opening import calendar_token as _calendar_token
from .windows_opening import facts_on_keys as _facts_on_keys
from .windows_opening import named_currencies as _named_currencies

_PERIOD_CONFLICT = object()


def _rekey_flow(row, facts, periods, aligned, window_periods, keys, sheet):
    """Значения ряда на ключи окна. Совпадает календарь, не имя оси.

    Два разных числа одного физического периода на одной оси и в одном
    сценарии — не сумма, а отказ.
    """

    window_tokens = {
        token
        for period in window_periods
        if (token := _calendar_token(period)) is not None
    }
    located = {
        (period.get("axis_id"), period.get("period_id")): period for period in periods
    }
    seen: dict[tuple, set[Decimal]] = {}
    rank: dict[object, tuple[str, str, str]] = {}
    for fact in facts:
        if fact.get("row_key") != row.get("row_key"):
            continue
        number = _figure_taken(fact, sheet=sheet)[0]
        if number is None:
            continue
        period = located.get((fact.get("axis_id"), fact.get("period_id")))
        token = None if period is None else _calendar_token(period)
        if token is None or token not in window_tokens:
            continue
        assert period is not None
        seen.setdefault((fact.get("axis_id"), token), set()).add(Decimal(number))
        identity = (
            "" if fact.get("cell_id") is None else str(fact.get("cell_id")),
            str(fact.get("period_id") or ""),
            str(fact.get("axis_id") or ""),
        )
        key = _aligned_period(period, aligned)
        current = rank.get(key)
        if current is None or identity < current:
            rank[key] = identity
    if any(len(amounts) > 1 for amounts in seen.values()):
        return _PERIOD_CONFLICT
    values = _sums(facts, row, aligned, periods, sheet=sheet)
    own_present = {
        (fact.get("axis_id"), fact.get("period_id"))
        for fact in facts
        if fact.get("row_key") == row.get("row_key")
    }
    by_token: dict[object, tuple[object, object]] = {}
    missing = ("\uffff", "\uffff", "\uffff")
    for period in periods:
        own = (period.get("axis_id"), period.get("period_id"))
        # Чужой период с тем же выровненным ключом свои даты не подставляет.
        if own not in own_present:
            continue
        token = _calendar_token(period)
        key = _aligned_period(period, aligned)
        if token is None or key not in values:
            continue
        previous = by_token.get(token)
        if previous is not None and previous[1] != values[key]:
            return None
        if previous is None or rank.get(key, missing) < rank.get(previous[0], missing):
            by_token[token] = (key, values[key])
    rekeyed = {}
    alias = {}
    for period, window_key in zip(window_periods, keys, strict=True):
        token = _calendar_token(period)
        # Выровненный ключ не подменяет другие физические даты или зерно.
        if token is not None and token in by_token:
            source_key, amount = by_token[token]
        elif token is None and window_key in values:
            source_key, amount = window_key, values[window_key]
        else:
            return None
        rekeyed[window_key] = amount
        alias[window_key] = source_key
    return rekeyed, alias


def _ytd_predecessors(row, periods, aligned, keys) -> set:
    """Ключи нарастающего итога, которые вычитаются из значений окна.

    Сам перевод их уже использовал. Проверка масштаба и валюты видит тот же вход.
    """

    basis, source = basis_of(row)
    if basis != "ytd" or source not in {"header", "formula"}:
        return set()
    totals = {
        aligned.get(
            (period.get("axis_id"), period.get("period_id")),
            (period.get("axis_id"), period.get("period_id")),
        ): Decimal(0)
        for period in periods
    }
    notes: list = []
    restate_series(totals, row, periods, aligned, journal=notes)
    return {
        note["previous_key"]
        for note in notes
        if note.get("previous_key") is not None and note.get("key") in keys
    }


def _flow_conflict(
    row, alias, facts, stock, periods, aligned, keys, opening_end
) -> str | None:
    used_keys = set(alias.values())
    used_keys.update(_ytd_predecessors(row, periods, aligned, used_keys))
    flow_facts = _facts_on_keys(facts, row.get("row_key"), aligned, used_keys)
    closing = set(keys[-1:])
    located = {(item.get("axis_id"), item.get("period_id")): item for item in periods}
    stock_facts = []
    for fact in facts:
        if fact.get("row_key") != stock.get("row_key"):
            continue
        period = located.get((fact.get("axis_id"), fact.get("period_id")))
        if period is None:
            continue
        if (
            period.get("period_end") == opening_end
            or _aligned_period(period, aligned) in closing
        ):
            stock_facts.append(fact)
    used = [*flow_facts, *stock_facts]
    if (
        unconfirmed_scale(used, [row, stock])
        or _scale_policy(used, [row, stock]) == "sheet"
    ):
        return "scale_unconfirmed"
    flow_codes = _named_currencies(row, flow_facts)
    stock_codes = _named_currencies(stock, stock_facts)
    if (
        len(flow_codes) > 1
        or len(stock_codes) > 1
        or (flow_codes and stock_codes and flow_codes != stock_codes)
    ):
        return "unit_mismatch"
    if bool(flow_codes) != bool(stock_codes):
        return "unit_unknown"
    return None


PERIOD_CONFLICT = _PERIOD_CONFLICT


flow_conflict = _flow_conflict


rekey_flow = _rekey_flow


ytd_predecessors = _ytd_predecessors

__all__ = [
    "PERIOD_CONFLICT",
    "flow_conflict",
    "rekey_flow",
    "ytd_predecessors",
]
