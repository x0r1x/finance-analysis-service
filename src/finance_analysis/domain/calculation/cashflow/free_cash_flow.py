"""Корпоративный FCFF. Произведение (1 − t) считает этот модуль, не YAML.

fcff = operating_cash_flow + shield − capex.
Щит есть только когда проценты уже вычтены из выбранной строки OCF:
величина уплаченных процентов × (1 − ставка этого периода).
Нет строки OCF — из прибыли и амортизации её не собирать. Ставку 20% не подставлять.
Сверка пишет fcff_book_mismatch только по цитатам аргумента book.
Разбор коэффициентов цитату не ищет. Ячейка книги входом не является.
"""

from __future__ import annotations

from typing import Any

from finance_analysis.domain.calculation.coverage.engine.metrics import (
    confirm_paid_interest,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import (
    stated_digits as _stated_digits,
)
from finance_analysis.domain.calculation.plan.metric_contract import implements
from finance_analysis.domain.mapping import (
    aligned_keys,
    unconfirmed_scale,
)
from finance_analysis.domain.mapping import primaries as _primaries
from finance_analysis.domain.model_types import sheet_name_key

from .fcf_book import ambiguous_primary as _ambiguous_primary
from .fcf_book import book_mismatch as _book_mismatch
from .fcf_formula import financing as _financing
from .fcf_formula import formula_candidate as _formula_candidate
from .fcf_formula import on_statement as _on_statement
from .fcf_period import fcff_rows
from .fcf_rates import PAID_BASES as _PAID_BASES
from .fcf_rates import interest_rows as _interest_rows
from .fcf_rates import rates as _rates
from .fcf_rows import ambiguous as _ambiguous
from .fcf_rows import blank as _blank
from .fcf_rows import flow as _flow
from .fcf_rows import missing as _missing
from .fcf_rows import ocf_periods as _ocf_periods


@implements(
    "fcff",
    "fcff",
    implementation_version="fcff@1",
    inputs=("operating_cash_flow", "capex"),
    optional_inputs=("interest", "interest_paid", "income_tax_rate"),
)
def free_cash_flow(
    *,
    facts: list[dict],
    bindings: list[dict],
    periods: list[dict],
    sign_convention: str = "outflow_negative",
    absent: frozenset[str] = frozenset(),
    links: list[dict] | None = None,
    book: list[dict] | None = None,
    statement_sheets: frozenset[str] = frozenset(),
    plan: Any | None = None,
    _inside: bool = False,
) -> dict:
    if not _inside:
        from finance_analysis.domain.calculation.plan.execution_branches import (
            FCFF,
            run_branch,
        )

        return run_branch(
            FCFF,
            {},
            facts,
            bindings,
            lambda: free_cash_flow(
                facts=facts,
                bindings=bindings,
                periods=periods,
                sign_convention=sign_convention,
                absent=absent,
                links=links,
                book=book,
                statement_sheets=statement_sheets,
                plan=plan,
                _inside=True,
            ),
            periods=periods,
        )
    if plan is not None:
        if plan.status == "needs_input":
            subject = (
                plan.needs_input[0].subject
                if plan.needs_input
                else "operating_cash_flow"
            )
            return _finish(_ambiguous(subject), [], periods, book)
        if plan.status != "resolved":
            subject = (
                plan.needs_input[0].subject
                if plan.needs_input
                else "operating_cash_flow"
            )
            return _finish(_missing(subject), [], periods, book)
        from finance_analysis.domain.calculation.plan.resolved_plan import bound_rows

        primaries = bound_rows(plan, bindings)
        from finance_analysis.domain.calculation.plan.execution_branches import claim

        claim("operating_cash_flow")
        claim("capex")
        ocf = primaries.get("operating_cash_flow")
        capex = primaries.get("capex")
        if ocf is None:
            return _finish(_missing("operating_cash_flow"), [], periods, book)
        if capex is None:
            return _finish(_missing("capex"), [], periods, book)
        basis = plan.shield.basis if plan.shield is not None else "unknown"
    else:
        primaries = _primaries(bindings, absent)
        clash = _ambiguous_primary(bindings, absent)
        if clash:
            return _finish(_ambiguous(clash), [], periods, book)
        from finance_analysis.domain.calculation.plan.execution_branches import claim

        claim("operating_cash_flow")
        claim("capex")
        ocf = primaries.get("operating_cash_flow")
        capex = primaries.get("capex")
        if ocf is None:
            return _finish(_missing("operating_cash_flow"), [], periods, book)
        if capex is None:
            return _finish(_missing("capex"), [], periods, book)
        confirm_paid_interest(primaries, bindings, absent)
        statement = frozenset(sheet_name_key(name) for name in statement_sheets)
        basis = _basis(ocf, bindings, absent, facts, links or [], statement)
    from finance_analysis.domain.calculation.plan.execution_branches import claim

    claim("interest_paid")
    claim("interest")
    paid = primaries.get("interest_paid")
    accrued = primaries.get("interest")
    if (
        accrued is not None
        and paid is not None
        and accrued.get("row_key") == paid.get("row_key")
    ):
        accrued = None
    watched = [ocf, capex]
    if paid is not None:
        watched.append(paid)
    if unconfirmed_scale(facts, watched):
        rows = [
            _blank(period, "scale_unconfirmed")
            for period in _ocf_periods(facts, ocf, periods)
        ]
        return _finish(
            {
                "metric": "fcff",
                "rows": rows,
                "needs_input": [],
                "warnings": [],
                "status": "not_computed",
            },
            rows,
            periods,
            book,
        )
    claim("income_tax_rate")
    rate_row = primaries.get("income_tax_rate")
    aligned = aligned_keys(periods)
    ocf_flow = _flow(facts, ocf, aligned, periods)
    capex_flow = _flow(facts, capex, aligned, periods)
    paid_flow = _flow(facts, paid, aligned, periods) if paid is not None else {}
    accrued_flow = (
        _flow(facts, accrued, aligned, periods) if accrued is not None else {}
    )
    ocf_axes = {
        fact.get("axis_id")
        for fact in facts
        if fact.get("row_key") == ocf.get("row_key")
    }
    table, rate_periods = (
        _rates(facts, rate_row, aligned, ocf_axes) if rate_row else ({}, [])
    )
    rows, warnings = fcff_rows(
        facts=facts,
        periods=periods,
        aligned=aligned,
        ocf=ocf,
        capex=capex,
        paid=paid,
        accrued=accrued,
        rate_row=rate_row,
        ocf_flow=ocf_flow,
        capex_flow=capex_flow,
        paid_flow=paid_flow,
        accrued_flow=accrued_flow,
        table=table,
        rate_periods=rate_periods,
        basis=basis,
        sign_convention=sign_convention,
    )
    status = (
        "succeeded"
        if any(item["status"] == "computed" for item in rows)
        else "not_computed"
    )
    return _finish(
        {
            "metric": "fcff",
            "rows": rows,
            "needs_input": [],
            "warnings": warnings,
            "status": status,
        },
        rows,
        periods,
        book,
    )


def shield_concepts(
    metric: str,
    bindings: list[dict],
    absent: frozenset[str],
    facts: list[dict],
    links: list[dict],
    statement_sheets: frozenset[str],
) -> tuple[str, ...]:
    """Понятия щита, которые читает расчёт. У любой метрики, кроме FCFF, пусто.

    Базис тот же, что у ``free_cash_flow``: ``interest_included`` и ``candidate``
    берут ``interest_paid``. ``interest_excluded`` и ``unknown`` не берут.
    """

    if metric != "fcff":
        return ()
    rows = [dict(row) for row in bindings]
    ocf = _primaries(rows, absent).get("operating_cash_flow")
    if ocf is None:
        return ()
    statement = frozenset(sheet_name_key(name) for name in statement_sheets)
    basis = _basis(ocf, rows, absent, list(facts or []), list(links or []), statement)
    if basis in _PAID_BASES:
        return ("interest_paid",)
    return ()


def _basis(
    ocf: dict,
    bindings: list[dict],
    absent: frozenset[str],
    facts: list[dict],
    links: list[dict],
    statement: frozenset[str],
) -> str:
    rows = _interest_rows(bindings, absent)
    coded = [row for row in rows if _stated_digits(row) == "4123"]
    if _on_statement(ocf, statement) and _stated_digits(ocf) == "4100" and coded:
        return "interest_included"
    if rows and not coded and all(_financing(row) for row in rows):
        return "interest_excluded"
    if _formula_candidate(ocf, bindings, absent, facts, links):
        return "candidate"
    return "unknown"


basis = _basis


def _finish(result: dict, rows: list[dict], periods: list[dict], book) -> dict:
    notes = _book_mismatch(rows, periods, book or [])
    if notes:
        result["warnings"] = [*result["warnings"], *notes]
    return result


ambiguous_primary = _ambiguous_primary


__all__ = [
    "ambiguous_primary",
    "basis",
    "free_cash_flow",
    "shield_concepts",
]
