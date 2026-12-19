"""Номинальный LLCR, ставка эскроу и сводки housing. NPV LLCR и pf этот модуль не считает.

Пустая ячейка не становится нулём. Исключённая или неразнесённая сумма не меняет число.
Каждая строка подписана своим составом и не называется универсальным DSCR.
"""

from __future__ import annotations

from decimal import (
    Decimal,
    localcontext,
)

from finance_analysis.domain.calculation.coverage.engine.cover_metrics import (
    WINDOW_MONTHS,
    grain_months,
)
from finance_analysis.domain.calculation.coverage.engine.cover_metrics import (
    ordered as _ordered,
)
from finance_analysis.domain.calculation.coverage.engine.cover_metrics import (
    window as _window,
)
from finance_analysis.domain.calculation.coverage.engine.housing_dscr import (
    COMPOSITION,
    SERVICE_NOTE,
    collect_interval,
    housing_dscr,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import (
    aligned_keys,
    quantize_ratio,
)
from finance_analysis.domain.calculation.plan.metric_contract import (
    ConceptDependency,
    ConceptGroup,
    DynamicInputs,
    implements,
)

from .housing_names import LLCR_FLOWS as _LLCR_FLOWS
from .housing_names import NOMINAL as _NOMINAL
from .housing_names import SUMMARY as _SUMMARY
from .housing_profile import decimal as _decimal
from .housing_profile import (
    llcr_definition_error,
    profile_variant,
    scale_error,
    use_housing_cover,
)
from .housing_rows import at as _at
from .housing_rows import axes as _axes
from .housing_rows import calendar_problem as _calendar_problem
from .housing_rows import cash_of as _cash_of
from .housing_rows import definition_id
from .housing_rows import divide as _divide
from .housing_rows import envelope as _envelope
from .housing_rows import horizon as _horizon
from .housing_rows import metric_row as _metric_row
from .housing_rows import none_confirmed as _none_confirmed
from .housing_rows import ratio_row as _ratio_row
from .housing_rows import series_problem as _series_problem
from .housing_rows import service as _service
from .housing_rows import shaped as _shaped
from .housing_rows import status as _status
from .housing_rows import stock as _stock
from .housing_rows import sum as _sum

_CBR = (
    "Вариант llcr.cbr590, не универсальный DSCR и не NPV LLCR. "
    "Номинальная сумма проектного потока (cfo_statement + cfi_statement + financing_inflows) "
    "плюс иные деньги guaranteed_funds один раз, делённая на номинальную сумму "
    "senior_principal и senior_interest_paid за весь срок. Дисконта нет. "
    "Пустая ячейка не заменяется нулём. Комиссии и свопы в эту дробь не входят. "
    "Запас читается на последнем периоде оси." + SERVICE_NOTE
)


_DOMRF = (
    "Вариант llcr.domrf, не универсальный DSCR и не NPV LLCR. "
    "Числитель — та же сумма проектного потока сервиса, не неопубликованная расшифровка ДОМ.РФ. "
    "Знаменатель — credit_limit плюс сумма senior_interest_paid. "
    "Погашение тела и debt_outstanding лимит не подменяют. Дисконта нет. "
    "Лимит читается на последнем периоде оси." + SERVICE_NOTE
)


_RATE = (
    "Ставка escrow_blended_rate: покрытая часть выбранного долга умножается на специальную ставку "
    "или на ступень профиля, непокрытая — на базовую, частное делится на выбранный долг. "
    "Шкала 2019 года в код не зашита. Это не коэффициент покрытия долга. "
    "Ставки — доли от 0 до 1. Пороги ступеней строго по возрастанию, код их не сортирует."
    + SERVICE_NOTE
)


def dispatch_cover(
    metric: str,
    *,
    metric_variant,
    dscr_variant,
    profile,
    basis: str,
    direction: str,
    common: dict,
    plan=None,
):
    if not use_housing_cover(metric, metric_variant, dscr_variant, profile):
        return None
    return housing_cover(
        metric,
        facts=common["facts"],
        bindings=common["bindings"],
        periods=common["periods"],
        sign_convention=common["sign_convention"],
        absent=common["absent"],
        profile=profile,
        variant=metric_variant,
        direction=direction,
        basis=basis,
        plan=plan,
    )


def housing_cover(
    metric: str,
    *,
    facts: list[dict],
    bindings: list[dict],
    periods: list[dict],
    sign_convention: str = "outflow_negative",
    absent: frozenset[str] = frozenset(),
    profile: dict | None = None,
    variant: str | None = None,
    direction: str = "lookback",
    basis: str = "period_end",
    plan=None,
) -> dict:
    if plan is not None:
        from finance_analysis.domain.calculation.plan.resolved_plan import (
            bindings_for_plan,
        )

        bindings = list(bindings_for_plan(bindings, plan))
    if metric == "escrow_blended_rate":
        return _rate(facts, bindings, periods, sign_convention, absent, profile)
    if metric == "llcr":
        return _llcr(
            facts, bindings, periods, sign_convention, absent, profile, variant
        )
    return _family(
        metric,
        facts,
        bindings,
        periods,
        sign_convention,
        absent,
        profile,
        direction,
        basis,
    )


_LLCR_CASH = ConceptGroup("проектный поток", _LLCR_FLOWS)


# collect_interval читает тот же _DEBT, что и жилищный DSCR.
_LLCR_DEBT = ConceptGroup(
    "старший долг",
    (
        "senior_principal",
        "senior_interest_paid",
        "principal",
        "interest",
        "debt_service",
    ),
)


_CBR_DYNAMIC = DynamicInputs(
    groups=(_LLCR_CASH, _LLCR_DEBT),
    dependencies=(
        ConceptDependency("profile", "guaranteed_funds_none", ("guaranteed_funds",)),
    ),
)


_DOMRF_DYNAMIC = DynamicInputs(
    groups=(_LLCR_CASH, _LLCR_DEBT),
    dependencies=(ConceptDependency("variant", "domrf", ("credit_limit",)),),
)


_FROM_HOUSING = DynamicInputs(components=(("dscr", "dscr.housing"),))


@implements(
    "llcr",
    "llcr.cbr590",
    mode="dynamic",
    reason="гарантированные деньги зависят от профиля, долг читается шире формулы",
    dynamic_inputs=_CBR_DYNAMIC,
    implementation_version="llcr.cbr590@1",
)
@implements(
    "llcr",
    "llcr.domrf",
    mode="dynamic",
    reason="лимит и старшее тело читаются по правилу варианта",
    dynamic_inputs=_DOMRF_DYNAMIC,
    implementation_version="llcr.domrf@1",
)
def _llcr(
    facts, bindings, periods, convention, absent, profile, variant, _inside=False
):
    choice = profile_variant(profile, "llcr_definition") or variant or "cbr590"
    if choice not in _NOMINAL:
        return _envelope(
            "llcr",
            [],
            "not_computed",
            message="llcr_definition.variant: cbr590 или domrf",
        )
    if not _inside:
        from finance_analysis.domain.calculation.plan.execution_branches import (
            branch_for,
            run_branch,
        )

        confirmed = _none_confirmed(profile)
        branch = (
            None
            if choice == "cbr590" and confirmed is None
            else branch_for("llcr", variant=choice)
        )
        if branch is None:
            return _llcr(
                facts, bindings, periods, convention, absent, profile, variant, True
            )
        values = (
            {"guaranteed_funds_none": confirmed is True} if choice == "cbr590" else {}
        )
        return run_branch(
            branch,
            values,
            facts,
            bindings,
            lambda: _llcr(
                facts, bindings, periods, convention, absent, profile, variant, True
            ),
            periods=periods,
        )
    aligned = aligned_keys(periods)
    rows = []
    for axis in _axes([], periods):
        ordered = _ordered(periods, axis)
        if _calendar_problem(ordered):
            rows.append(_life_stop(choice, axis, "calendar_gap"))
            continue
        rows.append(
            _life_row(
                choice,
                axis,
                ordered,
                facts,
                bindings,
                aligned,
                convention,
                absent,
                profile,
            )
        )
    return _envelope("llcr", rows, _status(rows), variant=choice)


def _life_stop(choice, axis, reason, missing=None):
    text = _CBR if choice == "cbr590" else _DOMRF
    composition = _llcr_composition(choice)
    return _metric_row(
        "llcr",
        axis,
        None,
        "not_computed",
        reason,
        choice,
        text,
        composition,
        missing=missing,
    )


def _llcr_composition(choice) -> str:
    if choice == "cbr590":
        return (
            "cfo_statement + cfi_statement + financing_inflows + guaranteed_funds / "
            "senior_principal + senior_interest_paid"
        )
    return "cfo_statement + cfi_statement + financing_inflows / credit_limit + senior_interest_paid"


def _life_row(
    choice, axis, ordered, facts, bindings, aligned, convention, absent, profile
):
    text = _CBR if choice == "cbr590" else _DOMRF
    composition = _llcr_composition(choice)
    if not ordered:
        return _life_stop(choice, axis, "missing_component")
    cash = Decimal(0)
    debt = Decimal(0)
    interest_total = Decimal(0)
    missing: list[str] = []
    blocked = None
    for period in ordered:
        item = collect_interval(period, facts, bindings, aligned, convention, absent)
        hole = [name for name in _LLCR_FLOWS if name in item["missing"]]
        if (
            hole
            or item["denom_reason"]
            or item["principal"] is None
            or item["interest"] is None
        ):
            missing.extend(hole)
            if item["principal"] is None and "senior_principal" not in hole:
                missing.append("senior_principal")
            if item["interest"] is None:
                missing.append("senior_interest_paid")
            blocked = item["denom_reason"] or "missing_component"
            continue
        for name in _LLCR_FLOWS:
            cash += item["flows"][name]
        debt += item["principal"] + item["interest"]
        interest_total += item["interest"]
    if blocked:
        return _life_stop(choice, axis, blocked, missing=sorted(set(missing)))
    if choice == "cbr590":
        from finance_analysis.domain.calculation.plan.execution_branches import claim

        claim("guaranteed_funds")
        extra, problem = _stock(
            facts, bindings, ordered, "guaranteed_funds", convention, absent
        )
        if problem == "stock_conflict":
            return _life_stop(choice, axis, "stock_conflict")
        if problem and _none_confirmed(profile) is not True:
            return _life_stop(
                choice, axis, "missing_component", missing=["guaranteed_funds"]
            )
        extra = Decimal(0) if problem else extra
        parts = {
            "project_cash": format(cash, "f"),
            "guaranteed_funds": format(extra, "f"),
            "denominator": format(debt, "f"),
        }
        return _ratio_row(
            "llcr",
            axis,
            cash + extra,
            debt,
            choice,
            text,
            composition,
            parts,
            horizon=_horizon(ordered),
        )
    from finance_analysis.domain.calculation.plan.execution_branches import claim

    claim("credit_limit")
    limit, problem = _stock(
        facts, bindings, ordered, "credit_limit", convention, absent
    )
    if problem == "stock_conflict":
        return _life_stop(choice, axis, "stock_conflict")
    if problem or limit is None:
        return _life_stop(choice, axis, "missing_component", missing=["credit_limit"])
    parts = {
        "project_cash": format(cash, "f"),
        "credit_limit": format(limit, "f"),
        "senior_interest_paid": format(interest_total, "f"),
    }
    return _ratio_row(
        "llcr",
        axis,
        cash,
        limit + interest_total,
        choice,
        text,
        composition,
        parts,
        horizon=_horizon(ordered),
    )


def _family(
    metric,
    facts,
    bindings,
    periods,
    convention,
    absent,
    profile,
    direction,
    basis,
    _inside=False,
):
    kept_basis = basis
    if not _inside:
        from finance_analysis.domain.calculation.plan.execution_branches import (
            branch_for,
            housing_flags,
            housing_values,
            run_branch,
        )

        parsed = housing_flags(profile)
        branch = branch_for(metric, variant="housing", profile=profile)
        if isinstance(parsed, tuple) and branch is not None:
            return run_branch(
                branch,
                housing_values(
                    parsed[0],
                    parsed[1],
                    parsed[2],
                    direction if metric == "adscr" else None,
                ),
                facts,
                bindings,
                lambda: _family(
                    metric,
                    facts,
                    bindings,
                    periods,
                    convention,
                    absent,
                    profile,
                    direction,
                    kept_basis,
                    True,
                ),
                periods=periods,
            )
    series = housing_dscr(
        facts=facts,
        bindings=bindings,
        periods=periods,
        sign_convention=convention,
        absent=absent,
        profile=profile,
    )
    if series.get("message"):
        return _envelope(
            metric, [], "not_computed", message=series["message"], variant="housing"
        )
    rows = []
    for axis in _axes(series["rows"], periods):
        members = [row for row in series["rows"] if row.get("axis_id") == axis]
        ordered = _ordered(periods, axis)
        shape = _series_problem(ordered)
        if shape:
            rows.extend(_shaped(metric, axis, shape))
            continue
        if metric == "adscr":
            rows.extend(_adscr(axis, members, ordered, direction))
        elif metric == "dscr_avg":
            rows.extend(_average(axis, members))
        else:
            rows.append(_minimum(axis, members))
    return _envelope(
        metric,
        rows,
        _status(rows),
        variant="housing",
        warnings=series.get("warnings") or [],
    )


@implements(
    "dscr_min",
    "dscr_min.housing",
    mode="dynamic",
    reason="ряд считает housing_dscr",
    dynamic_inputs=_FROM_HOUSING,
    implementation_version="dscr_min.housing@1",
)
def _minimum(axis, members):
    blocked = [row for row in members if row["status"] == "not_computed"]
    if blocked:
        missing = sorted({name for row in blocked for name in row.get("missing") or []})
        return _metric_row(
            "dscr_min",
            axis,
            None,
            "not_computed",
            "missing_component",
            "housing",
            _SUMMARY,
            COMPOSITION,
            missing=missing,
        )
    usable = [
        row
        for row in members
        if row["status"] == "computed" and row.get("value") is not None
    ]
    excluded = [
        row["period_id"] for row in members if row["status"] == "no_debt_service"
    ]
    if not usable:
        return _metric_row(
            "dscr_min",
            axis,
            None,
            "not_computed",
            "no_computed_intervals",
            "housing",
            _SUMMARY,
            COMPOSITION,
            excluded=excluded,
        )
    lowest = min(usable, key=lambda row: row["value"])
    return _metric_row(
        "dscr_min",
        axis,
        lowest["value"],
        "computed",
        None,
        "housing",
        _SUMMARY,
        lowest.get("composition") or COMPOSITION,
        excluded=excluded,
        over=[row["period_id"] for row in usable],
    )


@implements(
    "dscr_avg",
    "dscr_avg.housing",
    mode="dynamic",
    reason="ряд считает housing_dscr",
    dynamic_inputs=_FROM_HOUSING,
    implementation_version="dscr_avg.housing@1",
)
def _average(axis, members):
    blocked = [row for row in members if row["status"] == "not_computed"]
    excluded = [
        row["period_id"] for row in members if row["status"] == "no_debt_service"
    ]
    usable = [
        row
        for row in members
        if row["status"] == "computed" and row.get("value") is not None
    ]
    if blocked or not usable:
        missing = sorted({name for row in blocked for name in row.get("missing") or []})
        reason = "missing_component" if blocked else "no_computed_intervals"
        return [
            _metric_row(
                "dscr_avg",
                axis,
                None,
                "not_computed",
                reason,
                "housing",
                _SUMMARY,
                COMPOSITION,
                missing=missing,
                excluded=excluded,
                reduction=name,
            )
            for name in ("mean_of_ratios", "ratio_of_sums")
        ]
    with localcontext() as ctx:
        ctx.prec = 38
        ctx.rounding = "ROUND_HALF_EVEN"
        mean = quantize_ratio(
            sum((row["value"] for row in usable), Decimal(0)) / len(usable)
        )
    numerator = _sum(_cash_of, usable)
    denominator = _sum(_service, usable)
    ratio = None if denominator in (None, 0) else _divide(numerator, denominator)
    composition = usable[0].get("composition") or COMPOSITION
    return [
        _metric_row(
            "dscr_avg",
            axis,
            mean,
            "computed",
            None,
            "housing",
            _SUMMARY,
            composition,
            excluded=excluded,
            reduction="mean_of_ratios",
        ),
        _metric_row(
            "dscr_avg",
            axis,
            ratio,
            "computed" if ratio is not None else "not_computed",
            None if ratio is not None else "zero_denominator",
            "housing",
            _SUMMARY,
            composition,
            excluded=excluded,
            reduction="ratio_of_sums",
        ),
    ]


@implements(
    "adscr",
    "adscr.housing",
    mode="dynamic",
    reason="ряд считает housing_dscr, состав зависит от профиля",
    dynamic_inputs=_FROM_HOUSING,
    implementation_version="adscr.housing@1",
)
def _adscr(axis, members, ordered, direction):
    by_period = {row["period_id"]: row for row in members}
    months = grain_months(ordered[0].get("grain") if ordered else None)
    if months is None or months >= WINDOW_MONTHS:
        return [
            _metric_row(
                "adscr",
                axis,
                None,
                "not_computed",
                "adscr_not_applicable",
                "housing",
                _SUMMARY,
                COMPOSITION,
                period=ordered[0] if ordered else None,
            )
        ]
    rows = []
    for period in ordered:
        window = (
            _window(ordered, period, direction)
            if period.get("period_start") is not None
            else None
        )
        if window is None:
            rows.append(
                _metric_row(
                    "adscr",
                    axis,
                    None,
                    "not_computed",
                    "partial_window",
                    "housing",
                    _SUMMARY,
                    COMPOSITION,
                    period=period,
                )
            )
            continue
        chosen = [
            by_period[item["period_id"]]
            for item in window
            if item["period_id"] in by_period
        ]
        if len(chosen) != len(window) or any(
            row["status"] == "not_computed" for row in chosen
        ):
            missing = sorted(
                {
                    name
                    for row in chosen
                    if row["status"] == "not_computed"
                    for name in row.get("missing") or []
                }
            )
            rows.append(
                _metric_row(
                    "adscr",
                    axis,
                    None,
                    "not_computed",
                    "missing_component",
                    "housing",
                    _SUMMARY,
                    COMPOSITION,
                    period=period,
                    missing=missing,
                )
            )
            continue
        numerator = _sum(_cash_of, chosen)
        denominator = _sum(_service, chosen)
        rows.append(
            _ratio_row(
                "adscr",
                axis,
                numerator,
                denominator,
                "housing",
                _SUMMARY,
                chosen[0].get("composition") or COMPOSITION,
                period=period,
            )
        )
    return rows


@implements(
    "escrow_blended_rate",
    "escrow_blended_rate",
    mode="dynamic",
    reason="входы читаются только при шкале профиля",
    dynamic_inputs=DynamicInputs(
        groups=(ConceptGroup("покрытие", ("escrow_balance", "debt_outstanding")),)
    ),
    implementation_version="escrow_blended_rate@1",
)
def _rate(facts, bindings, periods, convention, absent, profile, _inside=False):
    scale = (profile or {}).get("escrow_rate_scale")
    problem = None if scale is None else scale_error(scale)
    if not _inside and scale is not None and not problem:
        from finance_analysis.domain.calculation.plan.execution_branches import (
            ESCROW,
            run_branch,
        )

        return run_branch(
            ESCROW,
            {"escrow_rate_scale": scale},
            facts,
            bindings,
            lambda: _rate(facts, bindings, periods, convention, absent, profile, True),
            periods=periods,
        )
    rows = []
    aligned = aligned_keys(periods)
    for period in periods:
        if scale is None:
            rows.append(
                _metric_row(
                    "escrow_blended_rate",
                    period.get("axis_id"),
                    None,
                    "not_computed",
                    "rate_scale_unconfigured",
                    "escrow_rate_scale",
                    _RATE,
                    _RATE_COMPOSITION,
                    period=period,
                )
            )
            continue
        if problem:
            rows.append(
                _metric_row(
                    "escrow_blended_rate",
                    period.get("axis_id"),
                    None,
                    "not_computed",
                    "rate_scale_unconfigured",
                    "escrow_rate_scale",
                    _RATE,
                    _RATE_COMPOSITION,
                    period=period,
                )
            )
            continue
        rows.append(_blend(facts, bindings, period, aligned, convention, absent, scale))
    return _envelope(
        "escrow_blended_rate", rows, _status(rows), variant="escrow_rate_scale"
    )


_RATE_COMPOSITION = (
    "(covered × special_or_rung + uncovered × base_rate) / debt_outstanding"
)


def _blend(facts, bindings, period, aligned, convention, absent, scale):
    from finance_analysis.domain.calculation.plan.execution_branches import claim

    claim("debt_outstanding")
    claim("escrow_balance")
    drawn, drawn_missing = _at(
        facts, bindings, period, aligned, "debt_outstanding", convention, absent
    )
    escrow, escrow_missing = _at(
        facts, bindings, period, aligned, "escrow_balance", convention, absent
    )
    missing = [
        name
        for name, flag in (
            ("debt_outstanding", drawn_missing),
            ("escrow_balance", escrow_missing),
        )
        if flag
    ]
    if missing or drawn is None or escrow is None:
        return _metric_row(
            "escrow_blended_rate",
            period.get("axis_id"),
            None,
            "not_computed",
            "missing_component",
            "escrow_rate_scale",
            _RATE,
            _RATE_COMPOSITION,
            period=period,
            missing=missing or ["debt_outstanding", "escrow_balance"],
        )
    if drawn == 0:
        return _metric_row(
            "escrow_blended_rate",
            period.get("axis_id"),
            None,
            "no_debt_service",
            "zero_denominator",
            "escrow_rate_scale",
            _RATE,
            _RATE_COMPOSITION,
            period=period,
        )
    if drawn < 0 or escrow < 0:
        return _metric_row(
            "escrow_blended_rate",
            period.get("axis_id"),
            None,
            "not_computed",
            "negative_balance",
            "escrow_rate_scale",
            _RATE,
            _RATE_COMPOSITION,
            period=period,
        )
    coverage = escrow / drawn
    special = _decimal(scale["special_rate"])
    for rung in sorted(
        scale.get("rungs") or [], key=lambda item: _decimal(item["coverage"])
    ):
        if coverage >= _decimal(rung["coverage"]):
            special = _decimal(rung["rate"])
    covered = min(escrow, drawn)
    uncovered = drawn - covered
    base = _decimal(scale["base_rate"])
    value = _divide(covered * special + uncovered * base, drawn)
    claim("effective_rate")
    book, book_missing = _at(
        facts, bindings, period, aligned, "effective_rate", convention, absent
    )
    warnings = []
    if not book_missing and book is not None and quantize_ratio(book) != value:
        warnings.append("escrow_rate_book_mismatch")
    return _metric_row(
        "escrow_blended_rate",
        period.get("axis_id"),
        value,
        "computed",
        None,
        "escrow_rate_scale",
        _RATE,
        _RATE_COMPOSITION,
        period=period,
        warnings=warnings,
        components={
            "covered": format(covered, "f"),
            "uncovered": format(uncovered, "f"),
            "base_rate": format(base, "f"),
            "special_rate": format(special, "f"),
        },
    )


__all__ = [
    "_LLCR_FLOWS",
    "definition_id",
    "dispatch_cover",
    "housing_cover",
    "llcr_definition_error",
    "profile_variant",
    "scale_error",
    "use_housing_cover",
]
