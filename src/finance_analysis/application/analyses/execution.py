"""Прогон audit, ratios, impact и full."""

from __future__ import annotations

import json
from collections import Counter
from typing import TYPE_CHECKING

import anyio
from ulid import ULID

from finance_analysis.application.acceptance import Accepted
from finance_analysis.application.analyses.citations import (
    attach_book_rows,
    citations,
    finding_row,
    ratio_rows,
)
from finance_analysis.application.analyses.definitions import (
    absent_params,
    composed_definitions,
    coverage_catalog,
    coverage_definitions,
    dscr_variant,
    identity_variant_absent,
    profile_dscr,
)
from finance_analysis.application.analyses.evidence import (
    RATIO_EXTRAS,
    RATIO_METRICS,
    apply_rule_evidence,
    apply_trace,
    bind_definition_hash,
    check_metrics,
    full_metrics,
    has_published_evidence,
    impact_target,
    origins,
    trace_depth,
    unsupported,
    with_row_scale,
)
from finance_analysis.application.analyses.evidence import (
    dim_rows as _dim_rows,
)
from finance_analysis.application.analyses.target import (
    Target,
    in_scope,
    now,
    pinned,
    prepare_analysis_body,
    scope,
)
from finance_analysis.application.explain import narrate
from finance_analysis.application.impact import impact_view
from finance_analysis.application.operations import is_terminal
from finance_analysis.application.rule_engine import (
    execute_rules,
    requirements,
    select_rules,
)
from finance_analysis.application.sheet_roles import load_sheet_roles
from finance_analysis.domain.audit import promote_needs_findings
from finance_analysis.domain.book import FAS_VERSION, Actor, Head, sha256_bytes
from finance_analysis.domain.calculation import (
    AVERAGE_STOCK_METRICS,
    BASES,
    DIRECTIONS,
    METRIC_INPUTS,
    CalculationRequest,
    MetricExecutionContext,
    origin_view,
    plans_for,
    route_for,
    run_calculation,
    variant_ids,
)
from finance_analysis.domain.findings import AuditInput, Finding, Location
from finance_analysis.domain.kernel import (
    FasError,
    InvalidArgument,
    NoAudit,
    NotAcceptable,
    NotFound,
    effective,
)
from finance_analysis.domain.mapping import cite_lbo_book_rows, cite_type_book_rows
from finance_analysis.domain.model_types import (
    applicability,
    applicable_metrics,
    confirmed_variants,
    decision_labels,
)
from finance_analysis.plugins.rules.coverage import (
    MISSING_TOTAL_ROW,
    PERIOD_GRAIN_MISMATCH,
)

if TYPE_CHECKING:
    from finance_analysis.application.analyses._contracts import ExecutionContract

ANALYSIS_TYPES = ("audit", "ratios", "impact", "full")

_INTERACTIVE = "fas:interactive"

COUNTER_RULES_INPUT = "counters"


class _AttachedFindings(list):
    """Находки метрик и отдельная полнота публикации их доказательств."""

    def __init__(self, findings, publications) -> None:
        super().__init__(findings)
        self.publications = list(publications)


def error_from_operation(error: dict) -> FasError:
    """Поднимает ту же ошибку, что воркер записал в операцию."""

    detail = str(error.get("detail") or error.get("title") or "операция не выполнена")
    exc = FasError(detail)
    exc.code = str(error.get("code") or "failed")
    exc.status = int(error.get("status") or 500)
    exc.title = str(error.get("title") or "Ошибка операции")
    exc.retryable = bool(error.get("retryable"))
    skip = {"type", "title", "status", "detail", "code", "retryable"}
    exc.extra = {key: value for key, value in error.items() if key not in skip}
    return exc


