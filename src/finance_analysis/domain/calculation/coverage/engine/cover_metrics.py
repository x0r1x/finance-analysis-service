"""ADSCR, min/avg DSCR, LLCR и PLCR (§5.7). Окна и NPV — Python `Decimal`.

Входы — только ячейки книги (§0 п. 2): ставка дисконтирования — привязанная
ячейка `discount_rate`, остаток — `debt_outstanding`. Неполные периоды FAS
не корректирует: окно ADSCR, которое не покрывается периодами книги целиком,
не считается (`not_computed`), а не досчитывается по долям.
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal, localcontext
from itertools import pairwise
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
from finance_analysis.domain.calculation.evidence.calculation_evidence import (
    EvidenceBook,
    PeriodResult,
    TransformationStep,
    seal,
    stage_evidence,
    trace_fields,
)
from finance_analysis.domain.calculation.plan.metric_contract import (
    REGISTRY,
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
from finance_analysis.domain.periods import GRAIN_MONTHS, keys_for_basis

WINDOW_MONTHS = 12
DAYS_IN_YEAR = Decimal(365)
LOAN_LIFE = ("llcr", "plcr")
# Черновик улики LLCR между внутренним расчётом и печатью следа.
_llcr_draft: ContextVar[EvidenceBook | None] = ContextVar("llcr_evidence_draft", default=None)
WINDOWED = ("adscr",)
REDUCED = ("dscr_min", "dscr_avg")
BASES = ("period_end", "period_start")
_DSCR_FAMILY = ("dscr", "adscr", "dscr_min", "dscr_avg", "llcr", "plcr")
# Понятие → метрики каталога, которым оно нужно (`needed_by` вопроса, §5.10.5).
METRIC_INPUTS = {
    "cfads": _DSCR_FAMILY,
    "debt_service": _DSCR_FAMILY,
    "interest": ("icr", "icr_ebit"),
    "ebit": ("icr_ebit",),
    "debt_outstanding": LOAN_LIFE,
    "discount_rate": LOAN_LIFE,
}
DIRECTIONS = ("lookback", "lookforward")
# `validation_range` понятия `discount_rate` в `configs/concepts/core.yaml`: доля, не проценты.
RATE_RANGE = (Decimal(0), Decimal("0.30"))


def add_months(day: date, months: int) -> date:
    """Тот же день через `months` месяцев; конец месяца остаётся концом."""

    month0 = day.month - 1 + months
    year, month = day.year + month0 // 12, month0 % 12 + 1
    last = _month_last(year, month)
    return date(year, month, min(day.day, last))


def _month_last(year: int, month: int) -> int:
    following = date(year + month // 12, month % 12 + 1, 1)
    return (following - timedelta(days=1)).day

month_last = _month_last


def grain_months(grain: str | None) -> int | None:
    return GRAIN_MONTHS.get(str(grain or "").lower())


def _ctx(ctx) -> None:
    ctx.prec = 38
    ctx.rounding = "ROUND_HALF_EVEN"

ctx = _ctx


def _dated(period: dict) -> bool:
    return period.get("period_start") is not None and period.get("period_end") is not None

dated = _dated


def _as_date(value) -> date | None:
    if value is None or isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])

as_date = _as_date


def _ordered(periods: list[dict], axis: str) -> list[dict]:
    found = [
        {**period, "period_start": _as_date(period.get("period_start")), "period_end": _as_date(period.get("period_end"))}
        for period in periods
        if period["axis_id"] == axis
    ]
    return sorted(found, key=lambda item: int(item.get("period_index") or 0))

ordered = _ordered


def _result(metric: str, rows: list[dict], *, needs=None, warnings=None, status="succeeded") -> dict:
    return {"metric": metric, "rows": rows, "needs_input": needs or [], "warnings": warnings or [], "status": status}


def _row(metric: str, period: dict | None, value, status: str, reason: str | None, **extra) -> dict:
    return {
        "metric": metric,
        "axis_id": None if period is None else period["axis_id"],
        "period_id": None if period is None else period["period_id"],
        "period_key_base": None if period is None else period.get("period_key_base"),
        "period_marker": None if period is None else period.get("period_marker"),
        "value": value,
        "status": status,
        "reason": reason,
        **extra,
    }


def _ratio(num: Decimal, den: Decimal) -> Decimal:
    with localcontext() as ctx:
        _ctx(ctx)
        return quantize_ratio(num / den)

ratio = _ratio


def _missing(metric: str, bindings: list[dict], needed: tuple[str, ...], absent: frozenset[str]) -> dict | None:
    """Первое недостающее или неоднозначное понятие → вопрос пакета (§5.10.5)."""

    primaries = _primaries(bindings, absent)
    ambiguous = [name for name, rows in _groups(bindings).items() if len(rows) > 1 and name in needed]
    if not ambiguous:
        ambiguous = [
            declared_concept(row)
            for row in bindings
            if row.get("status") == "ambiguous" and declared_concept(row) in needed
        ]
    names = [name for name in needed if name not in primaries]
    if ambiguous:
        result = _result(
            metric, [], needs=[{"kind": "concept", "reason": "ambiguous", "subject": ambiguous[0]}], status="needs_input"
        )
        result["missing_inputs"] = names or [ambiguous[0]]
        return result
    marked = absent_concepts(bindings, absent)
    for name in needed:
        if name not in primaries:
            reason = "absent_in_book" if name in marked else "concept_unknown"
            result = _result(
                metric, [], needs=[{"kind": "concept", "reason": reason, "subject": name}], status="missing_input"
            )
            result["missing_inputs"] = names
            return result
    return None

missing = _missing


_DSCR_CORE = ("cfads", "debt_service")


def _core_rows(bindings: list[dict], absent: frozenset[str], plan: Any | None) -> dict:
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
    period_phase: dict,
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
    sheet = _scale_policy(facts, [primaries["cfads"], primaries["debt_service"]]) == "sheet"
    cfads = _sums(facts, primaries["cfads"], aligned, periods, sheet=sheet)
    debt = _sums(facts, primaries["debt_service"], aligned, periods, sheet=sheet)
    rows: list[dict] = []
    sums: dict[tuple, tuple[Decimal, Decimal]] = {}
    warnings = list(dscr["warnings"])
    for axis in sorted(_axes_of(facts, primaries["debt_service"])):
        ordered = _ordered(periods, axis)
        months = grain_months(ordered[0].get("grain") if ordered else None)
        if months is None or months >= WINDOW_MONTHS:
            warnings.append({"code": "adscr_not_applicable", "params": {"axis_id": axis, "grain": ordered[0].get("grain")}})
            continue
        tested = {(row["axis_id"], row["period_id"]) for row in dscr["rows"] if row["status"] == "computed"}
        for period in ordered:
            if (axis, period["period_id"]) not in tested:
                continue
            if not _dated(period):
                rows.append(_row("adscr", period, None, "missing_input", "no_period_dates", direction=direction))
                continue
            window = _window(ordered, period, direction)
            if window is None:
                rows.append(_row("adscr", period, None, "not_computed", "partial_window", direction=direction))
                continue
            keys = [aligned.get((axis, item["period_id"]), (axis, item["period_id"])) for item in window]
            earned_keys = keys_for_basis(keys, primaries["cfads"])
            paid_keys = keys_for_basis(keys, primaries["debt_service"])
            if any(key not in cfads for key in earned_keys) or any(key not in debt for key in paid_keys):
                rows.append(_row("adscr", period, None, "missing_input", "no_binding", direction=direction))
                continue
            with localcontext() as ctx:
                _ctx(ctx)
                paid = sum((_payment(debt[key], sign_convention) for key in paid_keys), Decimal(0))
                earned = sum((cfads[key] for key in earned_keys), Decimal(0))
            if paid == 0:
                rows.append(_row("adscr", period, None, "no_debt_service", "zero_denominator", direction=direction))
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


def _window(ordered: list[dict], period: dict, direction: str) -> list[dict] | None:
    if direction == "lookforward":
        start = period["period_start"]
        stop = add_months(start, WINDOW_MONTHS) - timedelta(days=1)
    else:
        stop = period["period_end"]
        start = add_months(stop + timedelta(days=1), -WINDOW_MONTHS)
    window = [item for item in ordered if _dated(item) and item["period_start"] >= start and item["period_end"] <= stop]
    if not window or window[0]["period_start"] != start or window[-1]["period_end"] != stop:
        return None
    for before, after in pairwise(window):
        if before["period_end"] + timedelta(days=1) != after["period_start"]:
            return None
    return window

window = _window


@implements("dscr_min", "dscr_min", implementation_version="dscr_min@1", inputs=_DSCR_CORE)
@implements("dscr_avg", "dscr_avg", implementation_version="dscr_avg@1", inputs=_DSCR_CORE)
def dscr_reductions(
    metric: str,
    *,
    facts: list[dict],
    bindings: list[dict],
    periods: list[dict],
    period_phase: dict,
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
    sheet = _scale_policy(facts, [primaries["cfads"], primaries["debt_service"]]) == "sheet"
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
            mean = quantize_ratio(sum((row["value"] for row in computed), Decimal(0)) / len(computed))
            covered: list[str] = []
            for row in computed:
                for period_id in row.get("window") or [row["period_id"]]:
                    if period_id not in covered:
                        covered.append(period_id)
            keys = [aligned.get((axis, pid), (axis, pid)) for pid in covered]
            earned_keys = keys_for_basis(keys, primaries["cfads"])
            paid_keys = keys_for_basis(keys, primaries["debt_service"])
            paid = sum((_payment(debt[key], sign_convention) for key in paid_keys), Decimal(0))
            earned = sum((cfads[key] for key in earned_keys), Decimal(0))
        base = {"axis_id": axis, "period_id": None}
        rows.append(_row(metric, base, mean, "computed", None, variant="mean_of_ratios", over=tested))
        rows.append(_row(metric, base, _ratio(earned, paid), "computed", None, variant="ratio_of_sums", over=tested))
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


def _dscr_result(**kwargs) -> dict:
    with_evidence = kwargs.pop("with_evidence")
    if not with_evidence:
        return coverage_ratio(metric="dscr", **kwargs)
    return calculate_coverage(metric="dscr", evidence=True, **kwargs).result


def _period_ids(source) -> tuple[str, ...]:
    """Узлы периодов, которые свёртка читает. Это не идентификаторы улик."""

    found: list[str] = []
    seen: set[str] = set()
    for period in source.period_results:
        if period.status != "computed" or not period.period_id:
            continue
        node = period.node_id or f"period:{period.axis_id}:{period.period_id}"
        if node in seen:
            continue
        seen.add(node)
        found.append(node)
    return tuple(found)


def _evidence_parent(source) -> tuple[str, ...]:
    if source is not None and source.evidence_id:
        return (source.evidence_id,)
    return ()


def _store_parent(collect, source) -> None:
    """Родитель лежит в том же списке, что и производная улика. Повтор того же id не копируется."""

    if source is None or not source.evidence_id:
        return
    if any(getattr(item, "evidence_id", None) == source.evidence_id for item in collect):
        return
    collect.append(source)


def _copy_trace(collect, metric: str, start: int = 0) -> None:
    """Кладёт след на улики этого вызова. Более ранние улики той же метрики не переписывает."""

    if not collect or start >= len(collect):
        return
    from finance_analysis.domain.calculation.plan.execution_branches import peek_trace

    fields = trace_fields(peek_trace())
    if not fields:
        return
    for index in range(start, len(collect)):
        item = collect[index]
        if getattr(item, "metric", None) == metric:
            collect[index] = seal(replace(item, **fields))


def _carry_source(book: EvidenceBook, source) -> None:
    """Переносит факты, использования и масштаб исходного расчёта в новую улику."""

    book.observations = list(source.fact_observations)
    book.fact_uses = list(source.fact_uses)
    book.basis_sides = list(source.basis_sides)
    book.sums_additions = source.sums_additions
    book.plan_content_sha256 = source.plan_content_sha256
    book.semantic_model_version = source.semantic_model_version


def _keep_adscr(collect, rows, sums, source, *, sign_convention, marker_class, explicit_phases, direction) -> None:
    periods = []
    for row in rows:
        if row["status"] != "computed":
            continue
        window = tuple(row.get("window") or ())
        earned, paid = sums[(row["axis_id"], row["period_id"])]
        periods.append(
            PeriodResult(
                axis_id=row["axis_id"],
                period_id=row["period_id"],
                status="computed",
                reason=None,
                value=row["value"],
                numerator=earned,
                denominator=paid,
                steps=(
                    TransformationStep(
                        1,
                        "adscr_window",
                        tuple(f"period:{row['axis_id']}:{period_id}" for period_id in window),
                        row["value"],
                        {
                            "window_months": WINDOW_MONTHS,
                            "direction": direction,
                            "input_periods": list(window),
                            "cfads_sum": earned,
                            "debt_service_sum": paid,
                        },
                    ),
                ),
                window_periods=window,
                node_id=f"period:adscr:{row['axis_id']}:{row['period_id']}",
            )
        )
    if not periods:
        return
    book = EvidenceBook(
        metric="adscr",
        sign_convention=sign_convention,
        marker_class=marker_class,
        explicit_phases=explicit_phases,
        plan_content_sha256=None,
    )
    if source is not None:
        _carry_source(book, source)
    book.periods = [*periods, *(source.period_results if source is not None else ())]
    version = REGISTRY[("adscr", "adscr")].implementation_version
    _store_parent(collect, source)
    collect.append(
        book.freeze(
            "succeeded",
            version,
            executor_id="adscr",
            executor_version=version,
            parent_evidence_ids=_evidence_parent(source),
            calculation_origin="calculated",
        )
    )


def _keep_reduction(collect, metric, rows, source, *, sign_convention, marker_class, explicit_phases) -> None:
    axes = []
    for row in rows:
        if row.get("status") == "computed" and row.get("axis_id") not in axes:
            axes.append(row.get("axis_id"))
    summaries = []
    for axis in axes:
        cited = [
            period
            for period in source.period_results
            if period.status == "computed" and period.axis_id == axis
        ]
        refs = tuple(f"period:{period.axis_id}:{period.period_id}" for period in cited)
        steps = []
        for row in rows:
            if row.get("status") != "computed" or row.get("axis_id") != axis:
                continue
            steps.append(
                TransformationStep(
                    len(steps) + 1,
                    metric,
                    refs,
                    row["value"],
                    {"variant": row.get("variant"), "over": list(row.get("over") or [])},
                )
            )
        if not steps:
            continue
        first = next(row for row in rows if row.get("status") == "computed" and row.get("axis_id") == axis)
        summaries.append(
            PeriodResult(
                axis_id=axis,
                period_id=None,
                status="computed",
                reason=None,
                value=first["value"],
                numerator=None,
                denominator=None,
                steps=tuple(steps),
            )
        )
    if not summaries:
        return
    book = EvidenceBook(
        metric=metric,
        sign_convention=sign_convention,
        marker_class=marker_class,
        explicit_phases=explicit_phases,
        plan_content_sha256=source.plan_content_sha256,
        semantic_model_version=source.semantic_model_version,
    )
    _carry_source(book, source)
    book.periods = [*source.period_results, *summaries]
    version = REGISTRY[(metric, metric)].implementation_version
    _store_parent(collect, source)
    collect.append(
        book.freeze(
            "succeeded",
            version,
            executor_id=metric,
            executor_version=version,
            parent_evidence_ids=_evidence_parent(source),
            parent_period_ids=_period_ids(source),
            calculation_origin="calculated",
        )
    )


LOAN_LIFE_INPUTS = ("debt_service", "cfads", "debt_outstanding", "discount_rate")


@implements("llcr", "llcr", implementation_version="llcr@1", inputs=LOAN_LIFE_INPUTS)
@implements("plcr", "plcr", implementation_version="plcr@1", inputs=LOAN_LIFE_INPUTS)
def loan_life_ratio(
    metric: str,
    *,
    facts: list[dict],
    bindings: list[dict],
    periods: list[dict],
    period_phase: dict,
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
    sheet = _assume_sheet_units(facts, [primaries["cfads"], primaries["debt_outstanding"]], warnings)
    book = _open_llcr_book(plan, sign_convention, marker_class, explicit_phases) if metric == "llcr" else None
    cfads = _sums(facts, primaries["cfads"], aligned, periods, sheet=sheet, book=book, concept="cfads")
    debt = _sums(facts, primaries["debt_service"], aligned, periods, sheet=sheet, book=book, concept="debt_service")
    balance = _sums(
        facts, primaries["debt_outstanding"], aligned, periods, sheet=sheet, book=book, concept="debt_outstanding"
    )
    rate_by_key = _sums(facts, primaries["discount_rate"], aligned, periods, book=book, concept="discount_rate")
    rates = sorted(set(rate_by_key.values()))
    rows: list[dict] = []
    for axis in sorted(_axes_of(facts, primaries["debt_service"])):
        ordered = _ordered(periods, axis)
        keyed = [(period, aligned.get((axis, period["period_id"]), (axis, period["period_id"]))) for period in ordered]
        paying = [index for index, (_period, key) in enumerate(keyed) if _payment(debt.get(key, Decimal(0)), sign_convention) != 0]
        if not paying:
            continue
        final = paying[-1]
        fractions = _fractions([period for period, _key in keyed])
        if fractions is None:
            warnings.append({"code": "npv_period_dates_missing", "params": {"axis_id": axis}})
        elif any(not _dated(period) for period, _key in keyed):
            warnings.append({"code": "npv_by_grain", "params": {"axis_id": axis, "grain": ordered[0].get("grain")}})
        for index, (period, key) in enumerate(keyed):
            payment = _payment(debt.get(key, Decimal(0)), sign_convention)
            phase = period_phase.get((axis, period["period_id"]))
            if phase is None:
                phase = period_phase.get((axis, period.get("period_key_base") or period["period_id"]))
            marker = period.get("marker_class")
            if marker_class and marker and marker != marker_class:
                continue
            if not is_coverage_test_period(debt_service_nonzero=payment != 0, phase=phase, explicit_phases=explicit_phases):
                continue
            if metric == "llcr" and index == final:
                horizon = {}
                if book is not None:
                    horizon["_trace_periods"] = [item["period_id"] for item, _key in keyed]
                _emit(rows, book, metric, period, None, "not_computed", "final_debt_service_period", **horizon)
                continue
            if fractions is None:
                _emit(rows, book, metric, period, None, "missing_input", "no_period_dates")
                continue
            owed = balance.get(key)
            if owed is None:
                _emit(rows, book, metric, period, None, "missing_input", "no_binding")
                continue
            if owed <= 0:
                reason = "zero_balance" if owed == 0 else "negative_balance"
                _emit(rows, book, metric, period, None, "not_computed", reason)
                continue
            first = index + 1 if basis == "period_end" else index
            last = final if metric == "llcr" else len(keyed) - 1
            window = keyed[first : last + 1]
            audit: dict = {}
            npv, used, error = _npv(
                window, fractions[first : last + 1], cfads, rate_by_key, rates, key, audit if book is not None else None
            )
            if error:
                _emit(rows, book, metric, period, None, "missing_input", error)
                continue
            if metric == "llcr":
                # §5.7: в числителе LLCR ещё DSRA без дисконта; понятия `dsra_balance` пока нет.
                warnings.append({"code": "dsra_not_included", "params": {"axis_id": axis, "period_id": period["period_id"]}})
            steps = ()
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
                inputs={"npv_cfads": str(npv.quantize(Decimal("0.000001"))), "debt_outstanding": str(owed), "periods": used},
                numerator=npv,
                denominator=owed,
                steps=steps,
            )
        if book is not None:
            _adopt(
                book,
                keyed[final][0],
                aligned,
                (("horizon_boundary", "debt_service", {item_key for _item, item_key in keyed}),),
                {},
            )
    if book is not None and _llcr_audit_ready(book):
        _llcr_draft.set(book)
    return _result(metric, rows, warnings=warnings)


def _debt_service_pinned(plan) -> bool:
    """LLCR без закреплённой строки debt_service полную улику не получает."""

    if plan is None or getattr(plan, "status", None) != "resolved":
        return False
    roles = {
        item.role
        for item in getattr(plan, "execution_control", ()) or ()
        if item.concept == "debt_service" and item.row_key
    }
    return {"coverage_test_eligibility", "horizon_boundary"} <= roles


def _open_llcr_book(plan, sign_convention: str, marker_class, explicit_phases: bool) -> EvidenceBook | None:
    """Книга LLCR. Способ показа периода здесь не сверяется, basis_sides остаётся пустым."""

    if not _debt_service_pinned(plan):
        return None
    return EvidenceBook(
        metric="llcr",
        sign_convention=sign_convention,
        marker_class=marker_class,
        explicit_phases=explicit_phases,
        plan_content_sha256=plan.content_sha256,
        semantic_model_version=getattr(plan, "semantic_model_version", None),
    )


def _emit(rows: list[dict], book: EvidenceBook | None, metric: str, period, value, status: str, reason, **extra) -> None:
    numerator = extra.pop("numerator", None)
    denominator = extra.pop("denominator", None)
    steps = extra.pop("steps", ())
    rows.append(_row(metric, period, value, status, reason, **extra))
    if book is None:
        return
    book.periods.append(
        PeriodResult(
            axis_id=rows[-1].get("axis_id"),
            period_id=rows[-1].get("period_id"),
            status=str(rows[-1].get("status")),
            reason=rows[-1].get("reason"),
            value=rows[-1].get("value"),
            numerator=numerator,
            denominator=denominator,
            steps=tuple(steps),
            window_periods=tuple(rows[-1].get("window") or ()),
        )
    )


def _npv_step(book: EvidenceBook, window, total: Decimal, audit: dict) -> TransformationStep:
    refs: list[str] = []
    origins = (book.origins or {}).get("cfads", {})
    for _period, key in window:
        refs.extend(origins.get(key, {}).get("refs") or ())
    return TransformationStep(
        1,
        "npv",
        tuple(refs),
        total,
        {
            "window_periods": tuple(audit.get("window_periods") or ()),
            "rates": tuple(audit.get("rates") or ()),
            "time_fractions": tuple(audit.get("time_fractions") or ()),
            "discount_result": audit.get("discount_result", total),
        },
    )


def _llcr_audit_ready(book: EvidenceBook) -> bool:
    """Полная улика есть, только когда факты, числитель, знаменатель и шаги NPV записаны."""

    computed = [item for item in book.periods or [] if item.status == "computed"]
    if not book.observations or not book.fact_uses or not computed:
        return False
    return all(item.numerator is not None and item.denominator is not None and item.steps for item in computed)


def _stage_llcr_evidence(result: dict, plan) -> None:
    """Полная улика только у решённого плана с закреплённым debt_service.

    Хеш — содержание книги, FIPS 180-4. Идентичность прогона остаётся на исходе.
    Без фактов и шагов NPV статус evidence_available не ставится.
    https://csrc.nist.gov/publications/detail/fips/180/4/final
    """

    book = _llcr_draft.get()
    _llcr_draft.set(None)
    if result.get("status") != "succeeded" or not _debt_service_pinned(plan) or book is None:
        return
    if not _llcr_audit_ready(book):
        return
    from finance_analysis.domain.calculation.plan.execution_branches import peek_trace

    fields = trace_fields(peek_trace())
    version = REGISTRY[("llcr", "llcr")].implementation_version
    stage_evidence(
        book.freeze(
            "succeeded",
            version,
            executor_id="llcr",
            executor_version=version,
            definition_hash=getattr(plan, "definition_hash", None),
            calculation_origin="calculated",
            evidence_status="evidence_available",
            **fields,
        )
    )


def _unresolved_plan(metric: str, plan) -> dict:
    """Статус плана — ответ. Связанный путь сюда не доходит, если план не resolved."""

    return {
        "metric": metric,
        "rows": [],
        "needs_input": [item.as_dict() for item in plan.needs_input],
        "missing_inputs": [item.subject for item in plan.needs_input],
        "warnings": [item.as_dict() for item in plan.warnings],
        "status": "needs_input" if plan.status == "needs_input" else "missing_input",
    }


def _fractions(ordered: list[dict]) -> list[Decimal] | None:
    """Доля года каждого периода: по датам, иначе по `grain`; ни того ни другого — None."""

    found = []
    for period in ordered:
        if _dated(period):
            days = (period["period_end"] - period["period_start"]).days + 1
            found.append(Decimal(days) / DAYS_IN_YEAR)
            continue
        months = grain_months(period.get("grain"))
        if months is None:
            return None
        found.append(Decimal(months) / Decimal(12))
    return found

fractions = _fractions


def _npv(window, fractions, cfads, rate_by_key, rates, valuation_key, audit: dict | None = None) -> tuple[Decimal, int, str | None]:
    """NPV CFADS окна на дату оценки; дисконт накапливается по периодам.

    Период окна без CFADS — `no_binding`, как у DSCR: ноль вместо факта не
    подставляется. Ставка вне `RATE_RANGE` — `rate_out_of_range`.
    ``audit`` получает окно, ставки, доли года и итог только у успешного прохода.
    """

    with localcontext() as ctx:
        _ctx(ctx)
        total = Decimal(0)
        factor = Decimal(1)
        used = 0
        seen_periods: list[str] = []
        seen_rates: list[Decimal] = []
        seen_fractions: list[Decimal] = []
        for (period, key), fraction in zip(window, fractions, strict=True):
            rate = rate_by_key.get(key)
            if rate is None:
                rate = rate_by_key.get(valuation_key)
            if rate is None:
                if len(rates) != 1:
                    return Decimal(0), 0, "rate_not_at_period"
                rate = rates[0]
            if not RATE_RANGE[0] <= rate <= RATE_RANGE[1]:
                return Decimal(0), 0, "rate_out_of_range"
            factor = factor / (Decimal(1) + rate) ** fraction
            flow = cfads.get(key)
            if flow is None:
                return Decimal(0), 0, "no_binding"
            total += flow * factor
            used += 1
            seen_periods.append(str(period["period_id"]))
            seen_rates.append(rate)
            seen_fractions.append(fraction)
        if audit is not None:
            audit["window_periods"] = seen_periods
            audit["rates"] = seen_rates
            audit["time_fractions"] = seen_fractions
            audit["discount_result"] = total
        return total, used, None

npv = _npv


# Метрика → понятия, чьи ячейки цитируются за периоды окна строки (§5.7).
_CITED = {
    "dscr": ("cfads", "debt_service"),
    "adscr": ("cfads", "debt_service"),
    "dscr_min": ("cfads", "debt_service"),
    "dscr_avg": ("cfads", "debt_service"),
    "llcr": ("cfads",),
    "plcr": ("cfads",),
    "icr": ("ebitda", "ebit", "interest"),
    "icr_ebit": ("ebit", "interest"),
}


def ratio_cells(row: dict, facts: list[dict], bindings: list[dict], periods: list[dict], absent: frozenset[str]) -> list[dict]:
    """Факты книги, из которых посчитана строка коэффициента: окно строки и знаменатель LLCR/PLCR.

    Периоды окна — с оси обслуживания долга; факты других листов стыкуются по шкале.
    """

    if row.get("status") != "computed" or row.get("axis_id") is None:
        return []
    components = row.get("components")
    if isinstance(components, list):
        wanted = set()
        for component in components:
            if not isinstance(component, dict) or component.get("included") is False or component.get("value") is None:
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
    cited_cells = [cell for group in named.values() if isinstance(group, list) for cell in group]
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
        scoped["debt_outstanding"] = {aligned.get((axis, row["period_id"]), (axis, row["period_id"]))}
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
    "DIRECTIONS",
    "LOAN_LIFE",
    "METRIC_INPUTS",
    "RATIO",
    "REDUCED",
    "WINDOWED",
    "add_months",
    "adscr",
    "dscr_reductions",
    "grain_months",
    "loan_life_ratio",
    "ratio_cells",
]
