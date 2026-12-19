"""Расхождения коэффициента, смесь маркеров и дыра в цепочке (§6.1, фаза 2)."""

from __future__ import annotations

from decimal import Decimal

from finance_analysis.domain.audit import (
    ROWS,
    ROWS_LINKS,
    Rule,
    RuleRunResult,
    project_finance_dscr,
)
from finance_analysis.domain.calculation import calculate_coverage
from finance_analysis.domain.findings import (
    AuditInput,
    Finding,
)

from .ratios_bind import TOLERANCE as _TOLERANCE
from .ratios_bind import bound_rows as _bound_rows
from .ratios_bind import cached as _cached
from .ratios_bind import cached_model_row as _cached_model_row
from .ratios_bind import fact_number as _fact_number
from .ratios_bind import named_cells as _named_cells
from .ratios_bind import primary as _primary
from .ratios_bind import row_axes as _row_axes
from .ratios_bind import same_period as _same_period
from .ratios_bind import scaled_facts as _scaled_facts
from .ratios_chain import (
    MARKER_MIX,
    UNMAPPED_IN_METRIC_CHAIN,
    MarkerMix,
    UnmappedInMetricChain,
)
from .ratios_cuts import fact_formula as _fact_formula
from .ratios_cuts import formula_periods_match as _formula_periods_match
from .ratios_periods import dedupe as _dedupe
from .ratios_statement import STATEMENT_REFERENCE, StatementReference
from .ratios_statement import row_metadata_factor as _metadata_factor

_EMPTY_REFERENCE = "справочная строка пуста"


_INCOMPLETE_NUMERATOR = "справочный расчёт книги неполон: числитель пуст"


_ICR_DIVERGENCE = "Справочный коэффициент книги расходится с расчётом FAS."


_ICR_AMBIGUOUS = (
    "На оси расчёта ICR несколько справочных строк покрытия. Сверка не выполнена."
)


class RatioMismatch(Rule):
    def check(self, data: AuditInput) -> list[Finding]:
        return list(self.run(data).findings)

    def run(self, data: AuditInput) -> RuleRunResult:
        if not data.bindings or not project_finance_dscr(data):
            return RuleRunResult(())
        model = _cached_model_row(data, "dscr")
        if (
            model is None
            or _primary(data, "cfads", "dscr") is None
            or _primary(data, "debt_service", "dscr") is None
        ):
            return RuleRunResult(())
        phases = {}
        for row in data.periods:
            phase = row.get("phase")
            if not phase:
                continue
            phases[(row["axis_id"], row["period_id"])] = phase
            base = row.get("period_key_base")
            if base:
                phases[(row["axis_id"], base)] = phase
        outcome = calculate_coverage(
            metric="dscr",
            facts=data.facts,
            bindings=data.bindings,
            periods=data.periods,
            period_phase=phases,
            explicit_phases=bool(phases),
            plan=(data.plans or {}).get("dscr"),
            evidence=True,
        )
        result = outcome.result
        evidence = () if outcome.evidence is None else (outcome.evidence,)
        cached = _cached(data, model["row_key"])
        findings = []
        for row in result["rows"]:
            if row.get("value") is None:
                continue
            key = (row["axis_id"], row["period_id"])
            other = cached.get(key)
            if other is None or abs(Decimal(row["value"]) - other) <= _TOLERANCE:
                continue
            findings.append(
                self.finding(
                    data,
                    row_key=model["row_key"],
                    axis_id=row["axis_id"],
                    period_id=row["period_id"],
                    params={
                        "metric": "dscr",
                        "fas": str(row["value"]),
                        "model": str(other),
                    },
                )
            )
        return RuleRunResult(tuple(findings), evidence)


