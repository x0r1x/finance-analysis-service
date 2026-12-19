"""Выбор окна себестоимости и остатка для оборачиваемости."""

from __future__ import annotations

from datetime import timedelta

from finance_analysis.domain.calculation.coverage.engine.metrics import sums as _sums

from .calculation.windows import binding_id as _binding_id
from .calculation.windows import borrowed_openings as _borrowed_openings
from .calculation.windows import flow_conflict as _flow_conflict
from .calculation.windows import rekey_flow as _rekey_flow
from .calculation.windows import select_cogs_window as _select_cogs_window
from .calculation.windows import select_stock_window as _select_stock_window
from .calculation.windows import usable_openings as _usable_openings
from .composed_messages import AMBIGUOUS_STOCK as _AMBIGUOUS_STOCK
from .composed_messages import FLOW_REASONS as _FLOW_REASONS
from .composed_messages import STOCK_DISAGREE as _STOCK_DISAGREE
from .fold import line as _line


def _turnover_sheet_stock(
    facts,
    periods,
    aligned,
    primaries,
    home_name,
    book,
    earlier,
    axis,
    axis_series,
    borrowed_rows,
    opening_rows,
    chosen_row,
):
    stock_binding = primaries[home_name]
    stock_facts = facts
    if earlier is not None and axis == earlier[0]:
        _ignored, _first, stock_binding, stock_facts = earlier
    if book is not None and book.observations is not None:
        owner = stock_binding.get("binding_key")
        book.observations = [
            obs
            for obs in book.observations
            if obs.concept != home_name
            or (owner is not None and obs.binding_key != owner)
        ]
    rebuilt = _sums(
        stock_facts,
        stock_binding,
        aligned,
        periods,
        sheet=False,
        book=book,
        concept=home_name,
    )
    den_series = {**axis_series, home_name: rebuilt}
    if not borrowed_rows:
        return den_series, None
    prepared, ambiguous = _usable_openings(
        facts,
        opening_rows,
        chosen_row,
        periods,
        aligned,
        False,
        None,
        home_name,
    )
    borrowed, owners, slots = _borrowed_openings(rebuilt, prepared, ambiguous)
    den_openings = (
        borrowed,
        [
            item
            for item in periods
            if (item.get("axis_id"), item.get("period_id")) in slots
        ],
    )
    den_owners = {key: _binding_id(owner) for key, owner in owners.items()}
    return den_series, (den_openings, den_owners, owners)


def choose_turnover(
    *,
    metric,
    facts,
    bindings,
    periods,
    aligned,
    primaries,
    keys,
    window,
    ordered,
    period,
    axis,
    home_name,
    book,
    sign_convention,
    payment_terms,
    opening_end,
    window_name,
    inputs,
    series,
    basis,
    sheet,
    earlier,
    borrowed_rows,
    axis_series,
    opening_values,
    opening_owners,
    before_primary,
    stock_binding_key,
    opening_rows,
    first_forecast,
    marker,
    held_problem,
    held_message,
    scale_assumed,
) -> dict:
    numerator_series = series
    numerator_alias = None
    numerator_binding = _binding_id(primaries["cogs"])
    fold_basis = basis
    den_series = axis_series
    den_openings = opening_values
    den_owners = opening_owners
    den_rows = borrowed_rows
    den_periods = ordered if before_primary is not None else periods
    cited_stock = stock_binding_key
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
        return {
            "stop": _line(
                metric,
                period,
                None,
                "not_computed",
                flow_problem,
                inputs,
                window,
                message=_FLOW_REASONS.get(flow_problem),
            ),
            "scale_assumed": scale_assumed,
        }
    if chosen is not None:
        (
            rekeyed,
            numerator_alias,
            numerator_binding,
            chosen_row,
            keys,
            window,
            row_basis,
        ) = chosen
        fold_basis = {**basis, "cogs": row_basis}
        numerator_series = {**series, "cogs": rekeyed}
        if sheet:
            den_series, rebuilt = _turnover_sheet_stock(
                facts,
                periods,
                aligned,
                primaries,
                home_name,
                book,
                earlier,
                axis,
                axis_series,
                borrowed_rows,
                opening_rows,
                chosen_row,
            )
            if rebuilt is not None:
                den_openings, den_owners, den_rows = rebuilt
    elif held_problem:
        return {
            "stop": _line(
                metric,
                period,
                None,
                "not_computed",
                held_problem,
                inputs,
                window,
                message=held_message,
            ),
            "scale_assumed": scale_assumed,
        }
    elif (
        len(span_periods) == len(keys)
        and _rekey_flow(
            primaries["cogs"],
            facts,
            periods,
            aligned,
            span_periods,
            keys,
            False,
        )
        is not None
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
            return {
                "stop": _line(
                    metric,
                    period,
                    None,
                    "not_computed",
                    issue,
                    inputs,
                    window,
                    message=_FLOW_REASONS.get(issue),
                ),
                "scale_assumed": scale_assumed,
            }
        if sheet:
            scale_assumed = True
    elif all(key in (series.get("cogs") or {}) for key in keys):
        return {
            "stop": _line(
                metric,
                period,
                None,
                "not_computed",
                "window_dates",
                inputs,
                window,
                message=_FLOW_REASONS["window_dates"],
            ),
            "scale_assumed": scale_assumed,
        }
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
        return {
            "stop": _line(
                metric,
                period,
                None,
                "not_computed",
                stock_problem,
                inputs,
                window,
                message={
                    "incomparable_inputs": _STOCK_DISAGREE,
                    "ambiguous_stock": _AMBIGUOUS_STOCK,
                }.get(stock_problem)
                or _FLOW_REASONS.get(stock_problem),
            ),
            "scale_assumed": scale_assumed,
        }
    if picked is not None:
        den_series = {**den_series, home_name: picked[0]}
        if picked[1] is not None:
            cited_stock = picked[1]
        den_owners = {**den_owners, **picked[2]}
        den_rows = {**den_rows, **picked[3]}
        den_periods = periods
    return {
        "keys": keys,
        "window": window,
        "numerator_series": numerator_series,
        "numerator_alias": numerator_alias,
        "numerator_binding": numerator_binding,
        "fold_basis": fold_basis,
        "den_series": den_series,
        "den_openings": den_openings,
        "den_owners": den_owners,
        "den_rows": den_rows,
        "den_periods": den_periods,
        "cited_stock": cited_stock,
        "scale_assumed": scale_assumed,
    }


__all__ = ["choose_turnover"]
