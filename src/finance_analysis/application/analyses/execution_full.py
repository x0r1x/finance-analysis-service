"""Полный отчёт: метрики, правила и публикация."""

from __future__ import annotations

from typing import TYPE_CHECKING

import anyio

from finance_analysis.application.analyses.citations import (
    attach_book_rows,
    finding_row,
    ratio_rows,
)
from finance_analysis.application.analyses.evidence import apply_rule_evidence
from finance_analysis.application.analyses.target import Target, in_scope, scope
from finance_analysis.application.rule_engine import requirements
from finance_analysis.domain.audit import promote_needs_findings
from finance_analysis.domain.book import FAS_VERSION, Actor

if TYPE_CHECKING:
    from finance_analysis.application.analyses._contracts import (
        AnalysesSelf as _FullBase,
    )
else:
    _FullBase = object


class FullMixin(_FullBase):
    """Полный анализ книги."""

    async def execute_full(
        self,
        job_id: str,
        target: Target,
        analysis_id: str,
        metrics: list[str],
        spec: dict | None,
        body: dict,
        actor: Actor,
        op_id: str,
    ) -> dict:
        """Считает полный отчёт. Успех и провал операции закрывает воркер Taskiq."""
        from finance_analysis.application.analyses import execution as execution_mod

        ready = await self._publish_ready(op_id, job_id, analysis_id, actor)
        if ready is not None:
            return {
                "analysis_id": analysis_id,
                "resource": f"/v1/books/{job_id}/analyses/{analysis_id}",
            }
        if op_id and await self._cancelled(op_id):
            return {"skipped": True}
        started = execution_mod.now()
        rules = execution_mod.select_rules(self.rules, body.get("rules"))
        chosen = scope(body)
        if op_id:
            await self.ops.progress_op(op_id, "loading")
        data = await self.input(job_id, target, requirements(rules) | {"links"})
        if op_id and await self._cancelled(op_id):
            return {"skipped": True}
        if op_id:
            await self.ops.progress_op(op_id, "semantics")
            await self.ops.progress_op(op_id, "mapping")
            await self.ops.progress_op(op_id, "evaluating")
        got = await self.compute_metrics(job_id, target, metrics)
        if await self._seal_before_publish(op_id) is False:
            return {"skipped": True}
        await self._publish_traces(
            analysis_id,
            got.get("evidences") or [],
            got.get("applicability"),
            execution_source="full",
            actor=actor,
            state_seq=target.head.state_seq,
            bindings=got.get("bindings"),
            branch_traces=got.get("branch_traces"),
        )
        data.plans = got.get("plans") or {}
        self._trace_plans(data, metrics)
        ruled = await anyio.to_thread.run_sync(
            lambda: execution_mod.execute_rules(rules, data), limiter=self.host._cpu
        )
        rule_evidence = await self._publish_ruled(
            analysis_id,
            ruled,
            actor=actor,
            state_seq=target.head.state_seq,
            bindings=data.bindings,
        )
        found = ruled.findings
        bound: set[str] = set()
        if "concepts" in chosen:
            bound = await self._bound_keys(
                job_id, target, target.derive_key, chosen["concepts"]
            )
        candidates = list(found) + promote_needs_findings(got["needs_input"])
        findings = [item for item in candidates if in_scope(item, chosen, data, bound)]
        warnings = list(got["warnings"])
        impact = None
        if spec:
            current = [
                item.as_dict(target.manifest.get("builder_ref")) for item in findings
            ]
            impact, extra = await self._impact_of(
                job_id, target, spec, body, findings=current
            )
            warnings.extend(extra)
        if op_id:
            await self.ops.progress_op(op_id, "rendering")
        text_rows, citations = ratio_rows(got)
        head = target.head
        envelope = {
            "analysis_id": analysis_id,
            "status": "succeeded",
            "builder_ref": target.manifest.get("builder_ref"),
            "versions": target.versions_with_smv(
                rules={rule.code: rule.version for rule in rules},
                fas=FAS_VERSION,
                state_seq=head.state_seq,
                derive_key=target.derive_key,
            ),
            "build_key": target.build,
            "is_latest": target.is_latest,
            "summary": {
                "code": "full_completed",
                "params": {"metrics": metrics, "findings": len(findings)},
                "text": None,
            },
            "result_data": {
                "findings": [
                    item.as_dict(target.manifest.get("builder_ref"))
                    for item in findings
                ],
                "ratios": text_rows,
                "series": [],
                "expression": None,
                "impact": impact,
            },
            "tables": [],
            "charts": [],
            "citations": citations,
            "needs_input": got["needs_input"],
            "warnings": warnings,
            "model_type": got["model_type"],
        }
        envelope["versions"]["model_types"] = self.host.model_types.version
        envelope["result_data"]["metrics"] = got["applicability"]
        envelope["result_data"]["formula_origin"] = self._formula_origin(data, findings)
        attach_book_rows(envelope, got)
        apply_rule_evidence(envelope, rule_evidence)
        await self._annotate(envelope)
        stored = [
            finding_row(job_id, target.build, head.state_seq, analysis_id, item)
            for item in findings
        ]
        stored_ratios = execution_mod.ratio_stored(
            job_id, target, analysis_id, head, got["rows"]
        )
        tables = {}
        if stored:
            tables["findings"] = stored
        if stored_ratios:
            tables["ratios"] = stored_ratios
        if (
            await self._save_tables(
                job_id,
                target,
                analysis_id,
                "full",
                tables,
                envelope,
                actor,
                started,
                op_id=op_id,
                body=body,
            )
            is False
        ):
            return {"skipped": True}
        return {
            "analysis_id": analysis_id,
            "resource": f"/v1/books/{job_id}/analyses/{analysis_id}",
        }
