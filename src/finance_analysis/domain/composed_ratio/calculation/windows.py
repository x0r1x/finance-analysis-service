"""Окно оборота: себестоимость и остаток."""

from __future__ import annotations

from datetime import (
    date,
    timedelta,
)
from decimal import Decimal

from finance_analysis.domain.binding_resolution import declared_concept
from finance_analysis.domain.cover_metrics import add_months
from finance_analysis.domain.fact_reading import (
    HUMAN_SOURCES,
    unconfirmed_scale,
)
from finance_analysis.domain.fact_reading import (
    assume_sheet_units as _assume_sheet_units,
)
from finance_analysis.domain.fact_reading import axes_of as _axes_of
from finance_analysis.domain.fact_reading import binding_evidence as _binding_evidence
from finance_analysis.domain.fact_reading import figure_taken as _figure_taken
from finance_analysis.domain.fact_reading import payment as _payment
from finance_analysis.domain.fact_reading import scale_policy as _scale_policy
from finance_analysis.domain.metrics import sums as _sums
from finance_analysis.domain.period_basis import as_date as _as_date
from finance_analysis.domain.period_basis import (
    basis_of,
    restate_series,
)
from finance_analysis.domain.resolved_plan import (
    ResolvedInput,
    recover_row,
)
from finance_analysis.domain.semantic_input import inventory_window_inputs

from ..fold import span as _span
from ..fold import stock_choice as _stock_choice


def _opening_rows(metric, bindings, primaries, absent, plan, stock, flow):
    """Строки знаменателя, которые план уже допустил как более ранний остаток."""

    if plan is None:
        inputs = [
            ResolvedInput(name, "all_of", "", row.get("binding_key"), row["row_key"])
            for name, row in primaries.items()
        ]
        controls = inventory_window_inputs(
            metric, bindings, inputs, absent, numerator=(flow,), denominator=(stock,),
        )
    else:
        controls = plan.execution_control
    return [
        row
        for item in controls if item.concept == stock and item.role == "earlier_stock"
        if (row := recover_row(bindings, item)) is not None
    ]

opening_rows = _opening_rows


def _earlier_inventory(facts, periods, candidates, primaries, home_axes, sheet, stock, flow):
    """Единственный остаток на оси потока до начала основного ряда."""

    if not candidates:
        return None
    flow_row = primaries[flow]
    flow_axes = _axes_of(facts, flow_row)
    if len(flow_axes) != 1 or flow_axes & home_axes:
        return None
    axis = next(iter(flow_axes))
    calendar = {(period["axis_id"], period["period_id"]): _as_date(period.get("period_end")) for period in periods}
    first = min(
        (
            end for fact in facts
            if fact["row_key"] == primaries[stock]["row_key"]
            and (end := calendar.get((fact["axis_id"], fact["period_id"]))) is not None
            and _figure_taken(fact, sheet=sheet)[0] is not None
        ),
        default=None,
    )
    if first is None:
        return None
    on_axis = [fact for fact in facts if fact["axis_id"] == axis]
    stock_rows = {fact["row_key"] for fact in on_axis}
    eligible = [
        row for row in candidates
        if row["row_key"] in stock_rows and _binding_evidence(row).get("component_of") not in stock_rows
    ]
    if len(eligible) != 1:
        return None
    chosen = eligible[0]
    pair = [flow_row, chosen]
    if unconfirmed_scale(facts, pair) or _assume_sheet_units(facts, pair, []) != sheet:
        return None
    stock_facts = [fact for fact in on_axis if fact["row_key"] == chosen["row_key"]]
    numeric = [fact["period_id"] for fact in stock_facts if _figure_taken(fact, sheet=sheet)[0] is not None]
    if len(numeric) != len(set(numeric)):
        return None
    return axis, first, chosen, stock_facts

earlier_inventory = _earlier_inventory


