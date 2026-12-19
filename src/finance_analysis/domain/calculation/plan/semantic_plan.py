"""semantic plan."""

from __future__ import annotations

from collections.abc import (
    Mapping,
    Sequence,
)
from typing import Any

from finance_analysis.domain.calculation.cashflow.free_cash_flow import (
    ambiguous_primary as _ambiguous_primary,
)
from finance_analysis.domain.calculation.plan.formula_choice import active as _active
from finance_analysis.domain.calculation.plan.formula_choice import (
    interest_slot as _interest_slot,
)
from finance_analysis.domain.calculation.plan.resolved_plan import (
    AppliedFallback,
    DiagnosticCandidate,
    ExecutionControlInput,
    NeedsInput,
    PlanWarning,
    RejectedAlternative,
    ResolvedInput,
    ShieldDecision,
)
from finance_analysis.domain.calculation.plan.slots import ExecutionContractError
from finance_analysis.domain.mapping import (
    HUMAN_SOURCES,
    declared_concept,
)
from finance_analysis.domain.model_types import MetricExpression

from .semantic_types import PAID_BASES as _PAID_BASES
from .semantic_types import Selection as _Selection
from .semantic_types import SemanticInput
from .semantic_types import fresh as _fresh


def _control_roles(
    roles: tuple[str, ...],
    binding_key: str | None = None,
    row_key: str | None = None,
) -> tuple[ExecutionControlInput, ...]:
    return tuple(
        ExecutionControlInput("debt_service", role, binding_key, row_key)
        for role in roles
    )


