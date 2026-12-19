"""Прогон влияния: граф, драйверы и публикация."""

from __future__ import annotations

from typing import TYPE_CHECKING

from finance_analysis.application.analyses.evidence import origins, trace_depth
from finance_analysis.application.analyses.target import Target
from finance_analysis.application.impact import impact_view
from finance_analysis.domain.book import FAS_VERSION, Actor
from finance_analysis.domain.findings import Location
from finance_analysis.domain.kernel import InvalidArgument, NoAudit

if TYPE_CHECKING:
    from finance_analysis.application.analyses._contracts import (
        AnalysesSelf as _ImpactBase,
    )
else:
    _ImpactBase = object


class ImpactMixin(_ImpactBase):
    """Влияние ячейки, строки или понятия."""

    async def execute_impact(
        self,
        job_id: str,
        target: Target,
        analysis_id: str,
        spec: dict,
        body: dict,
        actor: Actor,
        op_id: str | None = None,
    ) -> dict:
        from finance_analysis.application.analyses import execution as execution_mod

        ready = await self._publish_ready(op_id, job_id, analysis_id, actor)
        if ready is not None:
            return ready["result"]
        started = execution_mod.now()
        view, warnings = await self._impact_of(job_id, target, spec, body)
        head = target.head
        envelope: dict[str, object] = {
            "analysis_id": analysis_id,
            "status": "succeeded",
            "builder_ref": target.manifest.get("builder_ref"),
            "versions": target.versions_with_smv(
                fas=FAS_VERSION, state_seq=head.state_seq, derive_key=target.derive_key
            ),
            "build_key": target.build,
            "is_latest": target.is_latest,
            "summary": {
                "code": "impact_completed",
                "params": {"drivers": len(view["drivers"])},
                "text": None,
            },
            "result_data": {
                "findings": [],
                "ratios": [],
                "series": [],
                "expression": None,
                "impact": view,
            },
            "tables": [],
            "charts": [],
            "citations": [],
            "needs_input": [],
            "warnings": warnings,
        }
        await self._annotate(envelope)
        if op_id and await self._cancelled(op_id):
            return {"skipped": True}
        if (
            await self._save_tables(
                job_id,
                target,
                analysis_id,
                "impact",
                {},
                envelope,
                actor,
                started,
                op_id=op_id,
            )
            is False
        ):
            return {"skipped": True}
        return envelope

    async def _impact_of(
        self,
        job_id: str,
        target: Target,
        spec: dict,
        body: dict,
        findings: list[dict] | None = None,
    ) -> tuple[dict, list[dict]]:
        direction = body.get("direction") or "precedents"
        if direction not in {"precedents", "dependents"}:
            raise InvalidArgument("direction: precedents или dependents")
        depth = trace_depth(body.get("depth"), {})
        data = await self.input(job_id, target, frozenset({"links"}))
        cells = origins(data, spec)
        locations = [Location(cell, None, None, None) for cell in cells]
        trace = await self._trace(
            job_id, target, data, locations, direction=direction, depth=depth
        )
        if findings is None:
            try:
                marker = await self._last_findings_report(job_id, target)
                findings = list(marker["result"]["result_data"]["findings"])
            except NoAudit:
                findings = []
        origin = spec.get("cell_id") or spec.get("row_key") or spec.get("concept")
        view = impact_view(
            trace, data.link_cells, findings, str(origin), data.facts_by_cell
        )
        return view, list(view["warnings"])
