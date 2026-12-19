"""Подготовка входов составного коэффициента: определение, план, ряды и окно."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from finance_analysis.domain.calculation.coverage.engine.metrics import sums as _sums
from finance_analysis.domain.mapping import (
    aligned_keys,
)
from finance_analysis.domain.mapping import assume_sheet_units as _assume_sheet_units
from finance_analysis.domain.mapping import axes_of as _axes_of
from finance_analysis.domain.mapping import scale_policy as _scale_policy
from finance_analysis.domain.model_types import Composed
from finance_analysis.domain.periods import basis_of

from .calculation.windows import borrowed_openings as _borrowed_openings
from .calculation.windows import earlier_inventory as _earlier_inventory
from .calculation.windows import opening_rows as _opening_rows
from .calculation.windows import turnover_selected_facts as _turnover_selected_facts
from .calculation.windows import usable_openings as _usable_openings
from .composed_admit import admit_composed
from .composed_messages import AVERAGE_STOCK as _AVERAGE_STOCK_METRICS
from .composed_messages import EBITDA_STOCK
from .composed_messages import stock_message as _stock_message
from .fold import all_last as _all_last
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

    admitted = admit_composed(
        metric,
        formula,
        facts=facts,
        bindings=bindings,
        periods=periods,
        sign_convention=sign_convention,
        marker_class=marker_class,
        absent=absent,
        profile=profile,
        aggregations=aggregations,
        plan=plan,
        definition=definition,
        outflows=outflows,
        slots=slots,
        book=book,
    )
    if "stop" in admitted:
        return admitted
    formula = admitted["formula"]
    primaries = admitted["primaries"]
    inputs = admitted["inputs"]
    needed = admitted["needed"]
    unbound = admitted["unbound"]
    cogs_turnover = admitted["cogs_turnover"]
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
    home_name = (
        formula.denominator.plus[0]
        if formula.denominator.plus
        else formula.denominator.minus[0]
    )
    shared = frozenset(formula.numerator.plus) & frozenset(formula.denominator.plus)
    payment_terms = formula.payment_terms
    rows: list[object] = []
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
            metric,
            bindings,
            primaries,
            absent,
            plan,
            home_name,
            flow_name,
        )
        earlier = _earlier_inventory(
            facts,
            periods,
            opening_rows,
            primaries,
            home_axes,
            sheet,
            home_name,
            flow_name,
        )
        prepared, ambiguous = _usable_openings(
            facts,
            opening_rows,
            primaries[flow_name],
            periods,
            aligned,
            sheet,
            book,
            home_name,
        )
        borrowed_stock, borrowed_rows, borrowed_slots = _borrowed_openings(
            series.get(home_name) or {},
            prepared,
            ambiguous,
        )
        borrowed_calendar = [
            item
            for item in periods
            if (item["axis_id"], item["period_id"]) in borrowed_slots
        ]
    selected_facts = (
        _turnover_selected_facts(facts, aligned, sheet) if borrowed_rows else {}
    )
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
