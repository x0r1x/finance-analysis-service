"""Маржа периода и её след."""

from __future__ import annotations

from finance_analysis.domain.calculation.composed_ratio.gross_margin_pair import (
    select_gross_margin_pairs,
)
from finance_analysis.domain.calculation.coverage.engine.cover_metrics import (
    ordered as _ordered,
)
from finance_analysis.domain.calculation.coverage.engine.cover_metrics import (
    ratio as _ratio,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import (
    SCALE_UNCONFIRMED,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import step as _step
from finance_analysis.domain.calculation.coverage.engine.metrics import sums as _sums
from finance_analysis.domain.calculation.evidence.calculation_evidence import (
    EvidenceBook,
)
from finance_analysis.domain.mapping import aligned_keys
from finance_analysis.domain.mapping import assume_sheet_units as _assume_sheet_units
from finance_analysis.domain.periods import basis_of

from ..fold import STATEMENT_TRACE_METRICS
from ..fold import assembly_refs as _assembly_refs
from ..fold import fold_side as _fold_side
from ..fold import line as _line
from ..fold import missing_ytd_steps as _missing_ytd_steps
from ..fold import record_period as _record_period
from ..fold import refused as _refused
from ..fold import span as _span

_MARGIN_PHRASE = {
    "gross_profit": ("валовой прибыли", "Валовая прибыль", "Валовая маржа"),
    "profit_from_sales": (
        "прибыли от продаж",
        "Прибыль от продаж",
        "Операционная маржа",
    ),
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
    metric,
    numerator_name,
    facts,
    bindings,
    periods,
    absent,
    marker_class,
    slots,
    book,
    formula,
    aggregations,
    sign_convention,
):
    from finance_analysis.domain.calculation.coverage.engine.metrics import (
        warnings_from_slots as _warnings_from_slots,
    )
    from finance_analysis.domain.calculation.plan.fact_note import note_fact

    inputs = [numerator_name, "revenue"]
    messages = _margin_messages(numerator_name)
    selected, problem = select_gross_margin_pairs(
        bindings,
        facts,
        periods,
        absent,
        marker_class,
        numerator=numerator_name,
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
            row = _line(
                metric,
                period,
                None,
                status,
                item.reason,
                inputs,
                window,
                messages.get(item.reason),
            )
            rows.append(row)
            traced.append((item, row, False))
            continue

        assert (
            item.pair is not None
            and item.numerator is not None
            and item.denominator is not None
        )
        sources = {
            "numerator": item.numerator.facts(),
            "denominator": item.denominator.facts(),
        }
        used = sources["numerator"] + sources["denominator"]
        scale_warnings: list[dict] = []
        sheet = _assume_sheet_units(
            used, [item.pair.profit, item.pair.revenue], scale_warnings
        )
        for warning in scale_warnings:
            if warning not in warnings:
                warnings.append(warning)
        for fact in used:
            note_fact(fact)
        denominator = item.denominator.amount(sheet=sheet)
        if denominator == 0:
            row = _line(
                metric,
                period,
                None,
                "missing_input",
                "zero_denominator",
                inputs,
                window,
            )
            rows.append(row)
            traced.append((item, row, sheet))
            continue
        if denominator < 0:
            row = _line(
                metric,
                period,
                None,
                "not_computed",
                "negative_denominator",
                inputs,
                window,
            )
            rows.append(row)
            traced.append((item, row, sheet))
            continue

        value = _ratio(item.numerator.amount(sheet=sheet), denominator)
        components = {
            name: list(
                dict.fromkeys(
                    str(fact["cell_id"]) for fact in observations if fact.get("cell_id")
                )
            )
            for name, observations in sources.items()
        }
        row = _line(
            metric,
            period,
            value,
            "computed",
            None,
            inputs,
            window,
            components=components,
        )
        rows.append(row)
        traced.append((item, row, sheet))

    if book is not None and metric in STATEMENT_TRACE_METRICS:
        folded = _trace_period_margin(
            book,
            metric,
            numerator_name,
            traced,
            facts,
            periods,
            formula,
            aggregations,
            sign_convention,
        )
        for row in rows:
            value = folded.get((row.get("axis_id"), row.get("period_id")))
            if value is not None:
                row["value"] = value

    result = {
        "metric": metric,
        "rows": rows,
        "needs_input": [],
        "warnings": warnings,
        "status": "succeeded",
    }
    if not any(row["status"] == "computed" for row in rows):
        refused = next((row for row in rows if row["status"] == "not_computed"), None)
        if refused is not None:
            result["status"] = "not_computed"
            if "message" in refused:
                result["message"] = refused["message"]
    return result


period_margin = _period_margin


def _trace_period_margin(
    book,
    metric,
    numerator_name,
    traced,
    facts,
    periods,
    formula,
    aggregations,
    sign_convention,
):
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
                facts,
                pair.profit,
                aligned,
                periods,
                sheet=sheet,
                book=scratch,
                concept=numerator_name,
            ),
            "revenue": _sums(
                facts,
                pair.revenue,
                aligned,
                periods,
                sheet=sheet,
                book=scratch,
                concept="revenue",
            ),
        }
        prepared[token] = (scratch, series)
        return prepared[token]

    for item, row, sheet in traced:
        pair = item.pair
        if pair is None or metric not in STATEMENT_TRACE_METRICS:
            continue
        if item.reason not in {
            None,
            "no_binding",
            "zero_denominator",
            "negative_denominator",
        }:
            continue
        if item.reason == "no_binding" and not item.ytd_gap:
            continue
        scratch, series = pair_book(pair, bool(sheet))
        period = item.period
        ordered = _ordered(periods, period["axis_id"])
        keys, window, problem = _span(
            "period", ordered, period, aligned, period["axis_id"]
        )
        if problem or not keys:
            continue
        basis = {
            numerator_name: basis_of(pair.profit)[0],
            "revenue": basis_of(pair.revenue)[0],
        }
        concepts = (numerator_name, "revenue")
        used_before = len(scratch.fact_uses or [])
        periods_before = len(scratch.periods or [])
        if item.ytd_gap:
            steps = _missing_ytd_steps(scratch, keys, concepts, basis, aggregations)
            if steps:
                _record_period(
                    scratch,
                    period,
                    "missing_input",
                    "no_binding",
                    None,
                    None,
                    None,
                    steps,
                    window,
                )
            book.periods.extend((scratch.periods or [])[periods_before:])
            book.fact_uses.extend((scratch.fact_uses or [])[used_before:])
            continue
        num_terms: list = []
        den_terms: list = []
        # Сюда попадаем только если каждый вход уже сворачивается суммой.
        sum_default = "sum"
        numerator, num_problem, num_used = _fold_side(
            keys,
            series,
            formula.numerator,
            aggregations=aggregations,
            default=sum_default,
            pay_plus=False,
            pay_names=frozenset(),
            pay_terms=formula.payment_terms,
            convention=sign_convention,
            basis=basis,
            period=period,
            periods=periods,
            aligned=aligned,
            terms=num_terms,
        )
        denominator, den_problem, den_used = _fold_side(
            keys,
            series,
            formula.denominator,
            aggregations=aggregations,
            default=sum_default,
            pay_plus=False,
            pay_names=frozenset(),
            pay_terms=formula.payment_terms,
            convention=sign_convention,
            basis=basis,
            period=period,
            periods=periods,
            aligned=aligned,
            terms=den_terms,
        )
        if num_problem or den_problem or numerator is None or denominator is None:
            steps = _missing_ytd_steps(scratch, keys, concepts, basis, aggregations)
            if steps:
                _record_period(
                    scratch,
                    period,
                    row["status"],
                    row["reason"],
                    None,
                    None,
                    None,
                    steps,
                    window,
                )
            book.periods.extend((scratch.periods or [])[periods_before:])
            book.fact_uses.extend((scratch.fact_uses or [])[used_before:])
            continue
        steps = []
        num_refs = _assembly_refs(
            steps, scratch, period, aligned, num_used, "numerator"
        )
        _step(steps, "numerator_assembly", num_refs, numerator, terms=num_terms)
        numerator_step = steps[-1].step_id
        den_refs = _assembly_refs(
            steps, scratch, period, aligned, den_used, "denominator"
        )
        _step(steps, "denominator_assembly", den_refs, denominator, terms=den_terms)
        if row["status"] != "computed":
            _record_period(
                scratch,
                period,
                row["status"],
                row["reason"],
                None,
                numerator,
                denominator,
                steps,
                window,
            )
        else:
            value = _ratio(numerator, denominator)
            _step(
                steps,
                "ratio",
                (f"step:{numerator_step}", f"step:{steps[-1].step_id}"),
                value,
            )
            _record_period(
                scratch,
                period,
                "computed",
                None,
                value,
                numerator,
                denominator,
                steps,
                window,
            )
            folded[(period.get("axis_id"), period.get("period_id"))] = value
        book.periods.extend((scratch.periods or [])[periods_before:])
        book.fact_uses.extend((scratch.fact_uses or [])[used_before:])
    return folded


trace_period_margin = _trace_period_margin
