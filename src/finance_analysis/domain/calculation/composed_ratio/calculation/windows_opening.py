"""windows opening."""

from __future__ import annotations

from datetime import date

from finance_analysis.domain.calculation.coverage.engine.metrics import sums as _sums
from finance_analysis.domain.calculation.plan.resolved_plan import (
    ResolvedInput,
    recover_row,
)
from finance_analysis.domain.calculation.plan.semantic_input import (
    inventory_window_inputs,
)
from finance_analysis.domain.mapping import assume_sheet_units as _assume_sheet_units
from finance_analysis.domain.mapping import axes_of as _axes_of
from finance_analysis.domain.mapping import binding_evidence as _binding_evidence
from finance_analysis.domain.mapping import figure_taken as _figure_taken
from finance_analysis.domain.mapping import unconfirmed_scale
from finance_analysis.domain.periods import as_date as _as_date


def _opening_rows(metric, bindings, primaries, absent, plan, stock, flow):
    """Строки знаменателя, которые план уже допустил как более ранний остаток."""

    if plan is None:
        inputs = [
            ResolvedInput(name, "all_of", "", row.get("binding_key"), row["row_key"])
            for name, row in primaries.items()
        ]
        controls = inventory_window_inputs(
            metric,
            bindings,
            inputs,
            absent,
            numerator=(flow,),
            denominator=(stock,),
        )
    else:
        controls = plan.execution_control
    return [
        row
        for item in controls
        if item.concept == stock and item.role == "earlier_stock"
        if (row := recover_row(bindings, item)) is not None
    ]


def _earlier_inventory(
    facts, periods, candidates, primaries, home_axes, sheet, stock, flow
):
    """Единственный остаток на оси потока до начала основного ряда."""

    if not candidates:
        return None
    flow_row = primaries[flow]
    flow_axes = _axes_of(facts, flow_row)
    if len(flow_axes) != 1 or flow_axes & home_axes:
        return None
    axis = next(iter(flow_axes))
    calendar = {
        (period["axis_id"], period["period_id"]): _as_date(period.get("period_end"))
        for period in periods
    }
    first = min(
        (
            end
            for fact in facts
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
        row
        for row in candidates
        if row["row_key"] in stock_rows
        and _binding_evidence(row).get("component_of") not in stock_rows
    ]
    if len(eligible) != 1:
        return None
    chosen = eligible[0]
    pair = [flow_row, chosen]
    if unconfirmed_scale(facts, pair) or _assume_sheet_units(facts, pair, []) != sheet:
        return None
    stock_facts = [fact for fact in on_axis if fact["row_key"] == chosen["row_key"]]
    numeric = [
        fact["period_id"]
        for fact in stock_facts
        if _figure_taken(fact, sheet=sheet)[0] is not None
    ]
    if len(numeric) != len(set(numeric)):
        return None
    return axis, first, chosen, stock_facts


def _usable_openings(facts, rows, flow_row, periods, aligned, sheet, book, stock):
    """Подтверждённый масштаб и не более одного числа на ключ остатка."""

    usable = []
    forecast_slots = {
        (period["axis_id"], period["period_id"])
        for period in periods
        if period.get("marker_class") in {"plan", "estimate"}
    }
    ambiguous: set[tuple] = set()
    for row in rows:
        pair = [flow_row, row]
        if (
            unconfirmed_scale(facts, pair)
            or _assume_sheet_units(facts, pair, []) != sheet
        ):
            continue
        single: dict[tuple, dict] = {}
        duplicates: set[tuple] = set()
        for fact in facts:
            if (
                fact.get("row_key") != row["row_key"]
                or _figure_taken(fact, sheet=sheet)[0] is None
            ):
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
            row,
            aligned,
            periods,
            sheet=sheet,
            book=book,
            concept=stock,
        )
        if values:
            slots = {
                key: (fact["axis_id"], fact["period_id"])
                for key, fact in single.items()
                if key in values
            }
            usable.append((row, values, slots))
    return usable, ambiguous


def _borrowed_openings(
    primary: dict, candidates: list, ambiguous: set[tuple]
) -> tuple[dict, dict, set[tuple]]:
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
        found = [
            (row, values[key], raw_slots[key])
            for row, values, raw_slots in candidates
            if key in values
        ]
        if len(found) != 1:
            continue
        row, value, slot = found[0]
        borrowed[key] = value
        owners[key] = row
        slots.add(slot)
    return borrowed, owners, slots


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
    return min(
        (
            start
            for item in candidates
            if (start := item.get("period_start")) is not None
        ),
        default=None,
    )


def _turnover_selected_facts(facts, aligned, sheet):
    selected: dict[tuple, list[dict]] = {}
    for fact in facts:
        if _figure_taken(fact, sheet=sheet)[0] is not None:
            own = (fact["axis_id"], fact["period_id"])
            selected.setdefault((fact["row_key"], aligned.get(own, own)), []).append(
                fact
            )
    return selected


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


def _scope_key(row: dict) -> tuple:
    evidence = _binding_evidence(row)
    scenario = evidence.get("scenario")
    return (
        "base" if scenario in (None, "") else str(scenario),
        str(evidence.get("perimeter") or ""),
        str(evidence.get("company") or ""),
        str(evidence.get("forecast_version") or ""),
    )


def _aligned_period(period: dict, aligned: dict):
    own = (period.get("axis_id"), period.get("period_id"))
    return aligned.get(own, own)


def _calendar_token(period: dict):
    """Даты, зерно и имя сценария. Пустое имя совпадает только с пустым."""

    start = period.get("period_start")
    end = period.get("period_end")
    if start is None or end is None:
        return None
    marker = period.get("period_marker")
    if not isinstance(marker, str) or not marker.strip():
        period_id = period.get("period_id")
        marker = (
            period_id.split("@", 1)[1]
            if isinstance(period_id, str) and "@" in period_id
            else ""
        )
    return start, end, period.get("grain"), marker.strip().casefold()


def _named_currencies(row: dict, facts: list[dict]) -> set[str]:
    found = set()
    for source in (row, *facts):
        raw = source.get("currency")
        if isinstance(raw, str) and raw.strip():
            found.add(raw.strip().casefold())
    return found


def _facts_on_keys(facts, row_key, aligned, keys: set) -> list[dict]:
    found = []
    for fact in facts:
        if fact.get("row_key") != row_key:
            continue
        own = (fact.get("axis_id"), fact.get("period_id"))
        if aligned.get(own, own) in keys:
            found.append(fact)
    return found


aligned_period = _aligned_period


borrowed_openings = _borrowed_openings


calendar_token = _calendar_token


earlier_inventory = _earlier_inventory


facts_on_keys = _facts_on_keys


first_forecast_start = _first_forecast_start


named_currencies = _named_currencies


opening_rows = _opening_rows


scope_key = _scope_key


turnover_currency_issue = _turnover_currency_issue


turnover_selected_facts = _turnover_selected_facts


usable_openings = _usable_openings

__all__ = [
    "aligned_period",
    "borrowed_openings",
    "calendar_token",
    "earlier_inventory",
    "facts_on_keys",
    "first_forecast_start",
    "named_currencies",
    "opening_rows",
    "scope_key",
    "turnover_currency_issue",
    "turnover_selected_facts",
    "usable_openings",
]
