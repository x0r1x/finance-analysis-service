"""Долг на дату: заемные средства плюс обязательство по аренде.

Частное не считается. Знак потока на запас не вешается. Разбор 76.07 — гипотеза.
"""

from __future__ import annotations

from collections import defaultdict

from finance_analysis.domain.calculation.plan.metric_contract import (
    ConceptDependency,
    ConceptGroup,
    DynamicInputs,
    implements,
)
from finance_analysis.domain.mapping import declared_concept

from .debt_amounts import dated_amount as _dated_amount
from .debt_compose import one_period as _one_period
from .debt_compose import planned_period as _planned_period
from .debt_compose import row as _row
from .debt_dates import dated_pool as _dated_pool
from .debt_dates import input_markers as _input_markers
from .debt_dates import note_source_markers as _note_source_markers
from .debt_dates import on_date as _on_date
from .debt_disclosure import disclosure_measurements as _disclosure_measurements
from .debt_measure import UNIT_CONFLICT as _UNIT_CONFLICT
from .debt_measure import compatible_units as _compatible_units
from .debt_text import BOUND as _BOUND
from .debt_text import DATED_CONCEPTS as _DATED_CONCEPTS
from .debt_text import LEASE_CONCEPTS as _LEASE_CONCEPTS

_STANDARDS = frozenset({"ras", "ifrs", "gaap"})


def debt_standard_error(value) -> str | None:
    if isinstance(value, str) and value in _STANDARDS:
        return None
    return "debt_standard: ras, ifrs или gaap"


def debt_standard(profile: dict | None) -> str:
    """Пустой профиль считает РСБУ. Язык подписи стандарт не выбирает."""

    raw = (profile or {}).get("debt_standard")
    if raw in (None, ""):
        return "ras"
    if isinstance(raw, str) and raw in _STANDARDS:
        return raw
    return "invalid"


def operating_lease_flag_error(value) -> str | None:
    if isinstance(value, bool):
        return None
    return "include_operating_lease_liability: true или false"


def include_operating_lease(profile: dict | None) -> bool | None:
    """По умолчанию операционная аренда входит в долг US GAAP. Ветки РСБУ и МСФО флаг не читают."""

    if profile is None or "include_operating_lease_liability" not in profile:
        return True
    raw = profile.get("include_operating_lease_liability")
    if isinstance(raw, bool):
        return raw
    return None


_TOTAL_DEBT_DYNAMIC = DynamicInputs(
    groups=(
        ConceptGroup("заемные", ("borrowings_lt", "borrowings_st", "borrowings_total")),
        ConceptGroup("итоги разделов", ("section_lt_total", "section_st_total")),
        ConceptGroup("аренда", ("lease_liability",)),
    ),
    dependencies=(
        ConceptDependency("standard", "gaap", ("finance_lease_liability",)),
        ConceptDependency(
            "profile",
            "include_operating_lease_liability",
            ("operating_lease_liability",),
        ),
    ),
)


@implements(
    "total_debt",
    "total_debt",
    mode="dynamic",
    reason="набор зависит от debt_standard и флага аренды",
    dynamic_inputs=_TOTAL_DEBT_DYNAMIC,
    implementation_version="total_debt@3",
)
def total_debt_result(
    *,
    facts: list[dict],
    bindings: list[dict],
    periods: list[dict],
    profile: dict | None = None,
    marker_class: str | None = None,
    plan=None,
) -> dict:
    standard = debt_standard(profile)
    flag = include_operating_lease(profile)
    selected = bindings
    owned: frozenset[str] = frozenset()
    if plan is not None:
        from finance_analysis.domain.calculation.plan.resolved_plan import (
            bindings_for_plan,
        )

        # План хранит основные привязки книги. На дату, где у них нет значения,
        # состав добирается из других строк того же понятия.
        selected = list(bindings_for_plan(bindings, plan))
        owned = _owned_concepts(plan)
    active = _DATED_CONCEPTS - _LEASE_CONCEPTS
    if standard == "gaap":
        active |= {"finance_lease_liability"}
        if flag:
            active |= {"operating_lease_liability"}
    else:
        active |= {"lease_liability"}
    ends = {(item.get("axis_id"), item.get("period_id")): item for item in periods}
    facts = _disclosure_measurements(facts, bindings, ends)
    facts = _note_source_markers(facts, ends)
    disclosures = [fact for fact in facts if fact.get("disclosure_currency")]
    pool = _dated_pool(facts, bindings, ends, owned & active)
    if standard == "invalid" or flag is None:
        return _blocked(
            "debt_standard: ras, ifrs или gaap; include_operating_lease_liability: true или false"
        )
    rows = []
    for period in periods:
        marker = period.get("marker_class")
        if marker_class and marker and marker != marker_class:
            continue
        rows.append(
            _debt_on_period(
                period,
                periods,
                facts,
                bindings,
                selected,
                pool,
                active,
                standard,
                flag,
                disclosures,
                ends,
                plan,
            )
        )
    if not rows:
        return {
            "metric": "total_debt",
            "rows": [],
            "needs_input": [],
            "warnings": [],
            "status": "missing_input",
        }
    if any(row["status"] == "computed" for row in rows):
        status = "succeeded"
    elif any(row["status"] == "not_computed" for row in rows):
        status = "not_computed"
    else:
        status = "missing_input"
    result = {
        "metric": "total_debt",
        "rows": rows,
        "needs_input": [],
        "warnings": [],
        "status": status,
    }
    if status != "succeeded":
        result["message"] = rows[0].get("message")
    return result


