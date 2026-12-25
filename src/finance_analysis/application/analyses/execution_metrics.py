"""Расчёт строк метрик и находки, которые к ним прикрепляются."""

from __future__ import annotations

from typing import TYPE_CHECKING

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
    RATIO_METRICS,
    apply_trace,
    bind_definition_hash,
    has_published_evidence,
    unsupported,
    with_row_scale,
)
from finance_analysis.application.analyses.evidence import dim_rows as load_dim_rows
from finance_analysis.application.analyses.target import Target, pinned
from finance_analysis.application.sheet_roles import load_sheet_roles
from finance_analysis.domain.audit import Rule
from finance_analysis.domain.book import Actor
from finance_analysis.domain.calculation import (
    AVERAGE_STOCK_METRICS,
    BASES,
    DIRECTIONS,
    METRIC_INPUTS,
    CalculationRequest,
    MetricExecutionContext,
    route_for,
    variant_ids,
)
from finance_analysis.domain.findings import AuditInput, Finding
from finance_analysis.domain.kernel import InvalidArgument, NotFound
from finance_analysis.domain.mapping import cite_lbo_book_rows, cite_type_book_rows
from finance_analysis.domain.model_types import (
    applicable_metrics,
    decision_labels,
)
from finance_analysis.plugins.rules import MISSING_TOTAL_ROW, PERIOD_GRAIN_MISMATCH


class _AttachedFindings(list):
    """Находки метрик и отдельная полнота публикации их доказательств."""

    def __init__(self, findings, publications) -> None:
        super().__init__(findings)
        self.publications = list(publications)


def _metric_inputs(metric, common, bindings, dim_rows):
    """Ряды одной метрики. Единицы, иерархия долга и валюта остатка добавляются здесь."""

    if metric in {"gross_margin", "net_margin", "operating_margin", "ncf"}:
        units = {
            row["row_key"]: {
                "unit": row.get("unit"),
                "currency": row.get("currency"),
                **({"scale": row.get("scale")} if metric == "ncf" else {}),
            }
            for row in dim_rows
            if row.get("row_key")
        }
        return {
            **common,
            "bindings": [
                {**row, **units.get(row.get("row_key"), {})} for row in bindings
            ],
        }
    if metric == "total_debt":
        # Bindings не хранят иерархию и меры строки проекции. Передаём
        # их отдельно: единицы расчёта уже учтены в фактах.
        debt_rows = {row["row_key"]: row for row in dim_rows if row.get("row_key")}
        return {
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
        return {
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
    return common


def _accept_metric(
    *,
    metric,
    use,
    outcome,
    before,
    evidences,
    branch_traces,
    warnings,
    needs,
    computed,
    uses,
    cover_catalog,
    named_dscr,
    variant_of,
    common,
) -> None:
    """След, предупреждения и опубликованные строки одной метрики."""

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
        warnings.append({"code": result["reason"], "params": {"metric": metric}})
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
        return
    if use == "optional" and identity_variant_absent(result):
        uses.append(
            {
                "metric": metric,
                "applicability": "optional",
                "skipped": "variant_absent",
            }
        )
        warnings.extend(result["warnings"])
        return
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


def _metric_catalog(
    svc,
    metrics,
    body,
    verdict,
    named_dscr,
    variant_of,
    profile_ref,
    warnings,
    semantic_model_version,
):
    """Каталог покрытия, определения и карты понятий для одного прогона."""

    money = frozenset(
        name for name, item in svc.catalog.concepts.items() if item.unit == "money"
    )
    aggregations = {
        name: item.effective_aggregation for name, item in svc.catalog.concepts.items()
    }
    outflows = frozenset(
        name
        for name, item in svc.catalog.concepts.items()
        if item.expected_sign == "outflow"
    )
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
        semantic_model_version=semantic_model_version,
    )
    definitions.update(
        composed_definitions(
            svc.model_types,
            getattr(svc, "financial_catalog", None),
            outflows=outflows,
            semantic_model_version=semantic_model_version,
        )
    )
    return money, aggregations, outflows, cover_catalog, definitions, profile_expression


if TYPE_CHECKING:
    from finance_analysis.application.analyses._contracts import (
        AnalysesSelf as _MetricsBase,
    )
else:
    _MetricsBase = object


class MetricsMixin(_MetricsBase):
    """Расчёт строк метрик."""

    async def compute_metrics(
        self, job_id: str, target: Target, metrics: list[str]
    ) -> dict:
        """Строки метрик на закреплённой сборке и состоянии; общий код `ratios` и `:compare`."""
        from finance_analysis.application.analyses import execution as execution_mod

        svc = self.host
        pinned_head = pinned(target)
        bindings = await self.books.dataset_rows(job_id, pinned_head, "bindings")
        facts = await self.books.dataset_rows(job_id, pinned_head, "fact_observation")
        periods = await self.books.dataset_rows(job_id, pinned_head, "dim_period")
        dim_rows = await load_dim_rows(self.books, job_id, pinned_head)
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
        absent = await self._absent(job_id, target)
        common = {
            "facts": facts,
            "bindings": bindings,
            "periods": periods,
            "period_phase": phase_of,
            "explicit_phases": explicit,
            "sign_convention": body.get("sign_convention") or "outflow_negative",
            "marker_class": body.get("marker_class"),
            "absent": absent,
        }
        statement_sheets = frozenset(load_sheet_roles().statement)
        verdict = await svc.resolve_model_type(job_id, target.head)
        labels = decision_labels(verdict)
        computed: list[object] = []
        needs: list[object] = []
        warnings: list[object] = []
        uses = []
        evidences: list = []
        branch_traces: list[dict] = []
        profile_ref = target.head.versions.get("profile")
        variant_of = execution_mod.confirmed_variants(svc.model_types, verdict)
        named_dscr = dscr_variant(svc.model_types, verdict, body)
        (
            money,
            aggregations,
            outflows,
            cover_catalog,
            definitions,
            profile_expression,
        ) = _metric_catalog(
            svc,
            metrics,
            body,
            verdict,
            named_dscr,
            variant_of,
            profile_ref,
            warnings,
            target.semantic_model,
        )
        plans = execution_mod.plans_for(
            metrics,
            bindings,
            svc.model_types.metric_expressions,
            variant_of=variant_of,
            dscr_variant=named_dscr,
            interest_order=svc.model_types.interest_order,
            row_fallbacks=svc.model_types.row_fallbacks,
            absent=absent,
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
            use = execution_mod.applicability(svc.model_types, labels, metric)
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
            metric_inputs = _metric_inputs(metric, common, bindings, dim_rows)
            outcome = execution_mod.run_calculation(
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
            _accept_metric(
                metric=metric,
                use=use,
                outcome=outcome,
                before=before,
                evidences=evidences,
                branch_traces=branch_traces,
                warnings=warnings,
                needs=needs,
                computed=computed,
                uses=uses,
                cover_catalog=cover_catalog,
                named_dscr=named_dscr,
                variant_of=variant_of,
                common=common,
            )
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
            "dim_rows": dim_rows,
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
                absent=absent,
            )
            or cite_type_book_rows(
                source=verdict.source,
                primary=verdict.primary,
                bindings=bindings,
                facts=facts,
                absent=absent,
            ),
        }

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
        rules: list[Rule] = []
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
        from finance_analysis.application.analyses import execution as execution_mod

        found = execution_mod.execute_rules(rules, data)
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
