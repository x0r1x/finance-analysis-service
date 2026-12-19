"""Окно оборота: себестоимость и остаток."""

from __future__ import annotations

from decimal import Decimal

from finance_analysis.domain.calculation.coverage.engine.metrics import sums as _sums
from finance_analysis.domain.mapping import (
    HUMAN_SOURCES,
    declared_concept,
)
from finance_analysis.domain.mapping import binding_evidence as _binding_evidence
from finance_analysis.domain.mapping import figure_taken as _figure_taken
from finance_analysis.domain.mapping.rows.fact_reading import payment as _payment
from finance_analysis.domain.periods import basis_of

from ..fold import span as _span
from .windows_flow import PERIOD_CONFLICT as _PERIOD_CONFLICT
from .windows_flow import flow_conflict as _flow_conflict
from .windows_flow import rekey_flow as _rekey_flow
from .windows_flow import ytd_predecessors as _ytd_predecessors
from .windows_opening import aligned_period as _aligned_period
from .windows_opening import borrowed_openings as _borrowed_openings
from .windows_opening import calendar_token as _calendar_token
from .windows_opening import earlier_inventory as _earlier_inventory
from .windows_opening import facts_on_keys as _facts_on_keys
from .windows_opening import first_forecast_start as _first_forecast_start
from .windows_opening import named_currencies as _named_currencies
from .windows_opening import opening_rows
from .windows_opening import scope_key as _scope_key
from .windows_opening import turnover_currency_issue as _turnover_currency_issue
from .windows_opening import turnover_selected_facts as _turnover_selected_facts
from .windows_opening import usable_openings as _usable_openings
from .windows_stock import (
    binding_id,
    select_stock_window,
)
from .windows_stock import other_stock_window as _other_stock_window
from .windows_stock import stock_rank as _stock_rank

earlier_inventory = _earlier_inventory


usable_openings = _usable_openings


borrowed_openings = _borrowed_openings


first_forecast_start = _first_forecast_start


turnover_selected_facts = _turnover_selected_facts


turnover_currency_issue = _turnover_currency_issue


scope_key = _scope_key


aligned_period = _aligned_period


calendar_token = _calendar_token


named_currencies = _named_currencies


facts_on_keys = _facts_on_keys


rekey_flow = _rekey_flow


ytd_predecessors = _ytd_predecessors


flow_conflict = _flow_conflict


def _cogs_rows(bindings, primary, stock) -> list[dict]:
    wanted = _scope_key(stock)
    if _scope_key(primary) != wanted:
        return []
    rows = []
    for row in bindings:
        if declared_concept(row) != "cogs" or row.get("stale"):
            continue
        if row.get("status") not in {"bound", "bound_with_warning"}:
            continue
        if row.get("unit") not in (None, "money"):
            continue
        if _binding_evidence(row).get("role") == "reference":
            continue
        if _scope_key(row) != wanted:
            continue
        rows.append(row)
    if primary.get("source") in HUMAN_SOURCES:
        return [row for row in rows if row.get("row_key") == primary.get("row_key")]
    return rows


cogs_rows = _cogs_rows


