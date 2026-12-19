"""Свёртка числителя и знаменателя одной строки составного коэффициента."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from finance_analysis.domain.calculation.coverage.engine.cover_metrics import (
    ratio as _ratio,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import (
    PARTIAL_DENOMINATOR,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import step as _step
from finance_analysis.domain.mapping import SCALE_ASSUMED
from finance_analysis.domain.mapping import component_cells as _component_cells

from .calculation.escrow import escrow_coverage_book as _escrow_coverage_book
from .calculation.windows import turnover_currency_issue as _turnover_currency_issue
from .composed_messages import AMBIGUOUS_STOCK as _AMBIGUOUS_STOCK
from .composed_messages import POSITIVE_DENOMINATOR as _POSITIVE_DENOMINATOR_METRICS
from .composed_messages import same_end as _same_end
from .fold import STATEMENT_TRACE_METRICS
from .fold import assembly_refs as _assembly_refs
from .fold import fold_side as _fold_side
from .fold import line as _line
from .fold import missing_ytd_steps as _missing_ytd_steps
from .fold import operand_refs as _operand_refs
from .fold import record_period as _record_period
from .fold import series_present as _series_present


def fold_period_row(
    *,
    metric,
    formula,
    facts,
    periods,
    ordered,
    period,
    keys,
    window,
    inputs,
    aggregations,
    sign_convention,
    marker,
    book,
    primaries,
    series,
    basis,
    num_names,
    den_names,
    num_default,
    shared,
    payment_terms,
    aligned,
    numerator_stock,
    absent_message,
    flow_ltm,
    turnover,
    numerator_series,
    numerator_alias,
    numerator_binding,
    fold_basis,
    den_series,
    den_openings,
    den_owners,
    den_rows,
    den_periods,
    cited_stock,
    opening_end,
    first_forecast,
    selected_facts,
) -> dict:
    num_terms: list[dict[str, str | int | Decimal]] | None = (
        [] if book is not None else None
    )
    den_terms: list[dict[str, str | int | Decimal]] | None = (
        [] if book is not None else None
    )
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
        opening_values=den_openings
        if (
            first_forecast is not None
            and opening_end == first_forecast - timedelta(days=1)
            and marker not in {"actual", "estimate"}
        )
        else None,
        terms=den_terms,
    )
    fold_problem = num_fold or den_fold
    if fold_problem:
        text = _AMBIGUOUS_STOCK if fold_problem == "ambiguous_stock" else None
        return _line(
            metric,
            period,
            None,
            "not_computed",
            fold_problem,
            inputs,
            window,
            message=text,
        )
    if (
        numerator_stock
        and numerator is None
        and not _series_present(keys, series, num_names)
    ):
        return _line(
            metric,
            period,
            None,
            "input_absent",
            "input_absent",
            inputs,
            window,
            message=absent_message,
        )
    if numerator is None or denominator is None:
        if book is not None and metric in STATEMENT_TRACE_METRICS:
            missing_steps = _missing_ytd_steps(book, keys, inputs, basis, aggregations)
            if missing_steps:
                _record_period(
                    book,
                    period,
                    "missing_input",
                    "no_binding",
                    None,
                    None,
                    None,
                    missing_steps,
                    window,
                )
        return _line(
            metric, period, None, "missing_input", "no_binding", inputs, window
        )
    if den_used and den_used[0][1] in den_owners:
        opening_key = den_used[0][1]
        picks = [
            (den_rows[opening_key], opening_key),
            *((primaries[concept], key) for concept, key in (*den_used[1:], *num_used)),
        ]
        if reason := _turnover_currency_issue(picks[0], picks[1:], selected_facts):
            return _line(metric, period, None, "not_computed", reason, inputs, window)
    steps: list = []
    num_refs = _assembly_refs(
        steps,
        book,
        period,
        aligned,
        num_used,
        "numerator",
        binding_key=numerator_binding,
        key_alias=numerator_alias,
    )
    _step(steps, "numerator_assembly", num_refs, numerator, terms=num_terms)
    numerator_step = steps[-1].step_id
    den_refs = _assembly_refs(
        steps,
        book,
        period,
        aligned,
        den_used,
        "denominator",
        binding_key=cited_stock,
        binding_by_key=den_owners,
    )
    _step(steps, "denominator_assembly", den_refs, denominator, terms=den_terms)
    if denominator == 0:
        status = "no_debt_service" if metric == "dscr" else "missing_input"
        _record_period(
            book,
            period,
            status,
            "zero_denominator",
            None,
            numerator,
            denominator,
            steps,
            window,
        )
        return _line(metric, period, None, status, "zero_denominator", inputs, window)
    if denominator < 0 and metric in _POSITIVE_DENOMINATOR_METRICS:
        _record_period(
            book,
            period,
            "not_computed",
            "negative_denominator",
            None,
            numerator,
            denominator,
            steps,
            window,
        )
        return _line(
            metric, period, None, "not_computed", "negative_denominator", inputs, window
        )
    value = _ratio(numerator, denominator)
    _step(
        steps, "ratio", (f"step:{numerator_step}", f"step:{steps[-1].step_id}"), value
    )
    _record_period(
        book, period, "computed", None, value, numerator, denominator, steps, window
    )
    line = _line(metric, period, value, "computed", None, inputs, window)
    if turnover and book is not None:
        line["components"] = {
            operand: [
                ref.removeprefix("cell:")
                for ref in _operand_refs(book, period, operand)
                if ref.startswith("cell:")
            ]
            for operand in ("numerator", "denominator")
        }
    if metric == "net_debt_ebitda":
        used = (
            [period]
            if flow_ltm
            else [item for item in ordered if item["period_id"] in set(window or [])]
        )
        line["components"] = {
            name: _component_cells(facts, primaries[name], _same_end(periods, period))
            for name in num_names
        }
        line["components"].update(
            {
                name: _component_cells(facts, primaries[name], used or [period])
                for name in den_names
            }
        )
    return line


def composed_status(
    *,
    metric: str,
    rows: list[dict],
    warnings: list[dict],
    facts: list[dict],
    bindings: list[dict],
    periods: list[dict],
    absent: frozenset[str],
    numerator_stock: bool,
    window_name: str,
    absent_message: str,
    roll: bool,
    scale_assumed: bool,
) -> dict:
    if scale_assumed:
        warnings.append({"code": "scale_assumed", "params": {"message": SCALE_ASSUMED}})
    if metric == "escrow_coverage":
        warnings.extend(
            _escrow_coverage_book(rows, facts, bindings, periods, absent, warnings)
        )
    status = "succeeded"
    message = None
    stock_absent = (
        numerator_stock
        and window_name == "LTM"
        and any(row["status"] == "input_absent" for row in rows)
    )
    if stock_absent and not any(row["status"] == "computed" for row in rows):
        status = "input_absent"
        message = next(
            (row.get("message") for row in rows if row.get("message")), absent_message
        )
    elif roll and rows and not any(row["status"] == "computed" for row in rows):
        if any(row.get("reason") == "partial_window" for row in rows):
            status = "partial_window"
            message = PARTIAL_DENOMINATOR
    elif any(row.get("reason") == "ambiguous_stock" for row in rows) and not any(
        row["status"] == "computed" for row in rows
    ):
        status = "not_computed"
        message = _AMBIGUOUS_STOCK
    elif any(
        row.get("reason")
        in {
            "not_folded",
            "aggregation_unknown",
            "stock_boundaries_absent",
            "negative_denominator",
        }
        for row in rows
    ) and not any(row["status"] == "computed" for row in rows):
        status = "not_computed"
    result = {
        "metric": metric,
        "rows": rows,
        "needs_input": [],
        "warnings": warnings,
        "status": status,
    }
    if message:
        result["message"] = message
    return result


__all__ = ["composed_status", "fold_period_row"]
