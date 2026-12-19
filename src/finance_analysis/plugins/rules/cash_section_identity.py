"""Публикация результата сверки разделов денежных потоков в аудите."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from finance_analysis.domain.audit import (
    ROWS_LINKS,
    Rule,
    RuleRunResult,
    cash_section_checks,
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
from finance_analysis.domain.identities import SectionCheck
from finance_analysis.domain.identities.cash_section_identity import TOLERANCE


@dataclass(frozen=True)
class CashSectionIdentity(Rule):
    unchecked: bool = False

    def check(self, data: AuditInput) -> list[Finding]:
        return list(self.run(data).findings)

    def run(self, data: AuditInput) -> RuleRunResult:
        findings = []
        checked: dict[tuple[str, str], list[SectionCheck]] = defaultdict(list)
        for check in cash_section_checks(data):
            if self.unchecked and check.issues:
                findings.append(_finding(self, data, check))
            if not self.unchecked and check.residual is not None:
                checked[(check.row_key, check.axis_id)].append(check)
                if check.residual.copy_abs() > TOLERANCE:
                    findings.append(_finding(self, data, check))
        evidence = tuple(_evidence(self, data, checks) for checks in checked.values())
        return RuleRunResult(tuple(findings), evidence)


def _finding(rule: Rule, data: AuditInput, check: SectionCheck) -> Finding:
    params: dict[str, object] = {"periods": [check.period_id]}
    if check.issues:
        params.update(
            message="Сверка итогов разделов денежных потоков не выполнена",
            issues=[
                {"role": role, "reason": reason}
                for role, reason in check.issues.items()
            ],
        )
    else:
        params.update(
            residual=format(check.residual, "f"),
            currency=check.currency,
            scale_factor=str(check.factor),
            tolerance=str(TOLERANCE),
            inputs={item.role: item.fact["cell_id"] for item in check.inputs},
        )
        if check.embedded_fx is not None:
            params["embedded_fx"] = check.embedded_fx
    return rule.finding(
        data,
        row_key=check.row_key,
        axis_id=check.axis_id,
        period_id=check.period_id,
        locations=dict.fromkeys(check.locations),
        params=params,
    )


def _evidence(rule: Rule, data: AuditInput, checks: list[SectionCheck]):
    book = EvidenceBook("cash_section_identity", "signed", None, False, None)
    for check in checks:
        refs = []
        for item in check.inputs:
            fact = item.fact
            book.fact_uses.append(
                FactUse(
                    concept=item.concept,
                    cell_id=fact["cell_id"],
                    axis_id=check.axis_id,
                    period_id=check.period_id,
                    timeline_id=None,
                    period_index=None,
                    field="value_raw"
                    if fact.get("value_raw") is not None
                    else "value_dec",
                    sheet=True,
                    raw_value=item.raw,
                    effective_value=item.value,
                    scale_factor=item.factor,
                    scale_policy="published_ncf_scale",
                    scale_applied=item.factor != check.factor,
                    normalization_source="row_scale_factor",
                    result_axis_id=check.axis_id,
                    result_period_id=check.period_id,
                    operand=item.role,
                    binding_key=data.rows_by_key[fact["row_key"]]["binding_key"],
                )
            )
            refs.append(f"cell:{fact['cell_id']}")
        params: dict[str, object] = {
            "currency": check.currency,
            "scale_factor": str(check.factor),
            "tolerance": str(TOLERANCE),
        }
        if check.embedded_fx is not None:
            params["embedded_fx"] = check.embedded_fx
        step = TransformationStep(
            1, "cash_section_residual", tuple(refs), check.residual, params
        )
        book.periods.append(
            PeriodResult(
                check.axis_id,
                check.period_id,
                "computed",
                None,
                check.residual,
                None,
                None,
                (step,),
            )
        )
    return book.freeze("executed", rule.code)


CASH_SECTION_IDENTITY_BREAK = CashSectionIdentity(
    "cash_section_identity_break",
    "1",
    "quantitative",
    "high",
    (),
    "Итоги разделов денежных потоков расходятся с опубликованным чистым потоком",
    ROWS_LINKS | {"glossary"},
    2,
    finding_kind="error",
)
CASH_SECTION_IDENTITY_UNCHECKED = CashSectionIdentity(
    "cash_section_identity_unchecked",
    "1",
    "omission",
    "medium",
    (),
    "Сверка итогов разделов денежных потоков не выполнена",
    ROWS_LINKS | {"glossary"},
    2,
    finding_kind="warning",
    unchecked=True,
)