def _usable_openings(facts, rows, flow_row, periods, aligned, sheet, book, stock):
    """Подтверждённый масштаб и не более одного числа на ключ остатка."""

    usable = []
    forecast_slots = {
        (period["axis_id"], period["period_id"])
        for period in periods if period.get("marker_class") in {"plan", "estimate"}
    }
    ambiguous: set[tuple] = set()
    for row in rows:
        pair = [flow_row, row]
        if unconfirmed_scale(facts, pair) or _assume_sheet_units(facts, pair, []) != sheet:
            continue
        single: dict[tuple, dict] = {}
        duplicates: set[tuple] = set()
        for fact in facts:
            if fact.get("row_key") != row["row_key"] or _figure_taken(fact, sheet=sheet)[0] is None:
                continue
            own = (fact["axis_id"], fact["period_id"])
            if own in forecast_slots:
                continue
            key = aligned.get(own, own)
            if key in single:
                duplicates.add(key)
            else:
                single[key] = fact
        ambiguous.update(duplicates)
        values = _sums(
            [fact for key, fact in single.items() if key not in duplicates],
            row, aligned, periods, sheet=sheet, book=book, concept=stock,
        )
        if values:
            slots = {
                key: (fact["axis_id"], fact["period_id"]) for key, fact in single.items() if key in values
            }
            usable.append((row, values, slots))
    return usable, ambiguous

usable_openings = _usable_openings


def _borrowed_openings(primary: dict, candidates: list, ambiguous: set[tuple]) -> tuple[dict, dict, set[tuple]]:
    """Резервные остатки: ключ отсутствует в основном ряду и имеет единственный источник."""

    borrowed: dict = {}
    owners: dict = {}
    slots: set[tuple] = set()
    keys = set()
    for _row, values, _slots in candidates:
        keys.update(values)
    for key in keys - ambiguous:
        if key in primary:
            continue
        found = [(row, values[key], raw_slots[key]) for row, values, raw_slots in candidates if key in values]
        if len(found) != 1:
            continue
        row, value, slot = found[0]
        borrowed[key] = value
        owners[key] = row
        slots.add(slot)
    return borrowed, owners, slots

borrowed_openings = _borrowed_openings


def _first_forecast_start(ordered: list[dict]) -> date | None:
    """Начало видно из календаря, не из полноты первого расчёта."""

    planned = [item for item in ordered if item.get("marker_class") == "plan"]
    if planned:
        candidates = planned
    elif any(item.get("marker_class") for item in ordered):
        return None
    else:
        # Ось без отметок: первый период считается началом отдельного прогноза.
        candidates = ordered
    return min((start for item in candidates if (start := item.get("period_start")) is not None), default=None)

first_forecast_start = _first_forecast_start


def _turnover_selected_facts(facts, aligned, sheet):
    selected: dict[tuple, list[dict]] = {}
    for fact in facts:
        if _figure_taken(fact, sheet=sheet)[0] is not None:
            own = (fact["axis_id"], fact["period_id"])
            selected.setdefault((fact["row_key"], aligned.get(own, own)), []).append(fact)
    return selected

turnover_selected_facts = _turnover_selected_facts


def _turnover_currency_issue(opening, others, selected_facts) -> str | None:
    def currencies(pick) -> set[str]:
        row, key = pick
        return {
            raw.strip().casefold()
            for source in (row, *selected_facts.get((row["row_key"], key), ()))
            if isinstance(raw := source.get("currency"), str) and raw.strip()
        }

    opening_codes = currencies(opening)
    known = opening_codes.union(*(currencies(pick) for pick in others))
    if len(known) > 1:
        return "unit_mismatch"
    # Don't implicitly assign the known currency of the window to the borrowed
    # opening. Preserve the existing convention when the whole window is unlabelled.
    if known and not opening_codes:
        return "unit_unknown"
    return None

turnover_currency_issue = _turnover_currency_issue

