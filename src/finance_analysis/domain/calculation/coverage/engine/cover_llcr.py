"""cover llcr."""

from __future__ import annotations

from contextvars import ContextVar
from decimal import (
    Decimal,
    localcontext,
)

from finance_analysis.domain.calculation.coverage.engine.window import dated as _dated
from finance_analysis.domain.calculation.evidence.calculation_evidence import (
    EvidenceBook,
    PeriodResult,
    TransformationStep,
    stage_evidence,
    trace_fields,
)
from finance_analysis.domain.calculation.plan.metric_contract import REGISTRY

from .cover_rows import DAYS_IN_YEAR, RATE_RANGE, grain_months
from .cover_rows import ctx as _ctx
from .cover_rows import row as _row

# Черновик улики LLCR между внутренним расчётом и печатью следа.
_llcr_draft: ContextVar[EvidenceBook | None] = ContextVar(
    "llcr_evidence_draft", default=None
)


LOAN_LIFE_INPUTS = ("debt_service", "cfads", "debt_outstanding", "discount_rate")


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


def _open_llcr_book(
    plan, sign_convention: str, marker_class, explicit_phases: bool
) -> EvidenceBook | None:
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


def _emit(
    rows: list[dict],
    book: EvidenceBook | None,
    metric: str,
    period,
    value,
    status: str,
    reason,
    **extra,
) -> None:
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


def _npv_step(
    book: EvidenceBook, window, total: Decimal, audit: dict
) -> TransformationStep:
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
    return all(
        item.numerator is not None and item.denominator is not None and item.steps
        for item in computed
    )


def _stage_llcr_evidence(result: dict, plan) -> None:
    """Полная улика только у решённого плана с закреплённым debt_service.

    Хеш — содержание книги, FIPS 180-4. Идентичность прогона остаётся на исходе.
    Без фактов и шагов NPV статус evidence_available не ставится.
    https://csrc.nist.gov/publications/detail/fips/180/4/final
    """

    book = _llcr_draft.get()
    _llcr_draft.set(None)
    if (
        result.get("status") != "succeeded"
        or not _debt_service_pinned(plan)
        or book is None
    ):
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


def _npv(
    window,
    fractions,
    cfads,
    rate_by_key,
    rates,
    valuation_key,
    audit: dict | None = None,
) -> tuple[Decimal, int, str | None]:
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


CITED = _CITED


debt_service_pinned = _debt_service_pinned


emit = _emit


fractions = _fractions


llcr_audit_ready = _llcr_audit_ready


llcr_draft = _llcr_draft


npv = _npv


npv_step = _npv_step


open_llcr_book = _open_llcr_book


stage_llcr_evidence = _stage_llcr_evidence


unresolved_plan = _unresolved_plan

__all__ = [
    "CITED",
    "LOAN_LIFE_INPUTS",
    "debt_service_pinned",
    "emit",
    "fractions",
    "llcr_audit_ready",
    "llcr_draft",
    "npv",
    "npv_step",
    "open_llcr_book",
    "stage_llcr_evidence",
    "unresolved_plan",
]
