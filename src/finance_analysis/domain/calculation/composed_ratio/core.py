"""Составной коэффициент и след его расчёта."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from decimal import Decimal
from typing import Any

from finance_analysis.domain.calculation.coverage.engine.cover_metrics import add_months
from finance_analysis.domain.calculation.coverage.engine.cover_metrics import (
    missing as _missing,
)
from finance_analysis.domain.calculation.coverage.engine.cover_metrics import (
    ordered as _ordered,
)
from finance_analysis.domain.calculation.coverage.engine.cover_metrics import (
    ratio as _ratio,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import (
    MIXED_BASIS,
    PARTIAL_DENOMINATOR,
    SCALE_UNCONFIRMED,
    methodology_block,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import step as _step
from finance_analysis.domain.calculation.coverage.engine.metrics import sums as _sums
from finance_analysis.domain.calculation.evidence.calculation_evidence import (
    EvidenceBook,
    PeriodResult,
    definition_fields,
)
from finance_analysis.domain.calculation.plan.metric_contract import UndeclaredInput
from finance_analysis.domain.calculation.plan.semantic_input import (
    AVERAGE_STOCK_METRICS,
)
from finance_analysis.domain.mapping import (
    SCALE_ASSUMED,
    aligned_keys,
    unconfirmed_scale,
)
from finance_analysis.domain.mapping import assume_sheet_units as _assume_sheet_units
from finance_analysis.domain.mapping import axes_of as _axes_of
from finance_analysis.domain.mapping import component_cells as _component_cells
from finance_analysis.domain.mapping import flow_basis as _flow_basis
from finance_analysis.domain.mapping import primaries as _primaries
from finance_analysis.domain.mapping import scale_policy as _scale_policy
from finance_analysis.domain.model_types import Composed, Side
from finance_analysis.domain.periods import basis_of

from .calculation.escrow import escrow_coverage_book as _escrow_coverage_book
from .calculation.margin import period_margin as _period_margin
from .calculation.windows import binding_id as _binding_id
from .calculation.windows import borrowed_openings as _borrowed_openings
from .calculation.windows import earlier_inventory as _earlier_inventory
from .calculation.windows import first_forecast_start as _first_forecast_start
from .calculation.windows import flow_conflict as _flow_conflict
from .calculation.windows import opening_rows as _opening_rows
from .calculation.windows import rekey_flow as _rekey_flow
from .calculation.windows import select_cogs_window as _select_cogs_window
from .calculation.windows import select_stock_window as _select_stock_window
from .calculation.windows import turnover_currency_issue as _turnover_currency_issue
from .calculation.windows import turnover_selected_facts as _turnover_selected_facts
from .calculation.windows import usable_openings as _usable_openings
from .fold import STATEMENT_TRACE_METRICS
from .fold import all_last as _all_last
from .fold import assembly_refs as _assembly_refs
from .fold import fold_side as _fold_side
from .fold import line as _line
from .fold import missing_ytd_steps as _missing_ytd_steps
from .fold import operand_refs as _operand_refs
from .fold import record_period as _record_period
from .fold import refused as _refused
from .fold import rolls as _rolls
from .fold import series_present as _series_present
from .fold import span as _span
from .fold import stock_choice as _stock_choice
from .fold import term_fold as _term_fold

_WINDOWS = frozenset({"LTM", "period"})

WINDOWS = _WINDOWS

def _unplanned(metric: str, names: list[str]) -> dict:
    """Понятие формулы нет среди подтверждённых входов плана. Привязки не сканируются."""

    return {
        "metric": metric,
        "rows": [],
        "needs_input": [{"kind": "concept", "reason": "concept_unknown", "subject": names[0]}],
        "missing_inputs": names,
        "warnings": [],
        "status": "missing_input",
    }

def _definition_formula(definition) -> Composed | str | None:
    """Стороны определения. Форма вне плюс/минус/окно не считается прежней формулой."""

    if definition is None:
        return None
    expr = definition.normalized_expression
    if (
        expr.one_of
        or expr.rate
        or expr.rates
        or expr.aggregate
        or expr.terminal
        or expr.compare_with
        or expr.add_back
        or expr.base
    ):
        return "unsupported_formula"
    if not (expr.numerator_plus or expr.numerator_minus):
        return "unsupported_formula"
    if not (expr.denominator_plus or expr.denominator_minus):
        return "unsupported_formula"
    if expr.window not in _WINDOWS:
        return "unsupported_formula"
    return Composed(
        Side(expr.numerator_plus, expr.numerator_minus),
        Side(expr.denominator_plus, expr.denominator_minus),
        expr.window,
    )

definition_formula = _definition_formula

def _composed_stop(metric: str, reason: str) -> dict:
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

composed_stop = _composed_stop

def _mark_profile(result: dict, definition) -> dict:
    if definition is None or definition.definition_source != "profile":
        return result
    ref = definition.definition_ref
    return {
        **result,
        "definition_source": definition.definition_source,
        "definition_ref": None if ref is None else dict(ref),
    }

def _open_trace(metric: str, definition, collect, sign_convention: str, plan, marker_class: str | None):
    if collect is None or definition is None:
        return None
    return EvidenceBook(
        metric=str(metric),
        sign_convention=sign_convention,
        marker_class=marker_class,
        explicit_phases=False,
        plan_content_sha256=getattr(plan, "content_sha256", None) if plan is not None else None,
        semantic_model_version=(
            getattr(plan, "semantic_model_version", None)
            if plan is not None
            else getattr(definition, "semantic_model_version", None)
        ),
    )

def _trace_ready(book: EvidenceBook) -> bool:
    """Готов только период, у которого свои FactUse числителя и знаменателя и непустые ссылки шага.

    Один FactUse на весь расчёт и пустой input_refs этого не заменяют.
    """

    computed = [item for item in book.periods or [] if item.status == "computed"]
    if not computed:
        return False
    for item in computed:
        if item.numerator is None or item.denominator is None or not item.steps:
            return False
        axis = None if item.axis_id is None else str(item.axis_id)
        period_id = None if item.period_id is None else str(item.period_id)
        operands = {
            use.operand
            for use in book.fact_uses or []
            if use.result_axis_id == axis and use.result_period_id == period_id
        }
        if "numerator" not in operands or "denominator" not in operands:
            return False
        assemblies = [step for step in item.steps if step.operation in {"numerator_assembly", "denominator_assembly"}]
        if len(assemblies) != 2 or any(not step.input_refs for step in assemblies):
            return False
    return True

trace_ready = _trace_ready

def _fill_periods(book: EvidenceBook, rows: list[dict]) -> None:
    detailed = {(item.axis_id, item.period_id): item for item in book.periods or []}
    ordered = []
    for row in rows:
        key = (row.get("axis_id"), row.get("period_id"))
        found = detailed.get(key)
        if found is not None:
            ordered.append(found)
            continue
        window = row.get("window") or ()
        ordered.append(
            PeriodResult(
                axis_id=row.get("axis_id"),
                period_id=row.get("period_id"),
                status=str(row.get("status")),
                reason=row.get("reason"),
                value=row.get("value"),
                numerator=None,
                denominator=None,
                steps=(),
                window_periods=tuple(window),
            )
        )
    book.periods = ordered

def _remember_composed(
    result: dict, definition, collect, sign_convention: str, plan, book=None, marker_class: str | None = None
) -> dict:
    """Версии определения и исполнителя. Пустой успешный след не публикуется как готовый."""

    if collect is None or definition is None:
        return result
    if book is None:
        book = _open_trace(
            str(result.get("metric") or definition.metric_id),
            definition,
            collect,
            sign_convention,
            plan,
            marker_class,
        )
    assert book is not None
    _fill_periods(book, list(result.get("rows") or []))
    status = result.get("status")
    if (
        book.metric in STATEMENT_TRACE_METRICS
        and any(item.steps for item in book.periods)
        and not any(item.status == "computed" for item in book.periods)
    ):
        execution = "refused"
    elif status == "succeeded":
        execution = "succeeded"
    elif status in {"scale_unconfirmed", "basis_mismatch", "input_absent"}:
        execution = "refused"
    else:
        execution = "not_run"
    ready = execution == "succeeded" and _trace_ready(book)
    collect.append(
        book.freeze(
            execution,
            "",
            evidence_status="evidence_available" if ready else "evidence_unavailable",
            calculation_origin="calculated",
            **definition_fields(definition),
        )
    )
    return result

def _publish_composed(
    result: dict, definition, collect, sign_convention: str, plan, book=None, marker_class: str | None = None
) -> dict:
    return _remember_composed(
        _mark_profile(result, definition), definition, collect, sign_convention, plan, book, marker_class
    )

def composed_ratio(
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
    collect: list | None = None,
    outflows: frozenset[str] | None = None,
    slots: tuple | None = None,
) -> dict:
    book = _open_trace(metric, definition, collect, sign_convention, plan, marker_class)

    def finish(result: dict) -> dict:
        return _publish_composed(result, definition, collect, sign_convention, plan, book, marker_class)

    resolved = _definition_formula(definition)
    if isinstance(resolved, str):
        return finish(_composed_stop(metric, resolved))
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
        return finish(_composed_stop(metric, "definition_mismatch"))
    if definition is not None and plan is not None and (
        (plan.semantic_model_version or "") != (definition.semantic_model_version or "")
    ):
        # Та же сверка, что у execute_bound. Прямой вызов не обходит её.
        # https://www.w3.org/TR/skos-reference/#concepts
        return finish(_composed_stop(metric, "semantic_mismatch"))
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
        return finish(blocked)
    if plan is not None and plan.status in {"needs_input", "missing_input"}:
        needs = [item.as_dict() for item in plan.needs_input]
        return finish(
            {
                "metric": metric,
                "rows": [],
                "needs_input": needs,
                "missing_inputs": [item.subject for item in plan.needs_input],
                "warnings": [item.as_dict() for item in plan.warnings],
                "status": plan.status,
            }
        )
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
            return finish(_unplanned(metric, outside))
        lost = [name for name in needed if name not in (primaries or {})]
        if lost:
            return finish(_unplanned(metric, lost))
    else:
        missing = _missing(metric, bindings, needed, absent)
        if missing:
            return finish(missing)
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
        return finish(_period_margin(
            metric, numerator_name, facts, bindings, periods, absent, marker_class, slots,
            book, formula, aggregations, sign_convention,
        ))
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
        return finish(_refused(metric, periods, "scale_unconfirmed", SCALE_UNCONFIRMED, inputs))
    flow = {_flow_basis(primaries[name]) for name in inputs}
    reconciled = formula.window == "LTM" or (formula.window == "period" and _rolls(primaries, formula))
    if len(flow) > 1 and not reconciled:
        return finish(_refused(metric, periods, "basis_mismatch", MIXED_BASIS, inputs))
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
    num_default = "last" if aggregations is None and metric in _EBITDA_STOCK else "sum"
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
    for axis in sorted(home_axes | ({earlier[0]} if earlier else set())):
        ordered = _ordered(periods, axis)
        axis_series = series
        stock_binding_key = _binding_id(primaries[home_name]) if earlier is not None else None
        opening_owners: dict = {}
        opening_values = None
        before_primary = None
        first_forecast = _first_forecast_start(ordered) if borrowed_rows else None
        if earlier is not None and axis == earlier[0]:
            _, before_primary, stock, stock_facts = earlier
            axis_series = {
                **series,
                home_name: _sums(
                    stock_facts, stock, aligned, ordered, sheet=sheet, book=book, concept=home_name,
                ),
            }
            stock_binding_key = _binding_id(stock)
        elif borrowed_rows:
            opening_values = (borrowed_stock, borrowed_calendar)
            opening_owners = {key: _binding_id(row) for key, row in borrowed_rows.items()}
            stock_binding_key = _binding_id(primaries[home_name])
        axis_keys = [aligned.get((axis, item["period_id"]), (axis, item["period_id"])) for item in ordered]
        dated = numerator_stock and any(
            _stock_choice(item, periods, aligned, series.get(name) or {})[0] is not None
            for item in ordered
            for name in num_names
        )
        on_axis = any(key in (series.get(name) or {}) for name in num_names for key in axis_keys)
        debt_on_axis = not (numerator_stock and window_name == "LTM") or on_axis or dated
        for period in ordered:
            marker = period.get("marker_class")
            if before_primary is not None and (
                marker in {"plan", "estimate"} or not period.get("period_end") or period["period_end"] >= before_primary
            ):
                continue
            if unbound:
                rows.append(
                    _line(
                        metric,
                        period,
                        None,
                        "input_absent",
                        "input_absent",
                        list(dict.fromkeys((*inputs, *unbound))),
                        None,
                        message=_OFF_BALANCE_ABSENT,
                    )
                )
                continue
            if marker_class and marker and marker != marker_class:
                continue
            opening_end = None
            if turnover:
                end = period.get("period_end")
                if end is None:
                    rows.append(_line(metric, period, None, "not_computed", "stock_boundaries_absent", inputs, None))
                    continue
                opening_end = add_months(end + timedelta(days=1), -12) - timedelta(days=1)
            keys, window, problem = _span(span_name, ordered, period, aligned, axis)
            if problem and not debt_on_axis:
                rows.append(
                    _line(
                        metric, period, None, "input_absent", "input_absent", inputs, window, message=absent_message
                    )
                )
                continue
            held_problem = None
            held_message = None
            if problem:
                message = PARTIAL_DENOMINATOR if roll and problem == "partial_window" else None
                period_keys, period_window, period_problem = (None, None, problem)
                if single_average and num_names == ("cogs",):
                    period_keys, period_window, period_problem = _span("period", ordered, period, aligned, axis)
                if period_problem or not period_keys:
                    rows.append(_line(metric, period, None, "not_computed", problem, inputs, window, message=message))
                    continue
                keys, window = period_keys, period_window
                held_problem = problem
                held_message = message
            numerator_series = series
            numerator_alias = None
            numerator_binding = _binding_id(primaries["cogs"]) if num_names == ("cogs",) else None
            fold_basis = basis
            den_series = axis_series
            den_openings = opening_values
            den_owners = opening_owners
            den_rows = borrowed_rows
            den_periods = ordered if before_primary is not None else periods
            cited_stock = stock_binding_key
            if single_average and num_names == ("cogs",):
                span_periods = [item for item in ordered if item["period_id"] in set(window or [])]
                chosen, flow_problem = _select_cogs_window(
                    facts,
                    bindings,
                    periods,
                    aligned,
                    primaries,
                    keys,
                    span_periods,
                    stock_name=home_name,
                    book=book,
                    convention=sign_convention,
                    pay="cogs" in payment_terms,
                    opening_end=opening_end,
                    ordered=ordered,
                    period=period,
                    axis=axis,
                    window_name=window_name,
                )
                if flow_problem:
                    rows.append(
                        _line(
                            metric, period, None, "not_computed", flow_problem, inputs, window,
                            message=_FLOW_REASONS.get(flow_problem),
                        )
                    )
                    continue
                if chosen is not None:
                    rekeyed, numerator_alias, numerator_binding, chosen_row, keys, window, row_basis = chosen
                    fold_basis = {**basis, "cogs": row_basis}
                    numerator_series = {**series, "cogs": rekeyed}
                    if sheet:
                        stock_binding = primaries[home_name]
                        stock_facts = facts
                        if earlier is not None and axis == earlier[0]:
                            _ignored, _first, stock_binding, stock_facts = earlier
                        if book is not None and book.observations is not None:
                            owner = stock_binding.get("binding_key")
                            book.observations = [
                                obs for obs in book.observations
                                if obs.concept != home_name or (owner is not None and obs.binding_key != owner)
                            ]
                        rebuilt = _sums(
                            stock_facts, stock_binding, aligned, periods, sheet=False, book=book, concept=home_name,
                        )
                        den_series = {**axis_series, home_name: rebuilt}
                        if borrowed_rows:
                            prepared, ambiguous = _usable_openings(
                                facts, opening_rows, chosen_row, periods, aligned, False, None, home_name,
                            )
                            borrowed, owners, slots = _borrowed_openings(rebuilt, prepared, ambiguous)
                            den_openings = (
                                borrowed,
                                [
                                    item for item in periods
                                    if (item.get("axis_id"), item.get("period_id")) in slots
                                ],
                            )
                            den_owners = {key: _binding_id(owner) for key, owner in owners.items()}
                            den_rows = owners
                elif held_problem:
                    rows.append(
                        _line(metric, period, None, "not_computed", held_problem, inputs, window, message=held_message)
                    )
                    continue
                elif (
                    len(span_periods) == len(keys)
                    and _rekey_flow(
                        primaries["cogs"], facts, periods, aligned, span_periods, keys, False,
                    ) is not None
                ):
                    issue = _flow_conflict(
                        primaries["cogs"],
                        {key: key for key in keys},
                        facts,
                        primaries[home_name],
                        periods,
                        aligned,
                        keys,
                        opening_end,
                    )
                    if issue:
                        rows.append(
                            _line(
                                metric, period, None, "not_computed", issue, inputs, window,
                                message=_FLOW_REASONS.get(issue),
                            )
                        )
                        continue
                    if sheet:
                        scale_assumed = True
                elif all(key in (series.get("cogs") or {}) for key in keys):
                    rows.append(
                        _line(
                            metric, period, None, "not_computed", "window_dates", inputs, window,
                            message=_FLOW_REASONS["window_dates"],
                        )
                    )
                    continue
                stock_row = primaries[home_name]
                if earlier is not None and axis == earlier[0]:
                    _ignored_axis, _first, stock_row, _stock_facts = earlier
                picked, stock_problem = _select_stock_window(
                    facts,
                    periods,
                    aligned,
                    period,
                    opening_end,
                    den_series.get(home_name) or {},
                    opening_rows,
                    chosen[3] if chosen is not None else primaries["cogs"],
                    numerator_alias or {key: key for key in keys},
                    active_key=stock_row.get("row_key"),
                    primary_key=primaries[home_name].get("row_key"),
                    active_binding=_binding_id(stock_row),
                    allow_opening=(
                        first_forecast is not None
                        and opening_end == first_forecast - timedelta(days=1)
                        and marker not in {"actual", "estimate"}
                    ),
                    sheet=False if sheet and chosen is not None else sheet,
                    book=book,
                    concept=home_name,
                )
                if stock_problem:
                    rows.append(
                        _line(
                            metric, period, None, "not_computed", stock_problem, inputs, window,
                            message={
                                "incomparable_inputs": _STOCK_DISAGREE,
                                "ambiguous_stock": _AMBIGUOUS_STOCK,
                            }.get(stock_problem) or _FLOW_REASONS.get(stock_problem),
                        )
                    )
                    continue
                if picked is not None:
                    den_series = {**den_series, home_name: picked[0]}
                    if picked[1] is not None:
                        cited_stock = picked[1]
                    den_owners = {**den_owners, **picked[2]}
                    den_rows = {**den_rows, **picked[3]}
                    den_periods = periods
            num_terms = [] if book is not None else None
            den_terms = [] if book is not None else None
            numerator, num_fold, num_used = _fold_side(
                keys,
                numerator_series,
                formula.numerator,
                aggregations=aggregations,
                default=num_default,
                pay_plus=False,
                pay_names=shared,
                pay_terms=payment_terms,
                convention=sign_convention,
                basis=fold_basis,
                period=period,
                periods=periods,
                aligned=aligned,
                terms=num_terms,
            )
            denominator, den_fold, den_used = _fold_side(
                keys,
                den_series,
                formula.denominator,
                aggregations=aggregations,
                default="sum",
                pay_plus=False,
                pay_names=frozenset(),
                pay_terms=payment_terms,
                convention=sign_convention,
                basis=basis,
                period=period,
                periods=den_periods,
                aligned=aligned,
                opening_end=opening_end,
                opening_values=den_openings if (
                    first_forecast is not None and opening_end == first_forecast - timedelta(days=1)
                    and marker not in {"actual", "estimate"}
                ) else None,
                terms=den_terms,
            )
            fold_problem = num_fold or den_fold
            if fold_problem:
                text = _AMBIGUOUS_STOCK if fold_problem == "ambiguous_stock" else None
                rows.append(_line(metric, period, None, "not_computed", fold_problem, inputs, window, message=text))
                continue
            if numerator_stock and numerator is None and not _series_present(keys, series, num_names):
                rows.append(
                    _line(
                        metric,
                        period,
                        None,
                        "input_absent",
                        "input_absent",
                        inputs,
                        window,
                        message=absent_message,
                    )
                )
                continue
            if numerator is None or denominator is None:
                if book is not None and metric in STATEMENT_TRACE_METRICS:
                    steps = _missing_ytd_steps(book, keys, inputs, basis, aggregations)
                    if steps:
                        _record_period(book, period, "missing_input", "no_binding", None, None, None, steps, window)
                rows.append(_line(metric, period, None, "missing_input", "no_binding", inputs, window))
                continue
            if den_used and den_used[0][1] in den_owners:
                opening_key = den_used[0][1]
                picks = [
                    (den_rows[opening_key], opening_key),
                    *((primaries[concept], key) for concept, key in (*den_used[1:], *num_used)),
                ]
                if reason := _turnover_currency_issue(picks[0], picks[1:], selected_facts):
                    rows.append(_line(metric, period, None, "not_computed", reason, inputs, window))
                    continue
            steps: list = []
            num_refs = _assembly_refs(
                steps, book, period, aligned, num_used, "numerator",
                binding_key=numerator_binding, key_alias=numerator_alias,
            )
            _step(steps, "numerator_assembly", num_refs, numerator, terms=num_terms)
            numerator_step = steps[-1].step_id
            den_refs = _assembly_refs(
                steps, book, period, aligned, den_used, "denominator",
                binding_key=cited_stock, binding_by_key=den_owners,
            )
            _step(steps, "denominator_assembly", den_refs, denominator, terms=den_terms)
            if denominator == 0:
                status = "no_debt_service" if metric == "dscr" else "missing_input"
                _record_period(book, period, status, "zero_denominator", None, numerator, denominator, steps, window)
                rows.append(_line(metric, period, None, status, "zero_denominator", inputs, window))
                continue
            if denominator < 0 and metric in _POSITIVE_DENOMINATOR_METRICS:
                _record_period(book, period, "not_computed", "negative_denominator", None, numerator, denominator, steps, window)
                rows.append(_line(metric, period, None, "not_computed", "negative_denominator", inputs, window))
                continue
            value = _ratio(numerator, denominator)
            _step(steps, "ratio", (f"step:{numerator_step}", f"step:{steps[-1].step_id}"), value)
            _record_period(book, period, "computed", None, value, numerator, denominator, steps, window)
            line = _line(metric, period, value, "computed", None, inputs, window)
            if turnover and book is not None:
                line["components"] = {
                    operand: [
                        ref.removeprefix("cell:") for ref in _operand_refs(book, period, operand)
                        if ref.startswith("cell:")
                    ]
                    for operand in ("numerator", "denominator")
                }
            if metric == "net_debt_ebitda":
                used = [period] if flow_ltm else [item for item in ordered if item["period_id"] in set(window or [])]
                line["components"] = {
                    name: _component_cells(facts, primaries[name], _same_end(periods, period)) for name in num_names
                }
                line["components"].update(
                    {
                        name: _component_cells(facts, primaries[name], used or [period])
                        for name in den_names
                    }
                )
            rows.append(line)
    if scale_assumed:
        warnings.append({"code": "scale_assumed", "params": {"message": SCALE_ASSUMED}})
    if metric == "escrow_coverage":
        warnings.extend(_escrow_coverage_book(rows, facts, bindings, periods, absent, warnings))
    status = "succeeded"
    message = None
    stock_absent = numerator_stock and window_name == "LTM" and any(row["status"] == "input_absent" for row in rows)
    if stock_absent and not any(row["status"] == "computed" for row in rows):
        status = "input_absent"
        message = next((row.get("message") for row in rows if row.get("message")), absent_message)
    elif roll and rows and not any(row["status"] == "computed" for row in rows):
        if any(row.get("reason") == "partial_window" for row in rows):
            status = "partial_window"
            message = PARTIAL_DENOMINATOR
    elif any(row.get("reason") == "ambiguous_stock" for row in rows) and not any(row["status"] == "computed" for row in rows):
        status = "not_computed"
        message = _AMBIGUOUS_STOCK
    elif any(row.get("reason") in {
        "not_folded", "aggregation_unknown", "stock_boundaries_absent", "negative_denominator",
    } for row in rows) and not any(
        row["status"] == "computed" for row in rows
    ):
        status = "not_computed"
    result = {"metric": metric, "rows": rows, "needs_input": [], "warnings": warnings, "status": status}
    if message:
        result["message"] = message
    return finish(result)

_MARGIN_NUMERATOR = {
    "gross_margin": "gross_profit",
    "operating_margin": "profit_from_sales",
    "net_margin": "net_income",
}

_FLOW_DISAGREE = (
    "Несколько рядов себестоимости покрывают окно и не дают одну сумму. "
    "Коэффициент не рассчитан."
)
_STOCK_DISAGREE = (
    "Несколько рядов остатка закрывают окно и не дают одни и те же остатки. "
    "Коэффициент не рассчитан."
)
_FLOW_BASIS = (
    "Способ показа выбранной себестоимости не сходится с окном. "
    "Коэффициент не рассчитан."
)
_FLOW_DATES = (
    "Годовой период не совпадает с датами окна. Коэффициент не рассчитан."
)
_FLOW_CURRENCY = "Валюта себестоимости и остатка не совпадает. Коэффициент не рассчитан."
_FLOW_CURRENCY_UNKNOWN = "Валюта себестоимости или остатка не указана. Коэффициент не рассчитан."
_FLOW_REASONS = {
    "incomparable_inputs": _FLOW_DISAGREE,
    "unit_mismatch": _FLOW_CURRENCY,
    "unit_unknown": _FLOW_CURRENCY_UNKNOWN,
    "scale_unconfirmed": SCALE_UNCONFIRMED,
    "basis_mismatch": _FLOW_BASIS,
    "window_dates": _FLOW_DATES,
}

_AVERAGE_STOCK_METRICS = AVERAGE_STOCK_METRICS

_POSITIVE_DENOMINATOR_METRICS = frozenset({
    "debt_to_equity", "gross_margin", "operating_margin", "net_margin", "cfo_margin", "working_capital_turnover",
})

POSITIVE_DENOMINATOR_METRICS = _POSITIVE_DENOMINATOR_METRICS

def _stock_message(names: tuple[str, ...]) -> str:
    if "off_balance_obligations" in names:
        return _OFF_BALANCE_ABSENT
    if names == ("net_debt",):
        return _NET_DEBT_ABSENT
    return _STOCK_ABSENT

_AMBIGUOUS_STOCK = (
    "На одну дату конца периода приходится несколько остатков одной зернистости. "
    "Остаток не выбран, коэффициент не рассчитан."
)

def _same_end(periods: list[dict], period: dict) -> list[dict]:
    """Периоды с той же датой конца, включая период оси коэффициента.

    Остаток на другой оси цитируется по этой дате. Период без даты остаётся один.
    """

    end = period.get("period_end")
    found = []
    seen = set()
    for item in periods:
        own = (item.get("axis_id"), item.get("period_id"))
        if own in seen:
            continue
        if own == (period.get("axis_id"), period.get("period_id")) or (end is not None and item.get("period_end") == end):
            seen.add(own)
            found.append(item)
    return found or [period]

_NET_DEBT_ABSENT = (
    "Чистый долг не содержит значений на оси, по которой считается отношение к EBITDA. "
    "Коэффициент не рассчитан."
)
_EBITDA_STOCK = frozenset({"net_debt_ebitda", "total_debt_ebitda", "debt_off_balance_ebitda"})
_OFF_BALANCE_ABSENT = (
    "Забалансовые обязательства не привязаны. "
    "Показатель долговой нагрузки с их учётом не рассчитан."
)
_STOCK_ABSENT = (
    "Остаток долга не содержит значений на оси, по которой считается отношение к EBITDA. "
    "Коэффициент не рассчитан."
)
