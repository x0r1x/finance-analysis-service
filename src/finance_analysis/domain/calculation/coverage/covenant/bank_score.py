"""bank score."""

from __future__ import annotations

from decimal import Decimal

from finance_analysis.domain.calculation.composed_ratio.fold import line as _line
from finance_analysis.domain.calculation.coverage.engine.cover_metrics import (
    grain_months,
)
from finance_analysis.domain.calculation.coverage.engine.cover_metrics import (
    ordered as _ordered,
)
from finance_analysis.domain.calculation.coverage.engine.cover_metrics import (
    ratio as _ratio,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import sums as _sums
from finance_analysis.domain.mapping import aligned_keys
from finance_analysis.domain.mapping import axes_of as _axes_of
from finance_analysis.domain.mapping.rows.fact_reading import payment as _payment
from finance_analysis.domain.periods import basis_of

from .bank_fiscal import FISCAL_REASONS as _FISCAL_REASONS
from .bank_fiscal import QUARTER_LABEL as _QUARTER_LABEL
from .bank_fiscal import concept_amount as _concept_amount
from .bank_lease import DEP_PERIOD as _DEP_PERIOD
from .bank_lease import ask as _ask
from .bank_lease import denominator as _denominator
from .bank_lease import depreciation_grain_mismatch as _depreciation_grain_mismatch
from .bank_lease import sign_name as _sign_name


def _bank_scored(
    formula,
    names,
    warnings,
    dep_grains,
    mode,
    profile,
    primaries,
    facts,
    periods,
    sign_convention,
    marker_class,
):
    bases = {basis_of(primaries[name])[0] for name in names}
    if len(bases) != 1:
        return _ask("icr", "period_basis", "basis_mismatch")
    basis = bases.pop()
    if basis == "unknown":
        return _ask("icr", "period_basis", "basis_mismatch")
    aligned = aligned_keys(periods)
    raw = basis in {"ytd", "ltm"}
    series = {
        name: _sums(facts, primaries[name], aligned, None if raw else periods)
        for name in dict.fromkeys(names)
    }
    home_name = formula.denominator.plus[0]
    attested_axis = None
    attested_period = None
    if mode == "in_interest":
        evidence = _denominator(profile) or {}
        axis_name = str(evidence.get("axis") or "").strip()
        period_name = str(evidence.get("period") or "").strip()
        if axis_name != "each":
            attested_axis = axis_name
        if period_name != "each":
            attested_period = period_name
    rows = []
    for axis in sorted(_axes_of(facts, primaries[home_name])):
        ordered = _ordered(periods, axis)
        for period in ordered:
            marker = period.get("marker_class")
            if marker_class and marker and marker != marker_class:
                continue
            if attested_axis is not None and period.get("axis_id") != attested_axis:
                rows.append(
                    _line(
                        "icr",
                        period,
                        None,
                        "needs_input",
                        "denominator_axis",
                        names,
                        "LTM",
                        variant="bank",
                    )
                )
                continue
            if (
                attested_period is not None
                and period.get("period_id") != attested_period
            ):
                rows.append(
                    _line(
                        "icr",
                        period,
                        None,
                        "needs_input",
                        "denominator_period",
                        names,
                        "LTM",
                        variant="bank",
                    )
                )
                continue
            if dep_grains is not None and any(
                _depreciation_grain_mismatch(grains, period) for grains in dep_grains
            ):
                rows.append(
                    _line(
                        "icr",
                        period,
                        None,
                        "not_computed",
                        "depreciation_period_mismatch",
                        names,
                        "LTM",
                        variant="bank",
                        message=_DEP_PERIOD,
                    )
                )
                continue
            number, den, reason = _bank_pair(
                formula, series, period, ordered, aligned, basis, sign_convention
            )
            if reason == "partial_window" and basis != "ytd":
                rows.append(
                    _line(
                        "icr",
                        period,
                        None,
                        "not_computed",
                        "partial_window",
                        names,
                        "LTM",
                        variant="bank",
                    )
                )
                continue
            if number is None or den is None:
                published = reason if reason in _FISCAL_REASONS else "needs_input"
                rows.append(
                    _line(
                        "icr",
                        period,
                        None,
                        "needs_input",
                        published,
                        names,
                        "LTM",
                        variant="bank",
                    )
                )
                continue
            if den == 0:
                rows.append(
                    _line(
                        "icr",
                        period,
                        None,
                        "missing_input",
                        "no_interest",
                        names,
                        "LTM",
                        variant="bank",
                        ebitda_sign=_sign_name(number),
                    )
                )
                continue
            if den < 0:
                rows.append(
                    _line(
                        "icr",
                        period,
                        None,
                        "not_computed",
                        "invalid_denominator",
                        names,
                        "LTM",
                        variant="bank",
                    )
                )
                continue
            value = _ratio(number, den)
            row = _line(
                "icr", period, value, "computed", None, names, "LTM", variant="bank"
            )
            if number <= 0:
                warnings.append(
                    {
                        "code": "negative_numerator",
                        "params": {
                            "period_id": period["period_id"],
                            "ebitda_sign": _sign_name(number),
                        },
                    }
                )
            rows.append(row)
            step = _bank_pair(
                formula,
                series,
                period,
                ordered,
                aligned,
                basis,
                sign_convention,
                quarter=True,
            )
            if (
                grain_months(period.get("grain")) == 3
                and basis != "ltm"
                and step[0] is not None
                and step[1] not in (None, 0)
                and step[1] > 0
            ):
                rows.append(
                    _line(
                        "icr",
                        period,
                        _ratio(step[0], step[1]),
                        "computed",
                        None,
                        names,
                        "period",
                        variant="quarter_reference",
                        message=_QUARTER_LABEL,
                    )
                )
    ltm = [row for row in rows if row.get("variant") == "bank"]
    status = "succeeded"
    if ltm and not any(row["status"] == "computed" for row in ltm):
        if any(row["status"] == "needs_input" for row in ltm):
            status = "needs_input"
        elif any(row.get("reason") == "no_interest" for row in ltm):
            status = "missing_input"
        elif any(
            row.get("reason") in {"invalid_denominator", "depreciation_period_mismatch"}
            for row in ltm
        ):
            status = "not_computed"
        elif any(row.get("reason") == "partial_window" for row in ltm):
            status = "partial_window"
    return {
        "metric": "icr",
        "rows": rows,
        "needs_input": [],
        "warnings": warnings,
        "status": status,
    }


def _bank_pair(
    formula, series, period, ordered, aligned, basis, sign, *, quarter: bool = False
):
    parts = {}
    names = (
        *formula.numerator.plus,
        *formula.numerator.minus,
        *formula.denominator.plus,
        *formula.denominator.minus,
    )
    for name in dict.fromkeys(names):
        value, problem = _concept_amount(
            name, series, period, ordered, aligned, basis, quarter
        )
        if value is None:
            if problem in _FISCAL_REASONS:
                return None, None, problem
            return (
                None,
                None,
                "partial_window" if basis != "ytd" and not quarter else "needs_input",
            )
        parts[name] = value
    number = Decimal(0)
    for name in formula.numerator.plus:
        number += parts[name]
    for name in formula.numerator.minus:
        number -= parts[name]
    den = Decimal(0)
    for name in formula.denominator.plus:
        den += _payment(parts[name], sign)
    for name in formula.denominator.minus:
        den -= _payment(parts[name], sign)
    return number, den, None


bank_pair = _bank_pair


bank_scored = _bank_scored

__all__ = [
    "bank_pair",
    "bank_scored",
]
