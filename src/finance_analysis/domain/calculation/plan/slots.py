"""Слоты решённого плана и типы, которые слот собирает.

Лист относительно ``metrics``: калькулятор читает слот, контракт исполнения
собирает его один раз. Обратного ребра на ``metrics`` нет.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace

from finance_analysis.domain.calculation.plan.formula_choice import interest_slot
from finance_analysis.domain.calculation.plan.resolved_plan import ResolvedMetricPlan


class ExecutionContractError(Exception):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class NormalizedExpression:
    numerator_plus: tuple[str, ...] = ()
    numerator_minus: tuple[str, ...] = ()
    denominator_plus: tuple[str, ...] = ()
    denominator_minus: tuple[str, ...] = ()
    one_of: tuple[str, ...] = ()
    window: str | None = None
    base: str | None = None
    rate: str | None = None
    rates: tuple[str, ...] = ()
    aggregate: str | None = None
    terminal: str | None = None
    compare_with: str | None = None
    add_back: tuple[str, str] | None = None


@dataclass(frozen=True)
class EffectiveMetricDefinition:
    metric_id: str
    formula_id: str
    definition_version: str | None
    variant: str | None
    variant_source: str
    definition_source: str
    definition_ref: Mapping[str, str | None] | None
    definition_hash: str
    normalized_expression: NormalizedExpression
    applicability: str
    executor_key: str
    executor_id: str
    executor_version: str
    # Плюс-термы с expected_sign outflow. Модуль платежа берётся отсюда.
    # В хеш не входит: знак живёт на понятии, не в теле формулы.
    # https://www.w3.org/TR/skos-reference/#concepts
    payment_terms: frozenset[str] = field(default_factory=frozenset)
    # SMV на момент сборки. В definition_hash не входит: смена понятия не меняет формулу.
    semantic_model_version: str | None = None


@dataclass(frozen=True)
class ResolvedFormulaSlot:
    slot_id: str
    original_terms: tuple[str, ...]
    resolved_terms: tuple[str, ...]
    resolution_reason: str
    # (concept, binding_key, row_key). binding_key устойчив, row_key — текущая строка.
    # Чтение идёт из этого слота, план заново не выбирает строку.
    # https://www.w3.org/TR/prov-dm/#term-Plan
    term_rows: tuple[tuple[str, str | None, str | None], ...] = ()
    warning_code: str | None = None
    # Параметры предупреждения, уже собранные со плана. None — текста на слоте нет.
    # Связанный путь plan.warnings заново не читает.
    # https://www.w3.org/TR/prov-dm/#term-Plan
    warning_params: tuple[tuple[str, str], ...] | None = None


def slots_for(
    definition: EffectiveMetricDefinition,
    plan: ResolvedMetricPlan,
) -> tuple[ResolvedFormulaSlot, ...]:
    found: list[ResolvedFormulaSlot] = []
    expression = definition.normalized_expression
    one_of_rows = [item for item in plan.inputs if item.role == "one_of"]
    if len(one_of_rows) > 1:
        raise ExecutionContractError("ambiguous_one_of")
    if expression.one_of and one_of_rows:
        chosen = one_of_rows[0]
        if chosen.concept not in expression.one_of:
            raise ExecutionContractError("undeclared_alternative")
        if not _is_confirmed(chosen):
            raise ExecutionContractError("inconsistent_fallback")
        found.append(
            ResolvedFormulaSlot(
                "numerator",
                expression.one_of,
                (chosen.concept,),
                "one_of",
                (_term_row(chosen),),
            )
        )
    denominator = set(expression.denominator_plus) | set(expression.denominator_minus)
    confirmed = _confirmed_names(plan)
    seen: set[str] = set()
    for item in plan.fallbacks:
        allowed = interest_slot(definition.metric_id, definition.variant)
        if (
            item.replaced in seen
            or item.slot != allowed
            or item.replaced not in denominator
        ):
            raise ExecutionContractError("inconsistent_fallback")
        if item.chosen not in confirmed:
            raise ExecutionContractError("inconsistent_fallback")
        seen.add(item.replaced)
        if item.replaced == "debt_service":
            if "principal" not in confirmed or _unconfirmed(plan, "principal"):
                raise ExecutionContractError("inconsistent_fallback")
            found.append(
                ResolvedFormulaSlot(
                    "debt_service",
                    ("debt_service",),
                    (item.chosen, "principal"),
                    "fallback",
                    _rows_of(plan, (item.chosen, "principal")),
                    item.warning_code,
                    _ready_params(plan, item.warning_code),
                )
            )
        elif item.replaced == "interest":
            found.append(
                ResolvedFormulaSlot(
                    "interest",
                    ("interest",),
                    (item.chosen,),
                    "fallback",
                    _rows_of(plan, (item.chosen,)),
                    item.warning_code,
                    _ready_params(plan, item.warning_code),
                )
            )
        else:
            raise ExecutionContractError("inconsistent_fallback")
    covered = {concept for slot in found for concept, _key, _row in slot.term_rows}
    named = _expression_names(expression)
    for resolved in plan.inputs:
        if (
            not _is_confirmed(resolved)
            or resolved.concept in covered
            or resolved.concept not in named
        ):
            continue
        found.append(
            ResolvedFormulaSlot(
                f"input:{resolved.concept}",
                (resolved.concept,),
                (resolved.concept,),
                "confirmed",
                (_term_row(resolved),),
            )
        )
    _place_ready_warnings(found, plan)
    return tuple(found)


def _ready_params(plan, code: str | None):
    """Параметры предупреждения с тем же кодом. Нет записи — на слоте текста нет."""

    if not code:
        return None
    found = next((item for item in plan.warnings if item.code == code), None)
    return None if found is None else found.params


# Код предупреждения называет слот. Свободный числитель не выбирается.
# https://www.w3.org/TR/prov-dm/#term-Plan
_WARNING_HOME = {
    "icr_numerator": frozenset({"numerator"}),
    "interest_basis_fallback": frozenset({"interest", "debt_service"}),
}


def _place_ready_warnings(slots: list, plan) -> None:
    """Предупреждение без своего запаса ложится на слот, который называет код.

    Предупреждение не всегда про числитель, поэтому свободный числитель его не принимает.
    Два кода остаются на двух слотах. Калькулятор потом читает слот, а не plan.warnings.
    https://www.w3.org/TR/prov-dm/#term-Plan
    """

    taken = {slot.warning_code for slot in slots if slot.warning_code}
    for item in plan.warnings:
        if item.code in taken:
            continue
        homes = _WARNING_HOME.get(item.code)
        if not homes:
            continue
        hits = [
            index
            for index, slot in enumerate(slots)
            if slot.slot_id in homes and slot.warning_code is None
        ]
        if len(hits) != 1:
            continue
        slots[hits[0]] = replace(
            slots[hits[0]], warning_code=item.code, warning_params=item.params
        )
        taken.add(item.code)


def _term_row(item) -> tuple[str, str | None, str | None]:
    return (item.concept, item.binding_key, item.row_key)


def _rows_of(
    plan: ResolvedMetricPlan, concepts: tuple[str, ...]
) -> tuple[tuple[str, str | None, str | None], ...]:
    rows = []
    for concept in concepts:
        item = next(
            (
                row
                for row in plan.inputs
                if row.concept == concept and _is_confirmed(row)
            ),
            None,
        )
        if item is not None:
            rows.append(_term_row(item))
    return tuple(rows)


def _expression_names(expression: NormalizedExpression) -> set[str]:
    return (
        set(expression.numerator_plus)
        | set(expression.numerator_minus)
        | set(expression.denominator_plus)
        | set(expression.denominator_minus)
        | set(expression.one_of)
    )


def _is_confirmed(item: object) -> bool:
    return bool(getattr(item, "confirmed", False)) and not bool(
        getattr(item, "ambiguous", False)
    )


def _confirmed_names(plan: ResolvedMetricPlan) -> set[str]:
    return {item.concept for item in plan.inputs if _is_confirmed(item)}


def _unconfirmed(plan: ResolvedMetricPlan, concept: str) -> bool:
    return any(
        item.concept == concept and not _is_confirmed(item) for item in plan.inputs
    )
