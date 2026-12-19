"""Сборка входа аудита и текст сводки анализа."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from finance_analysis.application.analyses.evidence import RATIO_METRICS
from finance_analysis.application.analyses.target import Target, pinned
from finance_analysis.application.explain import narrate
from finance_analysis.application.sheet_roles import load_sheet_roles
from finance_analysis.domain.findings import AuditInput
from finance_analysis.domain.kernel import NotFound, effective
from finance_analysis.domain.model_types import applicable_metrics, decision_labels

from .definitions import dscr_variant

if TYPE_CHECKING:
    from finance_analysis.application.analyses._contracts import (
        AnalysesSelf as _InputBase,
    )
else:
    _InputBase = object


class InputMixin(_InputBase):
    """Сборка входа аудита и текст сводки."""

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
                await self.books.package_for(glossary_version)
                if "glossary" in needed
                and isinstance(
                    glossary_version := target.head.versions.get("glossary"), str
                )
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
