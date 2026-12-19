"""Следы расчёта и цепочка ячейки."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from finance_analysis.application import keys
from finance_analysis.application.analyses.citations import citation
from finance_analysis.application.analyses.evidence import (
    TRACE_CELLS,
    llcr_ready,
)
from finance_analysis.application.analyses.target import (
    Target,
    dumps,
)
from finance_analysis.domain.book import Actor, ReportNotReady, sha256_bytes
from finance_analysis.domain.findings import AuditInput, Location
from finance_analysis.domain.kernel import (
    DependencyUnavailable,
    NotAcceptable,
    NotFound,
)
from finance_analysis.domain.kernel import ulid as check_ulid

if TYPE_CHECKING:
    from finance_analysis.application.analyses._contracts import TracesContract


def _execution_id(source: str, metric: str, index: int) -> str:
    if source.startswith("rule:"):
        return f"{source}:{metric}-{index}"
    return f"{metric}-{index}"


def _branch_trace(trace: dict) -> str:
    """Полный след ветви есть только у узла, который сам её выбрал.

    Родитель хранит формулу и результаты периодов. Его ``branch_id`` не
    достраивается: иначе цепь выглядит как полный прогон каждого узла.
    Связь родителя — https://www.w3.org/TR/prov-dm/#term-Communication
    """

    if trace.get("branch_id") and trace.get("actual_inputs"):
        return "complete"
    return "incomplete"


def _trace_item(execution_id: str, trace: dict) -> dict:
    return {
        "execution_id": execution_id,
        "evidence_id": trace.get("evidence_id"),
        "metric": trace.get("metric"),
        "branch_trace": _branch_trace(trace),
    }


def _publication(
    analysis_id: str,
    source: str,
    execution_id: str,
    metric: str,
    *,
    status: str,
    complete: bool,
) -> dict:
    return {
        "analysis_id": analysis_id,
        "code": source.removeprefix("rule:") if source.startswith("rule:") else None,
        "source": source,
        "execution_id": execution_id,
        "metric": metric,
        "evidence_complete": complete,
        "status": status,
    }


def _chain(data: AuditInput, location: Location) -> dict:
    link = data.link_cells.get(location.cell_id or "")
    refs = list(link.refs) if link else []
    precedents = []
    for ref in refs[:32]:
        placed = data.placed(ref)
        cited = citation(data, placed)
        precedents.append(cited or placed.as_dict())
    return {
        "cell_id": location.cell_id,
        "formula": link.formula if link else None,
        "formula_class": link.formula_class if link else None,
        "precedents": precedents,
        "truncated": len(refs) > 32,
    }


if TYPE_CHECKING:
    _TracesBase = TracesContract
else:
    _TracesBase = object


class TracesMixin(_TracesBase):
    def _trace_plans(self, data, metrics: list[str]) -> None:
        """След читает тот же объект плана, что расчёт и аудит. metricTrace не публикуется."""

        from finance_analysis.domain.calculation import trace_metric

        catalog = self.host.model_types
        plans = data.plans or {}
        for metric in metrics:
            plan = plans.get(metric)
            if plan is None:
                continue
            trace_metric(
                metric,
                inputs=None,
                bindings=data.bindings,
                facts=data.facts,
                graph_links=data.links,
                expressions=catalog.metric_expressions,
                interest_order=catalog.interest_order,
                row_fallbacks=catalog.row_fallbacks,
                absent=data.absent,
                statement_sheets=data.statement_sheets,
                plan=plan,
            )

    async def _publish_traces(
        self,
        analysis_id: str,
        evidences: list,
        metrics: list | None = None,
        *,
        execution_source: str = "ratios",
        actor: Actor | None = None,
        state_seq: int | None = None,
        bindings=None,
        branch_traces=None,
    ) -> list:
        """Пишет следы и возвращает полноту публикации. Сбой не меняет статус анализа.

        Книга LLCR пишется рядом и в список evidences не входит: там остаётся заглушка.
        """

        records: list[object] = []
        if not evidences:
            return records
        pointer = getattr(self.host, "trace_pointer", None)
        if pointer is None:
            if execution_source.startswith("rule:"):
                for index, evidence in enumerate(evidences):
                    if evidence is None:
                        continue
                    records.append(
                        _publication(
                            analysis_id,
                            execution_source,
                            _execution_id(execution_source, evidence.metric, index),
                            evidence.metric,
                            status="absent",
                            complete=False,
                        )
                    )
            return records
        from finance_analysis.application.trace_tail import (
            TracePublishError,
            publish_trace,
            record_trace_failure,
        )
        from finance_analysis.domain.calculation import (
            TraceLimitError,
            trace_actor_fields,
        )

        retention = self.host.settings.fas_trace_retention
        retainer = getattr(self.host, "trace_retainer", None)
        subjects = getattr(self.host.settings, "service_subjects", None)
        ready = llcr_ready(branch_traces)
        failed = False
        for index, evidence in enumerate(evidences):
            if evidence is None:
                continue
            execution_id = _execution_id(execution_source, evidence.metric, index)
            fields = trace_actor_fields(
                actor, bindings, state_seq, subjects, evidence=evidence
            )
            companion = None
            companion_fields = None
            if (
                ready is not None
                and evidence.metric == "llcr"
                and evidence.evidence_status == "evidence_not_supported"
            ):
                companion = ready
                companion_fields = trace_actor_fields(
                    actor, bindings, state_seq, subjects, evidence=ready
                )
            try:
                view = await publish_trace(
                    self.store,
                    pointer,
                    analysis_id=analysis_id,
                    execution_id=execution_id,
                    evidence=evidence,
                    retention=retention,
                    retainer=retainer,
                    execution_source=execution_source,
                    actor_fields=fields,
                    llcr_book=companion,
                    llcr_fields=companion_fields,
                )
            except TracePublishError as exc:
                failed = True
                record_trace_failure(
                    analysis_id, execution_id, exc.stage, exc.__cause__ or exc
                )
                records.append(
                    _publication(
                        analysis_id,
                        execution_source,
                        execution_id,
                        evidence.metric,
                        status="absent",
                        complete=False,
                    )
                )
            except TraceLimitError as exc:
                failed = True
                record_trace_failure(analysis_id, execution_id, "limit", exc)
                records.append(
                    _publication(
                        analysis_id,
                        execution_source,
                        execution_id,
                        evidence.metric,
                        status="incomplete",
                        complete=False,
                    )
                )
            else:
                complete = bool(view.get("evidence_complete"))
                records.append(
                    _publication(
                        analysis_id,
                        execution_source,
                        execution_id,
                        evidence.metric,
                        status="published" if complete else "incomplete",
                        complete=complete,
                    )
                )
        if failed and metrics:
            for item in metrics:
                if isinstance(item, dict):
                    item["evidence_complete"] = False
        return records

    async def traces(self, job_id: str, analysis_id: str) -> dict:
        """Список подтверждённых улик. Незавершённый указатель — только стадия, без тела.

        Объект до ``committed`` наружу не читается: публикация не объявляется
        раньше подтверждения указателя.
        https://microservices.io/patterns/data/transactional-outbox.html
        """

        await self._require_analysis(job_id, analysis_id)
        items = []
        for row in self._trace_rows(analysis_id):
            state = str(row.get("state") or "committed")
            if state != "committed":
                items.append(
                    {"execution_id": row["execution_id"], "publication": state}
                )
                continue
            trace = await self._saved_trace(analysis_id, row["execution_id"])
            items.append(_trace_item(row["execution_id"], trace))
        return {"analysis_id": analysis_id, "items": items}

    async def trace(
        self,
        job_id: str,
        analysis_id: str,
        execution_id: str,
        accept: str | None = None,
    ) -> dict:
        """Одна подтверждённая улика. Родитель без следа ветви помечен неполным.

        Нет строки — «след не найден». Строка ``pending_object``,
        ``pending_retention`` или ``pending_commit`` — «след не опубликован»,
        объект не читается.
        https://microservices.io/patterns/data/transactional-outbox.html
        """

        await self._require_analysis(job_id, analysis_id)
        row = self._trace_row(analysis_id, execution_id)
        if row is None:
            raise NotFound("след не найден")
        state = str(row.get("state") or "committed")
        if state != "committed":
            raise NotFound("след не опубликован", extra={"publication": state})
        saved = await self._saved_trace(analysis_id, execution_id)
        if saved.get("reason") == "pointer_missing":
            raise NotFound("след не найден")
        from finance_analysis.application.trace_tail import (
            LLCR_TRACE_MEDIA,
            chosen_trace_media,
            llcr_unavailable_reason,
            read_llcr_book,
        )

        chosen = chosen_trace_media(accept)
        if accept is not None and str(accept).strip() and chosen is None:
            raise NotAcceptable(
                "нет допустимого представления analysis-trace",
                extra={"formats": [LLCR_TRACE_MEDIA, "json"]},
            )
        if chosen == LLCR_TRACE_MEDIA:
            book = await read_llcr_book(
                self.store,
                self.host.trace_pointer,
                analysis_id=analysis_id,
                execution_id=execution_id,
            )
            if book is None:
                extra: dict[str, object] = {"formats": [LLCR_TRACE_MEDIA, "json"]}
                reason = await llcr_unavailable_reason(
                    self.store,
                    self.host.trace_pointer,
                    analysis_id=analysis_id,
                    execution_id=execution_id,
                )
                if reason:
                    extra["reason"] = reason
                raise NotAcceptable(
                    "контракт analysis-trace llcr не опубликован", extra=extra
                )
            saved = book
        return {
            "analysis_id": analysis_id,
            "execution_id": execution_id,
            "branch_trace": _branch_trace(saved),
            "trace": saved,
        }

    async def _require_analysis(self, job_id: str, analysis_id: str) -> None:
        check_ulid(analysis_id)
        try:
            await self.store.get(keys.report_index_key(job_id, analysis_id))
        except NotFound:
            raise NotFound("анализ не найден") from None

    def _trace_rows(self, analysis_id: str) -> list:
        pointer = getattr(self.host, "trace_pointer", None)
        if pointer is None:
            return []
        return pointer.list_analysis(analysis_id)

    def _trace_row(self, analysis_id: str, execution_id: str):
        pointer = getattr(self.host, "trace_pointer", None)
        if pointer is None:
            return None
        return pointer.get(analysis_id, execution_id)

    async def _saved_trace(self, analysis_id: str, execution_id: str) -> dict:
        from finance_analysis.application.trace_tail import read_trace

        return await read_trace(
            self.store,
            self.host.trace_pointer,
            analysis_id=analysis_id,
            execution_id=execution_id,
        )

    async def _trace(
        self,
        job_id,
        target: Target,
        data: AuditInput,
        locations,
        *,
        direction: str,
        depth: int,
    ) -> dict:
        """Цепочка ячеек находки — trace builder (R5, §2.1), кэш Redis по `summary_etag`.

        Если builder не отвечает или публикация пересобирается, цепочка строится
        на один уровень по `graph_links` сборки и помечается `source: graph_links`.
        """

        origins = [item.cell_id for item in locations if item.cell_id][:TRACE_CELLS]
        etag = (target.manifest.get("builder_ref") or {}).get(
            "summary_etag"
        ) or target.build
        items = []
        try:
            for origin in origins:
                found = await self._builder_trace(
                    job_id, etag, origin, direction, depth
                )
                if found is None:
                    raise DependencyUnavailable("builder пересобирает публикацию")
                items.append(found)
        except (DependencyUnavailable, NotFound) as exc:
            return {
                "source": "graph_links",
                "direction": "precedents",
                "depth": 1,
                "items": [
                    _chain(data, Location(origin, None, None, None))
                    for origin in origins
                ],
                "warnings": [
                    {"code": "trace_unavailable", "params": {"detail": str(exc)}}
                ],
                "truncated": len(locations) > len(origins),
            }
        return {
            "source": "builder",
            "direction": direction,
            "depth": depth,
            "items": items,
            "warnings": [],
            "truncated": len(locations) > len(origins),
        }

    async def _builder_trace(
        self, job_id: str, etag: str, origin: str, direction: str, depth: int
    ) -> dict | None:
        svc = self.host
        digest = sha256_bytes(f"{etag}|{origin}|{direction}|{depth}".encode())[:32]
        key = f"fas:trace:{job_id}:{digest}"
        cached = await svc.support.cache_get(key)
        if cached:
            return json.loads(cached)
        found = await svc.builder.trace(
            job_id, origin, direction=direction, depth=depth
        )
        if isinstance(found, ReportNotReady):
            return None
        await svc.support.cache_set(key, dumps(found), svc.settings.etag_ttl)
        return found