def _debt_service_rows(
    bindings: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    return [
        row
        for row in bindings
        if row.get("is_primary")
        and row.get("status") in {"bound", "bound_with_warning"}
        and not row.get("stale")
        and declared_concept(row) == "debt_service"
    ]


def _control_absence(
    missing: str | None,
    bindings: Sequence[Mapping[str, Any]],
    absent: frozenset[str],
) -> str:
    """Причина select_primary. Отсутствие в книге и устаревшая строка — разные ответы."""

    if "debt_service" in _absent_names(bindings, absent):
        return "absent_in_book"
    # select_primary: MISSING_STALE. Константу не импортируем: штамп принимает функцию, класс или множество.
    if missing == "stale_binding":
        return missing
    return "concept_unknown"


def _discounted_loan_life(expr: MetricExpression) -> bool:
    from finance_analysis.domain.calculation.plan.execution_branches import (
        discounted_loan_life,
    )

    return discounted_loan_life(expr)


def _split(
    items: tuple[SemanticInput, ...],
) -> tuple[tuple[ResolvedInput, ...], tuple[DiagnosticCandidate, ...]]:
    confirmed: list[ResolvedInput] = []
    diagnostic: list[DiagnosticCandidate] = []
    for item in items:
        if item.ambiguous:
            diagnostic.append(
                DiagnosticCandidate(item.concept, item.binding_key, item.row_key)
            )
            continue
        if item.row_key is None:
            continue
        confirmed.append(
            ResolvedInput(
                item.concept,
                item.role,
                item.source,
                item.binding_key,
                item.row_key,
                None,
                False,
                True,
            )
        )
    return tuple(confirmed), tuple(diagnostic)


def _outcome(
    metric: str,
    bindings: Sequence[Mapping[str, Any]],
    items: tuple[SemanticInput, ...],
    absent: frozenset[str],
    selection: _Selection,
    variant: str | None = None,
) -> tuple[
    str, tuple[NeedsInput, ...], tuple[PlanWarning, ...], tuple[AppliedFallback, ...]
]:
    if metric == "fcff":
        return _fcff_outcome(bindings, items, absent)
    warnings = tuple(selection.warnings)
    fallbacks = tuple(selection.fallbacks)
    if metric == "dscr" and variant in {None, "pf"} or metric in {"icr", "icr_ebit"}:
        return _coverage_status(items, bindings, absent, warnings, fallbacks)
    if any(item.ambiguous for item in items):
        return (
            "needs_input",
            tuple(
                NeedsInput("concept", "ambiguous", item.concept)
                for item in items
                if item.ambiguous
            ),
            warnings,
            fallbacks,
        )
    missing = [item.concept for item in items if item.row_key is None]
    if missing:
        return (
            "missing_input",
            tuple(NeedsInput("concept", "concept_unknown", name) for name in missing),
            warnings,
            fallbacks,
        )
    return "resolved", (), warnings, fallbacks


def _coverage_status(
    items: tuple[SemanticInput, ...],
    bindings: Sequence[Mapping[str, Any]],
    absent: frozenset[str],
    warnings: tuple[PlanWarning, ...],
    fallbacks: tuple[AppliedFallback, ...],
) -> tuple[
    str, tuple[NeedsInput, ...], tuple[PlanWarning, ...], tuple[AppliedFallback, ...]
]:
    """Статус — проекция уже выбранных входов. Второй группировки привязок нет."""

    ambiguous = [item.concept for item in items if item.ambiguous]
    if ambiguous:
        return (
            "needs_input",
            tuple(NeedsInput("concept", "ambiguous", name) for name in ambiguous),
            warnings,
            fallbacks,
        )
    rows = [dict(row) for row in bindings]
    missing = [item.concept for item in items if item.row_key is None]
    if missing:
        subject = missing[0]
        reason = (
            "absent_in_book"
            if subject in _absent_names(rows, absent)
            else "concept_unknown"
        )
        return (
            "missing_input",
            tuple(
                NeedsInput(
                    "concept", reason if name == subject else "concept_unknown", name
                )
                for name in missing
            ),
            warnings,
            fallbacks,
        )
    return "resolved", (), warnings, fallbacks


def _absent_names(
    rows: Sequence[Mapping[str, Any]], absent: frozenset[str]
) -> set[str]:
    marked = {
        declared_concept(row)
        for row in rows
        if row.get("source") == "confirmed"
        and row.get("status") == "unknown"
        and declared_concept(row)
    }
    restored = {
        declared_concept(row)
        for row in rows
        if row.get("is_primary")
        and row.get("status") in {"bound", "bound_with_warning"}
        and not row.get("stale")
        and declared_concept(row)
        and row.get("source") in HUMAN_SOURCES
    }
    return (marked | set(absent)) - restored


def _fcff_outcome(
    bindings: Sequence[Mapping[str, Any]],
    items: tuple[SemanticInput, ...],
    absent: frozenset[str],
) -> tuple[
    str, tuple[NeedsInput, ...], tuple[PlanWarning, ...], tuple[AppliedFallback, ...]
]:
    clash = _ambiguous_primary([dict(row) for row in bindings], absent)
    if clash:
        return "needs_input", (NeedsInput("concept", "ambiguous", clash),), (), ()
    present = {item.concept for item in items if item.row_key and not item.ambiguous}
    for name in ("operating_cash_flow", "capex"):
        if name not in present:
            return (
                "missing_input",
                (NeedsInput("concept", "concept_unknown", name),),
                (),
                (),
            )
    return "resolved", (), (), ()


def _rejected(
    metric: str,
    items: tuple[SemanticInput, ...],
    bindings: Sequence[Mapping[str, Any]],
    expressions: Mapping[str, MetricExpression] | None,
    variant: str | None,
    interest_order: Mapping[str, Sequence[str]] | None,
    shield: ShieldDecision | None,
) -> tuple[RejectedAlternative, ...]:
    found: list[RejectedAlternative] = []
    seen: set[tuple[str, str, str]] = set()

    def add(
        reason: str, concept: str, binding_key: str | None, row_key: str | None
    ) -> None:
        key = (reason, concept, binding_key or "")
        if key in seen:
            return
        seen.add(key)
        found.append(RejectedAlternative(reason, concept, binding_key, row_key))

    for item in items:
        if not item.ambiguous:
            continue
        for row in _fresh(bindings, item.concept):
            key = str(row.get("binding_key") or "")
            if key and key != item.binding_key:
                add(
                    "not_min_binding_key",
                    item.concept,
                    key,
                    str(row.get("row_key") or "") or None,
                )
    chosen = {item.concept for item in items if item.row_key}
    active = _active(metric, variant, expressions) if expressions else None
    if active is not None:
        expr = active[0]
        members = expr.one_of_order or tuple(sorted(expr.one_of))
        for name in members:
            if name in chosen:
                continue
            row = _named_row(bindings, name)
            if row is not None:
                add(
                    "not_selected_one_of",
                    name,
                    str(row.get("binding_key") or "") or None,
                    str(row.get("row_key") or "") or None,
                )
    slot = _interest_slot(metric, variant)
    order = (interest_order or {}).get(slot or "", ())
    picked = next((item.concept for item in items if item.source == "fallback"), None)
    if picked and order:
        for name in order:
            if name == picked or name in chosen:
                continue
            row = _named_row(bindings, name)
            if row is not None:
                add(
                    "interest_order_skipped",
                    name,
                    str(row.get("binding_key") or "") or None,
                    str(row.get("row_key") or "") or None,
                )
    if metric == "dscr" and "debt_service" in chosen:
        row = _named_row(bindings, "interest_paid")
        if row is not None and "interest_paid" not in chosen:
            add(
                "debt_service_present",
                "interest_paid",
                str(row.get("binding_key") or "") or None,
                str(row.get("row_key") or "") or None,
            )
    if shield is not None and shield.basis not in _PAID_BASES:
        add("shield_not_applied", "interest_paid", None, None)
    return tuple(found)


def _named_row(
    bindings: Sequence[Mapping[str, Any]], concept: str
) -> Mapping[str, Any] | None:
    """Свежая строка для диагноза отвергнутого пути. Правило выбора не вызывает."""

    rows = _fresh(bindings, concept)
    if not rows:
        return None
    return min(rows, key=lambda row: str(row.get("binding_key") or ""))


def _definition_expressions(
    definition: object,
    metric: str,
    variant: str | None,
    expressions: Mapping[str, MetricExpression] | None,
) -> Mapping[str, MetricExpression] | None:
    """Стороны плана берутся из определения. Чужая карта не может их подменить."""

    if (
        getattr(definition, "metric_id", None) != metric
        or getattr(definition, "variant", None) != variant
    ):
        return expressions
    normalized = getattr(definition, "normalized_expression", None)
    source = getattr(definition, "variant_source", None)
    if normalized is None or not isinstance(source, str):
        raise ExecutionContractError("definition_mismatch")
    defined = _as_metric_expression(normalized)
    if expressions is not None:
        probed = _active(metric, variant, expressions)
        if (
            probed is None
            or probed[1] != source
            or not _same_formula(probed[0], defined)
        ):
            raise ExecutionContractError("definition_mismatch")
    if source.startswith("variant:") and variant:
        return {f"{metric}.{variant}": defined}
    if source.startswith("base:"):
        base_name = source.split(":", 1)[1]
        return {metric: MetricExpression(base=base_name), base_name: defined}
    return {metric: defined}


def _as_metric_expression(expr: object) -> MetricExpression:
    one_of = tuple(getattr(expr, "one_of", ()))
    return MetricExpression(
        numerator_plus=tuple(getattr(expr, "numerator_plus", ())),
        numerator_minus=tuple(getattr(expr, "numerator_minus", ())),
        denominator_plus=tuple(getattr(expr, "denominator_plus", ())),
        denominator_minus=tuple(getattr(expr, "denominator_minus", ())),
        one_of=frozenset(one_of),
        one_of_order=one_of,
        rate=getattr(expr, "rate", None),
        base=getattr(expr, "base", None),
        aggregate=getattr(expr, "aggregate", None),
        rates=tuple(getattr(expr, "rates", ())),
        terminal=getattr(expr, "terminal", None),
        compare_with=getattr(expr, "compare_with", None),
        add_back=getattr(expr, "add_back", None),
    )


def _same_formula(left: MetricExpression, right: MetricExpression) -> bool:
    def order(expr: MetricExpression) -> tuple[str, ...]:
        return expr.one_of_order or tuple(sorted(expr.one_of))

    return (
        left.numerator_plus == right.numerator_plus
        and left.numerator_minus == right.numerator_minus
        and left.denominator_plus == right.denominator_plus
        and left.denominator_minus == right.denominator_minus
        and frozenset(left.one_of) == frozenset(right.one_of)
        and order(left) == order(right)
        and left.rate == right.rate
        and left.base == right.base
        and left.aggregate == right.aggregate
        and left.rates == right.rates
        and left.terminal == right.terminal
        and left.compare_with == right.compare_with
        and left.add_back == right.add_back
    )


def _bound_definition(
    definition: object | None, metric: str, variant: str | None, variant_source: str
) -> str | None:
    """Хеш определения записывается при сборке плана, не заменой готового плана."""

    if definition is None:
        return None
    if getattr(definition, "metric_id", None) != metric:
        raise ExecutionContractError("metric_mismatch")
    if (
        getattr(definition, "variant", None) != variant
        or getattr(definition, "variant_source", None) != variant_source
    ):
        raise ExecutionContractError("variant_mismatch")
    digest = getattr(definition, "definition_hash", None)
    if not isinstance(digest, str) or not digest:
        raise ExecutionContractError("definition_mismatch")
    return digest


absent_names = _absent_names


as_metric_expression = _as_metric_expression


bound_definition = _bound_definition


control_absence = _control_absence


control_roles = _control_roles


coverage_status = _coverage_status


debt_service_rows = _debt_service_rows


definition_expressions = _definition_expressions


discounted_loan_life = _discounted_loan_life


fcff_outcome = _fcff_outcome


named_row = _named_row


outcome = _outcome


rejected = _rejected


same_formula = _same_formula


split = _split

__all__ = [
    "absent_names",
    "as_metric_expression",
    "bound_definition",
    "control_absence",
    "control_roles",
    "coverage_status",
    "debt_service_rows",
    "definition_expressions",
    "discounted_loan_life",
    "fcff_outcome",
    "named_row",
    "outcome",
    "rejected",
    "same_formula",
    "split",
]