def _bounds_cover(row, facts, periods, aligned, fresh, row_keys):
    """Год закрывает окно, только если его начало и конец совпадают с окном.

    Сумма кладётся один раз: кварталы её не повторяют.
    """

    if not fresh or not row_keys:
        return None
    start, end = fresh[0].get("period_start"), fresh[-1].get("period_end")
    if start is None or end is None:
        return None
    values = _sums(facts, row, aligned, periods, sheet=False)
    wanted = {
        token[3] for period in fresh if (token := _calendar_token(period)) is not None
    }
    if len(wanted) != 1:
        return None
    scenario = next(iter(wanted))
    located = {
        (period.get("axis_id"), period.get("period_id")): period for period in periods
    }
    # Сценарий подтверждает факт, который вошёл в сумму, а не соседний период того же ключа.
    contributed: dict[tuple, set[str]] = {}
    owned: set[tuple] = set()
    best: dict[tuple, tuple] = {}
    for fact in facts:
        if (
            fact.get("row_key") != row.get("row_key")
            or _figure_taken(fact, sheet=False)[0] is None
        ):
            continue
        own = (fact.get("axis_id"), fact.get("period_id"))
        period = located.get(own)
        if period is None:
            continue
        token = _calendar_token(period)
        if token is None:
            continue
        owned.add(own)
        key = _aligned_period(period, aligned)
        contributed.setdefault(key, set()).add(token[3])
        identity = (
            "" if fact.get("cell_id") is None else str(fact.get("cell_id")),
            str(fact.get("period_id") or ""),
            str(fact.get("axis_id") or ""),
        )
        current = best.get(key)
        if current is None or identity < current:
            best[key] = identity
    found = []
    for period in periods:
        own = (period.get("axis_id"), period.get("period_id"))
        if own not in owned:
            continue
        key = _aligned_period(period, aligned)
        token = _calendar_token(period)
        scenarios = contributed.get(key)
        if (
            key not in values
            or token is None
            or token[3] != scenario
            or scenarios != {scenario}
        ):
            continue
        if period.get("period_start") == start and period.get("period_end") == end:
            found.append((key, values[key]))
    amounts = {amount for _key, amount in found}
    if len(amounts) != 1:
        return None
    missing = ("\uffff", "\uffff", "\uffff")
    source_key = min(
        {key for key, _amount in found}, key=lambda key: best.get(key, missing)
    )
    amount = amounts.pop()
    last = row_keys[-1]
    return {last: amount}, {last: source_key}, [last], [fresh[-1]["period_id"]]


bounds_cover = _bounds_cover


def _shifted_year(row, facts, periods, aligned, fresh) -> bool:
    """Год пересекает окно, но даты границ другие. Это не покрытие."""

    if not fresh:
        return False
    start, end = fresh[0].get("period_start"), fresh[-1].get("period_end")
    if start is None or end is None:
        return False
    values = _sums(facts, row, aligned, periods, sheet=False)
    wanted = {
        token[3] for period in fresh if (token := _calendar_token(period)) is not None
    }
    scenario = next(iter(wanted)) if len(wanted) == 1 else None
    for period in periods:
        token = _calendar_token(period)
        if (
            period.get("grain") != "year"
            or token is None
            or token[3] != scenario
            or _aligned_period(period, aligned) not in values
        ):
            continue
        opened, closed = period.get("period_start"), period.get("period_end")
        if opened is None or closed is None or (opened == start and closed == end):
            continue
        if opened <= end and closed >= start:
            return True
    return False


shifted_year = _shifted_year


def _cogs_wanted_basis(row, window_name):
    raw_basis, raw_source = basis_of(row)
    if raw_basis == "ltm":
        return "period", "ltm", None
    if raw_basis == "period" or (
        raw_basis == "ytd" and raw_source in {"header", "formula"}
    ):
        return window_name, raw_basis, None
    return None, None, "basis_mismatch"


def _cogs_row_window(
    row,
    facts,
    periods,
    aligned,
    stock,
    located,
    *,
    convention,
    pay,
    opening_end,
    ordered,
    period,
    axis,
    window_name,
):
    wanted, fold_basis, problem = _cogs_wanted_basis(row, window_name)
    if problem:
        return None, problem
    row_keys, row_window, span_problem = _span(wanted, ordered, period, aligned, axis)
    fresh = [located[item] for item in row_window or [] if item in located]
    if (
        span_problem == "partial_window"
        or row_keys is None
        or len(fresh) != len(row_keys or ())
    ):
        return None, None
    if span_problem:
        return None, "basis_mismatch"
    covered = _rekey_flow(row, facts, periods, aligned, fresh, row_keys, False)
    if covered is _PERIOD_CONFLICT:
        return None, "incomparable_inputs"
    spanned = False
    if covered is None:
        covered = _bounds_cover(row, facts, periods, aligned, fresh, row_keys)
        spanned = covered is not None
    if covered is None:
        if _shifted_year(row, facts, periods, aligned, fresh):
            return None, "window_dates"
        return None, None
    rekeyed, alias = covered[:2]
    if spanned:
        row_keys, row_window = covered[2], covered[3]
    problem = _flow_conflict(
        row, alias, facts, stock, periods, aligned, row_keys, opening_end
    )
    if problem:
        return None, problem
    folded = row_keys[-1:] if fold_basis == "ltm" else row_keys
    total = Decimal(0)
    for key in folded:
        amount = rekeyed[key]
        total += _payment(amount, convention) if pay else amount
    return (row, rekeyed, alias, total, row_keys, row_window, fold_basis, spanned), None


