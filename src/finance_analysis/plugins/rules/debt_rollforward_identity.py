"""Публикация сверки остатка долга в штатном аудите.

Разрыв внутри периода и разрыв переноса — разные коды. Пропуск состава
улику не публикует: в находке остаются адреса уже найденных фактов и причина.
Голое равенство конца t и начала t+1 по-прежнему отдаёт rollforward_break.
Числовой перенос снимается только если эта находка подтвердила именно пару
конец → открытие. Чужой адрес открытия сверку не отменяет.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from finance_analysis.domain.audit import (
    ROWS_LINKS,
    Rule,
    RuleRunResult,
    debt_rollforward_checks,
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
from finance_analysis.domain.identities import DebtCheck
from finance_analysis.domain.identities.debt_rollforward_identity import TOLERANCE
from finance_analysis.plugins.rules.structure import ROLLFORWARD_BREAK


@dataclass(frozen=True)
class DebtRollforwardIdentity(Rule):
    mode: str = "break"

    def check(self, data: AuditInput) -> list[Finding]:
        return list(self.run(data).findings)

    def run(self, data: AuditInput) -> RuleRunResult:
        selected: frozenset[str] = getattr(data, "selected_rule_codes", frozenset())
        covered = (
            _linked_value_breaks(data)
            if self.mode == "carry" and "rollforward_break" in selected
            else set()
        )
        findings = []
        checked: dict[tuple[str, str], list[DebtCheck]] = defaultdict(list)
        for item in debt_rollforward_checks(data):
            if self.mode == "unchecked":
                if item.issues:
                    findings.append(_finding(self, data, item))
                continue
            if self.mode == "carry" and item.gap != "carry_forward":
                continue
            if self.mode == "break" and item.gap != "within_period":
                continue
            if item.delta is None:
                continue
            if _confirmed_link(item) in covered and item.delta.copy_abs() > TOLERANCE:
                continue
            checked[(item.row_key, item.axis_id)].append(item)
            if item.delta.copy_abs() > TOLERANCE:
                findings.append(_finding(self, data, item))
        evidence = tuple(_evidence(self, data, items) for items in checked.values())
        return RuleRunResult(tuple(findings), evidence)


def _linked_value_breaks(data: AuditInput) -> set[tuple[str, str]]:
    """Пары (ячейка конца, ячейка открытия), где rollforward_break уже подтвердил разрыв."""

    pairs: set[tuple[str, str]] = set()
    for finding in ROLLFORWARD_BREAK.check(data):
        if finding.params.get("reason") != "value_differs":
            continue
        for item in finding.locations:
            cell = item.cell_id
            if not cell:
                continue
            link = data.link_cells.get(cell)
            if link is None or len(link.refs) != 1:
                continue
            source = link.refs[0]
            if source:
                pairs.add((source, cell))
    return pairs


def _confirmed_link(item: DebtCheck) -> tuple[str | None, str | None]:
    closing = next(
        (entry.fact.get("cell_id") for entry in item.inputs if entry.role == "closing"),
        None,
    )
    return closing, item.opening_cell


def _finding(rule: Rule, data: AuditInput, item: DebtCheck) -> Finding:
    params: dict = {"periods": [item.period_id], "gap": item.gap}
    if item.formula is not None:
        params["formula"] = item.formula
    if item.formula_covers is not None:
        params["formula_covers"] = item.formula_covers
    if item.components:
        params["components"] = list(item.components)
    if item.inputs:
        params["inputs"] = {entry.role: entry.fact["cell_id"] for entry in item.inputs}
    if item.issues:
        params["issues"] = item.issues
        params["message"] = (
            "Сверка остатка долга с привлечением и погашением не выполнена"
        )
    else:
        params.update(
            expected=format(item.expected, "f"),
            published=format(item.published, "f"),
            delta=format(item.delta, "f"),
            currency=item.currency,
            scale_factor=str(item.factor),
            tolerance=str(TOLERANCE),
            repayment_sign=item.repayment_sign,
        )
    return rule.finding(
        data,
        row_key=item.row_key,
        axis_id=item.axis_id,
        period_id=item.period_id,
        locations=dict.fromkeys(item.locations),
        params=params,
    )


def _evidence(rule: Rule, data: AuditInput, checks: list[DebtCheck]):
    book = EvidenceBook(
        "debt_rollforward_identity", "published_sign", None, False, None
    )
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
                    scale_policy="matched_published_scale",
                    scale_applied=False,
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
            "gap": item.gap,
            "currency": item.currency,
            "scale_factor": str(item.factor),
            "tolerance": str(TOLERANCE),
            "repayment_sign": item.repayment_sign,
            "formula": item.formula,
            "formula_covers": item.formula_covers,
        }
        step = TransformationStep(
            1, "debt_rollforward_delta", tuple(refs), item.delta, params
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


DEBT_ROLLFORWARD_IDENTITY_BREAK = DebtRollforwardIdentity(
    "debt_rollforward_identity_break",
    "1",
    "quantitative",
    "high",
    (),
    "Опубликованный остаток долга расходится с началом, привлечением и погашением",
    ROWS_LINKS,
    2,
    finding_kind="error",
)
DEBT_ROLLFORWARD_CARRY_BREAK = DebtRollforwardIdentity(
    "debt_rollforward_carry_break",
    "1",
    "quantitative",
    "high",
    (),
    "Остаток долга не переносится на начало следующего периода",
    ROWS_LINKS,
    2,
    finding_kind="error",
    mode="carry",
)
DEBT_ROLLFORWARD_IDENTITY_UNCHECKED = DebtRollforwardIdentity(
    "debt_rollforward_identity_unchecked",
    "1",
    "omission",
    "medium",
    (),
    "Сверка остатка долга с привлечением и погашением не выполнена",
    ROWS_LINKS,
    2,
    finding_kind="warning",
    mode="unchecked",
)
