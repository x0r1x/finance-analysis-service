"""Прогон аудита: правила, конверт и происхождение формул."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

import anyio

from finance_analysis.application.analyses.citations import citations
from finance_analysis.application.analyses.definitions import profile_dscr
from finance_analysis.application.analyses.evidence import apply_rule_evidence
from finance_analysis.application.analyses.target import Target, in_scope
from finance_analysis.application.rule_engine import requirements
from finance_analysis.domain.book import FAS_VERSION, Actor

if TYPE_CHECKING:
    from finance_analysis.application.analyses._contracts import (
        AnalysesSelf as _AuditBase,
    )
else:
    _AuditBase = object


class AuditMixin(_AuditBase):
    """Аудит правил книги."""

    async def execute(
        self,
        job_id: str,
        target: Target,
        analysis_id: str,
        rules: list,
        scope: dict,
        notes: list[dict],
        actor: Actor,
        op_id: str | None = None,
    ) -> dict:
        from finance_analysis.application.analyses import execution as execution_mod

        ready = await self._publish_ready(op_id, job_id, analysis_id, actor)
        if ready is not None:
            return ready["result"]
        started = execution_mod.now()
        needed = requirements(rules)
        data = await self.input(job_id, target, needed)
        catalog = self.host.model_types
        names = (
            sorted(data.applicable_metrics)
            if data.applicable_metrics is not None
            else sorted(name for name in catalog.metric_expressions if "." not in name)
        )
        data.plans = execution_mod.plans_for(
            names,
            data.bindings,
            catalog.metric_expressions,
            dscr_variant=data.dscr_variant,
            interest_order=catalog.interest_order,
            row_fallbacks=catalog.row_fallbacks,
            absent=data.absent,
            facts=data.facts,
            links=data.links,
            statement_sheets=data.statement_sheets,
            catalog_version=self.host.financial_catalog.version,
            semantic_model_version=target.semantic_model,
            build_key=target.build,
            model_id=job_id,
            dscr_expression=profile_dscr(data.profile),
        )
        ruled = await anyio.to_thread.run_sync(
            lambda: execution_mod.execute_rules(rules, data), limiter=self.host._cpu
        )
        if await self._seal_before_publish(op_id) is False:
            return {"skipped": True}
        rule_evidence = await self._publish_ruled(
            analysis_id,
            ruled,
            actor=actor,
            state_seq=target.head.state_seq,
            bindings=data.bindings,
        )
        found = ruled.findings
        bound: set[str] = set()
        if "concepts" in scope:
            bound = await self._bound_keys(
                job_id, target, target.derive_key, scope["concepts"]
            )
        findings = [item for item in found if in_scope(item, scope, data, bound)]
        warnings = list(notes)
        if target.fresh:
            warnings.insert(0, {"code": "freshness_unknown", "params": {}})
        if execution_mod.COUNTER_RULES_INPUT in needed and not target.manifest.get(
            "builder_counters"
        ):
            skipped = sorted(
                rule.code
                for rule in rules
                if execution_mod.COUNTER_RULES_INPUT in rule.requires
            )
            warnings.append(
                {"code": "builder_counters_missing", "params": {"rules": skipped}}
            )
        envelope = self._envelope(
            job_id, target, analysis_id, rules, data, findings, warnings
        )
        apply_rule_evidence(envelope, rule_evidence)
        await self._annotate(envelope)
        if (
            await self._save(
                job_id,
                target,
                analysis_id,
                rules,
                findings,
                envelope,
                actor,
                started,
                op_id=op_id,
            )
            is False
        ):
            return {"skipped": True}
        return envelope

    def _envelope(
        self, job_id, target: Target, analysis_id, rules, data, findings, warnings
    ) -> dict:
        ref = target.manifest.get("builder_ref")
        severity = Counter(item.severity for item in findings)
        by_rule = Counter((item.code, item.severity) for item in findings)
        head = target.head
        envelope = {
            "analysis_id": analysis_id,
            "status": "succeeded",
            "builder_ref": ref,
            "versions": target.versions_with_smv(
                latest_glossary=head.versions.get("glossary"),
                rules={rule.code: rule.version for rule in rules},
                fas=FAS_VERSION,
                state_seq=head.state_seq,
                derive_key=target.derive_key,
            ),
            "build_key": target.build,
            "is_latest": target.is_latest,
            "summary": {
                "code": "audit_completed",
                "params": {
                    "findings": len(findings),
                    "by_severity": dict(sorted(severity.items())),
                },
                "text": None,
            },
            "result_data": {
                "findings": [item.as_dict(ref) for item in findings],
                "ratios": [],
                "series": [],
                "expression": None,
                "impact": None,
            },
            "tables": [
                {
                    "id": "findings_by_rule",
                    "columns": ["code", "severity", "count"],
                    "rows": [
                        [code, sev, count]
                        for (code, sev), count in sorted(by_rule.items())
                    ],
                }
            ],
            "charts": [],
            "citations": citations(data, findings),
            "needs_input": [],
            "warnings": warnings,
        }
        envelope["result_data"]["formula_origin"] = self._formula_origin(data, findings)
        return envelope

    def _formula_origin(self, data, findings) -> dict:
        catalog = self.host.model_types
        from finance_analysis.application.analyses import execution as execution_mod

        return execution_mod.origin_view(
            data,
            findings,
            catalog.metric_expressions,
            interest_order=catalog.interest_order,
            row_fallbacks=catalog.row_fallbacks,
        )
