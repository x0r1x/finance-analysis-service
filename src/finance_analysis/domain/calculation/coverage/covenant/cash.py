"""Денежный ковенантный DSCR."""

from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal
from itertools import pairwise
from typing import Any

from finance_analysis.domain.calculation.composed_ratio.fold import line as _line
from finance_analysis.domain.calculation.composed_ratio.fold import refused as _refused
from finance_analysis.domain.calculation.coverage.engine.cover_metrics import (
    grain_months,
)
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
    SCALE_UNCONFIRMED,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import sums as _sums
from finance_analysis.domain.calculation.plan.metric_contract import (
    BoundInputs,
    implements,
)
from finance_analysis.domain.mapping import (
    aligned_keys,
    unconfirmed_scale,
)
from finance_analysis.domain.mapping import assume_sheet_units as _assume_sheet_units
from finance_analysis.domain.mapping import axes_of as _axes_of
from finance_analysis.domain.mapping import component_cells as _component_cells
from finance_analysis.domain.mapping import flow_basis as _flow_basis
from finance_analysis.domain.mapping import primaries as _primaries
from finance_analysis.domain.mapping.rows.fact_reading import payment as _payment

_CASH_OTHER = "other_financial_debt_service"


_CASH_CORE = ("operating_cash_flow", "interest_paid", "capex", "principal")


_CAPITALIZED_INTEREST = re.compile(r"(?<!\d)4224(?!\d)")


CAPITALIZED_INTEREST = (
    "Проценты в стоимости инвестиционного актива, в надбавку к OCF не входят."
)


# shortcut: год i — календарный год по дате конца периода, другой финансовый год — когда в книге появится дата закрытия года
PARTIAL_YEAR = "Год i неполный: нет непрерывных двенадцати месяцев до 31 декабря. Коэффициент не рассчитан."


@implements(
    "dscr",
    "dscr.cash_covenant",
    implementation_version="dscr.cash_covenant@1",
    inputs=(*_CASH_CORE, _CASH_OTHER),
)
def cash_covenant_dscr(
    *,
    facts: list[dict],
    bindings: list[dict],
    periods: list[dict],
    sign_convention: str = "outflow_negative",
    marker_class: str | None = None,
    absent: frozenset[str] = frozenset(),
    plan: Any | None = None,
    _inside: bool = False,
) -> dict:
    """Кассовый DSCR года i. OCF со знаком, остальные входы — модули платежей.

    `debt_service` в знаменатель не входит. Выплата по прочей финансовой
    задолженности входит в этот состав. Нет строки, строка неоднозначна или
    стоит `concept.absent` — это missing_input, не ноль и не посчитанный
    коэффициент. Неполный календарный год не считается.
    """

    if plan is not None:
        from finance_analysis.domain.calculation.plan.resolved_plan import (
            bindings_for_plan,
        )

        bindings = list(bindings_for_plan(bindings, plan))
    if not _inside:
        from finance_analysis.domain.calculation.plan.execution_branches import (
            CASH,
            run_branch,
        )

        return run_branch(
            CASH,
            {},
            facts,
            bindings,
            lambda: _CASH_IMPL(
                facts=facts,
                bindings=bindings,
                periods=periods,
                sign_convention=sign_convention,
                marker_class=marker_class,
                absent=absent,
                plan=None,
                _inside=True,
            ),
            periods=periods,
        )
    known = _primaries(bindings, absent)
    needed = (*_CASH_CORE, _CASH_OTHER)
    missing = _missing("dscr", bindings, needed, absent)
    if missing:
        needs = missing.get("needs_input") or []
        subject = str(needs[0].get("subject") or "") if needs else ""
        if subject == _CASH_OTHER or _CASH_OTHER in (
            missing.get("missing_inputs") or []
        ):
            missing = {**missing, "status": "missing_input"}
        note = _capitalized_interest(bindings)
        if note:
            missing["warnings"] = [*missing["warnings"], note]
        return missing
    primaries = BoundInputs(needed, known)
    inputs = list(needed)
    from finance_analysis.domain.calculation.plan.execution_branches import claim

    for name in inputs:
        claim(name)
    if unconfirmed_scale(facts, [primaries[name] for name in inputs]):
        return _refused("dscr", periods, "scale_unconfirmed", SCALE_UNCONFIRMED, inputs)
    if len({_flow_basis(primaries[name]) for name in inputs}) > 1:
        return _refused("dscr", periods, "basis_mismatch", MIXED_BASIS, inputs)
    warnings: list[dict] = []
    note = _capitalized_interest(bindings)
    if note:
        warnings.append(note)
    sheet = _assume_sheet_units(facts, [primaries[name] for name in inputs], warnings)
    aligned = aligned_keys(periods)
    series = {
        name: _sums(facts, primaries[name], aligned, periods, sheet=sheet)
        for name in inputs
    }
    rows = []
    for axis in sorted(_axes_of(facts, primaries["operating_cash_flow"])):
        ordered = _ordered(periods, axis)
        for window, problem in _cash_spans(ordered):
            anchor = window[-1]
            marker = anchor.get("marker_class")
            if marker_class and marker and marker != marker_class:
                continue
            keys = [
                aligned.get((axis, item["period_id"]), (axis, item["period_id"]))
                for item in window
            ]
            window_ids = [item["period_id"] for item in window]
            if problem:
                message = PARTIAL_YEAR if problem == "partial_window" else None
                rows.append(
                    _line(
                        "dscr",
                        anchor,
                        None,
                        "not_computed",
                        problem,
                        inputs,
                        window_ids,
                        message=message,
                    )
                )
                continue
            numerator = _cash_numerator(keys, series, sign_convention)
            denominator = _cash_denominator(
                keys, series, sign_convention, include_other=True
            )
            if numerator is None or denominator is None:
                rows.append(
                    _line(
                        "dscr",
                        anchor,
                        None,
                        "missing_input",
                        "no_binding",
                        inputs,
                        window_ids,
                    )
                )
                continue
            if denominator == 0:
                rows.append(
                    _line(
                        "dscr",
                        anchor,
                        None,
                        "no_debt_service",
                        "zero_denominator",
                        inputs,
                        window_ids,
                    )
                )
                continue
            line = _line(
                "dscr",
                anchor,
                _ratio(numerator, denominator),
                "computed",
                None,
                inputs,
                window_ids,
            )
            line["components"] = {
                name: _component_cells(facts, primaries[name], window)
                for name in inputs
            }
            line["variant"] = "cash_covenant"
            rows.append(line)
    status = "succeeded"
    message = None
    if rows and not any(row["status"] == "computed" for row in rows):
        if any(row.get("reason") == "partial_window" for row in rows):
            status = "partial_window"
            message = PARTIAL_YEAR
        elif any(
            row.get("reason") in {"no_period_dates", "grain_unknown"} for row in rows
        ):
            status = "not_computed"
    result = {
        "metric": "dscr",
        "rows": rows,
        "needs_input": [],
        "warnings": warnings,
        "status": status,
    }
    if message:
        result["message"] = message
    return result


