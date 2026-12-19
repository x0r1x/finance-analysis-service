"""Ряд составного коэффициента по осям и периодам."""

from __future__ import annotations

from datetime import timedelta

from finance_analysis.domain.calculation.coverage.engine.cover_metrics import add_months
from finance_analysis.domain.calculation.coverage.engine.cover_metrics import (
    ordered as _ordered,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import (
    PARTIAL_DENOMINATOR,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import sums as _sums

from .calculation.windows import binding_id as _binding_id
from .calculation.windows import first_forecast_start as _first_forecast_start
from .composed_fold import fold_period_row
from .composed_messages import OFF_BALANCE_ABSENT as _OFF_BALANCE_ABSENT
from .composed_turnover import choose_turnover
from .fold import line as _line
from .fold import span as _span
from .fold import stock_choice as _stock_choice


def evaluate_axes(ctx: dict) -> tuple[list, bool]:
    """Строки всех осей. Статус собирает вызывающий."""

    periods = ctx["periods"]
    book = ctx["book"]
    primaries = ctx["primaries"]
    series = ctx["series"]
    window_name = ctx["window_name"]
    num_names = ctx["num_names"]
    numerator_stock = ctx["numerator_stock"]
    home_name = ctx["home_name"]
    aligned = ctx["aligned"]
    sheet = ctx["sheet"]
    home_axes = ctx["home_axes"]
    earlier = ctx["earlier"]
    borrowed_stock = ctx["borrowed_stock"]
    borrowed_rows = ctx["borrowed_rows"]
    borrowed_calendar = ctx["borrowed_calendar"]
    rows = ctx["rows"]
    scale_assumed = ctx["scale_assumed"]

    for axis in sorted(home_axes | ({earlier[0]} if earlier else set())):
        ordered = _ordered(periods, axis)
        axis_series = series
        stock_binding_key = (
            _binding_id(primaries[home_name]) if earlier is not None else None
        )
        opening_owners: dict = {}
        opening_values = None
        before_primary = None
        first_forecast = _first_forecast_start(ordered) if borrowed_rows else None
        if earlier is not None and axis == earlier[0]:
            _, before_primary, stock, stock_facts = earlier
            axis_series = {
                **series,
                home_name: _sums(
                    stock_facts,
                    stock,
                    aligned,
                    ordered,
                    sheet=sheet,
                    book=book,
                    concept=home_name,
                ),
            }
            stock_binding_key = _binding_id(stock)
        elif borrowed_rows:
            opening_values = (borrowed_stock, borrowed_calendar)
            opening_owners = {
                key: _binding_id(row) for key, row in borrowed_rows.items()
            }
            stock_binding_key = _binding_id(primaries[home_name])
        axis_keys = [
            aligned.get((axis, item["period_id"]), (axis, item["period_id"]))
            for item in ordered
        ]
        dated = numerator_stock and any(
            _stock_choice(item, periods, aligned, series.get(name) or {})[0] is not None
            for item in ordered
            for name in num_names
        )
        on_axis = any(
            key in (series.get(name) or {}) for name in num_names for key in axis_keys
        )
        debt_on_axis = (
            not (numerator_stock and window_name == "LTM") or on_axis or dated
        )
        for period in ordered:
            row, scale_assumed = _evaluate_period(
                ctx,
                period=period,
                axis=axis,
                ordered=ordered,
                axis_series=axis_series,
                stock_binding_key=stock_binding_key,
                opening_owners=opening_owners,
                opening_values=opening_values,
                before_primary=before_primary,
                first_forecast=first_forecast,
                debt_on_axis=debt_on_axis,
                scale_assumed=scale_assumed,
            )
            if row is not None:
                rows.append(row)
    return rows, scale_assumed


def _evaluate_period(
    ctx: dict,
    *,
    period,
    axis,
    ordered,
    axis_series,
    stock_binding_key,
    opening_owners,
    opening_values,
    before_primary,
    first_forecast,
    debt_on_axis,
    scale_assumed,
):
    """Одна строка периода. None — период в ряд не входит."""

    metric = ctx["metric"]
    formula = ctx["formula"]
    facts = ctx["facts"]
    bindings = ctx["bindings"]
    periods = ctx["periods"]
    sign_convention = ctx["sign_convention"]
    marker_class = ctx["marker_class"]
    aggregations = ctx["aggregations"]
    book = ctx["book"]
    primaries = ctx["primaries"]
    inputs = ctx["inputs"]
    series = ctx["series"]
    basis = ctx["basis"]
    roll = ctx["roll"]
    window_name = ctx["window_name"]
    num_names = ctx["num_names"]
    den_names = ctx["den_names"]
    num_default = ctx["num_default"]
    flow_ltm = ctx["flow_ltm"]
    span_name = ctx["span_name"]
    numerator_stock = ctx["numerator_stock"]
    turnover = ctx["turnover"]
    absent_message = ctx["absent_message"]
    home_name = ctx["home_name"]
    shared = ctx["shared"]
    payment_terms = ctx["payment_terms"]
    aligned = ctx["aligned"]
    sheet = ctx["sheet"]
    earlier = ctx["earlier"]
    borrowed_rows = ctx["borrowed_rows"]
    single_average = ctx["single_average"]
    opening_rows = ctx["opening_rows"]
    selected_facts = ctx["selected_facts"]
    unbound = ctx["unbound"]

    marker = period.get("marker_class")
    if before_primary is not None and (
        marker in {"plan", "estimate"}
        or not period.get("period_end")
        or period["period_end"] >= before_primary
    ):
        return None, scale_assumed
    if unbound:
        return _line(
            metric,
            period,
            None,
            "input_absent",
            "input_absent",
            list(dict.fromkeys((*inputs, *unbound))),
            None,
            message=_OFF_BALANCE_ABSENT,
        ), scale_assumed
    if marker_class and marker and marker != marker_class:
        return None, scale_assumed
    opening_end = None
    if turnover:
        end = period.get("period_end")
        if end is None:
            return _line(
                metric,
                period,
                None,
                "not_computed",
                "stock_boundaries_absent",
                inputs,
                None,
            ), scale_assumed
        opening_end = add_months(end + timedelta(days=1), -12) - timedelta(days=1)
    keys, window, problem = _span(span_name, ordered, period, aligned, axis)
    if problem and not debt_on_axis:
        return _line(
            metric,
            period,
            None,
            "input_absent",
            "input_absent",
            inputs,
            window,
            message=absent_message,
        ), scale_assumed
    held_problem = None
    held_message = None
    if problem:
        message = PARTIAL_DENOMINATOR if roll and problem == "partial_window" else None
        period_keys, period_window, period_problem = (None, None, problem)
        if single_average and num_names == ("cogs",):
            period_keys, period_window, period_problem = _span(
                "period", ordered, period, aligned, axis
            )
        if period_problem or not period_keys:
            return _line(
                metric,
                period,
                None,
                "not_computed",
                problem,
                inputs,
                window,
                message=message,
            ), scale_assumed
        keys, window = period_keys, period_window
        held_problem = problem
        held_message = message
    numerator_series = series
    numerator_alias = None
    numerator_binding = (
        _binding_id(primaries["cogs"]) if num_names == ("cogs",) else None
    )
    fold_basis = basis
    den_series = axis_series
    den_openings = opening_values
    den_owners = opening_owners
    den_rows = borrowed_rows
    den_periods = ordered if before_primary is not None else periods
    cited_stock = stock_binding_key
    if single_average and num_names == ("cogs",):
        chosen = choose_turnover(
            metric=metric,
            facts=facts,
            bindings=bindings,
            periods=periods,
            aligned=aligned,
            primaries=primaries,
            keys=keys,
            window=window,
            ordered=ordered,
            period=period,
            axis=axis,
            home_name=home_name,
            book=book,
            sign_convention=sign_convention,
            payment_terms=payment_terms,
            opening_end=opening_end,
            window_name=window_name,
            inputs=inputs,
            series=series,
            basis=basis,
            sheet=sheet,
            earlier=earlier,
            borrowed_rows=borrowed_rows,
            axis_series=axis_series,
            opening_values=opening_values,
            opening_owners=opening_owners,
            before_primary=before_primary,
            stock_binding_key=stock_binding_key,
            opening_rows=opening_rows,
            first_forecast=first_forecast,
            marker=marker,
            held_problem=held_problem,
            held_message=held_message,
            scale_assumed=scale_assumed,
        )
        scale_assumed = chosen["scale_assumed"]
        if "stop" in chosen:
            return chosen["stop"], scale_assumed
        keys = chosen["keys"]
        window = chosen["window"]
        numerator_series = chosen["numerator_series"]
        numerator_alias = chosen["numerator_alias"]
        numerator_binding = chosen["numerator_binding"]
        fold_basis = chosen["fold_basis"]
        den_series = chosen["den_series"]
        den_openings = chosen["den_openings"]
        den_owners = chosen["den_owners"]
        den_rows = chosen["den_rows"]
        den_periods = chosen["den_periods"]
        cited_stock = chosen["cited_stock"]
    return fold_period_row(
        metric=metric,
        formula=formula,
        facts=facts,
        periods=periods,
        ordered=ordered,
        period=period,
        keys=keys,
        window=window,
        inputs=inputs,
        aggregations=aggregations,
        sign_convention=sign_convention,
        marker=marker,
        book=book,
        primaries=primaries,
        series=series,
        basis=basis,
        num_names=num_names,
        den_names=den_names,
        num_default=num_default,
        shared=shared,
        payment_terms=payment_terms,
        aligned=aligned,
        numerator_stock=numerator_stock,
        absent_message=absent_message,
        flow_ltm=flow_ltm,
        turnover=turnover,
        numerator_series=numerator_series,
        numerator_alias=numerator_alias,
        numerator_binding=numerator_binding,
        fold_basis=fold_basis,
        den_series=den_series,
        den_openings=den_openings,
        den_owners=den_owners,
        den_rows=den_rows,
        den_periods=den_periods,
        cited_stock=cited_stock,
        opening_end=opening_end,
        first_forecast=first_forecast,
        selected_facts=selected_facts,
    ), scale_assumed


__all__ = ["evaluate_axes"]
