"""Period rows of a coverage ratio."""

from __future__ import annotations

from decimal import localcontext

from finance_analysis.domain.calculation.coverage.engine.coverage import (
    is_coverage_test_period,
)
from finance_analysis.domain.calculation.evidence.calculation_evidence import (
    TransformationStep,
)
from finance_analysis.domain.mapping import component_cells as _component_cells
from finance_analysis.domain.mapping.rows.fact_reading import payment as _payment
from finance_analysis.domain.mapping.rows.fact_reading import row as _row

from .metrics_ratio import RATIO, quantize_ratio
from .metrics_trace import adopt as _adopt
from .metrics_trace import adopt_side as _adopt_side
from .metrics_trace import cell_roles as _cell_roles
from .metrics_trace import denominator_names as _denominator_names
from .metrics_trace import exclusion as _exclusion
from .metrics_trace import numerator_steps as _numerator_steps
from .metrics_trace import origin_refs as _origin_refs
from .metrics_trace import period_steps as _period_steps
from .metrics_trace import remember as _remember
from .metrics_trace import skipped_restatement as _skipped_restatement
from .metrics_trace import step as _step


def coverage_period_rows(
    *,
    metric,
    facts,
    primaries,
    periods,
    aligned,
    home,
    numerator,
    denominator,
    numerator_name,
    denominator_name,
    fallback_parts,
    sign_convention,
    period_phase,
    explicit_phases,
    marker_class,
    book,
):
    rows = []
    for period in periods:
        axis, period_id = period["axis_id"], period["period_id"]
        if axis not in home:
            _remember(book, period, "skipped", "axis_not_home", ())
            continue
        key = aligned.get((axis, period_id), (axis, period_id))
        excluded = _exclusion(book, key)
        # shortcut: период без числителя или знаменателя пропускается, ноль вместо факта не подставляется
        if key not in denominator or key not in numerator:
            if excluded is not None:
                skipped_steps: list[TransformationStep] = []
                _skipped_restatement(skipped_steps, book, excluded, aligned)
                concept = excluded.get("concept")
                operand = "numerator" if concept == numerator_name else "denominator"
                cells = tuple(excluded.get("current_cells") or ()) + tuple(
                    excluded.get("previous_cells") or ()
                )
                _adopt(
                    book,
                    period,
                    aligned,
                    (),
                    {(concept, cell): operand for cell in cells},
                )
                _remember(
                    book, period, "skipped", "previous_ytd_missing", skipped_steps
                )
            else:
                _remember(book, period, "skipped", "missing_side", ())
            continue
        den = denominator[key]
        payment = _payment(den, sign_convention)
        phase = period_phase.get((axis, period_id))
        if phase is None:
            phase = period_phase.get((axis, period.get("period_key_base") or period_id))
        marker = period.get("marker_class")
        if marker_class and marker and marker != marker_class:
            _remember(book, period, "skipped", "marker_mismatch", ())
            continue
        if metric == "dscr" and not is_coverage_test_period(
            debt_service_nonzero=payment != 0,
            phase=phase,
            explicit_phases=explicit_phases,
        ):
            # Ноль — использование знаменателя. Ненулевой платёж, который фаза исключила, — роль eligibility.
            _adopt_side(
                book,
                period,
                aligned,
                _denominator_names(denominator_name, fallback_parts),
                {key},
                "denominator" if payment == 0 else "eligibility",
            )
            _remember(book, period, "skipped", "not_coverage_test_period", ())
            continue
        steps: list[TransformationStep] = []
        if book is not None:
            steps = _period_steps(
                book,
                key=key,
                aligned=aligned,
                denominator_name=denominator_name,
                den=den,
                payment=payment,
                sign_convention=sign_convention,
            )
        if payment == 0:
            _adopt_side(
                book,
                period,
                aligned,
                _denominator_names(denominator_name, fallback_parts),
                {key},
                "denominator",
            )
            rows.append(
                _row(
                    metric,
                    period,
                    None,
                    "no_debt_service" if metric == "dscr" else "missing_input",
                    "zero_denominator",
                )
            )
            _remember(
                book,
                period,
                "no_debt_service" if metric == "dscr" else "missing_input",
                "zero_denominator",
                steps,
                denominator=payment,
            )
            continue
        num = numerator[key]
        with localcontext() as ctx:
            ctx.prec = 38
            ctx.rounding = "ROUND_HALF_EVEN"
            raw_ratio = num / payment
            value = quantize_ratio(raw_ratio)
        if book is not None:
            den_terminal = (
                (f"step:{steps[-1].step_id}",)
                if steps
                else _origin_refs(book, denominator_name, key)
            )
            start = len(steps)
            _numerator_steps(steps, book, numerator_name, key, aligned, num)
            num_terminal = (
                (f"step:{steps[-1].step_id}",)
                if len(steps) > start
                else _origin_refs(book, numerator_name, key)
            )
            _step(
                steps,
                "division",
                tuple(dict.fromkeys((*num_terminal, *den_terminal))),
                raw_ratio,
                numerator=num,
                denominator=payment,
            )
            if value != raw_ratio:
                _step(
                    steps,
                    "quantization",
                    (f"step:{steps[-1].step_id}",),
                    value,
                    precision=38,
                    quantum=RATIO,
                    rounding="ROUND_HALF_EVEN",
                )
            roles = {numerator_name: "numerator"}
            slots = [("numerator", numerator_name, {key})]
            if fallback_parts is None:
                roles[denominator_name] = "denominator"
                slots.append(("denominator", denominator_name, {key}))
            else:
                roles[fallback_parts[0]] = "denominator"
                roles["principal"] = "denominator"
                slots.append(("denominator", fallback_parts[0], {key}))
                slots.append(("denominator", "principal", {key}))
            _adopt(book, period, aligned, tuple(slots), _cell_roles(book, roles, {key}))
        built = _row(metric, period, value, "computed", None)
        built["components"] = {
            numerator_name: _component_cells(
                facts, primaries[numerator_name], [period]
            ),
            denominator_name: _component_cells(
                facts, primaries[denominator_name], [period]
            ),
        }
        if fallback_parts is not None:
            built["components"]["principal"] = _component_cells(
                facts, primaries["principal"], [period]
            )
        rows.append(built)
        _remember(
            book,
            period,
            "computed",
            None,
            steps,
            value=value,
            numerator=num,
            denominator=payment,
        )
    return rows