class IcrReference(Rule):
    """Сверяет ICR FAS со строкой коэффициента книги.

    Числитель — тот, что подтвердил план: EBITDA или EBIT. Ноль или пустое
    значение книги не считается расхождением, если пуст этот числитель.
    Строка `icr` книги — сверка, не вход формулы.
    """

    def check(self, data: AuditInput) -> list[Finding]:
        return list(self.run(data).findings)

    def run(self, data: AuditInput) -> RuleRunResult:
        if data.applicable_metrics is not None and "icr" not in data.applicable_metrics:
            return RuleRunResult(())
        plan = (data.plans or {}).get("icr")
        numerator_keys = None
        if plan is None:
            numerator = _primary(data, "ebitda")
            interest = _primary(data, "interest")
        else:
            chosen = next(
                (item.concept for item in plan.inputs if item.role == "one_of"), None
            )
            numerator = _primary(data, chosen, "icr") if chosen else None
            interest = _primary(data, "interest", "icr")
            numerator_keys = (
                {numerator["row_key"]}
                if numerator and numerator.get("row_key")
                else set()
            )
        if numerator is None or not data.periods:
            return RuleRunResult(())
        computed = {}
        evidence = ()
        if interest is not None:
            phases = {}
            for row in data.periods:
                phase = row.get("phase")
                if phase:
                    phases[(row["axis_id"], row["period_id"])] = phase
            outcome = calculate_coverage(
                metric="icr",
                facts=_scaled_facts(data),
                bindings=data.bindings,
                periods=data.periods,
                period_phase=phases,
                explicit_phases=bool(phases),
                plan=(data.plans or {}).get("icr"),
                evidence=True,
            )
            result = outcome.result
            evidence = () if outcome.evidence is None else (outcome.evidence,)
            computed = {
                (row["axis_id"], row["period_id"]): row
                for row in result["rows"]
                if row.get("value") is not None
            }
        fas_axes = {axis for axis, _period in computed}
        if not fas_axes:
            fas_axes = _row_axes(data, numerator["row_key"])
        reference = _coverage_reference(
            data,
            fas_axes,
            None if interest is None else interest["row_key"],
            numerator_keys,
        )
        if reference is None:
            return RuleRunResult((), evidence)
        if reference == "ambiguous":
            return RuleRunResult(
                (
                    self.finding(
                        data,
                        params={"cause": "ambiguous", "message": _ICR_AMBIGUOUS},
                        finding_kind="ambiguity",
                    ),
                ),
                evidence,
            )
        model_key = reference
        ref_axes = _row_axes(data, model_key) & fas_axes or _row_axes(data, model_key)
        if not ref_axes:
            ref_axes = {
                period["axis_id"] for period in data.periods if period.get("axis_id")
            }
        cached = _cached(data, model_key)
        source = _cached(data, numerator["row_key"])
        children = [
            row
            for row in _child_rows(data, model_key)
            if interest is None or row != interest["row_key"]
        ]
        findings = []
        seen: set[str] = set()
        for period in data.periods:
            if period["axis_id"] not in ref_axes:
                continue
            period_id = period["period_id"]
            if period_id in seen:
                continue
            seen.add(period_id)
            key = (period["axis_id"], period_id)
            book = cached.get(key)
            source_value = _same_period(source, key)
            if (
                _blank(book)
                and _numerator_blank(data, children, period_id)
                and source_value is not None
            ):
                findings.append(
                    self.finding(
                        data,
                        row_key=model_key,
                        axis_id=period["axis_id"],
                        period_id=period_id,
                        params={
                            "cause": "empty_numerator",
                            "message": _INCOMPLETE_NUMERATOR,
                            "cells": _named_cells(
                                data,
                                model_key,
                                numerator["row_key"],
                                children,
                                period_id,
                            ),
                        },
                    )
                )
                continue
            if _blank(book) and source_value is None:
                findings.append(
                    self.finding(
                        data,
                        row_key=model_key,
                        axis_id=period["axis_id"],
                        period_id=period_id,
                        params={
                            "cause": "empty_source",
                            "message": _EMPTY_REFERENCE,
                            "cells": [],
                        },
                    )
                )
                continue
            fas = computed.get(key)
            if (
                book is None
                or fas is None
                or abs(Decimal(fas["value"]) - book) <= _TOLERANCE
            ):
                continue
            findings.append(
                self.finding(
                    data,
                    row_key=model_key,
                    axis_id=period["axis_id"],
                    period_id=period_id,
                    params={
                        "cause": "mismatch",
                        "message": _ICR_DIVERGENCE,
                        "fas": str(fas["value"]),
                        "model": str(book),
                    },
                )
            )
        return RuleRunResult(tuple(findings), evidence)


