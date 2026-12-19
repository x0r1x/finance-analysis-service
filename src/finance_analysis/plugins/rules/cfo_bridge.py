"""Публикация разложения CFO и его сверки в аудите."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from finance_analysis.domain.audit import (
    ROWS_LINKS,
    Rule,
    RuleRunResult,
    cfo_bridges,
)
from finance_analysis.domain.calculation import (
    CalculationEvidence,
    EvidenceBook,
    FactUse,
    PeriodResult,
    TransformationStep,
)
from finance_analysis.domain.findings import (
    AuditInput,
    Finding,
)
from finance_analysis.domain.identities import Bridge
from finance_analysis.domain.identities.cfo_bridge import TOLERANCE


@dataclass(frozen=True)
class CfoBridgeRule(Rule):
    unchecked: bool = False

    def check(self, data: AuditInput) -> list[Finding]:
        return list(self.run(data).findings)

    def run(self, data: AuditInput) -> RuleRunResult:
        findings = []
        complete: dict[tuple[str, str], list[Bridge]] = defaultdict(list)
        for bridge in cfo_bridges(data):
            if self.unchecked:
                if bridge.issues:
                    findings.append(
                        self.finding(
                            data,
                            row_key=bridge.row_key,
                            axis_id=bridge.axis_id,
                            period_id=bridge.period_id,
                            locations=dict.fromkeys(bridge.locations),
                            params={
                                "periods": [bridge.period_id],
                                "issues": dict(bridge.issues),
                            },
                        )
                    )
            elif bridge.residual is not None:
                complete[bridge.row_key, bridge.axis_id].append(bridge)
                if bridge.residual.copy_abs() > TOLERANCE:
                    params = {
                        "periods": [bridge.period_id],
                        "residual": format(bridge.residual, "f"),
                        "currency": bridge.currency,
                        "scale_factor": str(bridge.scale),
                        "tolerance": str(TOLERANCE),
                        "inputs": {
                            item.role: item.fact["cell_id"] for item in bridge.inputs
                        },
                    }
                    findings.append(
                        self.finding(
                            data,
                            row_key=bridge.row_key,
                            axis_id=bridge.axis_id,
                            period_id=bridge.period_id,
                            locations=dict.fromkeys(bridge.locations),
                            params=params,
                        )
                    )
        evidence = tuple(
            _evidence(self, data, bridges) for bridges in complete.values()
        )
        return RuleRunResult(tuple(findings), evidence)


def _evidence(
    rule: Rule, data: AuditInput, bridges: list[Bridge]
) -> CalculationEvidence:
    book = EvidenceBook(
        "operating_cash_flow_bridge", "published_formula", None, False, None
    )
    for bridge in bridges:
        published, *inputs = bridge.inputs
        for item in bridge.inputs:
            fact = item.fact
            book.fact_uses.append(
                FactUse(
                    concept=item.role,
                    cell_id=fact["cell_id"],
                    axis_id=fact["axis_id"],
                    period_id=fact["period_id"],
                    timeline_id=None,
                    period_index=None,
                    field="value_raw"
                    if fact.get("value_raw") is not None
                    else "value_dec",
                    sheet=True,
                    raw_value=item.raw,
                    effective_value=item.signed,
                    scale_factor=bridge.scale,
                    scale_policy="published_cfo_scale",
                    scale_applied=False,
                    normalization_source="row_scale_factor",
                    result_axis_id=bridge.axis_id,
                    result_period_id=bridge.period_id,
                    operand=item.role,
                    binding_key=data.rows_by_key[fact["row_key"]]["binding_key"],
                )
            )
        explain = TransformationStep(
            1,
            "operating_cash_flow_assembly",
            tuple(f"cell:{item.fact['cell_id']}" for item in inputs),
            bridge.expected,
            {
                "coefficients": {item.role: item.coefficient for item in inputs},
                "role_sources": {item.role: item.role_source for item in inputs},
            },
        )
        compare = TransformationStep(
            2,
            "operating_cash_flow_residual",
            ("step:1", f"cell:{published.fact['cell_id']}"),
            bridge.residual,
            {
                "published": str(published.raw),
                "currency": bridge.currency,
                "scale_factor": str(bridge.scale),
                "tolerance": str(TOLERANCE),
            },
        )
        book.periods.append(
            PeriodResult(
                bridge.axis_id,
                bridge.period_id,
                "computed",
                None,
                bridge.residual,
                bridge.expected,
                published.raw,
                (explain, compare),
            )
        )
    return book.freeze("executed", rule.code)


CFO_BRIDGE_BREAK = CfoBridgeRule(
    "cfo_bridge_break",
    "1",
    "quantitative",
    "high",
    (),
    "Входы разложения не сходятся с опубликованным операционным денежным потоком",
    ROWS_LINKS,
    2,
    finding_kind="error",
)
CFO_BRIDGE_UNCHECKED = CfoBridgeRule(
    "cfo_bridge_unchecked",
    "1",
    "omission",
    "medium",
    (),
    "Разложение операционного денежного потока не подтверждено",
    ROWS_LINKS,
    2,
    finding_kind="warning",
    unchecked=True,
)
