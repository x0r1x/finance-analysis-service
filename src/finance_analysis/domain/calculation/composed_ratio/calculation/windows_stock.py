"""windows stock."""

from __future__ import annotations

from datetime import timedelta

from finance_analysis.domain.calculation.coverage.engine.cover_metrics import add_months
from finance_analysis.domain.calculation.coverage.engine.metrics import sums as _sums
from finance_analysis.domain.mapping import assume_sheet_units as _assume_sheet_units
from finance_analysis.domain.mapping import scale_policy as _scale_policy
from finance_analysis.domain.mapping import unconfirmed_scale

from ..fold import stock_choice as _stock_choice
from .windows_opening import facts_on_keys as _facts_on_keys
from .windows_opening import named_currencies as _named_currencies


def _stock_rank(facts, period):
    def rank(item):
        row = item[0]
        same = any(
            fact.get("row_key") == row.get("row_key")
            and fact.get("axis_id") == period.get("axis_id")
            for fact in facts
        )
        return 0 if same else 1, str(row.get("row_key") or "")

    return rank


def _other_stock_window(facts, located, row, opening_end, period) -> bool:
    """У ряда есть своя пара границ, и это не пара текущего окна."""

    found = set()
    for fact in facts:
        if fact.get("row_key") != row.get("row_key"):
            continue
        item = located.get((fact.get("axis_id"), fact.get("period_id")))
        end = None if item is None else item.get("period_end")
        if end is not None:
            found.add(end)
    close = period.get("period_end")
    for end in found:
        other = add_months(end + timedelta(days=1), 12) - timedelta(days=1)
        if other in found and (end, other) != (opening_end, close):
            return True
    return False


def _stock_boundary_facts(facts, located, row, ends):
    stock_facts = []
    for fact in facts:
        if fact.get("row_key") != row.get("row_key"):
            continue
        item = located.get((fact.get("axis_id"), fact.get("period_id")))
        if item is not None and item.get("period_end") in ends:
            stock_facts.append(fact)
    return stock_facts


def _stock_pair_block(flow_facts, stock_facts, flow_row, row):
    pair = [flow_row, row]
    if (
        unconfirmed_scale([*flow_facts, *stock_facts], pair)
        or _scale_policy([*flow_facts, *stock_facts], pair) == "sheet"
    ):
        return "scale_unconfirmed"
    flow_codes = _named_currencies(flow_row, flow_facts)
    stock_codes = _named_currencies(row, stock_facts)
    if flow_codes and stock_codes and flow_codes != stock_codes:
        return "unit_mismatch"
    if bool(flow_codes) != bool(stock_codes):
        return "unit_unknown"
    return None


def _stock_window_covers(
    facts,
    periods,
    aligned,
    period,
    opening_end,
    candidates,
    flow_row,
    flow_facts,
    located,
    ends,
    *,
    active_key,
    sheet,
):
    covers = []
    blocked = None
    for row in candidates:
        if row.get("row_key") == active_key:
            continue
        values = _sums(facts, row, aligned, periods, sheet=sheet)
        row_close = _stock_choice(period, periods, aligned, values)
        row_open = _stock_choice(period, periods, aligned, values, as_of=opening_end)
        if row_close[1] or row_open[1] or row_close[0] is None or row_open[0] is None:
            continue
        stock_facts = _stock_boundary_facts(facts, located, row, ends)
        problem = _stock_pair_block(flow_facts, stock_facts, flow_row, row)
        if problem:
            blocked = blocked or problem
            continue
        covers.append((row, values, row_open[0], row_close[0]))
    return covers, blocked


def _stock_own_disagrees(
    facts, periods, aligned, period, opening_end, primary_key, covers, sheet
):
    own = _sums(facts, {"row_key": primary_key}, aligned, periods, sheet=sheet)
    own_open = _stock_choice(period, periods, aligned, own, as_of=opening_end)
    own_close = _stock_choice(period, periods, aligned, own)
    row_open, row_close = covers[0][2], covers[0][3]
    return (
        own_open[1] is None and own_open[0] is not None and row_open != own_open[0]
    ) or (
        own_close[1] is None and own_close[0] is not None and row_close != own_close[0]
    )


def _stock_planned_opening(facts, row, planned, aligned, opening_key) -> bool:
    return any(
        fact.get("row_key") == row.get("row_key")
        and (fact.get("axis_id"), fact.get("period_id")) in planned
        and aligned.get(
            (fact.get("axis_id"), fact.get("period_id")),
            (fact.get("axis_id"), fact.get("period_id")),
        )
        == opening_key
        for fact in facts
    )


