"""Допуск составного коэффициента: определение, план, масштаб и базис."""

from __future__ import annotations

from typing import Any

from finance_analysis.domain.calculation.coverage.engine.cover_metrics import (
    missing as _missing,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import (
    MIXED_BASIS,
    SCALE_UNCONFIRMED,
    methodology_block,
)
from finance_analysis.domain.calculation.plan.metric_contract import UndeclaredInput
from finance_analysis.domain.mapping import flow_basis as _flow_basis
from finance_analysis.domain.mapping import primaries as _primaries
from finance_analysis.domain.mapping import unconfirmed_scale
from finance_analysis.domain.model_types import Composed

from .calculation.margin import period_margin as _period_margin
from .composed_guard import composed_stop as _composed_stop
from .composed_guard import definition_formula as _definition_formula
from .composed_guard import unplanned as _unplanned
from .composed_messages import AVERAGE_STOCK as _AVERAGE_STOCK_METRICS
from .composed_messages import MARGIN_NUMERATOR as _MARGIN_NUMERATOR
from .fold import refused as _refused
from .fold import rolls as _rolls
from .fold import term_fold as _term_fold


def _admit_formula(metric, formula, definition, outflows):
    resolved = _definition_formula(definition)
    if isinstance(resolved, str):
        return None, {"stop": _composed_stop(metric, resolved)}
    if resolved is not None:
        formula = resolved
    if definition is not None:
        # Знак уже на определении. Имя метрики и набор оттоков вызова его не заменяют.
        # https://www.w3.org/TR/skos-reference/#concepts
        formula = Composed(
            formula.numerator,
            formula.denominator,
            formula.window,
            definition.payment_terms,
        )
    elif outflows is not None:
        plus_names = (*formula.numerator.plus, *formula.denominator.plus)
        formula = Composed(
            formula.numerator,
            formula.denominator,
            formula.window,
            frozenset(name for name in plus_names if name in outflows),
        )
    return formula, None


def _admit_plan_mismatch(metric, definition, plan):
    if definition is None or plan is None:
        return None
    if (
        plan.metric_id != definition.metric_id
        or plan.variant != definition.variant
        or plan.variant_source != definition.variant_source
        or plan.definition_hash != definition.definition_hash
    ):
        return {"stop": _composed_stop(metric, "definition_mismatch")}
    if (plan.semantic_model_version or "") != (definition.semantic_model_version or ""):
        # Та же сверка, что у execute_bound. Прямой вызов не обходит её.
        # https://www.w3.org/TR/skos-reference/#concepts
        return {"stop": _composed_stop(metric, "semantic_mismatch")}
    return None


def _admit_plan_stop(metric, plan):
    if plan is None or plan.status not in {"needs_input", "missing_input"}:
        return None
    needs = [item.as_dict() for item in plan.needs_input]
    return {
        "stop": {
            "metric": metric,
            "rows": [],
            "needs_input": needs,
            "missing_inputs": [item.subject for item in plan.needs_input],
            "warnings": [item.as_dict() for item in plan.warnings],
            "status": plan.status,
        }
    }


def _admit_plan_rows(formula, plan, slots, bindings, definition):
    if slots is not None:
        from finance_analysis.domain.calculation.coverage.engine.metrics import (
            rows_from_slots as _rows_from_slots,
        )

        # Строку называет слот. plan.inputs на этом пути не читается.
        # https://www.w3.org/TR/prov-dm/#term-Plan
        primaries = _rows_from_slots(slots, bindings)
        return primaries, frozenset(primaries)
    from finance_analysis.domain.calculation.plan.resolved_plan import bound_rows

    primaries = bound_rows(plan, bindings)
    confirmed = frozenset(item.concept for item in plan.inputs)
    if definition is not None:
        declared = (
            set(formula.numerator.plus)
            | set(formula.numerator.minus)
            | set(formula.denominator.plus)
            | set(formula.denominator.minus)
        )
        for item in plan.inputs:
            if item.confirmed and not item.ambiguous and item.concept not in declared:
                raise UndeclaredInput(item.concept)
    return primaries, confirmed


def _admit_unbound(formula, bindings, absent, plan):
    if plan is not None or "off_balance_obligations" not in formula.numerator.plus:
        return frozenset()
    bound = _primaries(bindings, absent)
    others = [
        name for name in formula.numerator.plus if name != "off_balance_obligations"
    ]
    if "off_balance_obligations" not in bound and any(name in bound for name in others):
        return frozenset({"off_balance_obligations"})
    return frozenset()


def _admit_margin_stop(
    metric,
    formula,
    facts,
    bindings,
    periods,
    absent,
    marker_class,
    slots,
    book,
    aggregations,
    sign_convention,
    inputs,
):
    numerator_name = _MARGIN_NUMERATOR.get(metric)
    if not (
        numerator_name
        and formula.numerator.plus == (numerator_name,)
        and not formula.numerator.minus
        and formula.denominator.plus == ("revenue",)
        and not formula.denominator.minus
        and formula.window == "period"
        and all(_term_fold(name, aggregations, "sum") == "sum" for name in inputs)
    ):
        return None
    return {
        "stop": _period_margin(
            metric,
            numerator_name,
            facts,
            bindings,
            periods,
            absent,
            marker_class,
            slots,
            book,
            formula,
            aggregations,
            sign_convention,
        )
    }


def _admit_cogs_turnover(metric, formula) -> bool:
    return (
        formula.window == "LTM"
        and metric in _AVERAGE_STOCK_METRICS
        and formula.numerator.plus == ("cogs",)
        and not formula.numerator.minus
        and not formula.denominator.minus
        and len(formula.denominator.plus) == 1
    )


def admit_composed(
    metric: str,
    formula: Composed,
    *,
    facts: list[dict],
    bindings: list[dict],
    periods: list[dict],
    sign_convention: str,
    marker_class: str | None,
    absent: frozenset[str],
    profile: dict | None,
    aggregations,
    plan: Any | None,
    definition: Any | None,
    outflows: frozenset[str] | None,
    slots: tuple | None,
    book,
) -> dict:
    """Отказ или подтверждённые строки. Ряды и окно считаются после допуска."""

    formula, stopped = _admit_formula(metric, formula, definition, outflows)
    if stopped:
        return stopped
    if stopped := _admit_plan_mismatch(metric, definition, plan):
        return stopped
    blocked = methodology_block(
        profile,
        bindings,
        metric=metric,
        names=(
            *formula.numerator.plus,
            *formula.numerator.minus,
            *formula.denominator.plus,
            *formula.denominator.minus,
        ),
    )
    if blocked:
        return {"stop": blocked}
    if stopped := _admit_plan_stop(metric, plan):
        return stopped
    confirmed: frozenset[str] | None = None
    primaries: dict | None = None
    if plan is not None:
        primaries, confirmed = _admit_plan_rows(
            formula, plan, slots, bindings, definition
        )
    unbound = _admit_unbound(formula, bindings, absent, plan)
    needed = (
        *formula.numerator.plus,
        *formula.numerator.minus,
        *formula.denominator.plus,
        *formula.denominator.minus,
    )
    needed = tuple(name for name in needed if name not in unbound)
    if plan is not None:
        outside = [name for name in needed if name not in (confirmed or frozenset())]
        if outside:
            return {"stop": _unplanned(metric, outside)}
        lost = [name for name in needed if name not in (primaries or {})]
        if lost:
            return {"stop": _unplanned(metric, lost)}
    else:
        missing = _missing(metric, bindings, needed, absent)
        if missing:
            return {"stop": missing}
        primaries = _primaries(bindings, absent)
    assert primaries is not None
    inputs = list(dict.fromkeys(needed))
    if stopped := _admit_margin_stop(
        metric,
        formula,
        facts,
        bindings,
        periods,
        absent,
        marker_class,
        slots,
        book,
        aggregations,
        sign_convention,
        inputs,
    ):
        return stopped
    cogs_turnover = _admit_cogs_turnover(metric, formula)
    # Масштаб потока проверяется по ряду, который реально войдёт в окно.
    # У оборачиваемости масштаб смотрит окно и обе границы остатка, не весь ряд.
    scale_rows = [primaries[name] for name in inputs if not cogs_turnover]
    if unconfirmed_scale(facts, scale_rows):
        return {
            "stop": _refused(
                metric, periods, "scale_unconfirmed", SCALE_UNCONFIRMED, inputs
            )
        }
    flow = {_flow_basis(primaries[name]) for name in inputs}
    reconciled = formula.window == "LTM" or (
        formula.window == "period" and _rolls(primaries, formula)
    )
    if len(flow) > 1 and not reconciled:
        return {
            "stop": _refused(metric, periods, "basis_mismatch", MIXED_BASIS, inputs)
        }
    return {
        "formula": formula,
        "primaries": primaries,
        "inputs": inputs,
        "needed": needed,
        "unbound": unbound,
        "cogs_turnover": cogs_turnover,
    }


__all__ = ["admit_composed"]
