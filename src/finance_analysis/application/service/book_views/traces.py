from __future__ import annotations

from finance_analysis.application.acceptance import (
    Accepted,
)
from finance_analysis.application.sheet_roles import (
    load_sheet_roles,
)
from finance_analysis.domain.book import (
    Actor,
)
from finance_analysis.domain.kernel import (
    NotFound,
    PreconditionFailed,
)
from finance_analysis.domain.mapping import (
    absent_in_journal,
)
from finance_analysis.domain.model_types import (
    confirmed_variants,
    resolve_trace_variant,
)


def financial_model_indicator(self, metric_id: str) -> dict | None:
    item = self.financial_catalog.get(metric_id)
    if item is None:
        return None
    body = item.as_dict()
    body["catalog_version"] = self.financial_catalog.version
    return body


async def metric_trace_view(
    self,
    job_id: str,
    metric_id: str,
    actor: Actor,
    *,
    wait_sec: float,
    variant: str | None = None,
) -> dict | Accepted:
    """Read-only трассировка входа показателя (фаза 4, G2).

    Отсутствие обязательных `dim_row` / `fact_observation` — ошибка доступности
    трассировки, а не `missing_trace=no_cell`. `graph_links` опционален:
    отсутствие даёт `graph_available=false` и `physical_lineage_complete=false`.
    """

    from finance_analysis.domain.calculation import (
        assemble_metric_trace_response,
        check_metric_physical_trace,
    )

    head = await self.books.head_ready(job_id, actor, wait_sec)
    if isinstance(head, Accepted):
        return head
    bindings = await self._rows_or_accepted(
        job_id, head, "bindings", actor, "metric_trace"
    )
    if isinstance(bindings, Accepted):
        return bindings
    try:
        rows = await self.books.dataset_rows(job_id, head, "dim_row")
    except (NotFound, StopIteration) as exc:
        raise PreconditionFailed(
            "трассировка недоступна: нет dim_row в сборке"
        ) from exc
    try:
        facts = await self.books.dataset_rows(job_id, head, "fact_observation")
    except (NotFound, StopIteration) as exc:
        raise PreconditionFailed(
            "трассировка недоступна: нет fact_observation в сборке"
        ) from exc
    try:
        links = await self.books.dataset_rows(job_id, head, "graph_links")
        graph_links_available = True
    except (NotFound, StopIteration):
        links = []
        graph_links_available = False

    indicator = self.financial_catalog.get(metric_id)
    resolved_variant = variant
    if not resolved_variant:
        verdict = await self.resolve_model_type(job_id, head)
        book_variants = confirmed_variants(self.model_types, verdict)
        resolved_variant = resolve_trace_variant(
            None,
            verdict.source,
            book_variants,
            metric_id,
        )
        if metric_id == "dscr":
            named = await self._profile_dscr_variant(job_id)
            if named:
                resolved_variant = named
    inputs = None
    expressions = None
    if indicator is not None:
        expressions = self.model_types.metric_expressions
        if resolved_variant:
            spec = indicator.variants.get(resolved_variant)
            if spec is None:
                raise NotFound("вариант показателя не найден")
            inputs = spec.inputs.as_dict()
        else:
            inputs = indicator.inputs.as_dict()
    events = await self.guard.read_all(job_id)
    absent = absent_in_journal(
        [event for event in events if int(event["seq"]) <= head.state_seq]
    )
    from finance_analysis.domain.calculation import resolve_metric_plan

    plan = resolve_metric_plan(
        metric_id,
        bindings,
        expressions,
        variant=resolved_variant,
        interest_order=self.model_types.interest_order,
        row_fallbacks=self.model_types.row_fallbacks,
        absent=absent,
        inputs=inputs,
        facts=facts,
        links=links,
        statement_sheets=frozenset(load_sheet_roles().statement),
        catalog_version=self.financial_catalog.version,
        build_key=head.build_key,
        model_id=job_id,
    )
    trace, _findings = check_metric_physical_trace(
        metric_id,
        inputs=inputs,
        bindings=bindings,
        rows=rows,
        facts=facts,
        graph_links=links,
        variant=resolved_variant,
        catalog_version=self.financial_catalog.version,
        model_id=job_id,
        build_key=head.build_key,
        graph_links_available=graph_links_available,
        absent=absent,
        statement_sheets=frozenset(load_sheet_roles().statement),
        expressions=expressions,
        interest_order=self.model_types.interest_order,
        row_fallbacks=self.model_types.row_fallbacks,
        plan=plan,
    )
    # catalog_version / build_key уже в trace; ответ валидируется схемой.
    return assemble_metric_trace_response(trace)
