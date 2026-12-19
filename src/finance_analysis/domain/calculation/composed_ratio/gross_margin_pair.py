"""Пары прибыли и выручки с полными входами за расчётный период.

Один и тот же отбор служит валовой, операционной и чистой марже: сначала
полная сопоставимая пара периода, затем приоритет основной строки.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from finance_analysis.domain.mapping import (
    HUMAN_SOURCES,
    declared_concept,
    unconfirmed_scale,
)
from finance_analysis.domain.mapping import binding_evidence as _binding_evidence
from finance_analysis.domain.mapping import figure_taken as _figure_taken
from finance_analysis.domain.periods import as_date as _as_date
from finance_analysis.domain.periods import basis_of, restate_series

NO_COMPARABLE_PAIR = (
    "Нет пары валовой прибыли и выручки, сопоставимой по оси, сценарию, "
    "периметру и базе расчёта. Валовая маржа не рассчитана."
)
AMBIGUOUS_PAIR = (
    "Осталось несколько сопоставимых пар валовой прибыли и выручки. "
    "Валовая маржа не рассчитана."
)
_BOUND = frozenset({"bound", "bound_with_warning"})
_DROPPED_ROLES = frozenset({"component", "reference"})


@dataclass(frozen=True)
class _Operand:
    current: list[dict]
    previous: list[dict]

    def facts(self) -> list[dict]:
        return self.current + self.previous

    def amount(self, *, sheet: bool) -> Decimal:
        current = sum(
            (
                amount
                for fact in self.current
                if (amount := _figure_taken(fact, sheet=sheet)[0]) is not None
            ),
            Decimal(0),
        )
        previous = sum(
            (
                amount
                for fact in self.previous
                if (amount := _figure_taken(fact, sheet=sheet)[0]) is not None
            ),
            Decimal(0),
        )
        return current - previous


@dataclass(frozen=True)
class _Pair:
    profit: dict
    revenue: dict
    axis: str
    scenario: str
    basis: str
    primary: bool


@dataclass(frozen=True)
class GrossMarginPeriod:
    period: dict
    pair: _Pair | None = None
    numerator: _Operand | None = None
    denominator: _Operand | None = None
    reason: str | None = None
    ytd_gap: bool = False


def _perimeter(row: dict) -> tuple:
    parts = str(row.get("row_key") or "").split("|")
    parent = tuple(
        part.strip()
        for part in str(row.get("label_path_text") or "").split("›")
        if part.strip()
    )[:-1]
    # Ключ без листа и блока не называется периметром: иначе имя понятия
    # разводит единственную пару числителя и выручки.
    if len(parts) < 3:
        return "", "", parent
    return parts[0], parts[-1], parent


perimeter = _perimeter


def _scenario(row: dict) -> str:
    return str(_binding_evidence(row).get("scenario") or "base")


scenario = _scenario


def _eligible(bindings: list[dict], concept: str, absent: frozenset[str]) -> list[dict]:
    return [
        row
        for row in bindings
        if declared_concept(row) == concept
        and row.get("status") in _BOUND
        and not row.get("stale")
        and (
            row.get("source") in HUMAN_SOURCES
            or (
                concept not in absent
                and _binding_evidence(row).get("role") not in _DROPPED_ROLES
            )
        )
    ]


eligible = _eligible


def _pairs(
    profits: list[dict], revenues: list[dict], axes: dict[str, set[str]]
) -> list[_Pair]:
    profit_primary = [row for row in profits if row.get("is_primary")]
    revenue_primary = [row for row in revenues if row.get("is_primary")]
    pairs = []
    for profit in profits:
        scenario = _scenario(profit)
        basis = basis_of(profit)[0]
        perimeter = _perimeter(profit)
        for revenue in revenues:
            if (_scenario(revenue), basis_of(revenue)[0], _perimeter(revenue)) != (
                scenario,
                basis,
                perimeter,
            ):
                continue
            shared = axes.get(profit["row_key"], set()) & axes.get(
                revenue["row_key"], set()
            )
            if len(shared) == 1:
                (axis,) = shared
                primary = profit_primary == [profit] and revenue_primary == [revenue]
                pairs.append(_Pair(profit, revenue, axis, scenario, basis, primary))
    return pairs


def _period_key(period: dict) -> tuple:
    start = _as_date(period.get("period_start"))
    end = _as_date(period.get("period_end"))
    grain = period.get("grain")
    marker = period.get("marker_class") or period.get("period_marker")
    if start is not None and end is not None:
        return start, end, grain, marker
    # Без календарных границ сопоставление ограничено физической осью.
    return period["axis_id"], period["period_id"]


period_key = _period_key


def _operands(row: dict, periods: list[dict], observations: dict) -> tuple[dict, dict]:
    values = {
        key: sum(
            (
                amount
                for fact in items
                if (amount := _figure_taken(fact)[0]) is not None
            ),
            Decimal(0),
        )
        for key, items in observations.items()
    }
    notes: list[dict] = []
    # Физические ключи сохраняют ось и ячейки, включая предыдущий накопительный вход.
    restated = restate_series(values, row, periods, {}, journal=notes)
    previous = {note["key"]: note["previous_key"] for note in notes}
    operands = {
        key: _Operand(observations[key], observations.get(previous.get(key), []))
        for key in restated
    }
    return operands, {note["key"]: note for note in notes}


def _ytd_gap(
    numerator: _Operand | None,
    denominator: _Operand | None,
    profit_note: dict | None,
    revenue_note: dict | None,
) -> bool:
    """Оба входа есть, но вычитание накопительного итога не из чего сделать."""

    def ready(value: _Operand | None, note: dict | None) -> bool:
        if value is not None:
            return True
        return note is not None and note.get("reason") == "previous_ytd_missing"

    if numerator is not None and denominator is not None:
        return False
    if not ready(numerator, profit_note) or not ready(denominator, revenue_note):
        return False
    return any(
        note is not None and note.get("reason") == "previous_ytd_missing"
        for note in (profit_note, revenue_note)
    )


def _comparability(
    pair: _Pair, numerator: _Operand, denominator: _Operand
) -> str | None:
    profit_facts = numerator.facts()
    revenue_facts = denominator.facts()
    sources = ((pair.profit, profit_facts), (pair.revenue, revenue_facts))
    units = {
        str(unit).strip().casefold()
        for row, facts in sources
        for fact in facts
        if (unit := fact.get("unit") or row.get("unit"))
    }
    currencies = {
        str(currency).strip().casefold()
        for row, facts in sources
        for fact in facts
        if (currency := fact.get("currency") or row.get("currency"))
    }
    if (
        len(units - {"money"}) > 1
        or len(currencies) > 1
        or (
            "money" in units
            and units & {"rate", "ratio", "percent", "price", "count", "date", "%", "x"}
        )
    ):
        return "unit_mismatch"
    if unconfirmed_scale(profit_facts + revenue_facts, [pair.profit, pair.revenue]):
        return "scale_unconfirmed"
    return None


def _preferred(
    complete: list[GrossMarginPeriod], *, pinned: bool
) -> list[GrossMarginPeriod]:
    if not pinned:
        primary = [
            item for item in complete if item.pair is not None and item.pair.primary
        ]
        if primary:
            return primary
    if any(item.pair is not None and item.pair.scenario == "base" for item in complete):
        complete = [
            item
            for item in complete
            if item.pair is not None and item.pair.scenario == "base"
        ]
    if any(
        item.pair is not None and item.pair.basis in {"period", "unknown"}
        for item in complete
    ):
        complete = [
            item
            for item in complete
            if item.pair is not None and item.pair.basis != "ytd"
        ]
    return complete


def select_gross_margin_pairs(
    bindings: list[dict],
    facts: list[dict],
    periods: list[dict],
    absent: frozenset[str],
    marker_class: str | None,
    *,
    numerator: str = "gross_profit",
) -> tuple[list[GrossMarginPeriod], str | None]:
    """Применить книжные закрепления, затем выбрать полную пару для каждого периода."""
    profits = _eligible(bindings, numerator, absent)
    revenues = _eligible(bindings, "revenue", absent)
    pinned_profits = [row for row in profits if row.get("source") in HUMAN_SOURCES]
    pinned_revenues = [row for row in revenues if row.get("source") in HUMAN_SOURCES]
    if len(pinned_profits) > 1 or len(pinned_revenues) > 1:
        return [], "ambiguous_pair"

    axes, observations = _margin_observations(facts, profits, revenues)
    pairs = _pairs(profits, revenues, axes)
    if not pairs:
        return [], "no_comparable_pair"

    periods_by_axis, by_period = _margin_period_slots(periods, pairs, marker_class)
    pairs_by_axis, operands = _margin_operands(
        pairs,
        observations,
        periods_by_axis,
        pinned_profits,
        pinned_revenues,
    )
    results = []
    pinned = bool(pinned_profits or pinned_revenues)
    for slots in by_period.values():
        results.append(
            _margin_slot_result(slots, pairs_by_axis, operands, pinned=pinned)
        )
    results.sort(
        key=lambda item: (
            _as_date(item.period.get("period_end")) or date.max,
            _as_date(item.period.get("period_start")) or date.max,
            item.period["axis_id"],
            item.period.get("period_index") or 0,
            item.period["period_id"],
        )
    )
    return results, None


def _margin_observations(facts, profits, revenues):
    row_keys = {row["row_key"] for row in profits + revenues}
    axes: dict[str, set[str]] = defaultdict(set)
    observations: dict[str, dict[tuple, list[dict]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for fact in facts:
        row_key = fact.get("row_key")
        if row_key not in row_keys:
            continue
        axis = fact["axis_id"]
        axes[row_key].add(axis)
        amount = _figure_taken(fact)[0]
        if amount is not None and amount.is_finite():
            observations[row_key][(axis, fact["period_id"])].append(fact)
    return axes, observations


def _margin_period_slots(periods, pairs, marker_class):
    candidate_axes = {pair.axis for pair in pairs}
    periods_by_axis: dict[str, list[dict]] = defaultdict(list)
    for period in periods:
        if period["axis_id"] in candidate_axes:
            periods_by_axis[period["axis_id"]].append(period)
    # Периоды осей исходных пар нужны и для диагностики пропусков после закрепления.
    by_period: dict[tuple, list[dict]] = defaultdict(list)
    for axis in sorted(periods_by_axis):
        for period in sorted(
            periods_by_axis[axis],
            key=lambda item: (item.get("period_index") or 0, item["period_id"]),
        ):
            marker = period.get("marker_class")
            if not (marker_class and marker and marker != marker_class):
                by_period[_period_key(period)].append(period)
    return periods_by_axis, by_period


def _margin_operands(
    pairs, observations, periods_by_axis, pinned_profits, pinned_revenues
):
    pairs_by_axis: dict[str, list[_Pair]] = defaultdict(list)
    operands = {}
    for pair in pairs:
        if (pinned_profits and pair.profit not in pinned_profits) or (
            pinned_revenues and pair.revenue not in pinned_revenues
        ):
            continue
        pairs_by_axis[pair.axis].append(pair)
        for row in (pair.profit, pair.revenue):
            key = (row["row_key"], pair.axis)
            if key not in operands:
                on_axis = {
                    item_key: items
                    for item_key, items in observations[row["row_key"]].items()
                    if item_key[0] == pair.axis
                }
                operands[key] = _operands(row, periods_by_axis[pair.axis], on_axis)
    return pairs_by_axis, operands


def _margin_slot_candidates(slots, pairs_by_axis, operands):
    complete = []
    gaps = []
    reasons = set()
    for period in slots:
        axis = period["axis_id"]
        key = (axis, period["period_id"])
        for pair in pairs_by_axis[axis]:
            profit_values, profit_notes = operands[pair.profit["row_key"], axis]
            revenue_values, revenue_notes = operands[pair.revenue["row_key"], axis]
            profit = profit_values.get(key)
            revenue = revenue_values.get(key)
            if profit is None or revenue is None:
                if _ytd_gap(
                    profit, revenue, profit_notes.get(key), revenue_notes.get(key)
                ):
                    gaps.append((period, pair))
                continue
            problem = _comparability(pair, profit, revenue)
            if problem:
                reasons.add(problem)
            else:
                complete.append(GrossMarginPeriod(period, pair, profit, revenue))
    return complete, gaps, reasons


def _margin_slot_result(slots, pairs_by_axis, operands, *, pinned: bool):
    complete, gaps, reasons = _margin_slot_candidates(slots, pairs_by_axis, operands)
    preferred = _preferred(complete, pinned=pinned)
    if len(preferred) == 1:
        return preferred[0]
    if not preferred and not reasons and len(gaps) == 1:
        period, pair = gaps[0]
        return GrossMarginPeriod(period, pair=pair, reason="no_binding", ytd_gap=True)
    reason = (
        "ambiguous_pair"
        if preferred
        else next(
            (
                item
                for item in ("unit_mismatch", "scale_unconfirmed")
                if item in reasons
            ),
            "no_binding",
        )
    )
    return GrossMarginPeriod(slots[0], reason=reason)
