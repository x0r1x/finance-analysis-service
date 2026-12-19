"""debt compose."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from itertools import product

from finance_analysis.domain.mapping import (
    HUMAN_SOURCES,
    declared_concept,
)

from .debt_amounts import CONFLICT as _CONFLICT
from .debt_amounts import borrowings as _borrowings
from .debt_amounts import dated_amount as _dated_amount
from .debt_amounts import form_seen as _form_seen
from .debt_amounts import lease as _lease
from .debt_lease_parse import LEASE_MATURITIES as _LEASE_MATURITIES
from .debt_lease_parse import REQUIRED_SUBACCOUNTS as _REQUIRED_SUBACCOUNTS
from .debt_lease_parse import historical_lease_kind as _historical_lease_kind
from .debt_lease_parse import lease_subaccount_net as _lease_subaccount_net
from .debt_measure import UNIT_CONFLICT as _UNIT_CONFLICT
from .debt_measure import basis as _basis
from .debt_measure import compatible_units as _compatible_units
from .debt_measure import currencies as _currencies
from .debt_measure import has_known_amount_unit as _has_known_amount_unit
from .debt_measure import mixed_units as _mixed_units
from .debt_measure import scenario as _scenario
from .debt_measure import unit_scale as _unit_scale
from .debt_scope import reporting_scope as _reporting_scope
from .debt_scope import scope_matches as _scope_matches
from .debt_scope import (
    unproven_mixed_composition_reason as _unproven_mixed_composition_reason,
)
from .debt_text import evidence as _evidence

_METHODOLOGY = {
    "ras": "Долг (РСБУ: ФСБУ 4/2023, ФСБУ 25/2018)",
    "ifrs": "Долг (МСФО: IFRS 16)",
    "gaap": "Долг (US GAAP: ASC 842)",
}


_BORROWING_SPLIT = frozenset({"borrowings_lt", "borrowings_st"})


def _one_period(
    period: dict,
    periods: list[dict],
    facts: list[dict],
    bindings: list[dict],
    standard: str,
    flag: bool,
    *,
    historical_lease: bool = False,
) -> dict:
    form = _form_seen(bindings)
    missing: list[str] = []
    inferred: list[str] = []
    anomaly = False
    components: list[dict] = []
    total = Decimal(0)
    conflict = False

    (
        borrowings,
        borrow_missing,
        borrow_inferred,
        borrow_conflict,
        borrow_anomaly,
        borrow_parts,
    ) = _borrowings(period, periods, facts, bindings)
    missing.extend(borrow_missing)
    inferred.extend(borrow_inferred)
    anomaly = anomaly or borrow_anomaly
    conflict = conflict or borrow_conflict
    components.extend(borrow_parts)
    if borrowings is not None:
        total += borrowings

    lease, lease_missing, lease_anomaly, lease_part = _lease(
        period,
        periods,
        facts,
        bindings,
        standard,
        flag,
        historical=historical_lease,
    )
    missing.extend(lease_missing)
    anomaly = anomaly or lease_anomaly
    if lease_part.get("conflict"):
        conflict = True
    if lease is not None:
        total += lease
    if lease_part.get("parts"):
        components.extend(lease_part["parts"])
    elif lease_part:
        components.append(
            {
                key: value
                for key, value in lease_part.items()
                if key not in {"conflict", "missing_subaccounts"}
            }
        )

    engaged = (
        form or any(item.get("value") is not None for item in components) or inferred
    )
    if lease_part.get("missing_subaccounts"):
        return _row(
            period,
            None,
            "not_computed",
            "missing_subaccount",
            missing,
            standard,
            flag,
            components,
            inferred,
            anomaly,
            lease_part,
        )
    if _mixed_units(components):
        return _row(
            period,
            None,
            "not_computed",
            "unit_unknown",
            missing,
            standard,
            flag,
            components,
            inferred,
            anomaly,
            lease_part,
        )
    if conflict:
        return _row(
            period,
            None,
            "not_computed",
            "source_conflict",
            missing,
            standard,
            flag,
            components,
            inferred,
            anomaly,
            lease_part,
        )
    if missing and engaged:
        return _row(
            period,
            None,
            "not_computed",
            "missing_component",
            missing,
            standard,
            flag,
            components,
            inferred,
            anomaly,
            lease_part,
        )
    if missing:
        return _row(
            period,
            None,
            "missing_input",
            "no_binding",
            missing,
            standard,
            flag,
            components,
            inferred,
            anomaly,
            lease_part,
        )
    return _row(
        period,
        total,
        "computed",
        None,
        missing,
        standard,
        flag,
        components,
        inferred,
        anomaly,
        lease_part,
    )


def _row(
    period,
    value,
    status,
    reason,
    missing,
    standard,
    flag,
    components,
    inferred,
    anomaly,
    lease_part,
) -> dict:
    item = {
        "metric": "total_debt",
        "period_id": period.get("period_id"),
        "axis_id": period.get("axis_id"),
        "value": value,
        "status": status,
        "reason": reason,
        "missing_inputs": missing,
        "inputs": ["borrowings_lt", "borrowings_st", "lease_liability"],
        "methodology": _METHODOLOGY[standard],
        "standard": standard,
        "components": components,
        "inferred_zero": inferred,
        "sign_anomaly": anomaly,
        "lease_source": lease_part.get("source"),
        "lease_measurement": lease_part.get("measurement"),
    }
    if standard == "gaap":
        item["include_operating_lease_liability"] = flag
    if status != "computed":
        item["message"] = _message(status, reason, missing)
    return item


def _message(status: str, reason: str | None, missing: list[str]) -> str:
    if reason == "source_conflict":
        return "На одну дату квартал и год дают разные числа. Долг не выпущен."
    if reason == "ambiguous_composition":
        return (
            "На одну дату есть несколько равноценных составов долга. Долг не рассчитан."
        )
    if reason == "unit_unknown":
        return "Компоненты долга указаны в несопоставимых единицах."
    if reason == "missing_subaccount":
        return (
            "Нет субсчетов гипотезы 1С: "
            + ", ".join(missing)
            + ". Отсутствие в книге не считается нулём."
        )
    if missing:
        return "Не хватает компонента: " + ", ".join(missing)
    return status


def _planned_period(
    period,
    periods,
    facts,
    planned,
    pool,
    active,
    standard,
    flag,
    currencies,
    *,
    complete_counts=None,
):
    """Общий итог заимствований проверяется только в ветке его использования."""

    by_row, ends, pools = pool
    if "borrowings_total" in pools or any(
        declared_concept(row) == "borrowings_total" for row in planned
    ):
        split_pool = (
            by_row,
            ends,
            {
                concept: rows
                for concept, rows in pools.items()
                if concept != "borrowings_total"
            },
        )
        split_rows = [
            row for row in planned if declared_concept(row) != "borrowings_total"
        ]
        split = _evaluate_compositions(
            period,
            periods,
            facts,
            split_rows,
            split_pool,
            active,
            standard,
            flag,
            currencies,
            complete_counts=complete_counts,
        )
        if split["reason"] not in {
            "missing_component",
            "no_binding",
        } or not _BORROWING_SPLIT.issubset(split["missing_inputs"]):
            return split
    return _evaluate_compositions(
        period,
        periods,
        facts,
        planned,
        pool,
        active,
        standard,
        flag,
        currencies,
        complete_counts=complete_counts,
    )


def _compatible_lanes(
    period,
    periods,
    facts,
    planned,
    pool,
    active,
    standard,
    flag,
    currencies,
    lanes,
    *,
    complete_counts=None,
):
    """Один сценарий и одна основа периода на весь состав.

    Неполный состав — ``missing_component``. Несколько полных несовместимых
    составов — ``ambiguous_composition``. Такой отказ закрывает число и у другой
    группы. Конфликт строк без единого полного состава его не закрывает.
    """

    def refused(reason):
        return _row(
            period, None, "not_computed", reason, [], standard, flag, [], [], False, {}
        )

    def remember(count):
        if complete_counts is not None:
            complete_counts.append(count)

    results = []
    computed = []
    blocking = False
    for scenario, basis in lanes:
        lane_plan = [
            row
            for row in planned
            if declared_concept(row) not in active
            or (_scenario(row), _basis(row)) == (scenario, basis)
        ]
        counts: list[int] = []
        result = _evaluate_compositions(
            period,
            periods,
            facts,
            lane_plan,
            pool,
            active,
            standard,
            flag,
            currencies,
            lane=(scenario, basis),
            complete_counts=counts,
        )
        results.append(result)
        if result["status"] == "computed" and result not in computed:
            computed.append(result)
        blocking = blocking or any(count >= 2 for count in counts)
    if blocking or len(computed) > 1:
        remember(max(len(computed), 2))
        return refused("ambiguous_composition")
    if len(computed) == 1:
        return computed[0]
    if any(item["reason"] == "ambiguous_composition" for item in results):
        return refused("ambiguous_composition")
    if any(item["reason"] == "unit_unknown" for item in results):
        return refused("unit_unknown")
    if results and all(item["reason"] == "no_binding" for item in results):
        return results[0]
    return refused("missing_component")


def _composition_lanes(planned, active) -> list:
    lanes = []
    for row in planned:
        if declared_concept(row) not in active:
            continue
        item = (_scenario(row), _basis(row))
        if item not in lanes:
            lanes.append(item)
    return lanes


def _composition_anchor(planned, active, period, by_row, ends, currencies):
    anchor = []
    invalid = set()
    for row in planned:
        if declared_concept(row) not in active:
            continue
        amount = _dated_amount(row, period, by_row, ends)
        if amount is _UNIT_CONFLICT:
            return "unit_unknown"
        if not _compatible_units([row], currencies):
            if amount is not None and row.get("source") in HUMAN_SOURCES:
                return "unit_unknown"
            if amount is not None:
                invalid.add(row.get("row_key"))
        elif amount is not None and amount is not _CONFLICT:
            anchor.append(row)
    return anchor, invalid


def _composition_candidates(
    planned,
    pools,
    taken,
    invalid,
    period,
    by_row,
    ends,
    currencies,
    scenario,
    basis,
):
    candidates = {}
    require_lease_maturities = False
    for concept in sorted(pools):
        current = [row for row in planned if declared_concept(row) == concept]
        if any(row.get("source") in HUMAN_SOURCES for row in current):
            continue
        measured = [
            (row, amount)
            for row in current
            if row.get("row_key") not in invalid
            and (amount := _dated_amount(row, period, by_row, ends)) is not None
        ]
        lease = concept == "lease_liability"
        replacing_dash = (
            lease
            and measured
            and all(
                _dated_amount(row, period, by_row, ends, lease_dash=False) is None
                for row, _ in measured
            )
        )
        is_auto_maturity = (
            lease
            and measured
            and all(
                _historical_lease_kind(row) in _LEASE_MATURITIES for row, _ in measured
            )
        )
        is_auto_subaccount = (
            lease
            and measured
            and all(
                _historical_lease_kind(row) in _REQUIRED_SUBACCOUNTS
                for row, _ in measured
            )
        )
        if measured and not (is_auto_maturity or is_auto_subaccount or replacing_dash):
            if lease and _conflicting_planned_lease_total(
                measured, pools[concept], period, by_row, ends, currencies
            ):
                return "ambiguous_composition"
            continue
        if is_auto_maturity:
            require_lease_maturities = True
        present = [] if replacing_dash else list(measured)
        for row in pools[concept]:
            if (
                row.get("row_key") in taken
                or _scenario(row) != scenario
                or _basis(row) != basis
            ):
                continue
            if replacing_dash and not all(
                _may_replace_lease_dash(old, row, currencies) for old, _ in measured
            ):
                continue
            amount = _dated_amount(
                row, period, by_row, ends, lease_dash=not replacing_dash
            )
            if amount is not None:
                present.append((row, amount))
        if present:
            candidates[concept] = present
    return candidates, require_lease_maturities


def _composition_scopes(anchor, candidates):
    scope_values = []
    mixed_perimeters = False
    # Конфликт закреплённых охватов ещё не значит, что собраны два полных состава.
    conflicted = False
    for index in range(2):
        pinned = {
            scope[index] for row in anchor if (scope := _reporting_scope(row))[index]
        }
        available = {
            scope[index]
            for present in candidates.values()
            for row, _ in present
            if (scope := _reporting_scope(row))[index]
        }
        if index == 0:
            mixed_perimeters = len(pinned | available) > 1
        if len(pinned) > 1:
            conflicted = True
            scope_values.append(sorted(pinned))
            continue
        scope_values.append(sorted(pinned or available or {""}))
    return scope_values, mixed_perimeters, conflicted


def _dated_composition(
    selected_plan,
    anchor,
    candidates,
    scope,
    currencies,
    require_lease_maturities,
    mixed_perimeters,
    conflicted,
    period,
    by_row,
    ends,
    active,
):
    plan_rows, anchor_rows = selected_plan, anchor
    if conflicted:
        plan_rows = [row for row in selected_plan if _scope_matches(row, scope)]
        anchor_rows = [row for row in anchor if _scope_matches(row, scope)]
    dated = _bindings_for_date(
        plan_rows,
        candidates,
        anchor_rows,
        scope,
        currencies,
        require_lease_maturities=require_lease_maturities,
        mixed_perimeters=mixed_perimeters,
    )
    if isinstance(dated, str):
        return dated
    selected, historical_lease = dated
    # Книжная привязка без значения на эту дату не доказывает конфликт состава.
    measured = [
        row
        for row in selected
        if declared_concept(row) in active
        and _dated_amount(row, period, by_row, ends) is not None
    ]
    if reason := _unproven_mixed_composition_reason(measured, active):
        return reason
    return selected, historical_lease


def _evaluate_compositions(
    period,
    periods,
    facts,
    planned,
    pool,
    active,
    standard,
    flag,
    currencies,
    *,
    lane=None,
    complete_counts=None,
):
    """На дату добирается один полный состав, не смесь разных отчётностей.

    Сценарий и основа периода общие для основных и добранных строк. Неполный
    состав — ``missing_component``. Несколько полных несовместимых составов —
    ``ambiguous_composition``.
    """

    if lane is None:
        lanes = _composition_lanes(planned, active)
        if len(lanes) > 1:
            return _compatible_lanes(
                period,
                periods,
                facts,
                planned,
                pool,
                active,
                standard,
                flag,
                currencies,
                lanes,
                complete_counts=complete_counts,
            )
        lane = lanes[0] if lanes else ("base", "period")
    scenario, basis = lane

    def refused(reason):
        return _row(
            period, None, "not_computed", reason, [], standard, flag, [], [], False, {}
        )

    by_row, ends, pools = pool
    taken = {row.get("row_key") for row in planned}
    anchored = _composition_anchor(planned, active, period, by_row, ends, currencies)
    if isinstance(anchored, str):
        return refused(anchored)
    anchor, invalid = anchored
    if not _compatible_units(anchor, currencies):
        return refused("unit_unknown")

    gathered = _composition_candidates(
        planned,
        pools,
        taken,
        invalid,
        period,
        by_row,
        ends,
        currencies,
        scenario,
        basis,
    )
    if isinstance(gathered, str):
        return refused(gathered)
    candidates, require_lease_maturities = gathered

    scope_values, mixed_perimeters, conflicted = _composition_scopes(anchor, candidates)

    selected_plan = [row for row in planned if row.get("row_key") not in invalid]
    invalid_concepts = {
        declared_concept(row) for row in planned if row.get("row_key") in invalid
    }
    results = []
    computed = []
    for scope in product(*scope_values):
        dated = _dated_composition(
            selected_plan,
            anchor,
            candidates,
            scope,
            currencies,
            require_lease_maturities,
            mixed_perimeters,
            conflicted,
            period,
            by_row,
            ends,
            active,
        )
        if isinstance(dated, str):
            results.append(refused(dated))
            continue
        selected, historical_lease = dated
        result = _one_period(
            period,
            periods,
            facts,
            selected,
            standard,
            flag,
            historical_lease=historical_lease,
        )
        if invalid_concepts.intersection(result["missing_inputs"]):
            result = refused("unit_unknown")
        results.append(result)
        if result["status"] == "computed" and result not in computed:
            computed.append(result)

    def remember(count):
        if complete_counts is not None:
            complete_counts.append(count)

    if len(computed) == 1:
        return computed[0]
    if (
        conflicted
        or len(computed) > 1
        or (len(results) > 1 and any(item != results[0] for item in results[1:]))
    ):
        remember(len(computed))
        return refused("ambiguous_composition")
    return results[0]


def _same_lease_disclosure(left: dict, right: dict, currencies) -> bool:
    """Сверяем источники только при сопоставимом охвате, валюте и масштабе."""

    return (
        _reporting_scope(left) == _reporting_scope(right)
        and _currencies([left]) == _currencies([right])
        and _compatible_units([left, right], currencies)
        and _has_explicit_lease_scale(left) == _has_explicit_lease_scale(right)
    )


def _has_explicit_lease_scale(row: dict) -> bool:
    return _unit_scale(row) is not None


def _may_replace_lease_dash(left: dict, right: dict, currencies) -> bool:
    if not _same_lease_disclosure(left, right, currencies):
        return False
    left_sheet = (left.get("debt_row_metadata") or left).get("sheet")
    right_sheet = (right.get("debt_row_metadata") or right).get("sheet")
    if left_sheet and left_sheet == right_sheet:
        return True
    return (
        bool(left_sheet and right_sheet)
        and any(_reporting_scope(left))
        and all(
            any(
                source.get("currency")
                for source in (row, row.get("debt_row_metadata") or {}, _evidence(row))
            )
            for row in (left, right)
        )
        and _has_explicit_lease_scale(left)
        and _has_explicit_lease_scale(right)
    )


def _conflicting_planned_lease_total(
    measured, pool, period, by_row, ends, currencies
) -> bool:
    """Полные сопоставимые раскрытия проверяют итог плана."""

    for primary, amount in measured:
        if amount is _CONFLICT or _historical_lease_kind(primary) != "total":
            continue
        alternatives = []
        for row in pool:
            if (
                _historical_lease_kind(row)
                not in (*_LEASE_MATURITIES, *_REQUIRED_SUBACCOUNTS)
                or _scenario(row) != _scenario(primary)
                or _basis(row) != _basis(primary)
                or not _same_lease_disclosure(primary, row, currencies)
            ):
                continue
            value = _dated_amount(row, period, by_row, ends, lease_dash=False)
            if value is not None and value is not _UNIT_CONFLICT:
                alternatives.append((row, value))
        if (
            _historical_lease_rows([(primary, amount), *alternatives], currencies)
            is None
        ):
            return True
    return False


def _bindings_for_date(
    planned,
    candidates,
    original_anchor,
    scope,
    currencies,
    *,
    require_lease_maturities=False,
    mixed_perimeters=False,
):
    """Основная строка с числом и явное закрепление имеют приоритет."""

    chosen = list(planned)
    taken = {row.get("row_key") for row in chosen}
    anchor = list(original_anchor)
    unit_blocked = False
    historical_lease = False
    if mixed_perimeters and any(
        declared_concept(row) in _BORROWING_SPLIT | {"borrowings_total"}
        and not _reporting_scope(row)[0]
        and row.get("source") not in HUMAN_SOURCES
        for row in original_anchor
    ):
        return "ambiguous_composition"
    for concept, present in candidates.items():
        complete_lease = concept == "lease_liability" and require_lease_maturities
        scoped = [
            (row, amount)
            for row, amount in present
            if (concept == "lease_liability" or row.get("row_key") not in taken)
            and _scope_matches(row, scope)
        ]
        if mixed_perimeters:
            proven = [
                (row, amount) for row, amount in scoped if _reporting_scope(row)[0]
            ]
            if scoped and not proven:
                return "ambiguous_composition"
            scoped = proven
        if not scoped:
            continue
        if any(amount is _UNIT_CONFLICT for _, amount in scoped):
            return "unit_unknown"
        fitting = [
            (row, amount)
            for row, amount in scoped
            if _compatible_units([*anchor, row], currencies)
        ]
        if not fitting:
            unit_blocked = True
            continue
        if concept == "lease_liability":
            extra = _historical_lease_rows(
                fitting, currencies, require_maturities=complete_lease
            )
            if extra is None:
                return "ambiguous_composition"
            # Пустой общий итог не должен заслонять заполненную разбивку.
            chosen = [row for row in chosen if declared_concept(row) != concept]
            historical_lease = True
        else:
            extra = _equal_disclosures(fitting)
            if extra is None:
                return "ambiguous_composition"
        extra = sorted(extra, key=lambda row: str(row.get("row_key") or ""))
        if not _compatible_units([*anchor, *extra], currencies):
            return "unit_unknown"
        chosen.extend(extra)
        taken.update(row.get("row_key") for row in extra)
        anchor.extend(
            row for row, amount in fitting if row in extra and amount is not _CONFLICT
        )
    if unit_blocked:
        return "unit_unknown"
    return chosen, historical_lease


def _equal_disclosures(present):
    if len({amount for _, amount in present}) > 1:
        return None
    return [row for row, _ in present]


def _historical_lease_rows(present, currencies, *, require_maturities=False):
    """Сверить полные раскрытия и взять один состав аренды."""
    grouped = defaultdict(list)
    for row, amount in present:
        grouped[_historical_lease_kind(row)].append((row, amount))

    # Prefer a complete, scale-evidenced disclosure over a fallback with an
    # unknown denomination. Zero totals do not require a multiplier.
    measured = {
        key: [
            (row, amount)
            for row, amount in options
            if _has_known_amount_unit(row) or amount == 0
        ]
        for key, options in grouped.items()
    }
    disclosure_keys = (
        (_LEASE_MATURITIES,)
        if require_maturities
        else (
            ("total",),
            _LEASE_MATURITIES,
            _REQUIRED_SUBACCOUNTS,
        )
    )
    if any(all(measured.get(key) for key in keys) for keys in disclosure_keys):
        grouped = defaultdict(
            list, {key: rows for key, rows in measured.items() if rows}
        )

    complete: list[tuple[str, ...]] = [
        keys
        for keys in (("total",), _LEASE_MATURITIES, _REQUIRED_SUBACCOUNTS)
        if all(key in grouped for key in keys)
    ]
    if require_maturities and _LEASE_MATURITIES not in complete:
        return None
    selected: tuple[str, ...]
    if complete:
        selected = _LEASE_MATURITIES if require_maturities else complete[0]
    elif any(key in grouped for key in _REQUIRED_SUBACCOUNTS):
        # Preserve the missing-subaccount diagnostic when there is no alternative.
        selected = tuple(key for key in _REQUIRED_SUBACCOUNTS if key in grouped)
    else:
        return None

    chosen = [row for key in selected for row, _ in grouped[key]]
    amounts = set()
    for keys in complete or [selected]:
        disclosure = [(row, amount) for key in keys for row, amount in grouped[key]]
        if keys != selected and not _compatible_units(
            [*chosen, *(row for row, _ in disclosure)], currencies
        ):
            continue
        values = [{amount for _, amount in grouped[key]} for key in keys]
        if any(len(items) != 1 or _CONFLICT in items for items in values):
            return None
        pieces = tuple(next(iter(items)) for items in values)
        amounts.add(
            _lease_subaccount_net(pieces)
            if keys == _REQUIRED_SUBACCOUNTS
            else sum(pieces)
        )
    return chosen if len(amounts) == 1 else None


BORROWING_SPLIT = _BORROWING_SPLIT


METHODOLOGY = _METHODOLOGY


bindings_for_date = _bindings_for_date


compatible_lanes = _compatible_lanes


conflicting_planned_lease_total = _conflicting_planned_lease_total


equal_disclosures = _equal_disclosures


evaluate_compositions = _evaluate_compositions


has_explicit_lease_scale = _has_explicit_lease_scale


historical_lease_rows = _historical_lease_rows


may_replace_lease_dash = _may_replace_lease_dash


message = _message


one_period = _one_period


planned_period = _planned_period


row = _row


same_lease_disclosure = _same_lease_disclosure

__all__ = [
    "BORROWING_SPLIT",
    "METHODOLOGY",
    "bindings_for_date",
    "compatible_lanes",
    "conflicting_planned_lease_total",
    "equal_disclosures",
    "evaluate_compositions",
    "has_explicit_lease_scale",
    "historical_lease_rows",
    "may_replace_lease_dash",
    "message",
    "one_period",
    "planned_period",
    "row",
    "same_lease_disclosure",
]