def _cogs_rank(primary):
    def rank(item):
        row, _rekeyed, alias, _total, row_keys, _window, _basis, spanned = item
        same_axis = 0 if all(alias.get(key) == key for key in row_keys) else 1
        own = 0 if row.get("row_key") == primary.get("row_key") else 1
        # Кварталы того же окна ближе годового итога той же суммы.
        return own, same_axis, 1 if spanned else 0, str(row.get("row_key") or "")

    return rank


def _select_cogs_window(
    facts,
    bindings,
    periods,
    aligned,
    primaries,
    keys,
    window_periods,
    *,
    stock_name,
    book,
    convention,
    pay,
    opening_end,
    ordered,
    period,
    axis,
    window_name,
):
    """Ряд себестоимости, который закрывает своё окно. Основной ряд, если он уже закрывает.

    Окно ряда — его собственный способ показа: скользящие двенадцать месяцев
    берутся концом, кварталы периода складываются. Явное закрепление другого
    ряда не подменяет. Несколько рядов одной суммы не складываются.
    """

    primary = primaries["cogs"]
    stock = primaries[stock_name]
    if len(window_periods) != len(keys):
        return None, None
    located: dict[object, object] = {}
    for item in ordered:
        located.setdefault(item["period_id"], item)
    covers = []
    problems = []
    for row in _cogs_rows(bindings, primary, stock):
        cover, problem = _cogs_row_window(
            row,
            facts,
            periods,
            aligned,
            stock,
            located,
            convention=convention,
            pay=pay,
            opening_end=opening_end,
            ordered=ordered,
            period=period,
            axis=axis,
            window_name=window_name,
        )
        if cover is not None:
            covers.append(cover)
        elif problem:
            problems.append(problem)
    if not covers:
        return (None, problems[0] if problems else None)
    if len({item[3] for item in covers}) != 1:
        return None, "incomparable_inputs"
    row, rekeyed, alias, _total, row_keys, row_window, fold_basis, _spanned = min(
        covers, key=_cogs_rank(primary)
    )
    if row.get("row_key") == primary.get("row_key") and all(
        alias.get(key) == key for key in row_keys
    ):
        return None, None
    if book is not None:
        _sums(facts, row, aligned, periods, sheet=False, book=book, concept="cogs")
    binding_key = (
        row.get("binding_key") if isinstance(row.get("binding_key"), str) else None
    )
    return (rekeyed, alias, binding_key, row, row_keys, row_window, fold_basis), None


select_cogs_window = _select_cogs_window


stock_rank = _stock_rank


other_stock_window = _other_stock_window


__all__ = [
    "aligned_period",
    "binding_id",
    "borrowed_openings",
    "bounds_cover",
    "calendar_token",
    "cogs_rows",
    "earlier_inventory",
    "facts_on_keys",
    "first_forecast_start",
    "flow_conflict",
    "named_currencies",
    "opening_rows",
    "other_stock_window",
    "rekey_flow",
    "scope_key",
    "select_cogs_window",
    "select_stock_window",
    "shifted_year",
    "stock_rank",
    "turnover_currency_issue",
    "turnover_selected_facts",
    "usable_openings",
    "ytd_predecessors",
]
