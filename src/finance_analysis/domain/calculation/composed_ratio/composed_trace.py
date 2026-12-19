"""След составного коэффициента: открытие книги, готовность и публикация."""

from __future__ import annotations

from finance_analysis.domain.calculation.evidence.calculation_evidence import (
    EvidenceBook,
    PeriodResult,
    definition_fields,
)

from .fold import STATEMENT_TRACE_METRICS


def _mark_profile(result: dict, definition) -> dict:
    if definition is None or definition.definition_source != "profile":
        return result
    ref = definition.definition_ref
    return {
        **result,
        "definition_source": definition.definition_source,
        "definition_ref": None if ref is None else dict(ref),
    }


def _open_trace(
    metric: str,
    definition,
    collect,
    sign_convention: str,
    plan,
    marker_class: str | None,
):
    if collect is None or definition is None:
        return None
    return EvidenceBook(
        metric=str(metric),
        sign_convention=sign_convention,
        marker_class=marker_class,
        explicit_phases=False,
        plan_content_sha256=getattr(plan, "content_sha256", None)
        if plan is not None
        else None,
        semantic_model_version=(
            getattr(plan, "semantic_model_version", None)
            if plan is not None
            else getattr(definition, "semantic_model_version", None)
        ),
    )


def _trace_ready(book: EvidenceBook) -> bool:
    """Готов только период, у которого свои FactUse числителя и знаменателя и непустые ссылки шага.

    Один FactUse на весь расчёт и пустой input_refs этого не заменяют.
    """

    computed = [item for item in book.periods or [] if item.status == "computed"]
    if not computed:
        return False
    for item in computed:
        if item.numerator is None or item.denominator is None or not item.steps:
            return False
        axis = None if item.axis_id is None else str(item.axis_id)
        period_id = None if item.period_id is None else str(item.period_id)
        operands = {
            use.operand
            for use in book.fact_uses or []
            if use.result_axis_id == axis and use.result_period_id == period_id
        }
        if "numerator" not in operands or "denominator" not in operands:
            return False
        assemblies = [
            step
            for step in item.steps
            if step.operation in {"numerator_assembly", "denominator_assembly"}
        ]
        if len(assemblies) != 2 or any(not step.input_refs for step in assemblies):
            return False
    return True


trace_ready = _trace_ready


def _fill_periods(book: EvidenceBook, rows: list[dict]) -> None:
    detailed = {(item.axis_id, item.period_id): item for item in book.periods or []}
    ordered = []
    for row in rows:
        key = (row.get("axis_id"), row.get("period_id"))
        found = detailed.get(key)
        if found is not None:
            ordered.append(found)
            continue
        window = row.get("window") or ()
        ordered.append(
            PeriodResult(
                axis_id=row.get("axis_id"),
                period_id=row.get("period_id"),
                status=str(row.get("status")),
                reason=row.get("reason"),
                value=row.get("value"),
                numerator=None,
                denominator=None,
                steps=(),
                window_periods=tuple(window),
            )
        )
    book.periods = ordered


def _remember_composed(
    result: dict,
    definition,
    collect,
    sign_convention: str,
    plan,
    book=None,
    marker_class: str | None = None,
) -> dict:
    """Версии определения и исполнителя. Пустой успешный след не публикуется как готовый."""

    if collect is None or definition is None:
        return result
    if book is None:
        book = _open_trace(
            str(result.get("metric") or definition.metric_id),
            definition,
            collect,
            sign_convention,
            plan,
            marker_class,
        )
    assert book is not None
    _fill_periods(book, list(result.get("rows") or []))
    status = result.get("status")
    if (
        book.metric in STATEMENT_TRACE_METRICS
        and any(item.steps for item in book.periods)
        and not any(item.status == "computed" for item in book.periods)
    ):
        execution = "refused"
    elif status == "succeeded":
        execution = "succeeded"
    elif status in {"scale_unconfirmed", "basis_mismatch", "input_absent"}:
        execution = "refused"
    else:
        execution = "not_run"
    ready = execution == "succeeded" and _trace_ready(book)
    collect.append(
        book.freeze(
            execution,
            "",
            evidence_status="evidence_available" if ready else "evidence_unavailable",
            calculation_origin="calculated",
            **definition_fields(definition),
        )
    )
    return result


def _publish_composed(
    result: dict,
    definition,
    collect,
    sign_convention: str,
    plan,
    book=None,
    marker_class: str | None = None,
) -> dict:
    return _remember_composed(
        _mark_profile(result, definition),
        definition,
        collect,
        sign_convention,
        plan,
        book,
        marker_class,
    )


trace_ready = _trace_ready
mark_profile = _mark_profile
open_trace = _open_trace
fill_periods = _fill_periods
remember_composed = _remember_composed
publish_composed = _publish_composed

__all__ = [
    "fill_periods",
    "mark_profile",
    "open_trace",
    "publish_composed",
    "remember_composed",
    "trace_ready",
]