def _stock_opening_fillers(
    facts,
    periods,
    aligned,
    period,
    opening_end,
    candidates,
    flow_row,
    located,
    *,
    active_key,
    sheet,
):
    fillers = []
    seen_keys: dict[tuple, int] = {}
    planned = {
        (item.get("axis_id"), item.get("period_id"))
        for item in periods
        if item.get("marker_class") in {"plan", "estimate"}
    }
    for row in candidates:
        if row.get("row_key") == active_key or _other_stock_window(
            facts, located, row, opening_end, period
        ):
            continue
        if (
            unconfirmed_scale(facts, [flow_row, row])
            or _assume_sheet_units(facts, [flow_row, row], []) != sheet
        ):
            continue
        values = _sums(facts, row, aligned, periods, sheet=sheet)
        row_open = _stock_choice(period, periods, aligned, values, as_of=opening_end)
        row_close = _stock_choice(period, periods, aligned, values)
        if (
            row_open[1]
            or row_close[1]
            or row_open[0] is None
            or row_open[2] is None
            or row_close[0] is not None
        ):
            continue
        if _stock_planned_opening(facts, row, planned, aligned, row_open[2]):
            continue
        seen_keys[row_open[2]] = seen_keys.get(row_open[2], 0) + 1
        fillers.append((row, row_open[0], row_open[2]))
    return [item for item in fillers if seen_keys[item[2]] == 1]


def _select_stock_window(
    facts,
    periods,
    aligned,
    period,
    opening_end,
    active_values,
    candidates,
    flow_row,
    flow_alias,
    *,
    active_key,
    primary_key,
    active_binding,
    allow_opening,
    sheet,
    book,
    concept,
):
    """Ряд остатка, который закрывает обе границы окна. Свой ряд, если он уже закрывает.

    Другой ряд того же понятия не делает окно неоднозначным, пока сам эти
    границы не закрывает. На границе, где факт уже есть у своего ряда, чужое
    значение должно совпасть, иначе это `incomparable_inputs`. Факт другого
    ряда, уже попавший на ось, этой границей не считается. Ряд другого окна
    не забирает чужое начальное сальдо.
    """

    closing = _stock_choice(period, periods, aligned, active_values)
    opening = _stock_choice(period, periods, aligned, active_values, as_of=opening_end)
    if problem := closing[1] or opening[1]:
        return None, problem
    if closing[0] is not None and opening[0] is not None:
        return None, None
    located = {(item.get("axis_id"), item.get("period_id")): item for item in periods}
    ends = {opening_end, period.get("period_end")}
    flow_facts = _facts_on_keys(
        facts, flow_row.get("row_key"), aligned, set(flow_alias.values())
    )
    covers, blocked = _stock_window_covers(
        facts,
        periods,
        aligned,
        period,
        opening_end,
        candidates,
        flow_row,
        flow_facts,
        located,
        ends,
        active_key=active_key,
        sheet=sheet,
    )
    if covers:
        if len({(item[2], item[3]) for item in covers}) != 1:
            return None, "incomparable_inputs"
        if _stock_own_disagrees(
            facts, periods, aligned, period, opening_end, primary_key, covers, sheet
        ):
            return None, "incomparable_inputs"
        row = min(covers, key=_stock_rank(facts, period))[0]
        values = _sums(
            facts, row, aligned, periods, sheet=sheet, book=book, concept=concept
        )
        return (values, _binding_id(row), {}, {}), None
    if not allow_opening or closing[0] is None or opening[0] is not None:
        return None, blocked
    fillers = _stock_opening_fillers(
        facts,
        periods,
        aligned,
        period,
        opening_end,
        candidates,
        flow_row,
        located,
        active_key=active_key,
        sheet=sheet,
    )
    if len({item[1] for item in fillers}) != 1:
        return None, blocked
    row, amount, key = min(fillers, key=_stock_rank(facts, period))
    if book is not None:
        _sums(facts, row, aligned, periods, sheet=sheet, book=book, concept=concept)
    merged = dict(active_values)
    merged[key] = amount
    return (merged, active_binding, {key: _binding_id(row)}, {key: row}), None


select_stock_window = _select_stock_window


def _binding_id(row: dict) -> str | None:
    raw = row.get("binding_key")
    return raw if isinstance(raw, str) else None


binding_id = _binding_id


other_stock_window = _other_stock_window


select_stock_window = _select_stock_window


stock_rank = _stock_rank

__all__ = [
    "binding_id",
    "other_stock_window",
    "select_stock_window",
    "stock_rank",
]