def _coverage_reference(
    data: AuditInput,
    fas_axes: set[str],
    interest_key: str | None,
    numerator_keys: set[str] | None = None,
) -> str | None:
    """Строка покрытия на оси расчёта FAS.

    Сначала берётся формула, которая делит подтверждённый числитель на проценты.
    Если такой формулы нет, берётся привязка `icr` на той же оси. Строка `icr`
    на другой оси, в том числе на листе итогов, справочником не становится.
    Несколько кандидатов одного вида дают одну пометку неоднозначности.
    Без плана числитель — все привязанные строки EBITDA, как раньше.
    """

    if numerator_keys is None:
        numerator_keys = set(_bound_rows(data, "ebitda"))
    if not fas_axes:
        labeled = _bound_rows(data, "icr")
        if len(labeled) > 1:
            return "ambiguous"
        return labeled[0] if labeled else None
    formula_rows = []
    if interest_key and numerator_keys:
        children = _children_by_row(data)
        for row_key, refs in children.items():
            if row_key in numerator_keys or row_key == interest_key:
                continue
            if interest_key not in refs or not (refs & numerator_keys):
                continue
            if not (_row_axes(data, row_key) & fas_axes):
                continue
            if row_key not in formula_rows:
                formula_rows.append(row_key)
    if len(formula_rows) > 1:
        return "ambiguous"
    if len(formula_rows) == 1:
        return formula_rows[0]
    labeled = [
        row_key
        for row_key in _bound_rows(data, "icr")
        if _row_axes(data, row_key) & fas_axes
    ]
    if len(labeled) > 1:
        return "ambiguous"
    if len(labeled) == 1:
        return labeled[0]
    return None


def _children_by_row(data: AuditInput) -> dict[str, set[str]]:
    by_cell = {
        fact.get("cell_id"): fact.get("row_key")
        for fact in data.facts
        if fact.get("cell_id")
    }
    found: dict[str, set[str]] = {}
    for link in data.links:
        parent = link.get("row_key")
        child = by_cell.get(link.get("ref_cell"))
        if parent and child:
            found.setdefault(parent, set()).add(child)
    return found


def _blank(value: Decimal | None) -> bool:
    return value is None or value == 0


def _child_rows(data: AuditInput, row_key: str) -> list[str]:
    by_cell = {
        fact.get("cell_id"): fact.get("row_key")
        for fact in data.facts
        if fact.get("cell_id")
    }
    found: list[str] = []
    for link in data.links:
        if link.get("row_key") != row_key:
            continue
        child = by_cell.get(link.get("ref_cell"))
        if child and child not in found:
            found.append(child)
    return found


def _numerator_blank(data: AuditInput, rows: list[str], period_id: str) -> bool:
    if not rows:
        return False
    for row_key in rows:
        for fact in data.facts:
            if (
                fact.get("row_key") == row_key
                and fact.get("period_id") == period_id
                and _fact_number(fact) is not None
            ):
                return False
    return True


ICR_REFERENCE = IcrReference(
    "icr_reference",
    "1",
    "quantitative",
    "low",
    ("ICR reference row",),
    "Справочный ICR книги сверен с расчётом FAS",
    ROWS_LINKS,
    2,
)


RATIO_MISMATCH = RatioMismatch(
    "ratio_mismatch",
    "1",
    "quantitative",
    "high",
    ("DSCR model cache",),
    "Коэффициент расходится с кэшем модели",
    ROWS,
    2,
)


__all__ = [
    "ICR_REFERENCE",
    "MARKER_MIX",
    "RATIO_MISMATCH",
    "STATEMENT_REFERENCE",
    "UNMAPPED_IN_METRIC_CHAIN",
    "IcrReference",
    "MarkerMix",
    "RatioMismatch",
    "StatementReference",
    "UnmappedInMetricChain",
    "_dedupe",
    "_fact_formula",
    "_formula_periods_match",
    "_metadata_factor",
    "_primary",
]