def _scope_key(row: dict) -> tuple:
    evidence = _binding_evidence(row)
    scenario = evidence.get("scenario")
    return (
        "base" if scenario in (None, "") else str(scenario),
        str(evidence.get("perimeter") or ""),
        str(evidence.get("company") or ""),
        str(evidence.get("forecast_version") or ""),
    )

scope_key = _scope_key


def _aligned_period(period: dict, aligned: dict):
    own = (period.get("axis_id"), period.get("period_id"))
    return aligned.get(own, own)

aligned_period = _aligned_period


def _calendar_token(period: dict):
    """Даты, зерно и имя сценария. Пустое имя совпадает только с пустым."""

    start = period.get("period_start")
    end = period.get("period_end")
    if start is None or end is None:
        return None
    marker = period.get("period_marker")
    if not isinstance(marker, str) or not marker.strip():
        period_id = period.get("period_id")
        marker = period_id.split("@", 1)[1] if isinstance(period_id, str) and "@" in period_id else ""
    return start, end, period.get("grain"), marker.strip().casefold()

calendar_token = _calendar_token


def _named_currencies(row: dict, facts: list[dict]) -> set[str]:
    found = set()
    for source in (row, *facts):
        raw = source.get("currency")
        if isinstance(raw, str) and raw.strip():
            found.add(raw.strip().casefold())
    return found

named_currencies = _named_currencies


def _facts_on_keys(facts, row_key, aligned, keys: set) -> list[dict]:
    found = []
    for fact in facts:
        if fact.get("row_key") != row_key:
            continue
        own = (fact.get("axis_id"), fact.get("period_id"))
        if aligned.get(own, own) in keys:
            found.append(fact)
    return found

facts_on_keys = _facts_on_keys


_PERIOD_CONFLICT = object()


def _rekey_flow(row, facts, periods, aligned, window_periods, keys, sheet):
    """Значения ряда на ключи окна. Совпадает календарь, не имя оси.

    Два разных числа одного физического периода на одной оси и в одном
    сценарии — не сумма, а отказ.
    """

    window_tokens = {
        token for period in window_periods if (token := _calendar_token(period)) is not None
    }
    located = {(period.get("axis_id"), period.get("period_id")): period for period in periods}
    seen: dict[tuple, set[Decimal]] = {}
    rank: dict[tuple, tuple] = {}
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
    by_token = {}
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

rekey_flow = _rekey_flow


def _ytd_predecessors(row, periods, aligned, keys) -> set:
    """Ключи нарастающего итога, которые вычитаются из значений окна.

    Сам перевод их уже использовал. Проверка масштаба и валюты видит тот же вход.
    """

    basis, source = basis_of(row)
    if basis != "ytd" or source not in {"header", "formula"}:
        return set()
    totals = {
        aligned.get((period.get("axis_id"), period.get("period_id")), (period.get("axis_id"), period.get("period_id"))):
        Decimal(0)
        for period in periods
    }
    notes: list = []
    restate_series(totals, row, periods, aligned, journal=notes)
    return {
        note["previous_key"]
        for note in notes
        if note.get("previous_key") is not None and note.get("key") in keys
    }

ytd_predecessors = _ytd_predecessors


def _flow_conflict(row, alias, facts, stock, periods, aligned, keys, opening_end) -> str | None:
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
        if period.get("period_end") == opening_end or _aligned_period(period, aligned) in closing:
            stock_facts.append(fact)
    used = [*flow_facts, *stock_facts]
    if unconfirmed_scale(used, [row, stock]) or _scale_policy(used, [row, stock]) == "sheet":
        return "scale_unconfirmed"
    flow_codes = _named_currencies(row, flow_facts)
    stock_codes = _named_currencies(stock, stock_facts)
    if len(flow_codes) > 1 or len(stock_codes) > 1 or (
        flow_codes and stock_codes and flow_codes != stock_codes
    ):
        return "unit_mismatch"
    if bool(flow_codes) != bool(stock_codes):
        return "unit_unknown"
    return None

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
    located = {(period.get("axis_id"), period.get("period_id")): period for period in periods}
    # Сценарий подтверждает факт, который вошёл в сумму, а не соседний период того же ключа.
    contributed: dict[tuple, set[str]] = {}
    owned: set[tuple] = set()
    best: dict[tuple, tuple] = {}
    for fact in facts:
        if fact.get("row_key") != row.get("row_key") or _figure_taken(fact, sheet=False)[0] is None:
            continue
        own = (fact.get("axis_id"), fact.get("period_id"))
        period = located.get(own)
        token = None if period is None else _calendar_token(period)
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
    source_key = min({key for key, _amount in found}, key=lambda key: best.get(key, missing))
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


