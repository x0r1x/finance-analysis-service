"""Подготовка входов составного коэффициента: определение, план, ряды и окно."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from finance_analysis.domain.calculation.coverage.engine.cover_metrics import (
    missing as _missing,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import (
    MIXED_BASIS,
    SCALE_UNCONFIRMED,
    methodology_block,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import sums as _sums
from finance_analysis.domain.calculation.plan.metric_contract import UndeclaredInput
from finance_analysis.domain.mapping import (
    aligned_keys,
    unconfirmed_scale,
)
from finance_analysis.domain.mapping import assume_sheet_units as _assume_sheet_units
from finance_analysis.domain.mapping import axes_of as _axes_of
from finance_analysis.domain.mapping import flow_basis as _flow_basis
from finance_analysis.domain.mapping import primaries as _primaries
from finance_analysis.domain.mapping import scale_policy as _scale_policy
from finance_analysis.domain.model_types import Composed
from finance_analysis.domain.periods import basis_of

from .calculation.margin import period_margin as _period_margin
from .calculation.windows import borrowed_openings as _borrowed_openings
from .calculation.windows import earlier_inventory as _earlier_inventory
from .calculation.windows import opening_rows as _opening_rows
from .calculation.windows import turnover_selected_facts as _turnover_selected_facts
from .calculation.windows import usable_openings as _usable_openings
from .composed_guard import composed_stop as _composed_stop
from .composed_guard import definition_formula as _definition_formula
from .composed_guard import unplanned as _unplanned
from .composed_messages import AVERAGE_STOCK as _AVERAGE_STOCK_METRICS
from .composed_messages import EBITDA_STOCK
from .composed_messages import MARGIN_NUMERATOR as _MARGIN_NUMERATOR
from .composed_messages import stock_message as _stock_message
from .fold import all_last as _all_last
from .fold import refused as _refused
from .fold import rolls as _rolls
from .fold import term_fold as _term_fold


def prepare_composed(
    metric: str,
    formula: Composed,
    *,
    facts: list[dict],
    bindings: list[dict],
    periods: list[dict],
    sign_convention: str = "outflow_negative",
    marker_class: str | None = None,
    absent: frozenset[str] = frozenset(),
    profile: dict | None = None,
    aggregations: Mapping[str, str] | None = None,
    plan: Any | None = None,
    definition: Any | None = None,
    outflows: frozenset[str] | None = None,
    slots: tuple | None = None,
    book=None,
) -> dict:

    resolved = _definition_formula(definition)
    if isinstance(resolved, str):
        return {"stop": _composed_stop(metric, resolved)}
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
    if definition is not None and plan is not None and (
        plan.metric_id != definition.metric_id
        or plan.variant != definition.variant
        or plan.variant_source != definition.variant_source
        or plan.definition_hash != definition.definition_hash
    ):
        return {"stop": _composed_stop(metric, "definition_mismatch")}
    if definition is not None and plan is not None and (
        (plan.semantic_model_version or "") != (definition.semantic_model_version or "")
    ):
        # Та же сверка, что у execute_bound. Прямой вызов не обходит её.
        # https://www.w3.org/TR/skos-reference/#concepts
        return {"stop": _composed_stop(metric, "semantic_mismatch")}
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
    if plan is not None and plan.status in {"needs_input", "missing_input"}:
        needs = [item.as_dict() for item in plan.needs_input]
        return {"stop":
            {
                "metric": metric,
                "rows": [],
                "needs_input": needs,
                "missing_inputs": [item.subject for item in plan.needs_input],
                "warnings": [item.as_dict() for item in plan.warnings],
                "status": plan.status,
            }
        }
    confirmed: frozenset[str] | None = None
    primaries: dict | None = None
    if plan is not None:
        if slots is not None:
            from finance_analysis.domain.calculation.coverage.engine.metrics import (
                rows_from_slots as _rows_from_slots,
            )

            # Строку называет слот. plan.inputs на этом пути не читается.
            # https://www.w3.org/TR/prov-dm/#term-Plan
            primaries = _rows_from_slots(slots, bindings)
            confirmed = frozenset(primaries)
        else:
            from finance_analysis.domain.calculation.plan.resolved_plan import (
                bound_rows,
            )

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
    unbound: frozenset[str] = frozenset()
    if plan is None and "off_balance_obligations" in formula.numerator.plus:
        bound = _primaries(bindings, absent)
        others = [name for name in formula.numerator.plus if name != "off_balance_obligations"]
        if "off_balance_obligations" not in bound and any(name in bound for name in others):
            unbound = frozenset({"off_balance_obligations"})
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
    numerator_name = _MARGIN_NUMERATOR.get(metric)
    if (
        numerator_name
        and formula.numerator.plus == (numerator_name,)
        and not formula.numerator.minus
        and formula.denominator.plus == ("revenue",)
        and not formula.denominator.minus
        and formula.window == "period"
        and all(_term_fold(name, aggregations, "sum") == "sum" for name in inputs)
    ):
        return {"stop": _period_margin(
            metric, numerator_name, facts, bindings, periods, absent, marker_class, slots,
            book, formula, aggregations, sign_convention,
        )}
    cogs_turnover = (
        formula.window == "LTM"
        and metric in _AVERAGE_STOCK_METRICS
        and formula.numerator.plus == ("cogs",)
        and not formula.numerator.minus
        and not formula.denominator.minus
        and len(formula.denominator.plus) == 1
    )
    # Масштаб потока проверяется по ряду, который реально войдёт в окно.
    # У оборачиваемости масштаб смотрит окно и обе границы остатка, не весь ряд.
    scale_rows = [primaries[name] for name in inputs if not cogs_turnover]
    if unconfirmed_scale(facts, scale_rows):
        return {"stop": _refused(metric, periods, "scale_unconfirmed", SCALE_UNCONFIRMED, inputs)}
    flow = {_flow_basis(primaries[name]) for name in inputs}
    reconciled = formula.window == "LTM" or (formula.window == "period" and _rolls(primaries, formula))
    if len(flow) > 1 and not reconciled:
        return {"stop": _refused(metric, periods, "basis_mismatch", MIXED_BASIS, inputs)}
    warnings: list[dict] = []
    if slots is not None:
        from finance_analysis.domain.calculation.coverage.engine.metrics import (
            warnings_from_slots as _warnings_from_slots,
        )

        # Текст уже на слоте. plan.warnings на этом пути не читается.
        # https://www.w3.org/TR/prov-dm/#term-Plan
        warnings.extend(_warnings_from_slots(slots))
    primary_rows = [primaries[name] for name in inputs]
    if cogs_turnover:
        sheet = _scale_policy(facts, primary_rows) == "sheet"
    else:
        sheet = _assume_sheet_units(facts, primary_rows, warnings)
    aligned = aligned_keys(periods)
    series = {
        name: _sums(
            facts,
            primaries[name],
            aligned,
            periods,
            sheet=sheet,
            book=book,
            concept=name,
        )
        for name in dict.fromkeys(needed)
    }
    basis = {name: basis_of(primaries[name])[0] for name in series}
    roll = formula.window == "period" and _rolls(primaries, formula)
    window_name = "LTM" if roll else formula.window
    num_names = (*formula.numerator.plus, *formula.numerator.minus)
    den_names = (*formula.denominator.plus, *formula.denominator.minus)
    num_default = "last" if aggregations is None and metric in EBITDA_STOCK else "sum"
    # Поток со способом `ltm` уже покрывает двенадцать месяцев: полное окно не требуется.
    folds = {name: _term_fold(name, aggregations, num_default) for name in num_names}
    folds.update({name: _term_fold(name, aggregations, "sum") for name in den_names})
    summed = [name for name, fold in folds.items() if fold == "sum"]
    flow_ltm = bool(summed) and all(basis.get(name) == "ltm" for name in summed)
    span_name = "period" if flow_ltm else window_name
    numerator_stock = _all_last(num_names, aggregations, num_default)
    turnover = formula.window == "LTM" and metric in _AVERAGE_STOCK_METRICS
    absent_message = _stock_message(num_names)
    home_name = formula.denominator.plus[0] if formula.denominator.plus else formula.denominator.minus[0]
    shared = frozenset(formula.numerator.plus) & frozenset(formula.denominator.plus)
    payment_terms = formula.payment_terms
    rows = []
    scale_assumed = False
    home_axes = _axes_of(facts, primaries[home_name])
    earlier = None
    borrowed_stock: dict[tuple, Decimal] = {}
    borrowed_rows: dict = {}
    borrowed_calendar: list[dict] = []
    opening_rows = None
    single_average = (
        turnover
        and not formula.numerator.minus
        and not formula.denominator.minus
        and len(num_names) == 1
        and den_names == (home_name,)
    )
    if single_average:
        flow_name = num_names[0]
        opening_rows = _opening_rows(
            metric, bindings, primaries, absent, plan, home_name, flow_name,
        )
        earlier = _earlier_inventory(
            facts, periods, opening_rows, primaries, home_axes, sheet, home_name, flow_name,
        )
        prepared, ambiguous = _usable_openings(
            facts, opening_rows, primaries[flow_name], periods, aligned, sheet, book, home_name,
        )
        borrowed_stock, borrowed_rows, borrowed_slots = _borrowed_openings(
            series.get(home_name) or {}, prepared, ambiguous,
        )
        borrowed_calendar = [
            item for item in periods if (item["axis_id"], item["period_id"]) in borrowed_slots
        ]
    selected_facts = _turnover_selected_facts(facts, aligned, sheet) if borrowed_rows else {}
    return {
        "ready": {
            "metric": metric,
            "formula": formula,
            "facts": facts,
            "bindings": bindings,
            "periods": periods,
            "sign_convention": sign_convention,
            "marker_class": marker_class,
            "absent": absent,
            "aggregations": aggregations,
            "plan": plan,
            "slots": slots,
            "book": book,
            "primaries": primaries,
            "inputs": inputs,
            "warnings": warnings,
            "series": series,
            "basis": basis,
            "roll": roll,
            "window_name": window_name,
            "num_names": num_names,
            "den_names": den_names,
            "num_default": num_default,
            "flow_ltm": flow_ltm,
            "span_name": span_name,
            "numerator_stock": numerator_stock,
            "turnover": turnover,
            "absent_message": absent_message,
            "home_name": home_name,
            "shared": shared,
            "payment_terms": payment_terms,
            "aligned": aligned,
            "sheet": sheet,
            "home_axes": home_axes,
            "earlier": earlier,
            "borrowed_stock": borrowed_stock,
            "borrowed_rows": borrowed_rows,
            "borrowed_calendar": borrowed_calendar,
            "single_average": single_average,
            "opening_rows": opening_rows,
            "selected_facts": selected_facts,
            "unbound": unbound,
            "rows": rows,
            "scale_assumed": scale_assumed,
        }
    }


__all__ = ["prepare_composed"]
