"""cover trace."""

from __future__ import annotations

from dataclasses import replace

from finance_analysis.domain.calculation.coverage.engine.window import WINDOW_MONTHS
from finance_analysis.domain.calculation.evidence.calculation_evidence import (
    EvidenceBook,
    PeriodResult,
    TransformationStep,
    seal,
    trace_fields,
)
from finance_analysis.domain.calculation.plan.metric_contract import REGISTRY


def _period_ids(source) -> tuple[str, ...]:
    """Узлы периодов, которые свёртка читает. Это не идентификаторы улик."""

    found: list[str] = []
    seen: set[str] = set()
    for period in source.period_results:
        if period.status != "computed" or not period.period_id:
            continue
        node = period.node_id or f"period:{period.axis_id}:{period.period_id}"
        if node in seen:
            continue
        seen.add(node)
        found.append(node)
    return tuple(found)


def _evidence_parent(source) -> tuple[str, ...]:
    if source is not None and source.evidence_id:
        return (source.evidence_id,)
    return ()


def _store_parent(collect, source) -> None:
    """Родитель лежит в том же списке, что и производная улика. Повтор того же id не копируется."""

    if source is None or not source.evidence_id:
        return
    if any(
        getattr(item, "evidence_id", None) == source.evidence_id for item in collect
    ):
        return
    collect.append(source)


def _copy_trace(collect, metric: str, start: int = 0) -> None:
    """Кладёт след на улики этого вызова. Более ранние улики той же метрики не переписывает."""

    if not collect or start >= len(collect):
        return
    from finance_analysis.domain.calculation.plan.execution_branches import peek_trace

    fields = trace_fields(peek_trace())
    if not fields:
        return
    for index in range(start, len(collect)):
        item = collect[index]
        if getattr(item, "metric", None) == metric:
            collect[index] = seal(replace(item, **fields))


def _carry_source(book: EvidenceBook, source) -> None:
    """Переносит факты, использования и масштаб исходного расчёта в новую улику."""

    book.observations = list(source.fact_observations)
    book.fact_uses = list(source.fact_uses)
    book.basis_sides = list(source.basis_sides)
    book.sums_additions = source.sums_additions
    book.plan_content_sha256 = source.plan_content_sha256
    book.semantic_model_version = source.semantic_model_version


def _keep_adscr(
    collect,
    rows,
    sums,
    source,
    *,
    sign_convention,
    marker_class,
    explicit_phases,
    direction,
) -> None:
    periods = []
    for row in rows:
        if row["status"] != "computed":
            continue
        window = tuple(row.get("window") or ())
        earned, paid = sums[(row["axis_id"], row["period_id"])]
        periods.append(
            PeriodResult(
                axis_id=row["axis_id"],
                period_id=row["period_id"],
                status="computed",
                reason=None,
                value=row["value"],
                numerator=earned,
                denominator=paid,
                steps=(
                    TransformationStep(
                        1,
                        "adscr_window",
                        tuple(
                            f"period:{row['axis_id']}:{period_id}"
                            for period_id in window
                        ),
                        row["value"],
                        {
                            "window_months": WINDOW_MONTHS,
                            "direction": direction,
                            "input_periods": list(window),
                            "cfads_sum": earned,
                            "debt_service_sum": paid,
                        },
                    ),
                ),
                window_periods=window,
                node_id=f"period:adscr:{row['axis_id']}:{row['period_id']}",
            )
        )
    if not periods:
        return
    book = EvidenceBook(
        metric="adscr",
        sign_convention=sign_convention,
        marker_class=marker_class,
        explicit_phases=explicit_phases,
        plan_content_sha256=None,
    )
    if source is not None:
        _carry_source(book, source)
    book.periods = [*periods, *(source.period_results if source is not None else ())]
    version = REGISTRY[("adscr", "adscr")].implementation_version
    _store_parent(collect, source)
    collect.append(
        book.freeze(
            "succeeded",
            version,
            executor_id="adscr",
            executor_version=version,
            parent_evidence_ids=_evidence_parent(source),
            calculation_origin="calculated",
        )
    )


def _keep_reduction(
    collect, metric, rows, source, *, sign_convention, marker_class, explicit_phases
) -> None:
    axes = []
    for row in rows:
        if row.get("status") == "computed" and row.get("axis_id") not in axes:
            axes.append(row.get("axis_id"))
    summaries = []
    for axis in axes:
        cited = [
            period
            for period in source.period_results
            if period.status == "computed" and period.axis_id == axis
        ]
        refs = tuple(f"period:{period.axis_id}:{period.period_id}" for period in cited)
        steps: list[TransformationStep] = []
        for row in rows:
            if row.get("status") != "computed" or row.get("axis_id") != axis:
                continue
            steps.append(
                TransformationStep(
                    len(steps) + 1,
                    metric,
                    refs,
                    row["value"],
                    {
                        "variant": row.get("variant"),
                        "over": list(row.get("over") or []),
                    },
                )
            )
        if not steps:
            continue
        first = next(
            row
            for row in rows
            if row.get("status") == "computed" and row.get("axis_id") == axis
        )
        summaries.append(
            PeriodResult(
                axis_id=axis,
                period_id=None,
                status="computed",
                reason=None,
                value=first["value"],
                numerator=None,
                denominator=None,
                steps=tuple(steps),
            )
        )
    if not summaries:
        return
    book = EvidenceBook(
        metric=metric,
        sign_convention=sign_convention,
        marker_class=marker_class,
        explicit_phases=explicit_phases,
        plan_content_sha256=source.plan_content_sha256,
        semantic_model_version=source.semantic_model_version,
    )
    _carry_source(book, source)
    book.periods = [*source.period_results, *summaries]
    version = REGISTRY[(metric, metric)].implementation_version
    _store_parent(collect, source)
    collect.append(
        book.freeze(
            "succeeded",
            version,
            executor_id=metric,
            executor_version=version,
            parent_evidence_ids=_evidence_parent(source),
            parent_period_ids=_period_ids(source),
            calculation_origin="calculated",
        )
    )


carry_source = _carry_source


copy_trace = _copy_trace


evidence_parent = _evidence_parent


keep_adscr = _keep_adscr


keep_reduction = _keep_reduction


period_ids = _period_ids


store_parent = _store_parent

__all__ = [
    "carry_source",
    "copy_trace",
    "evidence_parent",
    "keep_adscr",
    "keep_reduction",
    "period_ids",
    "store_parent",
]