def _select_cogs_window(
    facts, bindings, periods, aligned, primaries, keys, window_periods, *,
    stock_name, book, convention, pay, opening_end, ordered, period, axis, window_name,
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
    located = {}
    for item in ordered:
        located.setdefault(item["period_id"], item)
    covers = []
    problems = []
    for row in _cogs_rows(bindings, primary, stock):
        raw_basis, raw_source = basis_of(row)
        if raw_basis == "ltm":
            wanted, fold_basis = "period", "ltm"
        elif raw_basis == "period" or (raw_basis == "ytd" and raw_source in {"header", "formula"}):
            wanted, fold_basis = window_name, raw_basis
        else:
            problems.append("basis_mismatch")
            continue
        row_keys, row_window, span_problem = _span(wanted, ordered, period, aligned, axis)
        fresh = [located[item] for item in row_window or [] if item in located]
        if span_problem == "partial_window" or row_keys is None or len(fresh) != len(row_keys or ()):
            continue
        if span_problem:
            problems.append("basis_mismatch")
            continue
        covered = _rekey_flow(row, facts, periods, aligned, fresh, row_keys, False)
        if covered is _PERIOD_CONFLICT:
            problems.append("incomparable_inputs")
            continue
        spanned = False
        if covered is None:
            covered = _bounds_cover(row, facts, periods, aligned, fresh, row_keys)
            spanned = covered is not None
        if covered is None:
            if _shifted_year(row, facts, periods, aligned, fresh):
                problems.append("window_dates")
            continue
        rekeyed, alias = covered[:2]
        if spanned:
            row_keys, row_window = covered[2], covered[3]
        problem = _flow_conflict(row, alias, facts, stock, periods, aligned, row_keys, opening_end)
        if problem:
            problems.append(problem)
            continue
        folded = row_keys[-1:] if fold_basis == "ltm" else row_keys
        total = Decimal(0)
        for key in folded:
            amount = rekeyed[key]
            total += _payment(amount, convention) if pay else amount
        covers.append((row, rekeyed, alias, total, row_keys, row_window, fold_basis, spanned))
    if not covers:
        return (None, problems[0] if problems else None)
    if len({item[3] for item in covers}) != 1:
        return None, "incomparable_inputs"

    def rank(item):
        row, _rekeyed, alias, _total, row_keys, _window, _basis, spanned = item
        same_axis = 0 if all(alias.get(key) == key for key in row_keys) else 1
        own = 0 if row.get("row_key") == primary.get("row_key") else 1
        # Кварталы того же окна ближе годового итога той же суммы.
        return own, same_axis, 1 if spanned else 0, str(row.get("row_key") or "")

    row, rekeyed, alias, _total, row_keys, row_window, fold_basis, _spanned = min(covers, key=rank)
    if row.get("row_key") == primary.get("row_key") and all(alias.get(key) == key for key in row_keys):
        return None, None
    if book is not None:
        _sums(facts, row, aligned, periods, sheet=False, book=book, concept="cogs")
    binding_key = row.get("binding_key") if isinstance(row.get("binding_key"), str) else None
    return (rekeyed, alias, binding_key, row, row_keys, row_window, fold_basis), None

select_cogs_window = _select_cogs_window


def _stock_rank(facts, period):
    def rank(item):
        row = item[0]
        same = any(
            fact.get("row_key") == row.get("row_key") and fact.get("axis_id") == period.get("axis_id")
            for fact in facts
        )
        return 0 if same else 1, str(row.get("row_key") or "")

    return rank

stock_rank = _stock_rank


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

other_stock_window = _other_stock_window


def _select_stock_window(
    facts, periods, aligned, period, opening_end, active_values, candidates, flow_row, flow_alias, *,
    active_key, primary_key, active_binding, allow_opening, sheet, book, concept,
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
    flow_facts = _facts_on_keys(facts, flow_row.get("row_key"), aligned, set(flow_alias.values()))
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
        stock_facts = []
        for fact in facts:
            if fact.get("row_key") != row.get("row_key"):
                continue
            item = located.get((fact.get("axis_id"), fact.get("period_id")))
            if item is not None and item.get("period_end") in ends:
                stock_facts.append(fact)
        pair = [flow_row, row]
        if unconfirmed_scale([*flow_facts, *stock_facts], pair) or _scale_policy([*flow_facts, *stock_facts], pair) == "sheet":
            blocked = blocked or "scale_unconfirmed"
            continue
        flow_codes = _named_currencies(flow_row, flow_facts)
        stock_codes = _named_currencies(row, stock_facts)
        if flow_codes and stock_codes and flow_codes != stock_codes:
            blocked = blocked or "unit_mismatch"
            continue
        if bool(flow_codes) != bool(stock_codes):
            blocked = blocked or "unit_unknown"
            continue
        covers.append((row, values, row_open[0], row_close[0]))
    if covers:
        if len({(item[2], item[3]) for item in covers}) != 1:
            return None, "incomparable_inputs"
        own = _sums(facts, {"row_key": primary_key}, aligned, periods, sheet=sheet)
        own_open = _stock_choice(period, periods, aligned, own, as_of=opening_end)
        own_close = _stock_choice(period, periods, aligned, own)
        row_open, row_close = covers[0][2], covers[0][3]
        if (own_open[1] is None and own_open[0] is not None and row_open != own_open[0]) or (
            own_close[1] is None and own_close[0] is not None and row_close != own_close[0]
        ):
            return None, "incomparable_inputs"
        row = min(covers, key=_stock_rank(facts, period))[0]
        values = _sums(facts, row, aligned, periods, sheet=sheet, book=book, concept=concept)
        return (values, _binding_id(row), {}, {}), None
    if not allow_opening or closing[0] is None or opening[0] is not None:
        return None, blocked
    fillers = []
    seen_keys: dict[tuple, int] = {}
    planned = {
        (item.get("axis_id"), item.get("period_id"))
        for item in periods if item.get("marker_class") in {"plan", "estimate"}
    }
    for row in candidates:
        if row.get("row_key") == active_key or _other_stock_window(facts, located, row, opening_end, period):
            continue
        if unconfirmed_scale(facts, [flow_row, row]) or _assume_sheet_units(facts, [flow_row, row], []) != sheet:
            continue
        values = _sums(facts, row, aligned, periods, sheet=sheet)
        row_open = _stock_choice(period, periods, aligned, values, as_of=opening_end)
        row_close = _stock_choice(period, periods, aligned, values)
        if row_open[1] or row_close[1] or row_open[0] is None or row_open[2] is None or row_close[0] is not None:
            continue
        if any(
            fact.get("row_key") == row.get("row_key")
            and (fact.get("axis_id"), fact.get("period_id")) in planned
            and aligned.get((fact.get("axis_id"), fact.get("period_id")), (fact.get("axis_id"), fact.get("period_id"))) == row_open[2]
            for fact in facts
        ):
            continue
        seen_keys[row_open[2]] = seen_keys.get(row_open[2], 0) + 1
        fillers.append((row, row_open[0], row_open[2]))
    fillers = [item for item in fillers if seen_keys[item[2]] == 1]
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