_CASH_IMPL = cash_covenant_dscr


def _capitalized_interest(bindings: list[dict]) -> dict | None:
    for row in bindings:
        blob = " ".join(
            str(row.get(key) or "") for key in ("label", "label_path_text", "code")
        )
        if _CAPITALIZED_INTEREST.search(blob):
            return {
                "code": "capitalized_interest",
                "params": {"message": CAPITALIZED_INTEREST, "code": "4224"},
            }
    return None


def _cash_spans(ordered: list[dict]) -> list[tuple[list[dict], str | None]]:
    if not ordered:
        return []
    months = {grain_months(item.get("grain")) for item in ordered}
    if len(months) != 1 or None in months:
        return [(ordered[-1:], "grain_unknown")]
    span = next(iter(months))
    if span is not None and span >= 12:
        return [([item], None) for item in ordered]
    if any(
        item.get("period_start") is None or item.get("period_end") is None
        for item in ordered
    ):
        return [(ordered[-1:], "no_period_dates")]
    groups: dict[int, list[dict]] = {}
    for item in ordered:
        groups.setdefault(item["period_end"].year, []).append(item)
    found = []
    for year in sorted(groups):
        items = sorted(
            groups[year],
            key=lambda item: (item["period_end"], int(item.get("period_index") or 0)),
        )
        problem = None
        if items[0]["period_start"] != date(year, 1, 1) or items[-1][
            "period_end"
        ] != date(year, 12, 31):
            problem = "partial_window"
        else:
            for before, after in pairwise(items):
                if before["period_end"] + timedelta(days=1) != after["period_start"]:
                    problem = "partial_window"
                    break
        found.append((items, problem))
    return found


def _cash_numerator(keys, series: dict, convention: str) -> Decimal | None:
    earned = _cash_signed(keys, series, "operating_cash_flow")
    paid = _cash_paid(keys, series, "interest_paid", convention)
    spent = _cash_paid(keys, series, "capex", convention)
    if earned is None or paid is None or spent is None:
        return None
    return earned + paid - spent


def _cash_denominator(
    keys, series: dict, convention: str, *, include_other: bool
) -> Decimal | None:
    principal = _cash_paid(keys, series, "principal", convention)
    paid = _cash_paid(keys, series, "interest_paid", convention)
    if principal is None or paid is None:
        return None
    total = principal + paid
    if not include_other:
        return total
    other = _cash_paid(keys, series, _CASH_OTHER, convention)
    if other is None:
        return None
    return total + other


def _cash_signed(keys, series: dict, name: str) -> Decimal | None:
    total = Decimal(0)
    values = series[name]
    for key in keys:
        if key not in values:
            return None
        total += values[key]
    return total


def _cash_paid(keys, series: dict, name: str, convention: str) -> Decimal | None:
    total = Decimal(0)
    values = series[name]
    for key in keys:
        if key not in values:
            return None
        total += _payment(values[key], convention)
    return total
