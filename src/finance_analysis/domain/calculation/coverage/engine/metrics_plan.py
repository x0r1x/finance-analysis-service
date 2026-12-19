"""metrics plan."""

from __future__ import annotations

from typing import Any

from finance_analysis.domain.calculation.plan.slots import (
    ExecutionContractError,
    slots_for,
)

# Запасной знаменатель DSCR читает interest, interest_paid и principal, хотя каталог называет только cfads и debt_service.
DSCR_INPUTS = ("cfads", "debt_service", "interest", "interest_paid", "principal")

# EBITDA выше EBIT. Порядок объявления one_of этот выбор не меняет.
_NUMERATOR_RANK = ("ebitda", "ebit")

ICR_INPUTS = ("ebitda", "ebit", "interest", "interest_paid")

ICR_EBIT_INPUTS = ("ebit", "interest", "interest_paid")

_COVERAGE_INPUTS = {"dscr": DSCR_INPUTS, "icr": ICR_INPUTS, "icr_ebit": ICR_EBIT_INPUTS}


def _rows_from_slots(slots, bindings) -> dict:
    """Строка, которую слот уже назвал. План и скан основных строк не выбирают её снова.

    Нет ключей, нет строки или два разных ключа одного понятия — отказ контракта.
    Слот — единственный источник чтения: https://www.w3.org/TR/prov-dm/#term-Plan
    """

    from types import SimpleNamespace

    from finance_analysis.domain.calculation.plan.resolved_plan import recover_row

    found: dict[str, dict] = {}
    keys: dict[str, tuple] = {}
    for slot in slots:
        if not slot.term_rows:
            raise ExecutionContractError("bound_slot_without_keys")
        for concept, binding_key, row_key in slot.term_rows:
            if not binding_key and not row_key:
                raise ExecutionContractError("bound_slot_without_keys")
            pair = (binding_key, row_key)
            previous = keys.get(concept)
            if previous is not None and previous != pair:
                raise ExecutionContractError("bound_row_conflict")
            source = recover_row(
                bindings, SimpleNamespace(binding_key=binding_key, row_key=row_key)
            )
            if source is None:
                raise ExecutionContractError("bound_row_not_found")
            copy = dict(source)
            copy["effective_concept"] = concept
            keys[concept] = pair
            found[concept] = copy
    return found


rows_from_slots = _rows_from_slots


def _warnings_from_slots(slots) -> list[dict]:
    """Текст предупреждения уже на слоте. План заново не читается.

    https://www.w3.org/TR/prov-dm/#term-Plan
    """

    found = []
    for slot in slots:
        if slot.warning_code and slot.warning_params is not None:
            found.append(
                {"code": slot.warning_code, "params": dict(slot.warning_params)}
            )
    return found


warnings_from_slots = _warnings_from_slots


def _plan_roles(
    metric: str, plan: Any
) -> tuple[tuple[str, str] | None, tuple[str, ...], str, str]:
    pf = next(
        (item for item in plan.fallbacks if item.replaced == "debt_service"), None
    )
    if metric == "dscr":
        if pf is not None:
            return (
                (pf.chosen, "principal"),
                ("cfads", pf.chosen, "principal"),
                pf.chosen,
                "cfads",
            )
        return None, ("cfads", "debt_service"), "debt_service", "cfads"
    one = [item.concept for item in plan.inputs if item.role == "one_of"]
    numerator = one[0] if one else ("ebit" if metric == "icr_ebit" else "ebitda")
    denominator = next(
        (item.concept for item in plan.inputs if item.concept != numerator), "interest"
    )
    return None, (denominator,), denominator, numerator


def _coverage_from_plan(metric: str, plan: Any, bindings: list[dict]) -> dict | None:
    if plan.status == "resolved":
        return None
    del bindings
    warnings = [item.as_dict() for item in plan.warnings]
    needs = [item.as_dict() for item in plan.needs_input]
    return {
        "metric": metric,
        "rows": [],
        "needs_input": needs,
        "missing_inputs": [item.subject for item in plan.needs_input],
        "warnings": warnings,
        "status": "needs_input" if plan.status == "needs_input" else "missing_input",
    }


def _not_computed(metric: str, reason: str) -> dict:
    return {
        "metric": metric,
        "rows": [],
        "needs_input": [],
        "missing_inputs": [],
        "warnings": [],
        "status": "not_computed",
        "reason": reason,
        "message": reason,
    }


