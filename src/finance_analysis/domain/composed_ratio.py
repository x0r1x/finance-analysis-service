"""Составные коэффициенты: свёртка формулы, запас и оборачиваемость.

Выбор ветви остаётся в ``select_ratio``.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from finance_analysis.domain.binding_resolution import declared_concept
from finance_analysis.domain.calculation_evidence import (
    EvidenceBook,
    FactUse,
    PeriodResult,
    TransformationStep,
    definition_fields,
)
from finance_analysis.domain.cover_metrics import (
    add_months,
    grain_months,
)
from finance_analysis.domain.cover_metrics import missing as _missing
from finance_analysis.domain.cover_metrics import ordered as _ordered
from finance_analysis.domain.cover_metrics import ratio as _ratio
from finance_analysis.domain.cover_metrics import window as _window
from finance_analysis.domain.fact_reading import (
    HUMAN_SOURCES,
    SCALE_ASSUMED,
    aligned_keys,
    unconfirmed_scale,
)
from finance_analysis.domain.fact_reading import (
    assume_sheet_units as _assume_sheet_units,
)
from finance_analysis.domain.fact_reading import axes_of as _axes_of
from finance_analysis.domain.fact_reading import binding_evidence as _binding_evidence
from finance_analysis.domain.fact_reading import component_cells as _component_cells
from finance_analysis.domain.fact_reading import figure_taken as _figure_taken
from finance_analysis.domain.fact_reading import flow_basis as _flow_basis
from finance_analysis.domain.fact_reading import payment as _payment
from finance_analysis.domain.fact_reading import primaries as _primaries
from finance_analysis.domain.fact_reading import scale_policy as _scale_policy
from finance_analysis.domain.gross_margin_pair import select_gross_margin_pairs
from finance_analysis.domain.metric_contract import (
    UndeclaredInput,
)
from finance_analysis.domain.metrics import (
    MIXED_BASIS,
    PARTIAL_DENOMINATOR,
    SCALE_UNCONFIRMED,
    methodology_block,
)
from finance_analysis.domain.metrics import note as _note
from finance_analysis.domain.metrics import origin_refs as _origin_refs
from finance_analysis.domain.metrics import restate_step as _restate_step
from finance_analysis.domain.metrics import step as _step
from finance_analysis.domain.metrics import sums as _sums
from finance_analysis.domain.model_type import Composed, Side
from finance_analysis.domain.period_basis import as_date as _as_date
from finance_analysis.domain.period_basis import (
    basis_of,
    restate_series,
)
from finance_analysis.domain.resolved_plan import ResolvedInput, recover_row
from finance_analysis.domain.semantic_input import (
    AVERAGE_STOCK_METRICS,
    inventory_window_inputs,
)

_WINDOWS = frozenset({"LTM", "period"})

_MISMATCH = Decimal("0.005")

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
    from finance_analysis.domain.calculation_evidence import composed_calculation_stamp

    ready = execution == "succeeded" and _trace_ready(book)
    collect.append(
        book.freeze(
            execution,
            "",
            evidence_status="evidence_available" if ready else "evidence_unavailable",
            stamp=composed_calculation_stamp(),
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
            from finance_analysis.domain.metrics import (
                rows_from_slots as _rows_from_slots,
            )

            # Строку называет слот. plan.inputs на этом пути не читается.
            # https://www.w3.org/TR/prov-dm/#term-Plan
            primaries = _rows_from_slots(slots, bindings)
            confirmed = frozenset(primaries)
        else:
            from finance_analysis.domain.resolved_plan import bound_rows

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
        from finance_analysis.domain.metrics import (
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
_MARGIN_PHRASE = {
    "gross_profit": ("валовой прибыли", "Валовая прибыль", "Валовая маржа"),
    "profit_from_sales": ("прибыли от продаж", "Прибыль от продаж", "Операционная маржа"),
    "net_income": ("чистой прибыли", "Чистая прибыль", "Чистая маржа"),
}


def _margin_messages(numerator: str) -> dict[str, str]:
    genitive, nominative, title = _MARGIN_PHRASE[numerator]
    return {
        "ambiguous_pair": (
            f"Осталось несколько сопоставимых пар {genitive} и выручки. {title} не рассчитана."
        ),
        "no_comparable_pair": (
            f"Нет пары {genitive} и выручки, сопоставимой по оси, сценарию, "
            f"периметру и базе расчёта. {title} не рассчитана."
        ),
        "scale_unconfirmed": SCALE_UNCONFIRMED,
        "unit_mismatch": f"{nominative} и выручка указаны в несопоставимых единицах.",
    }

margin_messages = _margin_messages


def _period_margin(
    metric, numerator_name, facts, bindings, periods, absent, marker_class, slots,
    book, formula, aggregations, sign_convention,
):
    from finance_analysis.domain.execution_branches import note_fact
    from finance_analysis.domain.metrics import (
        warnings_from_slots as _warnings_from_slots,
    )

    inputs = [numerator_name, "revenue"]
    messages = _margin_messages(numerator_name)
    selected, problem = select_gross_margin_pairs(
        bindings, facts, periods, absent, marker_class, numerator=numerator_name,
    )
    if problem:
        refused = _refused(metric, periods, "not_computed", messages[problem], inputs)
        refused["rows"][0]["reason"] = problem
        return refused

    rows = []
    traced: list[tuple] = []
    warnings = _warnings_from_slots(slots) if slots is not None else []
    for item in selected:
        period = item.period
        window = [period["period_id"]]
        if item.reason:
            status = "missing_input" if item.reason == "no_binding" else "not_computed"
            row = _line(metric, period, None, status, item.reason, inputs, window, messages.get(item.reason))
            rows.append(row)
            traced.append((item, row, False))
            continue

        assert item.pair is not None and item.numerator is not None and item.denominator is not None
        sources = {"numerator": item.numerator.facts(), "denominator": item.denominator.facts()}
        used = sources["numerator"] + sources["denominator"]
        scale_warnings: list[dict] = []
        sheet = _assume_sheet_units(used, [item.pair.profit, item.pair.revenue], scale_warnings)
        for warning in scale_warnings:
            if warning not in warnings:
                warnings.append(warning)
        for fact in used:
            note_fact(fact)
        denominator = item.denominator.amount(sheet=sheet)
        if denominator == 0:
            row = _line(metric, period, None, "missing_input", "zero_denominator", inputs, window)
            rows.append(row)
            traced.append((item, row, sheet))
            continue
        if denominator < 0:
            row = _line(metric, period, None, "not_computed", "negative_denominator", inputs, window)
            rows.append(row)
            traced.append((item, row, sheet))
            continue

        value = _ratio(item.numerator.amount(sheet=sheet), denominator)
        components = {
            name: list(dict.fromkeys(str(fact["cell_id"]) for fact in observations if fact.get("cell_id")))
            for name, observations in sources.items()
        }
        row = _line(metric, period, value, "computed", None, inputs, window, components=components)
        rows.append(row)
        traced.append((item, row, sheet))

    if book is not None and metric in STATEMENT_TRACE_METRICS:
        folded = _trace_period_margin(
            book, metric, numerator_name, traced, facts, periods, formula, aggregations, sign_convention,
        )
        for row in rows:
            value = folded.get((row.get("axis_id"), row.get("period_id")))
            if value is not None:
                row["value"] = value

    result = {"metric": metric, "rows": rows, "needs_input": [], "warnings": warnings, "status": "succeeded"}
    if not any(row["status"] == "computed" for row in rows):
        refused = next((row for row in rows if row["status"] == "not_computed"), None)
        if refused is not None:
            result["status"] = "not_computed"
            if "message" in refused:
                result["message"] = refused["message"]
    return result

period_margin = _period_margin


def _trace_period_margin(book, metric, numerator_name, traced, facts, periods, formula, aggregations, sign_convention):
    """Детальная трасса выбранной пары. Чужой ряд того же понятия в след не попадает."""

    aligned = aligned_keys(periods)
    prepared: dict = {}
    folded = {}

    def pair_book(pair, sheet: bool):
        token = (pair.profit.get("row_key"), pair.revenue.get("row_key"), sheet)
        found = prepared.get(token)
        if found is not None:
            return found
        scratch = EvidenceBook(
            metric=book.metric,
            sign_convention=book.sign_convention,
            marker_class=book.marker_class,
            explicit_phases=book.explicit_phases,
            plan_content_sha256=book.plan_content_sha256,
            semantic_model_version=book.semantic_model_version,
        )
        series = {
            numerator_name: _sums(
                facts, pair.profit, aligned, periods, sheet=sheet, book=scratch, concept=numerator_name,
            ),
            "revenue": _sums(
                facts, pair.revenue, aligned, periods, sheet=sheet, book=scratch, concept="revenue",
            ),
        }
        prepared[token] = (scratch, series)
        return prepared[token]

    for item, row, sheet in traced:
        pair = item.pair
        if pair is None or metric not in STATEMENT_TRACE_METRICS:
            continue
        if item.reason not in {None, "no_binding", "zero_denominator", "negative_denominator"}:
            continue
        if item.reason == "no_binding" and not item.ytd_gap:
            continue
        scratch, series = pair_book(pair, bool(sheet))
        period = item.period
        ordered = _ordered(periods, period["axis_id"])
        keys, window, problem = _span("period", ordered, period, aligned, period["axis_id"])
        if problem or not keys:
            continue
        basis = {numerator_name: basis_of(pair.profit)[0], "revenue": basis_of(pair.revenue)[0]}
        concepts = (numerator_name, "revenue")
        used_before = len(scratch.fact_uses or [])
        periods_before = len(scratch.periods or [])
        if item.ytd_gap:
            steps = _missing_ytd_steps(scratch, keys, concepts, basis, aggregations)
            if steps:
                _record_period(scratch, period, "missing_input", "no_binding", None, None, None, steps, window)
            book.periods.extend((scratch.periods or [])[periods_before:])
            book.fact_uses.extend((scratch.fact_uses or [])[used_before:])
            continue
        num_terms: list = []
        den_terms: list = []
        # Сюда попадаем только если каждый вход уже сворачивается суммой.
        sum_default = "sum"
        numerator, num_problem, num_used = _fold_side(
            keys, series, formula.numerator, aggregations=aggregations, default=sum_default, pay_plus=False,
            pay_names=frozenset(), pay_terms=formula.payment_terms, convention=sign_convention, basis=basis,
            period=period, periods=periods, aligned=aligned, terms=num_terms,
        )
        denominator, den_problem, den_used = _fold_side(
            keys, series, formula.denominator, aggregations=aggregations, default=sum_default, pay_plus=False,
            pay_names=frozenset(), pay_terms=formula.payment_terms, convention=sign_convention, basis=basis,
            period=period, periods=periods, aligned=aligned, terms=den_terms,
        )
        if num_problem or den_problem or numerator is None or denominator is None:
            steps = _missing_ytd_steps(scratch, keys, concepts, basis, aggregations)
            if steps:
                _record_period(scratch, period, row["status"], row["reason"], None, None, None, steps, window)
            book.periods.extend((scratch.periods or [])[periods_before:])
            book.fact_uses.extend((scratch.fact_uses or [])[used_before:])
            continue
        steps = []
        num_refs = _assembly_refs(steps, scratch, period, aligned, num_used, "numerator")
        _step(steps, "numerator_assembly", num_refs, numerator, terms=num_terms)
        numerator_step = steps[-1].step_id
        den_refs = _assembly_refs(steps, scratch, period, aligned, den_used, "denominator")
        _step(steps, "denominator_assembly", den_refs, denominator, terms=den_terms)
        if row["status"] != "computed":
            _record_period(scratch, period, row["status"], row["reason"], None, numerator, denominator, steps, window)
        else:
            value = _ratio(numerator, denominator)
            _step(steps, "ratio", (f"step:{numerator_step}", f"step:{steps[-1].step_id}"), value)
            _record_period(scratch, period, "computed", None, value, numerator, denominator, steps, window)
            folded[(period.get("axis_id"), period.get("period_id"))] = value
        book.periods.extend((scratch.periods or [])[periods_before:])
        book.fact_uses.extend((scratch.fact_uses or [])[used_before:])
    return folded

trace_period_margin = _trace_period_margin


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


_KNOWN_FOLDS = frozenset({"sum", "last", "average", "none"})
_AVERAGE_STOCK_METRICS = AVERAGE_STOCK_METRICS
STATEMENT_TRACE_METRICS = frozenset({"net_margin", "operating_margin", "quick_ratio"})
_POSITIVE_DENOMINATOR_METRICS = frozenset({
    "debt_to_equity", "gross_margin", "operating_margin", "net_margin", "cfo_margin", "working_capital_turnover",
})

POSITIVE_DENOMINATOR_METRICS = _POSITIVE_DENOMINATOR_METRICS


def _term_fold(name: str, aggregations: Mapping[str, str] | None, default: str) -> str | None:
    if aggregations is None:
        return default
    fold = aggregations.get(name)
    if fold not in _KNOWN_FOLDS:
        return None
    return fold

term_fold = _term_fold


def _all_last(names: tuple[str, ...], aggregations: Mapping[str, str] | None, default: str) -> bool:
    return bool(names) and all(_term_fold(name, aggregations, default) == "last" for name in names)

all_last = _all_last


def _series_present(keys, series: dict, names: tuple[str, ...]) -> bool:
    return any(key in (series.get(name) or {}) for name in names for key in keys)

series_present = _series_present


def _stock_message(names: tuple[str, ...]) -> str:
    if "off_balance_obligations" in names:
        return _OFF_BALANCE_ABSENT
    if names == ("net_debt",):
        return _NET_DEBT_ABSENT
    return _STOCK_ABSENT


def _fold_side(
    keys,
    series: dict,
    side: Side,
    *,
    aggregations: Mapping[str, str] | None,
    default: str,
    pay_plus: bool,
    pay_names: frozenset[str],
    pay_terms: frozenset[str],
    convention: str,
    basis: dict,
    period: dict,
    periods: list[dict],
    aligned: dict,
    opening_end: date | None = None,
    opening_values: tuple[dict[tuple, Decimal], list[dict]] | None = None,
    terms: list[dict[str, str | int | Decimal]] | None = None,
) -> tuple[Decimal | None, str | None, tuple[tuple[str, tuple], ...]]:
    """Остаток берётся на дату или на обе границы оборота. Поток собирается за окно."""

    total = Decimal(0)
    used: list[tuple[str, tuple]] = []
    for name, sign, forced_pay in (
        *((item, 1, False) for item in side.plus),
        *((item, -1, True) for item in side.minus),
    ):
        fold = "last" if opening_end is not None and aggregations is None else _term_fold(name, aggregations, default)
        if fold is None:
            return None, "aggregation_unknown", ()
        if fold == "last":
            values = series.get(name) or {}
            value, problem, key = _stock_choice(period, periods, aligned, values)
            if problem:
                return None, problem, ()
            if opening_end is not None:
                before, problem, opening_key = _stock_choice(period, periods, aligned, values, as_of=opening_end)
                if problem:
                    return None, problem, ()
                if before is None and value is not None and opening_values:
                    fallback_values, fallback_periods = opening_values
                    before, problem, opening_key = _stock_choice(
                        period, fallback_periods, aligned, fallback_values, as_of=opening_end,
                    )
                    if problem:
                        return None, problem, ()
                if before is None or value is None or opening_key is None:
                    return None, "stock_boundaries_absent", ()
                value = (before + value) / 2
                used.append((name, opening_key))
            if value is None or key is None:
                return None, None, ()
            used.append((name, key))
        else:
            pay = forced_pay or pay_plus or name in pay_names or name in pay_terms
            chosen, problem = _chosen_keys(keys, name, basis, aggregations)
            if problem:
                return None, problem, ()
            value, problem = _part(keys, series, name, convention, pay, basis, aggregations)
            if problem:
                return None, problem, ()
            if value is None:
                return None, None, ()
            used.extend((name, key) for key in chosen or ())
        total += sign * value
        if terms is not None:
            terms.append({"concept": name, "coefficient": sign, "value": value})
    return total, None, tuple(used)

fold_side = _fold_side


def _rolls(primaries: dict, formula: Composed) -> bool:
    """Числитель `ltm` и знаменатель за период: знаменатель собирается окном LTM.

    Привязка строк не меняется. Окно уже заданное как LTM здесь не подменяется.
    """

    numerator = [*formula.numerator.plus, *formula.numerator.minus]
    denominator = [*formula.denominator.plus, *formula.denominator.minus]
    if not numerator or not denominator:
        return False
    if any(_flow_basis(primaries[name]) != "ltm" for name in numerator):
        return False
    return all(_flow_basis(primaries[name]) == "period" for name in denominator)

rolls = _rolls

def _span(window: str, ordered: list[dict], period: dict, aligned: dict, axis: str):
    own = aligned.get((axis, period["period_id"]), (axis, period["period_id"]))
    if window == "period":
        return [own], [period["period_id"]], None
    months = grain_months(period.get("grain"))
    if months is not None and months >= 12:
        return [own], [period["period_id"]], None
    if months is None:
        return None, None, "grain_unknown"
    span = _window(ordered, period, "lookback")
    if span is None:
        return None, None, "partial_window"
    keys = [aligned.get((axis, item["period_id"]), (axis, item["period_id"])) for item in span]
    return keys, [item["period_id"] for item in span], None

span = _span


_AMBIGUOUS_STOCK = (
    "На одну дату конца периода приходится несколько остатков одной зернистости. "
    "Остаток не выбран, коэффициент не рассчитан."
)


def _stock_choice(
    period: dict, periods: list[dict], aligned: dict, values: dict, *, as_of: date | None = None,
) -> tuple[Decimal | None, str | None, tuple | None]:
    """Остаток на дату конца периода, без зависимости от порядка списка.

    Сначала берётся остаток той же оси. Если его нет, берётся единственный
    остаток той же зернистости. Несколько таких остатков не выбираются молча:
    метод возвращает причину `ambiguous_stock`. Ось без своей даты остаток не отдаёт.
    """

    axis = period["axis_id"]
    own = aligned.get((axis, period["period_id"]), (axis, period["period_id"]))
    if as_of is None and own in values:
        return values[own], None, own
    end = as_of or period.get("period_end")
    if end is None:
        return None, None, None
    seen: dict[tuple, dict] = {}
    for item in periods:
        if item.get("period_end") != end:
            continue
        key = aligned.get((item["axis_id"], item["period_id"]), (item["axis_id"], item["period_id"]))
        if key in values:
            seen[key] = item
    if not seen:
        return None, None, None
    same_axis = {key: item for key, item in seen.items() if item.get("axis_id") == axis}
    grain = period.get("grain")
    pool = same_axis or (
        {key: item for key, item in seen.items() if grain and item.get("grain") == grain} if grain else {}
    )
    if len(pool) == 1:
        chosen = next(iter(pool))
        return values[chosen], None, chosen
    if len(pool) > 1:
        return None, "ambiguous_stock", None
    return None, None, None

stock_choice = _stock_choice


def _stock_numerator(
    period: dict, periods: list[dict], aligned: dict, series: dict, side: Side
) -> tuple[Decimal | None, str | None]:
    """Сумма остатков на одну дату. Пропуск слагаемого нулём не становится."""

    total = Decimal(0)
    for name, sign in (*((item, 1) for item in side.plus), *((item, -1) for item in side.minus)):
        value, problem, _key = _stock_choice(period, periods, aligned, series.get(name) or {})
        if problem:
            return None, problem
        if value is None:
            return None, None
        total += sign * value
    return total, None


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


def _total(
    keys,
    series: dict,
    side: Side,
    convention: str,
    *,
    pay_plus: bool,
    basis: dict | None = None,
    pay_names: frozenset[str] = frozenset(),
    aggregations: Mapping[str, str] | None = None,
) -> tuple[Decimal | None, str | None]:
    total = Decimal(0)
    for name in side.plus:
        part, problem = _part(
            keys, series, name, convention, pay_plus or name in pay_names, basis, aggregations
        )
        if problem:
            return None, problem
        if part is None:
            return None, None
        total += part
    for name in side.minus:
        part, problem = _part(keys, series, name, convention, True, basis, aggregations)
        if problem:
            return None, problem
        if part is None:
            return None, None
        total -= part
    return total, None


def _chosen_keys(keys, name: str, basis: dict | None, aggregations: Mapping[str, str] | None):
    """Ключи окна, которые входят в свёртку. `average` и `none` на нескольких ключах не сворачиваются."""

    fold = None if not aggregations else aggregations.get(name)
    if fold == "average" and len(keys) > 1:
        return None, "not_folded"
    if keys and ((basis and basis.get(name) == "ltm") or fold == "last"):
        return keys[-1:], None
    if fold == "none" and len(keys) > 1:
        return None, "not_folded"
    return list(keys), None

chosen_keys = _chosen_keys


def _missing_ytd_steps(book, keys, concepts, basis, aggregations) -> list[TransformationStep]:
    steps: list[TransformationStep] = []
    for concept in concepts:
        chosen, _ = _chosen_keys(keys, concept, basis, aggregations)
        for key in chosen or ():
            note = _note(book, concept, key)
            if note is not None and note["reason"] == "previous_ytd_missing":
                _restate_step(steps, note, _origin_refs(book, concept, key))
    return steps


def _assembly_refs(
    steps: list[TransformationStep], book, period: dict, aligned: dict, used: tuple[tuple[str, tuple], ...],
    operand: str, *, binding_key: str | None = None, binding_by_key: dict | None = None,
    key_alias: dict | None = None,
) -> tuple[str, ...]:
    if book is None:
        return ()
    if book.metric not in STATEMENT_TRACE_METRICS:
        sources = list(used)
        for concept, key in used:
            wanted = key_alias.get(key, key) if key_alias else key
            note = _note(book, concept, wanted)
            previous = None if note is None or note.get("reason") is not None else note.get("previous_key")
            if previous is not None:
                sources.append((concept, previous))
        _cite_used(
            book, period, aligned, tuple(sources), operand,
            binding_key=binding_key, binding_by_key=binding_by_key, key_alias=key_alias,
        )
        return _operand_refs(book, period, operand)

    refs = []
    sources = list(used)
    for concept, key in used:
        current_refs = _origin_refs(book, concept, key)
        note = _note(book, concept, key)
        if note is None or note["reason"] is not None:
            refs.extend(current_refs)
            continue
        previous = note["previous_key"]
        sources.append((concept, previous))
        previous_refs = _origin_refs(book, concept, previous)
        _restate_step(steps, note, (*current_refs, *previous_refs))
        refs.append(f"step:{steps[-1].step_id}")
    _cite_used(
        book, period, aligned, tuple(sources), operand,
        binding_key=binding_key, binding_by_key=binding_by_key,
    )
    return tuple(dict.fromkeys(refs))


def _cite_used(
    book, period: dict, aligned: dict, used: tuple[tuple[str, tuple], ...], operand: str,
    *, binding_key: str | None = None, binding_by_key: dict | None = None,
    key_alias: dict | None = None,
) -> None:
    if book is None:
        return
    result_axis = period.get("axis_id")
    result_period = period.get("period_id")
    taken = set()
    for concept, key in used:
        owner = binding_by_key[key] if binding_by_key is not None and key in binding_by_key else binding_key
        wanted = key_alias.get(key, key) if key_alias else key
        for obs in book.observations or []:
            if obs.concept != concept or (owner is not None and obs.binding_key != owner):
                continue
            own = (obs.axis_id, obs.period_id)
            if aligned.get(own, own) != wanted:
                continue
            identity = (obs.cell_id, obs.concept, obs.axis_id, obs.period_id, result_period, operand)
            if identity in taken:
                continue
            taken.add(identity)
            book.fact_uses.append(
                FactUse(
                    concept=obs.concept,
                    cell_id=obs.cell_id,
                    axis_id=obs.axis_id,
                    period_id=obs.period_id,
                    timeline_id=obs.timeline_id,
                    period_index=obs.period_index,
                    field=obs.field,
                    sheet=obs.sheet,
                    raw_value=obs.raw_value,
                    effective_value=obs.effective_value,
                    scale_factor=obs.scale_factor,
                    scale_policy=obs.scale_policy,
                    scale_applied=obs.scale_applied,
                    normalization_source=obs.normalization_source,
                    result_axis_id=None if result_axis is None else str(result_axis),
                    result_period_id=None if result_period is None else str(result_period),
                    operand=operand,
                    binding_key=obs.binding_key,
                )
            )

cite_used = _cite_used


def _operand_refs(book, period: dict, operand: str) -> tuple[str, ...]:
    if book is None:
        return ()
    period_id = None if period.get("period_id") is None else str(period.get("period_id"))
    axis_id = None if period.get("axis_id") is None else str(period.get("axis_id"))
    refs = []
    for item in book.fact_uses or []:
        if item.result_axis_id != axis_id or item.result_period_id != period_id or item.operand != operand:
            continue
        refs.append(f"cell:{item.cell_id}" if item.cell_id else f"fact:{item.axis_id}:{item.period_id}")
    return tuple(refs)


def _record_period(book, period, status, reason, value, numerator, denominator, steps, window) -> None:
    if book is None:
        return
    book.periods.append(
        PeriodResult(
            axis_id=period.get("axis_id"),
            period_id=period.get("period_id"),
            status=status,
            reason=reason,
            value=value,
            numerator=numerator,
            denominator=denominator,
            steps=tuple(steps),
            window_periods=tuple(window or ()),
        )
    )


def _part(
    keys,
    series: dict,
    name: str,
    convention: str,
    pay: bool,
    basis: dict | None = None,
    aggregations: Mapping[str, str] | None = None,
) -> tuple[Decimal | None, str | None]:
    """Складывает окно. `ltm` и `last` берутся на конец. `none` и `average` не сворачиваются."""

    chosen, problem = _chosen_keys(keys, name, basis, aggregations)
    if problem:
        return None, problem
    assert chosen is not None
    total = Decimal(0)
    for key in chosen:
        if key not in series[name]:
            return None, None
        value = series[name][key]
        total += _payment(value, convention) if pay else value
    return total, None

part = _part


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


def _refused(metric: str, periods: list[dict], status: str, message: str, inputs: list[str]) -> dict:
    """Явный статус вместо числа, когда основания или масштаб нельзя свести."""

    period = periods[0] if periods else None
    if period is None:
        row = {
            "metric": metric,
            "axis_id": None,
            "period_id": None,
            "value": None,
            "status": status,
            "reason": status,
            "message": message,
            "inputs": inputs,
        }
    else:
        row = _line(metric, period, None, status, status, inputs, None, message=message)
    return {"metric": metric, "rows": [row], "needs_input": [], "warnings": [], "status": status, "message": message}


def _line(metric, period, value, status, reason, inputs, window, message: str | None = None, **extra) -> dict:
    row = {
        "metric": metric,
        "axis_id": period["axis_id"],
        "period_id": period["period_id"],
        "period_key_base": period.get("period_key_base"),
        "period_marker": period.get("period_marker"),
        "value": value,
        "status": status,
        "reason": reason,
        "inputs": inputs,
        "window": window,
    }
    if message:
        row["message"] = message
    row.update(extra)
    return row

_NOT_A_NUMBER = frozenset({"empty", "not_applicable", "error", "missing"})


def _escrow_coverage_book(rows, facts, bindings, periods, absent, warnings) -> list[dict]:
    """Сверяет покрытие эскроу со строкой книги. Допуск — 0,005.

    Ячейка ищется по ключу шкалы суммы: `timeline_id` и `period_index`.
    Строка книги не суммируется, пустая ячейка с нормализованным нулём остаётся
    пустой. На одном ключе берётся ячейка оси результата; если её нет и чужая
    ячейка ровно одна, берётся она. Пустая ячейка совпадает с нулевым
    знаменателем и вторым предупреждением не становится. Число 0 в книге — уже
    расхождение. Ставка из покрытия этого месяца не считается.
    """

    book = _primaries(bindings, absent).get("escrow_coverage")
    if book is None:
        return []
    aligned = aligned_keys(periods)
    grouped: dict[tuple, list[dict]] = {}
    for fact in facts:
        if fact.get("row_key") != book.get("row_key"):
            continue
        own = (fact.get("axis_id"), fact.get("period_id"))
        grouped.setdefault(aligned.get(own, own), []).append(fact)
    noted = _zero_denominator_periods(warnings)
    extra = []
    for row in rows:
        period = row.get("period_id")
        own = (row.get("axis_id"), period)
        chosen = _aligned_coverage(grouped.get(aligned.get(own, own), []), row.get("axis_id"))
        state, number = _coverage_state(chosen)
        if state == "blank" and (row.get("reason") == "zero_denominator" or period in noted):
            continue
        if state != "number":
            if state == "blank" and row.get("value") is not None:
                extra.append(_coverage_warning(row, row.get("value"), None))
            continue
        fas = row.get("value")
        if fas is None:
            extra.append(_coverage_warning(row, None, number))
            continue
        if abs(Decimal(fas) - number) <= _MISMATCH:
            continue
        extra.append(_coverage_warning(row, fas, number))
    return extra


def _aligned_coverage(facts: list[dict], axis) -> dict | None:
    """Ячейка оси результата. Нет её — ровно одна чужая ячейка того же ключа."""

    home = [fact for fact in facts if fact.get("axis_id") == axis]
    if len(home) == 1:
        return home[0]
    if home or len(facts) != 1:
        return None
    return facts[0]


def _zero_denominator_periods(warnings) -> set:
    found = set()
    for item in warnings:
        params = item.get("params") if isinstance(item.get("params"), dict) else {}
        if item.get("code") != "zero_denominator" and params.get("reason") != "zero_denominator":
            continue
        period = params.get("period_id", item.get("period_id"))
        if period is not None:
            found.add(period)
    return found


def _coverage_state(fact) -> tuple[str, Decimal | None]:
    """`blank` — пустая ячейка, в том числе если рядом лежит нормализованный ноль."""

    if not isinstance(fact, dict):
        return "absent", None
    if fact.get("value_status") in _NOT_A_NUMBER:
        return "blank", None
    if "value_dec" in fact:
        number = _as_decimal(fact.get("value_dec"))
        return ("blank", None) if number is None else ("number", number)
    number = _as_decimal(fact.get("normalized_value"))
    return ("blank", None) if number is None else ("number", number)


def _as_decimal(value) -> Decimal | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _coverage_warning(row, fas, model) -> dict:
    return {
        "code": "escrow_coverage_book_mismatch",
        "params": {
            "metric": "escrow_coverage",
            "period_id": row.get("period_id"),
            "fas": None if fas is None else format(Decimal(fas), "f"),
            "model": None if model is None else format(Decimal(model), "f"),
            "message": "Покрытие эскроу расходится со строкой книги.",
        },
    }

WINDOWS = _WINDOWS
MISMATCH = _MISMATCH
composed_stop = _composed_stop
trace_ready = _trace_ready
line = _line
refused = _refused
escrow_coverage_book = _escrow_coverage_book