def _debt_on_period(
    period,
    periods,
    facts,
    bindings,
    selected,
    pool,
    active,
    standard,
    flag,
    disclosures,
    ends,
    plan,
):
    """Один состав на дату. Разные явные фазы входов не сшиваются, даже без маркера оси."""

    markers = _input_markers(period, facts, bindings, ends, active)
    if not markers:
        return _debt_for_period(
            period,
            periods,
            facts,
            selected,
            pool,
            active,
            standard,
            flag,
            disclosures,
            ends,
            plan,
        )
    results = []
    computed = []
    blocking = False
    for marker in sorted(markers):
        stamped = {**period, "marker_class": marker}
        counts: list[object] = []
        result = _debt_for_period(
            stamped,
            periods,
            facts,
            selected,
            pool,
            active,
            standard,
            flag,
            disclosures,
            ends,
            plan,
            complete_counts=counts,
        )
        results.append(result)
        if result["status"] == "computed" and result not in computed:
            computed.append(result)
        blocking = blocking or any(count >= 2 for count in counts)
    return _chosen_lane(period, results, computed, standard, flag, blocking=blocking)


def _debt_for_period(
    period,
    periods,
    facts,
    selected,
    pool,
    active,
    standard,
    flag,
    disclosures,
    ends,
    plan,
    *,
    complete_counts=None,
):
    currencies: dict[str, set[str]] = defaultdict(set)
    for fact in disclosures:
        if _on_date(fact, period, ends):
            currencies[fact["row_key"]].add(fact["disclosure_currency"])
    if plan is None:
        by_row, _ends, _pools = pool
        present = [
            (row, amount)
            for row in selected
            if declared_concept(row) in active
            and row.get("status") in _BOUND
            and (amount := _dated_amount(row, period, by_row, ends)) is not None
        ]
        if any(
            amount is _UNIT_CONFLICT for _, amount in present
        ) or not _compatible_units([row for row, _ in present], currencies):
            return _row(
                period,
                None,
                "not_computed",
                "unit_unknown",
                [],
                standard,
                flag,
                [],
                [],
                False,
                {},
            )
        return _one_period(period, periods, facts, selected, standard, flag)
    return _planned_period(
        period,
        periods,
        facts,
        selected,
        pool,
        active,
        standard,
        flag,
        currencies,
        complete_counts=complete_counts,
    )


def _chosen_lane(period, results, computed, standard, flag, *, blocking=False):
    """Один полный состав остаётся. Несколько полных — отказ, неполный набор — тоже.

    Фаза с несколькими полными составами закрывает число и на оси без маркера.
    Конфликт строк, в котором ни один состав не собран, полный состав другой фазы не скрывает.
    """

    if blocking or len(computed) > 1:
        reason = "ambiguous_composition"
    elif len(computed) == 1:
        return computed[0]
    elif any(item["reason"] == "ambiguous_composition" for item in results):
        reason = "ambiguous_composition"
    elif any(item["reason"] == "unit_unknown" for item in results):
        reason = "unit_unknown"
    elif results and all(item["reason"] == "no_binding" for item in results):
        return results[0]
    else:
        reason = "missing_component"
    return _row(
        period, None, "not_computed", reason, [], standard, flag, [], [], False, {}
    )


def _blocked(message: str) -> dict:
    return {
        "metric": "total_debt",
        "rows": [],
        "needs_input": [],
        "warnings": [],
        "status": "not_computed",
        "message": message,
    }


def _owned_concepts(plan) -> frozenset[str]:
    controls = tuple(
        item
        for item in (getattr(plan, "execution_control", ()) or ())
        if getattr(item, "binding_key", None) or getattr(item, "row_key", None)
    )
    items = (
        *tuple(getattr(plan, "inputs", ()) or ()),
        *tuple(getattr(plan, "diagnostic", ()) or ()),
        *tuple(getattr(plan, "rejected", ()) or ()),
        *controls,
    )
    return frozenset(item.concept for item in items)


__all__ = [
    "ConceptDependency",
    "ConceptGroup",
    "DynamicInputs",
    "_disclosure_measurements",
    "annotations",
    "debt_standard",
    "debt_standard_error",
    "declared_concept",
    "defaultdict",
    "implements",
    "include_operating_lease",
    "operating_lease_flag_error",
    "total_debt_result",
]
