"""ADSCR, min/avg DSCR, LLCR и PLCR (§5.7). Окна и NPV — Python `Decimal`.

Входы — только ячейки книги (§0 п. 2): ставка дисконтирования — привязанная
ячейка `discount_rate`, остаток — `debt_outstanding`. Неполные периоды FAS
не корректирует: окно ADSCR, которое не покрывается периодами книги целиком,
не считается (`not_computed`), а не досчитывается по долям.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import (
    Decimal,
    localcontext,
)
from typing import Any

from finance_analysis.domain.calculation.coverage.engine.coverage import (
    is_coverage_test_period,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import (
    RATIO,
    calculate_coverage,
    coverage_ratio,
    quantize_ratio,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import adopt as _adopt
from finance_analysis.domain.calculation.coverage.engine.metrics import sums as _sums
from finance_analysis.domain.calculation.coverage.engine.window import (
    WINDOW_MONTHS,
    add_months,
)
from finance_analysis.domain.calculation.coverage.engine.window import dated as _dated
from finance_analysis.domain.calculation.coverage.engine.window import window as _window
from finance_analysis.domain.calculation.evidence.calculation_evidence import (
    TransformationStep,
)
from finance_analysis.domain.calculation.plan.metric_contract import (
    BoundInputs,
    implements,
)
from finance_analysis.domain.mapping import (
    absent_concepts,
    aligned_keys,
    declared_concept,
)
from finance_analysis.domain.mapping import assume_sheet_units as _assume_sheet_units
from finance_analysis.domain.mapping import axes_of as _axes_of
from finance_analysis.domain.mapping import primaries as _primaries
from finance_analysis.domain.mapping import scale_policy as _scale_policy
from finance_analysis.domain.mapping.rows.fact_reading import groups as _groups
from finance_analysis.domain.mapping.rows.fact_reading import payment as _payment
from finance_analysis.domain.periods import (
    GRAIN_MONTHS,
    keys_for_basis,
)

from .cover_llcr import CITED as _CITED
from .cover_llcr import LOAN_LIFE_INPUTS, fractions, npv
from .cover_llcr import emit as _emit
from .cover_llcr import fractions as _fractions
from .cover_llcr import llcr_audit_ready as _llcr_audit_ready
from .cover_llcr import llcr_draft as _llcr_draft
from .cover_llcr import npv as _npv
from .cover_llcr import npv_step as _npv_step
from .cover_llcr import open_llcr_book as _open_llcr_book
from .cover_llcr import stage_llcr_evidence as _stage_llcr_evidence
from .cover_llcr import unresolved_plan as _unresolved_plan
from .cover_rows import (
    BASES,
    DAYS_IN_YEAR,
    DIRECTIONS,
    LOAN_LIFE,
    METRIC_INPUTS,
    RATE_RANGE,
    REDUCED,
    WINDOWED,
    as_date,
    ctx,
    dated,
    grain_months,
    ordered,
    ratio,
    window,
)
from .cover_rows import DSCR_CORE as _DSCR_CORE
from .cover_rows import ctx as _ctx
from .cover_rows import ordered as _ordered
from .cover_rows import ratio as _ratio
from .cover_rows import result as _result
from .cover_rows import row as _row
from .cover_trace import copy_trace as _copy_trace
from .cover_trace import keep_adscr as _keep_adscr
from .cover_trace import keep_reduction as _keep_reduction


def _dscr_result(**kwargs) -> dict:
    with_evidence = kwargs.pop("with_evidence")
    if not with_evidence:
        return coverage_ratio(metric="dscr", **kwargs)
    return calculate_coverage(metric="dscr", evidence=True, **kwargs).result


def _missing(
    metric: str, bindings: list[dict], needed: tuple[str, ...], absent: frozenset[str]
) -> dict | None:
    """Первое недостающее или неоднозначное понятие → вопрос пакета (§5.10.5)."""

    primaries = _primaries(bindings, absent)
    ambiguous = [
        name
        for name, rows in _groups(bindings).items()
        if len(rows) > 1 and name in needed
    ]
    if not ambiguous:
        ambiguous = [
            declared_concept(row)
            for row in bindings
            if row.get("status") == "ambiguous" and declared_concept(row) in needed
        ]
    names = [name for name in needed if name not in primaries]
    if ambiguous:
        result = _result(
            metric,
            [],
            needs=[{"kind": "concept", "reason": "ambiguous", "subject": ambiguous[0]}],
            status="needs_input",
        )
        result["missing_inputs"] = names or [ambiguous[0]]
        return result
    marked = absent_concepts(bindings, absent)
    for name in needed:
        if name not in primaries:
            reason = "absent_in_book" if name in marked else "concept_unknown"
            result = _result(
                metric,
                [],
                needs=[{"kind": "concept", "reason": reason, "subject": name}],
                status="missing_input",
            )
            result["missing_inputs"] = names
            return result
    return None


missing = _missing


def _core_rows(
    bindings: list[dict], absent: frozenset[str], plan: Any | None
) -> BoundInputs:
    from finance_analysis.domain.calculation.plan.execution_branches import claim

    claim("cfads")
    claim("debt_service")
    if plan is None:
        return BoundInputs(_DSCR_CORE, _primaries(bindings, absent))
    from finance_analysis.domain.calculation.plan.resolved_plan import bound_rows

    return BoundInputs(_DSCR_CORE, bound_rows(plan, bindings))


@implements("adscr", "adscr", implementation_version="adscr@1", inputs=_DSCR_CORE)
def adscr(
    *,
    facts: list[dict],
    bindings: list[dict],
    periods: list[dict],
    period_phase: Mapping[tuple[str, str], str | None],
    explicit_phases: bool,
    sign_convention: str = "outflow_negative",
    marker_class: str | None = None,
    direction: str = "lookback",
    absent: frozenset[str] = frozenset(),
    plan: Any | None = None,
    collect: list | None = None,
    _inside: bool = False,
) -> dict:
    """Сумма CFADS ÷ сумма обслуживания долга за 12 месяцев на каждом тестовом периоде.

    Отдаётся только при известном `grain` короче года (§5.7); пустой или
    годовой `grain` — `adscr_not_applicable`. Окно собирается из целых
    периодов книги по датам; окно, которое периоды покрывают не целиком,
    не считается.
    """

    if not _inside:
        from finance_analysis.domain.calculation.plan.execution_branches import (
            ADSCR,
            run_branch,
        )

        prior = 0 if collect is None else len(collect)
        result = run_branch(
            ADSCR,
            {"adscr_direction": direction},
            facts,
            bindings,
            lambda: adscr(
                facts=facts,
                bindings=bindings,
                periods=periods,
                period_phase=period_phase,
                explicit_phases=explicit_phases,
                sign_convention=sign_convention,
                marker_class=marker_class,
                direction=direction,
                absent=absent,
                plan=plan,
                collect=collect,
                _inside=True,
            ),
            periods=periods,
        )
        _copy_trace(collect, "adscr", prior)
        return result
    source = None
    if collect is None:
        dscr = _dscr_result(
            facts=facts,
            bindings=bindings,
            periods=periods,
            period_phase=period_phase,
            explicit_phases=explicit_phases,
            sign_convention=sign_convention,
            marker_class=marker_class,
            absent=absent,
            plan=plan,
            with_evidence=False,
        )
    else:
        outcome = calculate_coverage(
            metric="dscr",
            facts=facts,
            bindings=bindings,
            periods=periods,
            period_phase=period_phase,
            explicit_phases=explicit_phases,
            sign_convention=sign_convention,
            marker_class=marker_class,
            absent=absent,
            plan=plan,
            evidence=True,
        )
        dscr = outcome.result
        source = outcome.evidence
    if dscr["status"] != "succeeded":
        return {**dscr, "metric": "adscr"}
    primaries = _core_rows(bindings, absent, plan)
    aligned = aligned_keys(periods)
    sheet = (
        _scale_policy(facts, [primaries["cfads"], primaries["debt_service"]]) == "sheet"
    )
    cfads = _sums(facts, primaries["cfads"], aligned, periods, sheet=sheet)
    debt = _sums(facts, primaries["debt_service"], aligned, periods, sheet=sheet)
    rows: list[dict] = []
    sums: dict[tuple, tuple[Decimal, Decimal]] = {}
    warnings = list(dscr["warnings"])
    for axis in sorted(_axes_of(facts, primaries["debt_service"])):
        ordered = _ordered(periods, axis)
        months = grain_months(ordered[0].get("grain") if ordered else None)
        if months is None or months >= WINDOW_MONTHS:
            warnings.append(
                {
                    "code": "adscr_not_applicable",
                    "params": {"axis_id": axis, "grain": ordered[0].get("grain")},
                }
            )
            continue
        tested = {
            (row["axis_id"], row["period_id"])
            for row in dscr["rows"]
            if row["status"] == "computed"
        }
        for period in ordered:
            if (axis, period["period_id"]) not in tested:
                continue
            if not _dated(period):
                rows.append(
                    _row(
                        "adscr",
                        period,
                        None,
                        "missing_input",
                        "no_period_dates",
                        direction=direction,
                    )
                )
                continue
            window = _window(ordered, period, direction)
            if window is None:
                rows.append(
                    _row(
                        "adscr",
                        period,
                        None,
                        "not_computed",
                        "partial_window",
                        direction=direction,
                    )
                )
                continue
            keys = [
                aligned.get((axis, item["period_id"]), (axis, item["period_id"]))
                for item in window
            ]
            earned_keys = keys_for_basis(keys, primaries["cfads"])
            paid_keys = keys_for_basis(keys, primaries["debt_service"])
            if any(key not in cfads for key in earned_keys) or any(
                key not in debt for key in paid_keys
            ):
                rows.append(
                    _row(
                        "adscr",
                        period,
                        None,
                        "missing_input",
                        "no_binding",
                        direction=direction,
                    )
                )
                continue
            with localcontext() as ctx:
                _ctx(ctx)
                paid = sum(
                    (_payment(debt[key], sign_convention) for key in paid_keys),
                    Decimal(0),
                )
                earned = sum((cfads[key] for key in earned_keys), Decimal(0))
            if paid == 0:
                rows.append(
                    _row(
                        "adscr",
                        period,
                        None,
                        "no_debt_service",
                        "zero_denominator",
                        direction=direction,
                    )
                )
                continue
            sums[(axis, period["period_id"])] = (earned, paid)
            rows.append(
                _row(
                    "adscr",
                    period,
                    _ratio(earned, paid),
                    "computed",
                    None,
                    direction=direction,
                    window=[item["period_id"] for item in window],
                )
            )
    if collect is not None:
        _keep_adscr(
            collect,
            rows,
            sums,
            source,
            sign_convention=sign_convention,
            marker_class=marker_class,
            explicit_phases=explicit_phases,
            direction=direction,
        )
    return _result("adscr", rows, warnings=warnings)


@implements(
    "dscr_min", "dscr_min", implementation_version="dscr_min@1", inputs=_DSCR_CORE
)
@implements(
    "dscr_avg", "dscr_avg", implementation_version="dscr_avg@1", inputs=_DSCR_CORE
)
def dscr_reductions(
    metric: str,
    *,
    facts: list[dict],
    bindings: list[dict],
    periods: list[dict],
    period_phase: Mapping[tuple[str, str], str | None],
    explicit_phases: bool,
    sign_convention: str = "outflow_negative",
    marker_class: str | None = None,
    absent: frozenset[str] = frozenset(),
    plan: Any | None = None,
    collect: list | None = None,
    _inside: bool = False,
) -> dict:
    """`dscr_min` — минимум по тестовым периодам; `dscr_avg` — двумя способами.

    Среднее отдаётся как среднее отношений (`mean_of_ratios`) и как отношение
    сумм (`ratio_of_sums`), с явным названием варианта (§5.7). Строка `ltm`
    в отношение сумм входит один раз, на последний тестовый период.
    """

    if not _inside:
        from finance_analysis.domain.calculation.plan.execution_branches import (
            DSCR_AVG,
            DSCR_MIN,
            run_branch,
        )

        branch = DSCR_MIN if metric == "dscr_min" else DSCR_AVG
        prior = 0 if collect is None else len(collect)
        result = run_branch(
            branch,
            {},
            facts,
            bindings,
            lambda: dscr_reductions(
                metric,
                facts=facts,
                bindings=bindings,
                periods=periods,
                period_phase=period_phase,
                explicit_phases=explicit_phases,
                sign_convention=sign_convention,
                marker_class=marker_class,
                absent=absent,
                plan=plan,
                collect=collect,
                _inside=True,
            ),
            periods=periods,
        )
        _copy_trace(collect, metric, prior)
        return result
    source = None
    if collect is None:
        dscr = _dscr_result(
            facts=facts,
            bindings=bindings,
            periods=periods,
            period_phase=period_phase,
            explicit_phases=explicit_phases,
            sign_convention=sign_convention,
            marker_class=marker_class,
            absent=absent,
            plan=plan,
            with_evidence=False,
        )
    else:
        outcome = calculate_coverage(
            metric="dscr",
            facts=facts,
            bindings=bindings,
            periods=periods,
            period_phase=period_phase,
            explicit_phases=explicit_phases,
            sign_convention=sign_convention,
            marker_class=marker_class,
            absent=absent,
            plan=plan,
            evidence=True,
        )
        dscr = outcome.result
        source = outcome.evidence
    if dscr["status"] != "succeeded":
        return {**dscr, "metric": metric}
    primaries = _core_rows(bindings, absent, plan)
    aligned = aligned_keys(periods)
    sheet = (
        _scale_policy(facts, [primaries["cfads"], primaries["debt_service"]]) == "sheet"
    )
    cfads = _sums(facts, primaries["cfads"], aligned, periods, sheet=sheet)
    debt = _sums(facts, primaries["debt_service"], aligned, periods, sheet=sheet)
    by_axis: dict[str, list[dict]] = {}
    for row in dscr["rows"]:
        if row["status"] == "computed":
            by_axis.setdefault(row["axis_id"], []).append(row)
    rows = []
    for axis, computed in sorted(by_axis.items()):
        tested = [period["period_id"] for period in computed]
        if metric == "dscr_min":
            lowest = min(computed, key=lambda item: item["value"])
            rows.append({**lowest, "metric": metric, "over": tested})
            continue
        with localcontext() as ctx:
            _ctx(ctx)
            mean = quantize_ratio(
                sum((row["value"] for row in computed), Decimal(0)) / len(computed)
            )
            covered: list[str] = []
            for row in computed:
                for period_id in row.get("window") or [row["period_id"]]:
                    if period_id not in covered:
                        covered.append(period_id)
            keys = [aligned.get((axis, pid), (axis, pid)) for pid in covered]
            earned_keys = keys_for_basis(keys, primaries["cfads"])
            paid_keys = keys_for_basis(keys, primaries["debt_service"])
            paid = sum(
                (_payment(debt[key], sign_convention) for key in paid_keys), Decimal(0)
            )
            earned = sum((cfads[key] for key in earned_keys), Decimal(0))
        base = {"axis_id": axis, "period_id": None}
        rows.append(
            _row(
                metric,
                base,
                mean,
                "computed",
                None,
                variant="mean_of_ratios",
                over=tested,
            )
        )
        rows.append(
            _row(
                metric,
                base,
                _ratio(earned, paid),
                "computed",
                None,
                variant="ratio_of_sums",
                over=tested,
            )
        )
    if collect is not None and source is not None:
        _keep_reduction(
            collect,
            metric,
            rows,
            source,
            sign_convention=sign_convention,
            marker_class=marker_class,
            explicit_phases=explicit_phases,
        )
    return _result(metric, rows, warnings=dscr["warnings"])


def _loan_life_axis(
    metric,
    axis,
    periods,
    aligned,
    debt,
    balance,
    cfads,
    rate_by_key,
    rates,
    sign_convention,
    marker_class,
    period_phase,
    explicit_phases,
    basis,
    book,
    rows,
    warnings,
) -> None:
    ordered = _ordered(periods, axis)
    keyed = [
        (
            period,
            aligned.get((axis, period["period_id"]), (axis, period["period_id"])),
        )
        for period in ordered
    ]
    paying = [
        index
        for index, (_period, key) in enumerate(keyed)
        if _payment(debt.get(key, Decimal(0)), sign_convention) != 0
    ]
    if not paying:
        return
    final = paying[-1]
    fractions = _fractions([period for period, _key in keyed])
    if fractions is None:
        warnings.append(
            {"code": "npv_period_dates_missing", "params": {"axis_id": axis}}
        )
    elif any(not _dated(period) for period, _key in keyed):
        warnings.append(
            {
                "code": "npv_by_grain",
                "params": {"axis_id": axis, "grain": ordered[0].get("grain")},
            }
        )
    for index, (period, key) in enumerate(keyed):
        _loan_life_period(
            metric,
            axis,
            index,
            period,
            key,
            keyed,
            final,
            fractions,
            debt,
            balance,
            cfads,
            rate_by_key,
            rates,
            sign_convention,
            marker_class,
            period_phase,
            explicit_phases,
            basis,
            aligned,
            book,
            rows,
            warnings,
        )
    if book is not None:
        _adopt(
            book,
            keyed[final][0],
            aligned,
            (
                (
                    "horizon_boundary",
                    "debt_service",
                    {item_key for _item, item_key in keyed},
                ),
            ),
            {},
        )


def _loan_life_period(
    metric,
    axis,
    index,
    period,
    key,
    keyed,
    final,
    fractions,
    debt,
    balance,
    cfads,
    rate_by_key,
    rates,
    sign_convention,
    marker_class,
    period_phase,
    explicit_phases,
    basis,
    aligned,
    book,
    rows,
    warnings,
) -> None:
    payment = _payment(debt.get(key, Decimal(0)), sign_convention)
    phase = period_phase.get((axis, period["period_id"]))
    if phase is None:
        phase = period_phase.get(
            (axis, period.get("period_key_base") or period["period_id"])
        )
    marker = period.get("marker_class")
    if marker_class and marker and marker != marker_class:
        return
    if not is_coverage_test_period(
        debt_service_nonzero=payment != 0,
        phase=phase,
        explicit_phases=explicit_phases,
    ):
        return
    if metric == "llcr" and index == final:
        horizon = {}
        if book is not None:
            horizon["_trace_periods"] = [item["period_id"] for item, _key in keyed]
        _emit(
            rows,
            book,
            metric,
            period,
            None,
            "not_computed",
            "final_debt_service_period",
            **horizon,
        )
        return
    if fractions is None:
        _emit(rows, book, metric, period, None, "missing_input", "no_period_dates")
        return
    owed = balance.get(key)
    if owed is None:
        _emit(rows, book, metric, period, None, "missing_input", "no_binding")
        return
    if owed <= 0:
        reason = "zero_balance" if owed == 0 else "negative_balance"
        _emit(rows, book, metric, period, None, "not_computed", reason)
        return
    first = index + 1 if basis == "period_end" else index
    last = final if metric == "llcr" else len(keyed) - 1
    window = keyed[first : last + 1]
    audit: dict = {}
    npv, used, error = _npv(
        window,
        fractions[first : last + 1],
        cfads,
        rate_by_key,
        rates,
        key,
        audit if book is not None else None,
    )
    if error:
        _emit(rows, book, metric, period, None, "missing_input", error)
        return
    if metric == "llcr":
        # §5.7: в числителе LLCR ещё DSRA без дисконта; понятия `dsra_balance` пока нет.
        warnings.append(
            {
                "code": "dsra_not_included",
                "params": {"axis_id": axis, "period_id": period["period_id"]},
            }
        )
    steps: tuple[TransformationStep, ...] = ()
    if book is not None:
        window_keys = {item_key for _item, item_key in window}
        _adopt(
            book,
            period,
            aligned,
            (
                ("numerator", "cfads", window_keys),
                ("denominator", "debt_outstanding", {key}),
                ("rate", "discount_rate", window_keys | {key}),
            ),
            {},
        )
        steps = (_npv_step(book, window, npv, audit),)
    _emit(
        rows,
        book,
        metric,
        period,
        _ratio(npv, owed),
        "computed",
        None,
        basis=basis,
        window=[item["period_id"] for item, _key in window],
        inputs={
            "npv_cfads": str(npv.quantize(Decimal("0.000001"))),
            "debt_outstanding": str(owed),
            "periods": used,
        },
        numerator=npv,
        denominator=owed,
        steps=steps,
    )


def _loan_life_outer(
    metric,
    *,
    facts,
    bindings,
    periods,
    period_phase,
    explicit_phases,
    sign_convention,
    marker_class,
    basis,
    absent,
    plan,
):
    from finance_analysis.domain.calculation.plan.execution_branches import (
        LLCR,
        PLCR,
        run_branch,
    )

    _llcr_draft.set(None)
    result = run_branch(
        LLCR if metric == "llcr" else PLCR,
        {"llcr_basis": basis},
        facts,
        bindings,
        lambda: loan_life_ratio(
            metric,
            facts=facts,
            bindings=bindings,
            periods=periods,
            period_phase=period_phase,
            explicit_phases=explicit_phases,
            sign_convention=sign_convention,
            marker_class=marker_class,
            basis=basis,
            absent=absent,
            plan=plan,
            _inside=True,
        ),
        periods=periods,
    )
    if metric == "llcr":
        _stage_llcr_evidence(result, plan)
    return result


@implements("llcr", "llcr", implementation_version="llcr@1", inputs=LOAN_LIFE_INPUTS)
@implements("plcr", "plcr", implementation_version="plcr@1", inputs=LOAN_LIFE_INPUTS)
def loan_life_ratio(
    metric: str,
    *,
    facts: list[dict],
    bindings: list[dict],
    periods: list[dict],
    period_phase: Mapping[tuple[str, str], str | None],
    explicit_phases: bool,
    sign_convention: str = "outflow_negative",
    marker_class: str | None = None,
    basis: str = "period_end",
    absent: frozenset[str] = frozenset(),
    plan: Any | None = None,
    _inside: bool = False,
) -> dict:
    """LLCR и PLCR: NPV CFADS ÷ остаток долга на каждом тестовом периоде.

    `basis = period_end`: CFADS со следующего периода, остаток — привязанная
    строка в этом периоде (закрывающий), дата оценки — конец периода.
    `basis = period_start`: CFADS с текущего периода, привязанная строка
    читается как открывающий остаток, дата оценки — день до начала периода.
    LLCR обрезает CFADS последним периодом обслуживания долга и в нём не
    считается; PLCR берёт CFADS до конца шкалы. Дисконт — по фактическим
    долям периода (дни ÷ 365) с периодной ставкой, если строка ставки
    меняется по периодам; без дат — по длине `grain` с предупреждением.
    """

    if not _inside:
        return _loan_life_outer(
            metric,
            facts=facts,
            bindings=bindings,
            periods=periods,
            period_phase=period_phase,
            explicit_phases=explicit_phases,
            sign_convention=sign_convention,
            marker_class=marker_class,
            basis=basis,
            absent=absent,
            plan=plan,
        )
    if plan is not None and getattr(plan, "status", "resolved") != "resolved":
        return _unresolved_plan(metric, plan)
    if plan is not None:
        from finance_analysis.domain.calculation.plan.resolved_plan import (
            bindings_for_plan,
        )

        bindings = list(bindings_for_plan(bindings, plan))
    missing = _missing(metric, bindings, LOAN_LIFE_INPUTS, absent)
    if missing is not None:
        return missing
    from finance_analysis.domain.calculation.plan.execution_branches import claim

    for name in LOAN_LIFE_INPUTS:
        claim(name)
    primaries = BoundInputs(LOAN_LIFE_INPUTS, _primaries(bindings, absent))
    aligned = aligned_keys(periods)
    warnings: list[dict] = []
    sheet = _assume_sheet_units(
        facts, [primaries["cfads"], primaries["debt_outstanding"]], warnings
    )
    book = (
        _open_llcr_book(plan, sign_convention, marker_class, explicit_phases)
        if metric == "llcr"
        else None
    )
    cfads = _sums(
        facts,
        primaries["cfads"],
        aligned,
        periods,
        sheet=sheet,
        book=book,
        concept="cfads",
    )
    debt = _sums(
        facts,
        primaries["debt_service"],
        aligned,
        periods,
        sheet=sheet,
        book=book,
        concept="debt_service",
    )
    balance = _sums(
        facts,
        primaries["debt_outstanding"],
        aligned,
        periods,
        sheet=sheet,
        book=book,
        concept="debt_outstanding",
    )
    rate_by_key = _sums(
        facts,
        primaries["discount_rate"],
        aligned,
        periods,
        book=book,
        concept="discount_rate",
    )
    rates = sorted(set(rate_by_key.values()))
    rows: list[dict] = []
    for axis in sorted(_axes_of(facts, primaries["debt_service"])):
        _loan_life_axis(
            metric,
            axis,
            periods,
            aligned,
            debt,
            balance,
            cfads,
            rate_by_key,
            rates,
            sign_convention,
            marker_class,
            period_phase,
            explicit_phases,
            basis,
            book,
            rows,
            warnings,
        )
    if book is not None and _llcr_audit_ready(book):
        _llcr_draft.set(book)
    return _result(metric, rows, warnings=warnings)


def ratio_cells(
    row: dict,
    facts: list[dict],
    bindings: list[dict],
    periods: list[dict],
    absent: frozenset[str],
) -> list[dict]:
    """Факты книги, из которых посчитана строка коэффициента: окно строки и знаменатель LLCR/PLCR.

    Периоды окна — с оси обслуживания долга; факты других листов стыкуются по шкале.
    """

    if row.get("status") != "computed" or row.get("axis_id") is None:
        return []
    components = row.get("components")
    if isinstance(components, list):
        wanted: set[object] = set()
        for component in components:
            if (
                not isinstance(component, dict)
                or component.get("included") is False
                or component.get("value") is None
            ):
                continue
            cells = component.get("cells")
            if isinstance(cells, list):
                wanted.update(cell for cell in cells if isinstance(cell, str) and cell)
        selected = []
        for fact in facts:
            if not wanted:
                break
            cell = fact.get("cell_id")
            if cell in wanted:
                selected.append(fact)
                wanted.remove(cell)
        return selected

    named = components or {}
    cited_cells = [
        cell for group in named.values() if isinstance(group, list) for cell in group
    ]
    if cited_cells:
        wanted_cells = set(cited_cells)
        return [fact for fact in facts if fact.get("cell_id") in wanted_cells]
    primaries = _primaries(bindings, absent)
    aligned = aligned_keys(periods)
    axis = row["axis_id"]
    own = row.get("window") or row.get("over") or [row["period_id"]]
    wanted = {aligned.get((axis, pid), (axis, pid)) for pid in own}
    cited = row.get("inputs") or _CITED.get(row["metric"], ())
    scoped = {name: wanted for name in cited if name in primaries}
    if row["metric"] in LOAN_LIFE and "debt_outstanding" in primaries:
        scoped["debt_outstanding"] = {
            aligned.get((axis, row["period_id"]), (axis, row["period_id"]))
        }
    by_row = {primaries[name]["row_key"]: keys for name, keys in scoped.items()}
    found = []
    for fact in facts:
        keys = by_row.get(fact.get("row_key"))
        if keys is None or not fact.get("cell_id"):
            continue
        place = (fact["axis_id"], fact["period_id"])
        if aligned.get(place, place) in keys:
            found.append(fact)
    return found


__all__ = [
    "BASES",
    "DAYS_IN_YEAR",
    "DIRECTIONS",
    "GRAIN_MONTHS",
    "LOAN_LIFE",
    "LOAN_LIFE_INPUTS",
    "METRIC_INPUTS",
    "RATE_RANGE",
    "RATIO",
    "REDUCED",
    "WINDOWED",
    "WINDOW_MONTHS",
    "add_months",
    "adscr",
    "as_date",
    "coverage_ratio",
    "ctx",
    "dated",
    "dscr_reductions",
    "fractions",
    "grain_months",
    "loan_life_ratio",
    "missing",
    "npv",
    "ordered",
    "ratio",
    "ratio_cells",
    "window",
]
