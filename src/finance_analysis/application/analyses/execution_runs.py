"""Запуск анализа: постановка, ratios, impact, full и audit."""

from __future__ import annotations

import json
from collections import Counter

import anyio
from ulid import ULID

from finance_analysis.application.acceptance import Accepted
from finance_analysis.application.analyses.citations import (
    attach_book_rows,
    citations,
    finding_row,
    ratio_rows,
)
from finance_analysis.application.analyses.definitions import profile_dscr
from finance_analysis.application.analyses.evidence import (
    apply_rule_evidence,
    check_metrics,
    full_metrics,
    impact_target,
    origins,
    trace_depth,
)
from finance_analysis.application.analyses.target import Target, in_scope, scope
from finance_analysis.application.impact import impact_view
from finance_analysis.application.operations import is_terminal
from finance_analysis.application.rule_engine import requirements
from finance_analysis.domain.audit import promote_needs_findings
from finance_analysis.domain.book import FAS_VERSION, Actor, sha256_bytes
from finance_analysis.domain.findings import AuditInput, Location
from finance_analysis.domain.kernel import (
    InvalidArgument,
    NoAudit,
    NotAcceptable,
    NotFound,
)

_INTERACTIVE = "fas:interactive"


class RunsMixin:
    """Запуск анализа."""

    async def run(
        self,
        job_id: str,
        body: dict,
        actor: Actor,
        *,
        wait_sec: float,
        queue: str | None = None,
    ):
        from finance_analysis.application.analyses import execution as execution_mod
        if "include" in body and body["include"] is not None:
            raise InvalidArgument("поле include не принимается")
        if "include" in body:
            body = {key: value for key, value in body.items() if key != "include"}
        body = execution_mod.prepare_analysis_body(body)
        kind = body.get("type")
        render = body.get("render")
        if render not in (None, "json", "md"):
            raise NotAcceptable(
                "render: json или md", extra={"formats": ["json", "md"]}
            )
        if kind not in execution_mod.ANALYSIS_TYPES:
            raise InvalidArgument(
                "type должен быть audit", extra={"supported": list(execution_mod.ANALYSIS_TYPES)}
            )
        metrics = None
        if kind == "ratios":
            metrics = check_metrics(body.get("metrics"))
        elif kind == "impact":
            impact_target(body.get("target"))
        elif kind == "full":
            if body.get("target"):
                impact_target(body.get("target"))
            metrics = full_metrics(body)
        else:
            execution_mod.select_rules(self.rules, body.get("rules"))
            scope(body)
        target = await self.target(
            job_id,
            actor,
            body.get("build_key"),
            wait_sec=wait_sec,
            require_published=True,
            min_state_seq=body.get("min_state_seq"),
        )
        if isinstance(target, Accepted):
            return target

        async def enqueue():
            analysis_id = str(ULID())
            if kind == "full":
                if not queue:
                    raise InvalidArgument("очередь для type=full не задана")
                return await self.host.begin_analysis_full(
                    job_id,
                    analysis_id,
                    list(metrics),
                    body,
                    actor=actor,
                    queue=queue,
                    build_key=target.build,
                    state_seq=target.head.state_seq,
                    derive_key=target.derive_key,
                    analysis_semantic_model=target.analysis_semantic_model,
                )
            wide = kind in ("ratios", "impact") and await self._wider_than_sync(
                job_id, target
            )
            return await self._enqueue_and_maybe_wait(
                job_id,
                body,
                actor,
                target,
                analysis_id,
                kind=kind,
                wait_sec=wait_sec,
                queue=queue,
                wide=wide,
                metrics=metrics,
            )

        if queue is None:
            return await enqueue()
        # A generic request-only flight can replay another analysis pinned
        # before the caller's decision. Resolve and fence first, then share.
        flight = [
            actor.user_id,
            actor.client_id,
            job_id,
            target.build,
            target.head.state_seq,
            target.derive_key,
            target.analysis_semantic_model,
            queue,
            body,
        ]
        digest = sha256_bytes(
            json.dumps(flight, sort_keys=True, separators=(",", ":")).encode()
        )
        return await self.host.support.singleflight(f"analysis:{digest}", enqueue)

    async def _wider_than_sync(self, job_id: str, target: Target) -> bool:
        try:
            periods = await self.books.dataset_rows(job_id, target.head, "dim_period")
        except (NotFound, StopIteration):
            return False
        return len(periods) > self.host.settings.sync_max_periods

    async def _enqueue_and_maybe_wait(
        self,
        job_id: str,
        body: dict,
        actor: Actor,
        target: Target,
        analysis_id: str,
        *,
        kind: str,
        wait_sec: float,
        queue: str | None,
        wide: bool,
        metrics: list[str] | None = None,
    ):
        """Ставит задачу в брокер и только потом ждёт бюджет. До kick ответа нет."""

        from finance_analysis.application.analyses import execution as execution_mod

        accepted = await self.host.begin_analysis_stage(
            kind,
            job_id,
            analysis_id,
            body,
            actor=actor,
            queue=queue or _INTERACTIVE,
            build_key=target.build,
            state_seq=target.head.state_seq,
            derive_key=target.derive_key,
            analysis_semantic_model=target.analysis_semantic_model,
            metrics=metrics,
        )
        if body.get("async") is True or wide:
            return accepted
        budget = max(
            0.1, min(wait_sec, self.host.settings.sync_deadline_ms / 1000) * 0.8
        )
        done = await self.ops.wait_op(accepted.operation["id"], int(budget * 1000))
        if done["status"] == "succeeded":
            return await self.result(job_id, analysis_id)
        if done["status"] == "failed":
            raise execution_mod.error_from_operation(done.get("error") or {})
        return accepted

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
        stored_ratios = execution_mod.ratio_stored(job_id, target, analysis_id, head, got["rows"])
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

    async def _cancelled(self, op_id: str) -> bool:
        current = await self.ops.get_op(op_id)
        if is_terminal(current["status"]):
            return True
        if not await self.host.support.cache_get(f"fas:op:{op_id}:cancel"):
            return False
        await self.ops.finish_op(op_id, "cancelled")
        return True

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
                rule.code for rule in rules if execution_mod.COUNTER_RULES_INPUT in rule.requires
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