def _declared_terms(definition, slots) -> set[str]:
    expr = definition.normalized_expression
    names = (
        set(expr.numerator_plus)
        | set(expr.numerator_minus)
        | set(expr.denominator_plus)
        | set(expr.denominator_minus)
        | set(expr.one_of)
    )
    if expr.rate:
        names.add(expr.rate)
    names.update(expr.rates)
    if expr.terminal:
        names.add(expr.terminal)
    if expr.compare_with:
        names.add(expr.compare_with)
    if expr.add_back:
        names.update(expr.add_back)
    for slot in slots:
        names.update(slot.original_terms)
        names.update(slot.resolved_terms)
    return names


def coverage_expression_supported(expression) -> bool:
    """Исполнитель покрытия считает одно слагаемое на сторону и не считает вычитание.

    Состав профиля может быть шире. Такое выражение не становится определением,
    которое заведомо кончится ``not_computed``.
    """

    return bool(
        len(expression.numerator_plus) == 1
        and not expression.numerator_minus
        and len(expression.denominator_plus) == 1
        and not expression.denominator_minus
        and not expression.one_of
        and not expression.rate
        and not expression.rates
        and not expression.aggregate
        and not expression.terminal
        and not expression.compare_with
        and not expression.add_back
        and not expression.base
    )


def _guard_declared(definition, plan, slots) -> None:
    """Подтверждённый вход вне выражения и слотов. Один проход, на предпроверке."""

    from finance_analysis.domain.calculation.plan.metric_contract import UndeclaredInput

    declared = _declared_terms(definition, slots)
    for item in plan.inputs:
        if item.confirmed and not item.ambiguous and item.concept not in declared:
            raise UndeclaredInput(item.concept)


guard_declared = _guard_declared


def _ratio_denominator(expr, by_id, numerator):
    debt = by_id.get("debt_service")
    interest = by_id.get("interest")
    if debt is not None:
        if len(debt.resolved_terms) != 2:
            return "unsupported_formula"
        return (
            debt.resolved_terms[0],
            debt.resolved_terms,
            (numerator, *debt.resolved_terms),
        )
    if interest is not None:
        if len(interest.resolved_terms) != 1:
            return "unsupported_formula"
        denominator = interest.resolved_terms[0]
        return denominator, None, (numerator, denominator)
    if len(expr.denominator_plus) == 1:
        denominator = expr.denominator_plus[0]
        return denominator, None, (numerator, denominator)
    return "unsupported_formula"


def _unsupported_ratio(expr) -> bool:
    return bool(
        expr.numerator_minus
        or expr.denominator_minus
        or len(expr.denominator_plus) > 1
        or (expr.numerator_plus and expr.one_of)
        or expr.rate
        or expr.rates
        or expr.aggregate
        or expr.terminal
        or expr.compare_with
        or expr.add_back
        or expr.base
    )


def _roles_from_definition(definition, plan, slots=None):
    """Стороны частного. Переданный слот уже выбран: план и запас заново не читаются.

    https://www.w3.org/TR/prov-dm/#term-Plan
    """

    from finance_analysis.domain.calculation.plan.metric_contract import UndeclaredInput

    if definition is None:
        return "unsupported_formula"
    expr = definition.normalized_expression
    if _unsupported_ratio(expr):
        return "unsupported_formula"
    if slots is None:
        if (
            plan.metric_id != definition.metric_id
            or plan.variant != definition.variant
            or plan.variant_source != definition.variant_source
            or plan.definition_hash != definition.definition_hash
        ):
            return "definition_mismatch"
        try:
            slots = slots_for(definition, plan)
        except ExecutionContractError as exc:
            return exc.reason
        _guard_declared(definition, plan, slots)
    declared = _declared_terms(definition, slots)
    by_id = {slot.slot_id: slot for slot in slots}
    if expr.one_of:
        chosen = by_id.get("numerator")
        if chosen is None or len(chosen.resolved_terms) != 1:
            return "unsupported_formula"
        numerator = chosen.resolved_terms[0]
    elif len(expr.numerator_plus) == 1:
        numerator = expr.numerator_plus[0]
    else:
        return "unsupported_formula"
    resolved = _ratio_denominator(expr, by_id, numerator)
    if isinstance(resolved, str):
        return resolved
    denominator, fallback, needed = resolved
    for name in needed:
        if name not in declared:
            raise UndeclaredInput(name)
    return fallback, needed, denominator, numerator


COVERAGE_INPUTS = _COVERAGE_INPUTS

NUMERATOR_RANK = _NUMERATOR_RANK

coverage_from_plan = _coverage_from_plan

declared_terms = _declared_terms

guard_declared = _guard_declared

not_computed = _not_computed

plan_roles = _plan_roles

roles_from_definition = _roles_from_definition

rows_from_slots = _rows_from_slots

warnings_from_slots = _warnings_from_slots