def _ratio_stored(
    job_id: str, target: Target, analysis_id: str, head: Head, rows: list[dict]
) -> list[dict]:
    stored = []
    for row in rows:
        value = row.get("value")
        stored.append(
            {
                "analysis_id": analysis_id,
                "model_id": job_id,
                "build_key": target.build,
                "state_seq": head.state_seq,
                "glossary_version": head.versions.get("glossary"),
                "metric": row["metric"],
                "axis_id": row["axis_id"],
                "period_id": row["period_id"],
                "period_key_base": row.get("period_key_base"),
                "period_marker": row.get("period_marker"),
                "value": value,
                "value_f": None if value is None else float(value),
                "status": row["status"],
                "reason": row.get("reason"),
                "variant": row.get("variant"),
                "inputs_json": json.dumps(
                    {
                        "metric": row["metric"],
                        **{
                            name: row[name]
                            for name in RATIO_EXTRAS
                            if row.get(name) is not None
                        },
                    },
                    sort_keys=True,
                ),
            }
        )
    return stored


if TYPE_CHECKING:
    _ExecutionBase = ExecutionContract
else:
    _ExecutionBase = object


class ExecutionMixin(_ExecutionBase):
    async def input(
        self, job_id: str, target: Target, needed: frozenset[str]
    ) -> AuditInput:
        files = target.manifest.get("files") or {}

        async def rows(dataset: str) -> list[dict]:
            rel = next(
                (item for item in files if str(item).endswith(f"/{dataset}.parquet")),
                None,
            )
            if rel is None:
                return []
            raw = await self.store.get(f"books/{job_id}/{target.build}/{rel}")
            return await self.host.parquet.read(raw)

        dim_rows = await rows("dim_row")
        for row in dim_rows:
            raw = row.get("formula_exceptions_json")
            row["formula_exceptions"] = json.loads(raw) if raw else []
        periods = await rows("dim_period")
        bindings: list[dict] = []
        row_semantics: list[dict] = []
        try:
            pinned_head = pinned(target)
            bindings = await self.books.dataset_rows(job_id, pinned_head, "bindings")
            semantics = await self.books.dataset_rows(
                job_id, pinned_head, "period_semantics"
            )
            if "semantics" in needed:
                row_semantics = await self.books.dataset_rows(
                    job_id, pinned_head, "row_semantics"
                )
        except (NotFound, StopIteration):
            semantics = []
        phases = {
            (row["axis_id"], row["period_id"]): row.get("phase")
            for row in semantics
            if row.get("phase")
        }
        for period in periods:
            phase = phases.get((period["axis_id"], period["period_id"]))
            if phase:
                period["phase"] = phase
        verdict = await self.host.resolve_model_type(job_id, target.head)
        live = applicable_metrics(
            self.host.model_types, decision_labels(verdict), RATIO_METRICS
        )
        from finance_analysis.application.catalog import load_dimensions

        catalog = load_dimensions()
        pricing, billing = await self.host.glossary.concept_price_facts(
            target.head.versions.get("glossary")
        )
        profile = await self._profile(target.head)
        link_file = next(
            (item for item in files if str(item).endswith("/graph_links.parquet")), None
        )
        links_loaded = "links" in needed and link_file is not None
        return AuditInput(
            rows=dim_rows,
            periods=periods,
            facts=await rows("fact_observation"),
            links=await rows("graph_links") if links_loaded else [],
            graph_links_available=links_loaded,
            counters=dict(target.manifest.get("builder_counters") or {}),
            bindings=bindings,
            semantics=row_semantics,
            composed_of=await self.host.glossary.composed_of(
                target.head.versions.get("glossary")
            ),
            concept_dimensions=await self.host.glossary.concept_dimensions(
                target.head.versions.get("glossary")
            ),
            dimension_exponents={
                name: dict(powers) for name, powers in catalog.exponents.items()
            },
            unit_dimensions=dict(catalog.units),
            concept_pricing=pricing,
            concept_billing=billing,
            dimension_pricing=dict(catalog.pricing_basis),
            unit_currency=dict(catalog.unit_currency),
            unit_billing=dict(catalog.unit_billing_period),
            profile=profile,
            absent=await self._absent(job_id, target),
            applicable_metrics=live,
            dscr_variant=dscr_variant(self.host.model_types, verdict, profile),
            statement_sheets=frozenset(load_sheet_roles().statement),
            actuals_end=await self._actuals_end(job_id, target),
            glossary=(
                await self.books.package_for(target.head.versions.get("glossary"))
                if "glossary" in needed
                else None
            ),
        )

    async def _annotate(self, envelope: dict) -> None:
        """Текст сводки и находок пишется в результат один раз. GET его не пересчитывает."""

        summary = envelope.get("summary") or {}
        findings = (envelope.get("result_data") or {}).get("findings") or []
        items = [
            {
                "id": "summary",
                "code": summary.get("code") or "analysis",
                "params": summary.get("params") or {},
                "title": None,
            }
        ]
        for item in findings:
            items.append(
                {
                    "id": item.get("fingerprint") or item.get("code"),
                    "code": item.get("code") or "",
                    "params": item.get("params") or {},
                    "title": item.get("code"),
                }
            )
        texts = await narrate(
            getattr(self.host.models, "llm", None),
            items,
            effective(self.host.settings.llm_timeout_sec * 1000),
        )
        summary["text"] = texts.get("summary")
        envelope["summary"] = summary
        for item in findings:
            item["explanation"] = texts.get(item.get("fingerprint") or item.get("code"))

    async def run(
        self,
        job_id: str,
        body: dict,
        actor: Actor,
        *,
        wait_sec: float,
        queue: str | None = None,
    ):
        if "include" in body and body["include"] is not None:
            raise InvalidArgument("поле include не принимается")
        if "include" in body:
            body = {key: value for key, value in body.items() if key != "include"}
        body = prepare_analysis_body(body)
        kind = body.get("type")
        render = body.get("render")
        if render not in (None, "json", "md"):
            raise NotAcceptable(
                "render: json или md", extra={"formats": ["json", "md"]}
            )
        if kind not in ANALYSIS_TYPES:
            raise InvalidArgument(
                "type должен быть audit", extra={"supported": list(ANALYSIS_TYPES)}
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
            select_rules(self.rules, body.get("rules"))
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
            raise error_from_operation(done.get("error") or {})
        return accepted

    async def compute_metrics(
        self, job_id: str, target: Target, metrics: list[str]
    ) -> dict:
        """Строки метрик на закреплённой сборке и состоянии; общий код `ratios` и `:compare`."""

        svc = self.host
        pinned_head = pinned(target)
        bindings = await self.books.dataset_rows(job_id, pinned_head, "bindings")
        facts = await self.books.dataset_rows(job_id, pinned_head, "fact_observation")
        periods = await self.books.dataset_rows(job_id, pinned_head, "dim_period")
        dim_rows = await _dim_rows(self.books, job_id, pinned_head)
        facts = with_row_scale(facts, dim_rows)
        try:
            semantics = await self.books.dataset_rows(
                job_id, pinned_head, "period_semantics"
            )
        except (NotFound, StopIteration):
            semantics = []
        try:
            links = await self.books.dataset_rows(job_id, pinned_head, "graph_links")
        except (NotFound, StopIteration):
            links = []
        phase_of = {
            (row["axis_id"], row["period_id"]): row.get("phase") for row in semantics
        }
        explicit = any(phase_of.values())
        body = await self._profile(target.head)
        direction = body.get("adscr_direction") or "lookback"
        basis = body.get("llcr_basis") or "period_end"
        if direction not in DIRECTIONS or basis not in BASES:
            raise InvalidArgument(
                "профиль: adscr_direction или llcr_basis вне списка",
                extra={"directions": list(DIRECTIONS), "bases": list(BASES)},
            )
        common = {
            "facts": facts,
            "bindings": bindings,
            "periods": periods,
            "period_phase": phase_of,
            "explicit_phases": explicit,
            "sign_convention": body.get("sign_convention") or "outflow_negative",
            "marker_class": body.get("marker_class"),
            "absent": await self._absent(job_id, target),
        }
        statement_sheets = frozenset(load_sheet_roles().statement)
        verdict = await svc.resolve_model_type(job_id, target.head)
        labels = decision_labels(verdict)
        computed = []
        needs = []
        warnings = []
        uses = []
        evidences: list = []
        branch_traces: list[dict] = []
        money = frozenset(
            name for name, item in svc.catalog.concepts.items() if item.unit == "money"
        )
        aggregations = {
            name: item.effective_aggregation
            for name, item in svc.catalog.concepts.items()
        }
        outflows = frozenset(
            name
            for name, item in svc.catalog.concepts.items()
            if item.expected_sign == "outflow"
        )
        profile_ref = target.head.versions.get("profile")
        variant_of = confirmed_variants(svc.model_types, verdict)
        named_dscr = dscr_variant(svc.model_types, verdict, body)
        cover_catalog = coverage_catalog(
            svc.model_types, getattr(svc, "financial_catalog", None)
        )
        definitions, profile_expression = coverage_definitions(
            metrics,
            svc.model_types.metric_expressions,
            dscr_variant=named_dscr,
            variant_of=variant_of,
            profile=body,
            profile_ref=profile_ref if isinstance(profile_ref, str) else None,
            concepts=svc.catalog.ids,
            money=money,
            warnings=warnings,
            catalog=cover_catalog,
            variants=variant_ids(svc.model_types.composed),
            semantic_model_version=target.semantic_model,
        )
        definitions.update(
            composed_definitions(
                svc.model_types,
                getattr(svc, "financial_catalog", None),
                outflows=outflows,
                semantic_model_version=target.semantic_model,
            )
        )
        plans = plans_for(
            metrics,
            bindings,
            svc.model_types.metric_expressions,
            variant_of=variant_of,
            dscr_variant=named_dscr,
            interest_order=svc.model_types.interest_order,
            row_fallbacks=svc.model_types.row_fallbacks,
            absent=common["absent"],
            facts=facts,
            links=links,
            statement_sheets=statement_sheets,
            catalog_version=getattr(
                getattr(svc, "financial_catalog", None), "version", None
            ),
            semantic_model_version=target.semantic_model,
            build_key=target.build,
            model_id=job_id,
            dscr_expression=profile_expression
            if named_dscr in {None, "pf"}
            else profile_dscr(body),
            definitions=definitions,
        )
        for metric in metrics:
            before = len(evidences)
            use = applicability(svc.model_types, labels, metric)
            if use == "not_applicable":
                uses.append(
                    {
                        "metric": metric,
                        "applicability": "not_applicable",
                        "reason": "model_type",
                        "model_type": verdict.primary,
                    }
                )
                continue
            route = route_for(
                metric,
                metric_variant=variant_of.get(metric),
                dscr_variant=named_dscr,
                profile=body,
            )
            plan = (
                plans.get("dscr")
                if route in {"reduced", "adscr"}
                else plans.get(metric)
            )
            metric_inputs = common
            if metric in {"gross_margin", "net_margin", "operating_margin"}:
                units = {
                    row["row_key"]: {
                        "unit": row.get("unit"),
                        "currency": row.get("currency"),
                    }
                    for row in dim_rows
                    if row.get("row_key")
                }
                metric_inputs = {
                    **common,
                    "bindings": [
                        {**row, **units.get(row.get("row_key"), {})} for row in bindings
                    ],
                }
            elif metric == "total_debt":
                # Bindings не хранят иерархию и меры строки проекции. Передаём
                # их отдельно: единицы расчёта уже учтены в фактах.
                debt_rows = {
                    row["row_key"]: row for row in dim_rows if row.get("row_key")
                }
                metric_inputs = {
                    **common,
                    "bindings": [
                        {**row, "debt_row_metadata": debt_rows.get(row.get("row_key"))}
                        for row in bindings
                    ],
                }
            if metric in AVERAGE_STOCK_METRICS:
                currencies = {
                    row["row_key"]: row["currency"]
                    for row in dim_rows
                    if row.get("row_key") and row.get("currency")
                }
                metric_inputs = {
                    **common,
                    "bindings": [
                        {
                            **row,
                            "currency": row.get("currency")
                            or currencies.get(row.get("row_key")),
                        }
                        for row in bindings
                    ],
                }
            outcome = run_calculation(
                route,
                CalculationRequest(
                    metric=metric,
                    variant=named_dscr if metric == "dscr" else variant_of.get(metric),
                    metric_variant=variant_of.get(metric),
                    dscr_variant=named_dscr,
                    common=metric_inputs,
                    basis=basis,
                    direction=direction,
                    profile=body,
                    profile_ref=profile_ref if isinstance(profile_ref, str) else None,
                    composed=svc.model_types.composed,
                    concepts=svc.catalog.ids,
                    money=money,
                    aggregations=aggregations,
                    interest_order=svc.model_types.interest_order,
                    row_fallbacks=svc.model_types.row_fallbacks,
                    links=links,
                    statement_sheets=statement_sheets,
                    collect=evidences,
                    outflows=outflows,
                ),
                MetricExecutionContext(
                    definition=definitions.get(metric),
                    plan=plan,
                    calculation_origin="calculated",
                ),
            )
            result = outcome.result
            if outcome.trace is not None:
                # Улика остаётся рядом со следом. В список публикации она не входит:
                # для LLCR там по-прежнему заглушка evidence_not_supported.
                entry = {"metric": metric, "trace": outcome.trace}
                if outcome.evidence is not None:
                    entry["evidence"] = outcome.evidence
                branch_traces.append(entry)
                apply_trace(evidences, outcome.trace, before, metric)
            bind_definition_hash(
                evidences,
                before,
                metric,
                cover_catalog,
                named_dscr if metric == "dscr" else variant_of.get(metric),
                named_dscr,
            )
            if result.get("reason") in {
                "missing_executor",
                "incompatible_executor",
                "definition_mismatch",
                "metric_mismatch",
                "variant_mismatch",
            }:
                warnings.append(
                    {"code": result["reason"], "params": {"metric": metric}}
                )
            if use == "optional" and result["status"] in {
                "needs_input",
                "missing_input",
            }:
                uses.append(
                    {
                        "metric": metric,
                        "applicability": "optional",
                        "skipped": "input_absent",
                    }
                )
                warnings.append(
                    {"code": "input_absent", "params": absent_params(metric, result)}
                )
                continue
            if use == "optional" and identity_variant_absent(result):
                uses.append(
                    {
                        "metric": metric,
                        "applicability": "optional",
                        "skipped": "variant_absent",
                    }
                )
                warnings.extend(result["warnings"])
                continue
            needs.extend(result["needs_input"])
            warnings.extend(result["warnings"])
            published = [{**row, "metric": metric} for row in result["rows"]]
            computed.extend(published)
            if published and not has_published_evidence(evidences[before:], metric):
                evidences.append(unsupported(metric, common["sign_convention"]))
                if outcome.trace is not None:
                    apply_trace(evidences, outcome.trace, len(evidences) - 1, metric)
                bind_definition_hash(
                    evidences,
                    len(evidences) - 1,
                    metric,
                    cover_catalog,
                    named_dscr if metric == "dscr" else variant_of.get(metric),
                    named_dscr,
                )
            entry = {"metric": metric, "applicability": use}
            if result.get("definition_source"):
                entry["definition_source"] = result["definition_source"]
            if result.get("definition_ref"):
                entry["definition_ref"] = result["definition_ref"]
            uses.append(entry)
        if verdict.source == "unresolved":
            warnings.append(
                {
                    "code": "model_type_unresolved",
                    "params": {
                        "reason": verdict.reason,
                        "candidates": [item.type_id for item in verdict.candidates],
                    },
                }
            )
        return {
            "rows": computed,
            "needs_input": needs,
            "warnings": warnings,
            "bindings": bindings,
            "facts": facts,
            "periods": periods,
            "phase_of": phase_of,
            "profile": body,
            "absent": common["absent"],
            "applicability": uses,
            "model_type": verdict.as_dict(),
            "dscr_variant": named_dscr,
            "plans": plans,
            "evidences": evidences,
            "branch_traces": branch_traces,
            "book_rows": cite_lbo_book_rows(
                source=verdict.source,
                primary=verdict.primary,
                bindings=bindings,
                facts=facts,
                absent=common["absent"],
            )
            or cite_type_book_rows(
                source=verdict.source,
                primary=verdict.primary,
                bindings=bindings,
                facts=facts,
                absent=common["absent"],
            ),
        }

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
        started = now()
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
        stored = _ratio_stored(job_id, target, analysis_id, head, computed)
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
        ready = await self._publish_ready(op_id, job_id, analysis_id, actor)
        if ready is not None:
            return ready["result"]
        started = now()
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

        ready = await self._publish_ready(op_id, job_id, analysis_id, actor)
        if ready is not None:
            return {
                "analysis_id": analysis_id,
                "resource": f"/v1/books/{job_id}/analyses/{analysis_id}",
            }
        if op_id and await self._cancelled(op_id):
            return {"skipped": True}
        started = now()
        rules = select_rules(self.rules, body.get("rules"))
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
            lambda: execute_rules(rules, data), limiter=self.host._cpu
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
        ratio_stored = _ratio_stored(job_id, target, analysis_id, head, got["rows"])
        tables = {}
        if stored:
            tables["findings"] = stored
        if ratio_stored:
            tables["ratios"] = ratio_stored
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

    async def _metric_findings(
        self,
        job_id,
        target: Target,
        metrics,
        bindings,
        facts,
        periods,
        phase_of,
        profile,
        absent,
        plans=None,
        *,
        analysis_id: str | None = None,
        actor: Actor | None = None,
    ) -> list[Finding]:
        """Находки, которые прикрепляются к результату метрики (§6.2): статус метрики они не меняют.

        `period_grain_mismatch` — к метрикам семейства DSCR; `missing_total_row` —
        если понятие, нужное запрошенной метрике, отмечено `concept.absent`.
        """

        verdict = await self.host.resolve_model_type(job_id, target.head)
        live = applicable_metrics(
            self.host.model_types, decision_labels(verdict), RATIO_METRICS
        )
        wanted = set(metrics) & live
        rules = []
        if wanted & set(METRIC_INPUTS["debt_service"]):
            rules.append(PERIOD_GRAIN_MISMATCH)
        absent_needed = {
            concept for concept, users in METRIC_INPUTS.items() if wanted & set(users)
        }
        if absent_needed:
            rules.append(MISSING_TOTAL_ROW)
        if not rules:
            return []
        dim_rows = await self.books.dataset_rows(job_id, pinned(target), "dim_row")
        staged = [
            {**period, "phase": phase_of.get((period["axis_id"], period["period_id"]))}
            for period in periods
        ]
        data = AuditInput(
            rows=dim_rows,
            periods=staged,
            facts=facts,
            bindings=bindings,
            composed_of=await self.host.glossary.composed_of(
                target.head.versions.get("glossary")
            ),
            profile=profile or {},
            absent=absent,
            applicable_metrics=live,
            dscr_variant=dscr_variant(self.host.model_types, verdict, profile),
            statement_sheets=frozenset(load_sheet_roles().statement),
            plans=plans,
        )
        found = execute_rules(rules, data)
        publications: list = []
        if analysis_id is not None:
            publications = await self._publish_ruled(
                analysis_id,
                found,
                actor=actor,
                state_seq=target.head.state_seq,
                bindings=bindings,
            )
        kept = [
            item
            for item in found.findings
            if item.code != "missing_total_row"
            or item.params.get("concept") in absent_needed
        ]
        return _AttachedFindings(kept, publications)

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
        ready = await self._publish_ready(op_id, job_id, analysis_id, actor)
        if ready is not None:
            return ready["result"]
        started = now()
        needed = requirements(rules)
        data = await self.input(job_id, target, needed)
        catalog = self.host.model_types
        names = (
            sorted(data.applicable_metrics)
            if data.applicable_metrics is not None
            else sorted(name for name in catalog.metric_expressions if "." not in name)
        )
        data.plans = plans_for(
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
            lambda: execute_rules(rules, data), limiter=self.host._cpu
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
        if COUNTER_RULES_INPUT in needed and not target.manifest.get(
            "builder_counters"
        ):
            skipped = sorted(
                rule.code for rule in rules if COUNTER_RULES_INPUT in rule.requires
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
        return origin_view(
            data,
            findings,
            catalog.metric_expressions,
            interest_order=catalog.interest_order,
            row_fallbacks=catalog.row_fallbacks,
        )
