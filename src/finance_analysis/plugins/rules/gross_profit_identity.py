"""Публикация сверки валовой прибыли в штатном аудите."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from finance_analysis.domain.audit import (
    ROWS_LINKS,
    Rule,
    RuleRunResult,
    gross_profit_checks,
)
from finance_analysis.domain.calculation import (
    EvidenceBook,
    FactUse,
    PeriodResult,
    TransformationStep,
)
from finance_analysis.domain.findings import (
    AuditInput,
    Finding,
)
from finance_analysis.domain.identities import ProfitCheck
from finance_analysis.domain.identities.gross_profit_identity import TOLERANCE


@dataclass(frozen=True)
class GrossProfitIdentity(Rule):
    unchecked: bool = False

    def check(self, data: AuditInput) -> list[Finding]:
        return list(self.run(data).findings)

    def run(self, data: AuditInput) -> RuleRunResult:
        findings = []
        checked: dict[tuple[str, str], list[ProfitCheck]] = defaultdict(list)
        for item in gross_profit_checks(data):
            if self.unchecked and item.issues:
                findings.append(_finding(self, data, item))
            if not self.unchecked and item.delta is not None:
                checked[(item.row_key, item.axis_id)].append(item)
                if item.delta.copy_abs() > TOLERANCE:
                    findings.append(_finding(self, data, item))
        evidence = tuple(_evidence(self, data, items) for items in checked.values())
        return RuleRunResult(tuple(findings), evidence)


def _finding(rule: Rule, data: AuditInput, item: ProfitCheck) -> Finding:
    params: dict[str, object] = {"periods": [item.period_id]}
    if item.issues:
        params.update(
            message="Сверка валовой прибыли с выручкой и себестоимостью не выполнена",
            issues=item.issues,
        )
        if item.applicability:
            params["applicability"] = item.applicability
    else:
        params.update(
            expected=format(item.expected, "f"),
            published=format(item.published, "f"),
            delta=format(item.delta, "f"),
            currency=item.currency,
            scale_factor=str(item.factor),
            tolerance=str(TOLERANCE),
            inputs={entry.role: entry.fact["cell_id"] for entry in item.inputs},
            cogs_sign=item.cogs_sign,
            composition=item.composition,
            applicability=item.applicability,
        )
    return rule.finding(
        data,
        row_key=item.row_key,
        axis_id=item.axis_id,
        period_id=item.period_id,
        locations=dict.fromkeys(item.locations),
        params=params,
    )


def _evidence(rule: Rule, data: AuditInput, checks: list[ProfitCheck]):
    book = EvidenceBook("gross_profit_identity", "outflow_role", None, False, None)
    for item in checks:
        refs = []
        for entry in item.inputs:
            fact = entry.fact
            book.fact_uses.append(
                FactUse(
                    concept=entry.concept,
                    cell_id=fact["cell_id"],
                    axis_id=fact["axis_id"],
                    period_id=fact["period_id"],
                    timeline_id=None,
                    period_index=None,
                    field="value_raw"
                    if fact.get("value_raw") is not None
                    else "value_dec",
                    sheet=True,
                    raw_value=entry.raw,
                    effective_value=entry.value,
                    scale_factor=entry.factor,
                    scale_policy="published_gross_profit_scale",
                    scale_applied=entry.factor != item.factor,
                    normalization_source="row_scale_factor",
                    result_axis_id=item.axis_id,
                    result_period_id=item.period_id,
                    operand=entry.role,
                    binding_key=data.rows_by_key[fact["row_key"]]["binding_key"],
                )
            )
            refs.append(f"cell:{fact['cell_id']}")
        params = {
            "expected": format(item.expected, "f"),
            "published": format(item.published, "f"),
            "delta": format(item.delta, "f"),
            "currency": item.currency,
            "scale_factor": str(item.factor),
            "tolerance": str(TOLERANCE),
            "cogs_sign": item.cogs_sign,
            "composition": item.composition,
            "applicability": item.applicability,
            "formula": "revenue + cogs"
            if item.cogs_sign == "add"
            else "revenue - cogs",
        }
        step = TransformationStep(
            1, "gross_profit_delta", tuple(refs), item.delta, params
        )
        book.periods.append(
            PeriodResult(
                item.axis_id,
                item.period_id,
                "computed",
                None,
                item.delta,
                item.expected,
                item.published,
                (step,),
            )
        )
    return book.freeze("executed", rule.code)


GROSS_PROFIT_IDENTITY_BREAK = GrossProfitIdentity(
    "gross_profit_identity_break",
    "1",
    "quantitative",
    "high",
    (),
    "Опубликованная валовая прибыль расходится с выручкой и себестоимостью",
    ROWS_LINKS | {"semantics"},
    2,
    finding_kind="error",
)
GROSS_PROFIT_IDENTITY_UNCHECKED = GrossProfitIdentity(
    "gross_profit_identity_unchecked",
    "1",
    "omission",
    "medium",
    (),
    "Сверка валовой прибыли с выручкой и себестоимостью не выполнена",
    ROWS_LINKS | {"semantics"},
    2,
    finding_kind="warning",
    unchecked=True,
)
