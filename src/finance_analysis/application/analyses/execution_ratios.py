"""Прогон коэффициентов: метрики, находки и публикация."""

from __future__ import annotations

from typing import TYPE_CHECKING

from finance_analysis.application.analyses.citations import (
    attach_book_rows,
    ratio_rows,
)
from finance_analysis.application.analyses.evidence import apply_rule_evidence
from finance_analysis.application.analyses.target import Target, in_scope, scope
from finance_analysis.domain.audit import promote_needs_findings
from finance_analysis.domain.book import FAS_VERSION, Actor
from finance_analysis.domain.findings import AuditInput

if TYPE_CHECKING:
    from finance_analysis.application.analyses._contracts import (
        AnalysesSelf as _RatiosBase,
    )
else:
    _RatiosBase = object


class RatiosMixin(_RatiosBase):
    """Коэффициенты книги."""

    async def execute_ratios(
        self,
        job_id: str,
        target: Target,
        analysis_id: str,
        metrics: list[str],
        body: dict,
        actor: Actor,
        op_id: str | None = None,
    ) -> dict:
        from finance_analysis.application.analyses import execution as execution_mod

        started = execution_mod.now()
        head = target.head
        chosen = scope(body)
        ready = await self._publish_ready(op_id, job_id, analysis_id, actor)
        if ready is not None:
            return ready["result"]
        got = await self.compute_metrics(job_id, target, metrics)
        if await self._seal_before_publish(op_id) is False:
            return {"skipped": True}
        await self._publish_traces(
            analysis_id,
            got.get("evidences") or [],
            got.get("applicability"),
            execution_source="ratios",
            actor=actor,
            state_seq=head.state_seq,
            bindings=got.get("bindings"),
            branch_traces=got.get("branch_traces"),
        )
        computed, needs, warnings = got["rows"], got["needs_input"], got["warnings"]
        text_rows, citations = ratio_rows(got)
        attached = await self._metric_findings(
            job_id,
            target,
            metrics,
            got["bindings"],
            got["facts"],
            got["periods"],
            got["phase_of"],
            got["profile"],
            got["absent"],
            got.get("plans"),
            analysis_id=analysis_id,
            actor=actor,
        )
        rule_evidence = list(getattr(attached, "publications", ()))
        candidates = list(attached) + promote_needs_findings(needs)
        bound: set[str] = set()
        if "concepts" in chosen:
            bound = await self._bound_keys(
                job_id, target, target.derive_key, chosen["concepts"]
            )
        data = AuditInput(
            periods=got["periods"],
            facts=got["facts"],
            bindings=got["bindings"],
            dscr_variant=got.get("dscr_variant"),
            plans=got.get("plans"),
        )
        attached = [item for item in candidates if in_scope(item, chosen, data, bound)]
        envelope = {
            "analysis_id": analysis_id,
            "status": "succeeded",
            "builder_ref": target.manifest.get("builder_ref"),
            "versions": target.versions_with_smv(
                fas=FAS_VERSION, state_seq=head.state_seq, derive_key=target.derive_key
            ),
            "build_key": target.build,
            "is_latest": target.is_latest,
            "summary": {
                "code": "ratios_completed",
                "params": {"rows": len(computed)},
                "text": None,
            },
            "result_data": {
                "findings": [
                    item.as_dict(target.manifest.get("builder_ref"))
                    for item in attached
                ],
                "ratios": text_rows,
                "series": [],
                "expression": None,
                "impact": None,
            },
            "tables": [],
            "charts": [],
            "citations": citations,
            "needs_input": needs,
            "warnings": warnings,
            "model_type": got["model_type"],
        }
        envelope["versions"]["model_types"] = self.host.model_types.version
        envelope["result_data"]["metrics"] = got["applicability"]
        attach_book_rows(envelope, got)
        apply_rule_evidence(envelope, rule_evidence)
        await self._annotate(envelope)
        stored = execution_mod.ratio_stored(job_id, target, analysis_id, head, computed)
        if (
            await self._save_tables(
                job_id,
                target,
                analysis_id,
                "ratios",
                {"ratios": stored},
                envelope,
                actor,
                started,
                op_id=op_id,
            )
            is False
        ):
            return {"skipped": True}
        return envelope
