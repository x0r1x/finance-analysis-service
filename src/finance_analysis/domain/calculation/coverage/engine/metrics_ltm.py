"""metrics ltm."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import (
    Decimal,
    localcontext,
)
from typing import Any

from finance_analysis.domain.calculation.coverage.engine.window import window as _window
from finance_analysis.domain.calculation.evidence.calculation_evidence import (
    EvidenceBook,
    TransformationStep,
)
from finance_analysis.domain.mapping import aligned_keys
from finance_analysis.domain.mapping import axes_of as _axes_of
from finance_analysis.domain.mapping import bound_name as _bound_name
from finance_analysis.domain.mapping import component_cells as _component_cells
from finance_analysis.domain.mapping import dated_periods as _dated_periods
from finance_analysis.domain.mapping import flow_basis as _flow_basis
from finance_analysis.domain.mapping import stored_scale as _stored_scale
from finance_analysis.domain.mapping.rows.fact_reading import payment as _payment
from finance_analysis.domain.mapping.rows.fact_reading import row as _row

from .metrics_ratio import PARTIAL_DENOMINATOR, RATIO, quantize_ratio
from .metrics_sums import sums as _sums
from .metrics_trace import adopt as _adopt
from .metrics_trace import adopt_side as _adopt_side
from .metrics_trace import cell_roles as _cell_roles
from .metrics_trace import denominator_names as _denominator_names
from .metrics_trace import numerator_steps as _numerator_steps
from .metrics_trace import origin_refs as _origin_refs
from .metrics_trace import part_terminal as _part_terminal
from .metrics_trace import remember as _remember
from .metrics_trace import step as _step
from .metrics_trace import window_gap as _window_gap


def _definition_ltm_window(
    metric,
    period,
    home,
    ordered,
    numerator,
    denominator,
    aligned,
    sign_convention,
    book,
    period_phase,
    explicit_phases,
    marker_class,
    is_coverage_test_period,
):
    if period.get("axis_id") not in home:
        _remember(book, period, "skipped", "axis_not_home", ())
        return None
    marker = period.get("marker_class")
    if marker_class and marker and marker != marker_class:
        _remember(book, period, "skipped", "marker_mismatch", ())
        return None
    window = None
    if period.get("period_start") is not None and period.get("period_end") is not None:
        window = _window(ordered, period, "lookback")
    if window is None:
        _remember(book, period, "partial_window", "partial_window", ())
        return _row(metric, period, None, "not_computed", "partial_window")
    total_num = Decimal(0)
    total_den = Decimal(0)
    complete = True
    for item in window:
        key = aligned.get(
            (item["axis_id"], item["period_id"]),
            (item["axis_id"], item["period_id"]),
        )
        if key not in numerator or key not in denominator:
            complete = False
            break
        total_num += numerator[key]
        total_den += _payment(denominator[key], sign_convention)
    phase = period_phase.get((period.get("axis_id"), period.get("period_id")))
    if phase is None:
        phase = period_phase.get(
            (
                period.get("axis_id"),
                period.get("period_key_base") or period.get("period_id"),
            )
        )
    if (
        complete
        and metric == "dscr"
        and not is_coverage_test_period(
            debt_service_nonzero=total_den != 0,
            phase=phase,
            explicit_phases=explicit_phases,
        )
    ):
        _remember(book, period, "skipped", "not_coverage_test_period", ())
        return None
    return window, total_num, total_den, complete


def _definition_ltm(
    metric: str,
    numerator: dict,
    denominator: dict,
    periods: list[dict],
    aligned: dict,
    home: set[str],
    sign_convention: str,
    warnings: list[dict],
    book: EvidenceBook | None,
    period_phase: Mapping[tuple[str, str], str | None],
    explicit_phases: bool,
    marker_class: str | None,
    numerator_name: str,
    denominator_name: str,
    fallback_parts,
) -> dict:
    """Окно ``LTM`` определения: сумма за двенадцать месяцев, не частное одного периода.

    Неполное окно не подменяется значением одного периода. ``period`` и пустое окно
    остаются на прежнем проходе по периодам. Фаза и маркер те же, что у частного за период.
    """

    from finance_analysis.domain.calculation.coverage.engine.coverage import (
        is_coverage_test_period,
    )

    ordered = _dated_periods([item for item in periods if item.get("axis_id") in home])
    rows = []
    for period in periods:
        prepared = _definition_ltm_window(
            metric,
            period,
            home,
            ordered,
            numerator,
            denominator,
            aligned,
            sign_convention,
            book,
            period_phase,
            explicit_phases,
            marker_class,
            is_coverage_test_period,
        )
        if prepared is None:
            continue
        if isinstance(prepared, dict):
            rows.append(prepared)
            continue
        window, total_num, total_den, complete = prepared
        if not complete or total_den == 0:
            reason = "zero_denominator" if complete else "partial_window"
            status = (
                "no_debt_service" if metric == "dscr" and complete else "not_computed"
            )
            rows.append(_row(metric, period, None, status, reason))
            _remember(book, period, status, reason, ())
            continue
        with localcontext() as ctx:
            ctx.prec = 38
            ctx.rounding = "ROUND_HALF_EVEN"
            raw_ratio = total_num / total_den
            value = quantize_ratio(raw_ratio)
        steps: list = []
        if book is not None:
            num_refs: list[str] = []
            den_refs: list[str] = []
            keys = set()
            for item in window:
                key = aligned.get(
                    (item["axis_id"], item["period_id"]),
                    (item["axis_id"], item["period_id"]),
                )
                keys.add(key)
                num_refs.extend(
                    _part_terminal(steps, book, numerator_name, key, aligned)
                )
                parts = (book.fallback or {}).get(key)
                if parts is None:
                    raw_den = denominator[key]
                    den_refs.extend(
                        _part_terminal(
                            steps,
                            book,
                            denominator_name,
                            key,
                            aligned,
                            before=raw_den,
                            after=_payment(raw_den, sign_convention),
                            rule=sign_convention,
                        )
                    )
                else:
                    for part in parts["parts"]:
                        den_refs.extend(
                            _part_terminal(
                                steps,
                                book,
                                part["concept"],
                                key,
                                aligned,
                                before=part["before"],
                                after=part["after"],
                                rule=sign_convention,
                            )
                        )
            num_terminal = tuple(dict.fromkeys(num_refs))
            if len(num_terminal) != 1:
                _step(steps, "aggregation", num_terminal, total_num, side="numerator")
                num_terminal = (f"step:{steps[-1].step_id}",)
            den_terminal = tuple(dict.fromkeys(den_refs))
            if len(den_terminal) != 1:
                _step(steps, "aggregation", den_terminal, total_den, side="denominator")
                den_terminal = (f"step:{steps[-1].step_id}",)
            _step(
                steps,
                "division",
                tuple(dict.fromkeys((*num_terminal, *den_terminal))),
                raw_ratio,
                numerator=total_num,
                denominator=total_den,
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
            names = _denominator_names(denominator_name, fallback_parts)
            slots = [("numerator", numerator_name, keys)]
            roles = {numerator_name: "numerator"}
            for name in names:
                slots.append(("denominator", name, keys))
                roles[name] = "denominator"
            _adopt(book, period, aligned, tuple(slots), _cell_roles(book, roles, keys))
        row = _row(metric, period, value, "computed", None)
        row["window"] = [item["period_id"] for item in window]
        rows.append(row)
        _remember(
            book,
            period,
            "computed",
            None,
            steps,
            value=value,
            numerator=total_num,
            denominator=total_den,
            window_periods=tuple(item["period_id"] for item in window),
        )
    return {
        "metric": metric,
        "rows": rows,
        "needs_input": [],
        "warnings": warnings,
        "status": "succeeded",
    }


definition_ltm = _definition_ltm


def _ltm_numerator(
    metric: str,
    facts: list[dict],
    numerator_binding: dict,
    denominator_binding: dict,
    periods: list[dict],
    warnings: list[dict],
    sign_convention: str,
    *,
    period_phase: Mapping[tuple[str, str], str | None],
    explicit_phases: bool,
    marker_class: str | None,
    sheet: bool = False,
    extra_denominators: list[dict] | None = None,
    book: EvidenceBook | None = None,
    numerator_name: str | None = None,
    denominator_name: str | None = None,
    scale_policy: str = "plain",
) -> dict:
    """Числитель `ltm` делится на сумму знаменателя за двенадцать месяцев до его конца.

    Дополнительные строки знаменателя, например основной долг рядом с процентами,
    входят в ту же сумму. Платёж берётся по каждой строке отдельно. Привязка строк
    не меняется. Неполное окно даёт `partial_window`. Окно то же, что у отношения
    чистого долга к EBITDA.
    """

    from finance_analysis.domain.calculation.coverage.engine.coverage import (
        is_coverage_test_period,
    )

    aligned = aligned_keys(periods)
    numerator_concept = _bound_name(
        numerator_binding, numerator_name or ("cfads" if metric == "dscr" else "ebitda")
    )
    numerator = _sums(
        facts,
        numerator_binding,
        aligned,
        periods,
        sheet=sheet,
        book=book,
        concept=numerator_concept,
        scale_policy=scale_policy,
    )
    denominator_bindings = [denominator_binding, *(extra_denominators or [])]
    denominators = []
    concepts: dict[int, str] = {}
    for binding in denominator_bindings:
        default = (
            denominator_name
            if binding is denominator_binding and denominator_name
            else ("debt_service" if metric == "dscr" else "interest")
        )
        name = _bound_name(binding, default)
        concepts[id(binding)] = name
        denominators.append(
            (
                binding,
                _sums(
                    facts,
                    binding,
                    aligned,
                    periods,
                    sheet=sheet,
                    book=book,
                    concept=name,
                    scale_policy=scale_policy,
                ),
            )
        )
    numerator_axes = _axes_of(facts, numerator_binding)
    denominator_axes = _axes_of(facts, denominator_binding)
    ordered = _dated_periods(
        [period for period in periods if period["axis_id"] in denominator_axes]
    )
    rows = []
    computed = False
    for period in _dated_periods(
        [period for period in periods if period["axis_id"] in numerator_axes]
    ):
        row, did = _ltm_period(
            metric,
            period,
            facts=facts,
            numerator=numerator,
            numerator_binding=numerator_binding,
            numerator_concept=numerator_concept,
            denominators=denominators,
            concepts=concepts,
            aligned=aligned,
            ordered=ordered,
            sign_convention=sign_convention,
            period_phase=period_phase,
            explicit_phases=explicit_phases,
            marker_class=marker_class,
            book=book,
            is_coverage_test_period=is_coverage_test_period,
        )
        if row is not None:
            rows.append(row)
        computed = computed or did
    if not rows:
        return _explained(
            metric, periods, "partial_window", PARTIAL_DENOMINATOR, warnings
        )
    status = "succeeded" if computed else "partial_window"
    result = {
        "metric": metric,
        "rows": rows,
        "needs_input": [],
        "warnings": warnings,
        "status": status,
    }
    if not computed:
        result["message"] = PARTIAL_DENOMINATOR
    return result


ltm_numerator = _ltm_numerator


def _ltm_period_window(
    metric,
    period,
    numerator,
    denominators,
    concepts,
    aligned,
    ordered,
    sign_convention,
    marker_class,
    book,
):
    marker = period.get("marker_class")
    if marker_class and marker and marker != marker_class:
        _remember(book, period, "skipped", "marker_mismatch", ())
        return None, False
    key = aligned.get(
        (period["axis_id"], period["period_id"]),
        (period["axis_id"], period["period_id"]),
    )
    if key not in numerator:
        _remember(book, period, "skipped", "missing_side", ())
        return None, False
    window = _window(ordered, period, "lookback")
    denominator_names = tuple(
        concepts[id(binding)] for binding, _series in denominators
    )
    if window is None:
        found, missing = _window_gap(ordered, period)
        _remember(
            book,
            period,
            "partial_window",
            "partial_window",
            (),
            window_periods=found,
            window_missing=missing,
            missing_concepts=tuple((item, denominator_names) for item in missing),
        )
        return _noted(metric, period, "partial_window", PARTIAL_DENOMINATOR), False
    total = Decimal(0)
    complete = True
    signed_parts = []
    for item in window:
        dkey = aligned.get(
            (item["axis_id"], item["period_id"]), (item["axis_id"], item["period_id"])
        )
        for binding, series in denominators:
            if dkey not in series:
                complete = False
                break
            raw = series[dkey]
            signed = _payment(raw, sign_convention)
            total += signed
            signed_parts.append((binding, dkey, raw, signed))
        if not complete:
            break
    if not complete:
        found_ids = tuple(item["period_id"] for item in window)
        missing_ids = []
        named_gaps = []
        for item in window:
            dkey = aligned.get(
                (item["axis_id"], item["period_id"]),
                (item["axis_id"], item["period_id"]),
            )
            absent = tuple(
                concepts[id(binding)]
                for binding, series in denominators
                if dkey not in series
            )
            if absent:
                missing_ids.append(item["period_id"])
                named_gaps.append((item["period_id"], absent))
        _remember(
            book,
            period,
            "partial_window",
            "partial_window",
            (),
            window_periods=found_ids,
            window_missing=tuple(missing_ids),
            missing_concepts=tuple(named_gaps),
        )
        return _noted(metric, period, "partial_window", PARTIAL_DENOMINATOR), False
    return window, total, signed_parts, denominator_names


def _ltm_period(
    metric: str,
    period: dict,
    *,
    facts: list[dict],
    numerator: dict,
    numerator_binding: dict,
    numerator_concept: str,
    denominators: list,
    concepts: dict,
    aligned: dict,
    ordered: list[dict],
    sign_convention: str,
    period_phase: Mapping[tuple[str, str], str | None],
    explicit_phases: bool,
    marker_class: str | None,
    book: EvidenceBook | None,
    is_coverage_test_period,
) -> tuple[dict | None, bool]:
    """Одна строка LTM. None — период в ряд не входит."""

    started = _ltm_period_window(
        metric,
        period,
        numerator,
        denominators,
        concepts,
        aligned,
        ordered,
        sign_convention,
        marker_class,
        book,
    )
    if not isinstance(started, tuple) or len(started) != 4:
        return started
    window, total, signed_parts, denominator_names = started
    key = aligned.get(
        (period["axis_id"], period["period_id"]),
        (period["axis_id"], period["period_id"]),
    )
    phase = period_phase.get((period["axis_id"], period["period_id"]))
    den_keys = {
        aligned.get(
            (item["axis_id"], item["period_id"]), (item["axis_id"], item["period_id"])
        )
        for item in window
    }
    if metric == "dscr" and not is_coverage_test_period(
        debt_service_nonzero=total != 0,
        phase=phase,
        explicit_phases=explicit_phases,
    ):
        _adopt_side(
            book,
            period,
            aligned,
            denominator_names,
            den_keys,
            "denominator" if total == 0 else "eligibility",
        )
        _remember(book, period, "skipped", "not_coverage_test_period", ())
        return None, False
    if total == 0:
        _adopt_side(book, period, aligned, denominator_names, den_keys, "denominator")
        status = "no_debt_service" if metric == "dscr" else "missing_input"
        _remember(book, period, status, "zero_denominator", (), denominator=total)
        return _row(metric, period, None, status, "zero_denominator"), False
    with localcontext() as ctx:
        ctx.prec = 38
        ctx.rounding = "ROUND_HALF_EVEN"
        raw_ratio = numerator[key] / total
        value = quantize_ratio(raw_ratio)
    steps: list[TransformationStep] = []
    if book is not None:
        terminals: list[str] = []
        for binding, dkey, raw, signed in signed_parts:
            terminals.extend(
                _part_terminal(
                    steps,
                    book,
                    concepts[id(binding)],
                    dkey,
                    aligned,
                    before=raw,
                    after=signed,
                    rule=sign_convention,
                )
            )
        unique = tuple(dict.fromkeys(terminals))
        if len(unique) != 1:
            _step(steps, "aggregation", unique, total, side="denominator")
            den_terminal = (f"step:{steps[-1].step_id}",)
        else:
            den_terminal = unique
        start = len(steps)
        _numerator_steps(steps, book, numerator_concept, key, aligned, numerator[key])
        num_terminal = (
            (f"step:{steps[-1].step_id}",)
            if len(steps) > start
            else _origin_refs(book, numerator_concept, key)
        )
        _step(
            steps,
            "division",
            tuple(dict.fromkeys((*num_terminal, *den_terminal))),
            raw_ratio,
            numerator=numerator[key],
            denominator=total,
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
        slots = [("numerator", numerator_concept, {key})]
        roles = {numerator_concept: "numerator"}
        for binding, _series in denominators:
            name = concepts[id(binding)]
            slots.append(("denominator", name, den_keys))
            roles[name] = "denominator"
        _adopt(
            book,
            period,
            aligned,
            tuple(slots),
            _cell_roles(book, roles, den_keys | {key}),
        )
    _remember(
        book,
        period,
        "computed",
        None,
        steps,
        value=value,
        numerator=numerator[key],
        denominator=total,
        window_periods=tuple(item["period_id"] for item in window),
    )
    row = _row(metric, period, value, "computed", None)
    row["window"] = [item["period_id"] for item in window]
    numerator_name = _bound_name(
        numerator_binding, "cfads" if metric == "dscr" else "ebitda"
    )
    row["components"] = {
        numerator_name: _component_cells(facts, numerator_binding, [period])
    }
    row["scale_factor"] = {numerator_name: _stored_scale(facts, numerator_binding)}
    for binding, _series in denominators:
        name = _bound_name(binding, "debt_service" if metric == "dscr" else "interest")
        row["components"][name] = _component_cells(facts, binding, window)
        row["scale_factor"][name] = _stored_scale(facts, binding)
    return row, True


def _noted(metric: str, period: dict, status: str, message: str) -> dict:
    row = _row(metric, period, None, status, status)
    row["message"] = message
    return row


noted = _noted


def _explained(
    metric: str,
    periods: list[dict],
    status: str,
    message: str,
    warnings: list[dict],
    *,
    home: dict | None = None,
    components: dict | None = None,
    scales: dict | None = None,
) -> dict:
    """Один явный исход вместо пустого списка строк.

    Ось — ось числителя, если она известна. Ячейки и масштаб остаются в строке,
    чтобы отказ можно было сверить с книгой.
    """

    period = home if home is not None else (periods[0] if periods else None)
    if period is None:
        row = {
            "metric": metric,
            "axis_id": None,
            "period_id": None,
            "period_key_base": None,
            "period_marker": None,
            "value": None,
            "status": status,
            "reason": status,
            "message": message,
        }
    else:
        row = _row(metric, period, None, status, status)
        row["message"] = message
    body: dict[str, Any] = dict(row)
    if components is not None:
        body["components"] = components
    if scales is not None:
        body["scale_factor"] = scales
    row = body
    return {
        "metric": metric,
        "rows": [row],
        "needs_input": [],
        "warnings": warnings,
        "status": status,
        "message": message,
    }


explained = _explained


def _basis_message(
    numerator_name: str, numerator: dict, denominator: dict
) -> str | None:
    """Сообщение, если способ показа числителя нельзя делить на проценты за период."""

    left = _flow_basis(numerator)
    right = _flow_basis(denominator)
    if left == right:
        return None
    title = "EBITDA" if numerator_name == "ebitda" else "EBIT"
    return (
        f"Строка {title} имеет способ показа «{left}», а строка процентов — «{right}». "
        "ICR по этим строкам не рассчитан."
    )


basis_message = _basis_message


def _numerator_misses_axis(
    numerator: dict,
    denominator: dict,
    periods: list[dict],
    aligned: dict,
    home: set[str],
) -> bool:
    """У процентов есть значения, но ни один период не содержит обе стороны."""

    seen_denominator = False
    for period in periods:
        if period["axis_id"] not in home:
            continue
        key = aligned.get(
            (period["axis_id"], period["period_id"]),
            (period["axis_id"], period["period_id"]),
        )
        if key not in denominator:
            continue
        seen_denominator = True
        if key in numerator:
            return False
    return seen_denominator


numerator_misses_axis = _numerator_misses_axis
