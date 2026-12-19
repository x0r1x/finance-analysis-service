"""Один разбор семантического входа метрики.

След, происхождение формулы и цепь находки читают этот список, а не собирают
его заново. Строка входа — не-stale основная привязка ``_select_primary``.
Полнота физической цепи тоже считается здесь один раз.

OpenLineage записывает входы выхода в одном фасете и запрещает потребителю
достраивать рёбра из общих списков. MetricFlow так же один раз раскрывает
определение метрики в запрос.
"""

from __future__ import annotations

from collections.abc import (
    Mapping,
    Sequence,
)
from dataclasses import replace
from typing import Any

from finance_analysis.domain.calculation.cashflow.free_cash_flow import basis as _basis
from finance_analysis.domain.calculation.coverage.engine.metrics import (
    choose_one_of,
    confirm_paid_interest,
    dscr_denominator_plan,
    interest_choice,
)
from finance_analysis.domain.calculation.plan.formula_choice import active as _active
from finance_analysis.domain.calculation.plan.formula_choice import (
    interest_slot as _interest_slot,
)
from finance_analysis.domain.calculation.plan.formula_choice import with_profile_dscr
from finance_analysis.domain.calculation.plan.resolved_plan import (
    RESOLUTION_ENGINE_VERSION,
    AppliedFallback,
    DiagnosticCandidate,
    ExecutionControlInput,
    LineageRow,
    NeedsInput,
    PlanWarning,
    ResolvedMetricPlan,
    ShieldDecision,
    recover_row,
    seal,
)
from finance_analysis.domain.mapping import primaries as _primaries
from finance_analysis.domain.mapping import select_primary as _select_primary
from finance_analysis.domain.model_types import MetricExpression, sheet_name_key

from .semantic_plan import bound_definition as _bound_definition
from .semantic_plan import control_absence as _control_absence
from .semantic_plan import control_roles as _control_roles
from .semantic_plan import debt_service_rows as _debt_service_rows
from .semantic_plan import definition_expressions as _definition_expressions
from .semantic_plan import discounted_loan_life as _discounted_loan_life
from .semantic_plan import outcome as _outcome
from .semantic_plan import rejected as _rejected
from .semantic_plan import split as _split
from .semantic_resolve import implied_variant as _implied_variant
from .semantic_resolve import interest_slot
from .semantic_resolve import visible as _visible
from .semantic_types import PAID_BASES as _PAID_BASES
from .semantic_types import (
    FormulaChain,
    FormulaOrigin,
    LineageCompleteness,
    SemanticInput,
    active,
    active_semantic_input,
    lineage_completeness,
    marked,
)
from .semantic_types import Selection as _Selection
from .semantic_types import plan_warning as _plan_warning
from .semantic_windows import (
    AVERAGE_STOCK_METRICS,
    inventory_window_inputs,
    opening_candidate,
    row_identity,
)
from .semantic_windows import opening_controls as _opening_controls
from .semantic_windows import row_identity as _row_identity


def resolve_metric_plan(
    metric: str,
    bindings: Sequence[Mapping[str, Any]],
    expressions: Mapping[str, MetricExpression] | None,
    *,
    variant: str | None = None,
    dscr_variant: str | None = None,
    interest_order: Mapping[str, Sequence[str]] | None = None,
    row_fallbacks: Mapping[str, Any] | None = None,
    absent: frozenset[str] = frozenset(),
    inputs: Mapping[str, Sequence[str]] | None = None,
    row_keys: Mapping[str, str] | None = None,
    facts: Sequence[Mapping[str, Any]] = (),
    links: Sequence[Mapping[str, Any]] = (),
    statement_sheets: frozenset[str] = frozenset(),
    catalog_version: str | None = None,
    semantic_model_version: str | None = None,
    build_key: str | None = None,
    model_id: str | None = None,
    definition: object | None = None,
) -> ResolvedMetricPlan | None:
    """Один проход выбора. Потребители читают план и эти функции больше не вызывают."""

    chosen_variant = variant if variant else _implied_variant(metric, dscr_variant)
    if definition is not None:
        expressions = _definition_expressions(
            definition, metric, chosen_variant, expressions
        )
    active = _active(metric, chosen_variant, expressions) if expressions else None
    variant_source = active[1] if active else "formula"
    bound_hash = _bound_definition(definition, metric, chosen_variant, variant_source)
    selection = _Selection()
    items = resolve_semantic_inputs(
        metric,
        bindings,
        expressions,
        variant=variant,
        dscr_variant=dscr_variant,
        interest_order=interest_order,
        row_fallbacks=row_fallbacks,
        absent=absent,
        inputs=inputs,
        row_keys=row_keys,
        facts=facts,
        links=links,
        statement_sheets=statement_sheets,
        selection=selection,
    )
    if items is None:
        return None
    shield = selection.shield
    confirmed, diagnostic = _split(items)
    rejected = _rejected(
        metric, items, bindings, expressions, chosen_variant, interest_order, shield
    )
    status, needs, warnings, fallbacks = _outcome(
        metric, bindings, items, absent, selection, chosen_variant
    )
    controls, control_diagnostic, control_needs, control_status = _execution_control(
        metric, active, bindings, absent, row_keys
    )
    # Как _outcome: неясный вход важнее отсутствующего.
    if status == "needs_input" or control_status == "needs_input":
        status = "needs_input"
    elif status == "missing_input" or control_status == "missing_input":
        status = "missing_input"
    if control_needs:
        seen = {(item.reason, item.subject) for item in needs}
        needs = needs + tuple(
            item for item in control_needs if (item.reason, item.subject) not in seen
        )
    if control_diagnostic:
        diagnostic = diagnostic + control_diagnostic
    return seal(
        metric_id=metric,
        variant=chosen_variant,
        variant_source=variant_source,
        catalog_version=catalog_version,
        semantic_model_version=semantic_model_version,
        build_key=build_key,
        model_id=model_id,
        status=status,
        inputs=confirmed,
        diagnostic=diagnostic,
        rejected=rejected,
        fallbacks=fallbacks,
        warnings=warnings,
        needs_input=needs,
        shield=shield,
        lineage=tuple(
            LineageRow(
                item.concept,
                item.source,
                item.role,
                item.row_key,
                item.binding_key,
                item.missing,
                item.ambiguous,
            )
            for item in items
        ),
        resolution_engine_version=RESOLUTION_ENGINE_VERSION,
        definition_hash=bound_hash,
        execution_control=controls
        + _opening_controls(metric, active, bindings, confirmed, absent, row_keys),
    )


def plans_for(
    metrics: Sequence[str],
    bindings: Sequence[Mapping[str, Any]],
    expressions: Mapping[str, MetricExpression] | None,
    *,
    variant_of: Mapping[str, str | None] | None = None,
    dscr_variant: str | None = None,
    interest_order: Mapping[str, Sequence[str]] | None = None,
    row_fallbacks: Mapping[str, Any] | None = None,
    absent: frozenset[str] = frozenset(),
    facts: Sequence[Mapping[str, Any]] = (),
    links: Sequence[Mapping[str, Any]] = (),
    statement_sheets: frozenset[str] = frozenset(),
    catalog_version: str | None = None,
    semantic_model_version: str | None = None,
    build_key: str | None = None,
    model_id: str | None = None,
    dscr_expression: MetricExpression | None = None,
    definitions: Mapping[str, object] | None = None,
) -> dict[str, ResolvedMetricPlan]:
    """Один план на метрику. Вызывающий передаёт этот словарь дальше как есть.

    ``dscr_expression`` — неименованный состав профиля. Он заменяет формулу
    варианта DSCR, чтобы план строился из понятий договора, а не каталога.
    """

    found: dict[str, ResolvedMetricPlan] = {}
    for metric in metrics:
        variant = dscr_variant if metric == "dscr" else (variant_of or {}).get(metric)
        active = with_profile_dscr(metric, expressions, variant, dscr_expression)
        plan = resolve_metric_plan(
            metric,
            bindings,
            active,
            variant=variant,
            dscr_variant=dscr_variant,
            interest_order=interest_order,
            row_fallbacks=row_fallbacks,
            absent=absent,
            facts=facts,
            links=links,
            statement_sheets=statement_sheets,
            catalog_version=catalog_version,
            semantic_model_version=semantic_model_version,
            build_key=build_key,
            model_id=model_id,
            definition=None if definitions is None else definitions.get(metric),
        )
        if plan is not None:
            found[metric] = plan
    return found


def resolve_semantic_inputs(
    metric: str,
    bindings: Sequence[Mapping[str, Any]],
    expressions: Mapping[str, MetricExpression] | None,
    *,
    variant: str | None = None,
    dscr_variant: str | None = None,
    interest_order: Mapping[str, Sequence[str]] | None = None,
    row_fallbacks: Mapping[str, Any] | None = None,
    absent: frozenset[str] = frozenset(),
    inputs: Mapping[str, Sequence[str]] | None = None,
    row_keys: Mapping[str, str] | None = None,
    facts: Sequence[Mapping[str, Any]] = (),
    links: Sequence[Mapping[str, Any]] = (),
    statement_sheets: frozenset[str] = frozenset(),
    include_shield: bool = True,
    selection: _Selection | None = None,
) -> tuple[SemanticInput, ...] | None:
    """Входы, которые расчёт реально берёт. None — метрики нет в этом вызове.

    ``expressions`` раскрывают вариант, one_of и запасной путь. Без них список
    ``inputs`` связывается как есть: так старый след не меняет набор понятий.
    """

    chosen = variant if variant else _implied_variant(metric, dscr_variant)
    active = _active(metric, chosen, expressions) if expressions else None
    visible = _with_confirmed_paid(_visible(bindings, absent), absent)
    if active is None:
        if inputs is None:
            return None
        listed = _listed(inputs, visible, row_keys)
        if not include_shield:
            return listed
        return _with_shield(
            listed,
            metric,
            visible,
            absent,
            facts,
            links,
            statement_sheets,
            row_keys,
            selection,
        )
    expr, source, _origin = active
    specs = _specs(
        expr, source, metric, chosen, visible, interest_order, row_fallbacks, selection
    )
    chosen_inputs = tuple(
        _materialize(name, src, role, visible, row_keys) for name, src, role in specs
    )
    if not include_shield:
        return chosen_inputs
    return _with_shield(
        chosen_inputs,
        metric,
        visible,
        absent,
        facts,
        links,
        statement_sheets,
        row_keys,
        selection,
    )


_SHIELD_REASON = {
    "interest_included": "statement_4100_with_4123",
    "interest_excluded": "financing_without_4123",
    "candidate": "formula_candidate",
    "unknown": "no_basis",
}


def _listed(
    inputs: Mapping[str, Sequence[str]],
    bindings: Sequence[Mapping[str, Any]],
    row_keys: Mapping[str, str] | None,
) -> tuple[SemanticInput, ...]:
    found: list[SemanticInput] = []
    for role in ("all_of", "one_of"):
        for concept in inputs.get(role) or ():
            found.append(
                _materialize(str(concept), "formula", role, bindings, row_keys)
            )
    return tuple(found)


def _specs(
    expr: MetricExpression,
    source: str,
    metric: str,
    variant: str | None,
    bindings: Sequence[Mapping[str, Any]],
    interest_order: Mapping[str, Sequence[str]] | None,
    row_fallbacks: Mapping[str, Any] | None,
    selection: _Selection | None = None,
) -> list[tuple[str, str, str]]:
    specs: list[tuple[str, str, str]] = []

    def add(name: str | None, src: str, role: str = "all_of") -> None:
        if name and all(item[0] != name for item in specs):
            specs.append((name, src, role))

    for name in (
        *expr.numerator_plus,
        *expr.numerator_minus,
        *expr.denominator_plus,
        *expr.denominator_minus,
        *expr.rates,
    ):
        add(name, source)
    add(expr.rate, source)
    add(expr.terminal, source)
    add(expr.compare_with, source)
    if expr.add_back:
        add(expr.add_back[0], source)
        add(expr.add_back[1], source)
    members = expr.one_of_order or tuple(sorted(expr.one_of))
    if members:
        present = {
            name for name in members if _select_primary(bindings, name)[0] is not None
        }
        chosen_name = choose_one_of(members, present)
        if chosen_name:
            for index, (name, src, _role) in enumerate(specs):
                if name == chosen_name:
                    specs[index] = (name, src, "one_of")
                    break
            else:
                specs.append((chosen_name, source, "one_of"))
        if (
            selection is not None
            and metric == "icr"
            and chosen_name == "ebitda"
            and "ebit" in present
        ):
            selection.warnings.append(
                PlanWarning("icr_numerator", (("concept", "ebitda"),))
            )
    return _fallbacks(
        metric, variant, specs, bindings, interest_order, row_fallbacks, selection
    )


def _fallbacks(
    metric: str,
    variant: str | None,
    specs: list[tuple[str, str, str]],
    bindings: Sequence[Mapping[str, Any]],
    interest_order: Mapping[str, Sequence[str]] | None,
    row_fallbacks: Mapping[str, Any] | None,
    selection: _Selection | None = None,
) -> list[tuple[str, str, str]]:
    """Замена interest и debt_service — та же, что у coverage_ratio, один раз.

    debt_service меняется только у dscr (база и pf): ADSCR эту замену не читает.
    """

    order = interest_order or {}
    names = [name for name, _src, _role in specs]
    slot = _interest_slot(metric, variant)
    if (
        "interest" in names
        and slot
        and order.get(slot)
        and _select_primary(bindings, "interest")[0] is None
    ):
        chosen, warning = _interest_pick(bindings, order[slot], row_fallbacks)
        if chosen and chosen != "interest":
            specs = [
                (chosen, "fallback", role) if name == "interest" else (name, src, role)
                for name, src, role in specs
            ]
            if selection is not None:
                code = warning["code"] if warning else None
                if warning:
                    selection.warnings.append(_plan_warning(warning))
                selection.fallbacks.append(
                    AppliedFallback(slot, "interest", chosen, code)
                )
    if metric == "dscr" and variant in {None, "pf"} and "debt_service" in names:
        specs = _dscr_plan(specs, bindings, order, row_fallbacks, selection)
    return specs


def _dscr_plan(
    specs: list[tuple[str, str, str]],
    bindings: Sequence[Mapping[str, Any]],
    order: Mapping[str, Sequence[str]],
    row_fallbacks: Mapping[str, Any] | None,
    selection: _Selection | None = None,
) -> list[tuple[str, str, str]]:
    """Состав DSCR из dscr_denominator_plan. ADSCR сюда не заходит."""

    watch = (
        "cfads",
        "debt_service",
        "principal",
        "interest",
        "interest_paid",
        *order.get("pf", ()),
    )
    primaries: dict[str, Mapping[str, Any]] = {}
    for name in dict.fromkeys(watch):
        row, _missing, _ambiguous = _select_primary(bindings, name)
        if row is not None:
            primaries[name] = row
    concepts, _denominator, parts, warnings = dscr_denominator_plan(
        primaries, order, row_fallbacks
    )
    if selection is not None:
        selection.warnings.extend(_plan_warning(item) for item in warnings)
        if parts is not None:
            code = warnings[0]["code"] if warnings else None
            selection.fallbacks.append(
                AppliedFallback("pf", "debt_service", parts[0], code)
            )
    previous = {name: (src, role) for name, src, role in specs}
    names = list(concepts)
    if "cfads" not in previous:
        numerator = next(
            (name for name, _src, _role in specs if name != "debt_service"), None
        )
        if numerator is not None:
            names = [numerator if name == "cfads" else name for name in names]
    return [
        (name, *previous[name]) if name in previous else (name, "fallback", "all_of")
        for name in names
    ]


def _interest_pick(
    bindings: Sequence[Mapping[str, Any]],
    order: Sequence[str],
    row_fallbacks: Mapping[str, Any] | None,
) -> tuple[str | None, dict | None]:
    primaries: dict[str, Mapping[str, Any]] = {}
    for name in order:
        row, _, _ = _select_primary(bindings, name)
        if row is not None:
            primaries[name] = row
        fallback = (row_fallbacks or {}).get(name)
        canonical = (
            getattr(fallback, "canonical", None)
            if fallback is not None
            else ("interest" if name == "interest_paid" else None)
        )
        if canonical and canonical not in primaries:
            canonical_row, _, _ = _select_primary(bindings, canonical)
            if canonical_row is not None:
                primaries[canonical] = canonical_row
    return interest_choice(primaries, order, row_fallbacks=dict(row_fallbacks or {}))


def _materialize(
    concept: str,
    source: str,
    role: str,
    bindings: Sequence[Mapping[str, Any]],
    row_keys: Mapping[str, str] | None,
) -> SemanticInput:
    primary, missing, ambiguous = _select_primary(bindings, concept)
    if primary is None:
        return SemanticInput(
            concept, source, role, None, None, missing or "no_primary_binding", False
        )
    raw_key = primary.get("binding_key")
    binding_key = str(raw_key) if raw_key else None
    row_key = (
        str(primary.get("row_key") or (row_keys or {}).get(binding_key or "") or "")
        or None
    )
    return SemanticInput(concept, source, role, row_key, binding_key, None, ambiguous)


def _with_confirmed_paid(
    bindings: Sequence[Mapping[str, Any]], absent: frozenset[str]
) -> list[Mapping[str, Any]]:
    """Та же подстановка 4123, что ``confirm_paid_interest`` кладёт в primaries.

    Копия снимает stale: расчёт вставляет строку уже после фильтра stale.
    Чужой список привязок не меняется. Занятый interest_paid не переписывается.
    """

    rows = [dict(row) for row in bindings]
    injected = confirm_paid_interest(_primaries(rows, absent), rows, absent)
    if injected is None:
        return list(bindings)
    return [*bindings, {**injected, "stale": False}]


def _with_shield(
    items: tuple[SemanticInput, ...],
    metric: str,
    bindings: Sequence[Mapping[str, Any]],
    absent: frozenset[str],
    facts: Sequence[Mapping[str, Any]],
    links: Sequence[Mapping[str, Any]],
    statement_sheets: frozenset[str],
    row_keys: Mapping[str, str] | None,
    selection: _Selection | None = None,
) -> tuple[SemanticInput, ...]:
    """Добавить понятия щита, которых нет в формуле. Базис считается один раз."""

    if metric != "fcff":
        return items
    rows = [dict(row) for row in bindings]
    statement = frozenset(sheet_name_key(name) for name in statement_sheets)
    ocf_item = next(
        (
            item
            for item in items
            if item.concept == "operating_cash_flow" and item.row_key
        ),
        None,
    )
    ocf = recover_row(rows, ocf_item) if ocf_item is not None else None
    if ocf is None:
        basis = "unknown"
    else:
        basis = _basis(
            dict(ocf),
            rows,
            absent,
            [dict(item) for item in facts],
            [dict(item) for item in links],
            statement,
        )
    if selection is not None:
        selection.shield = ShieldDecision(basis, _SHIELD_REASON[basis])
    if basis not in _PAID_BASES or any(
        item.concept == "interest_paid" for item in items
    ):
        return items
    return (
        *items,
        _materialize("interest_paid", "paid_interest", "all_of", bindings, row_keys),
    )


def _execution_control(
    metric: str,
    active: tuple[MetricExpression, str, str] | None,
    bindings: Sequence[Mapping[str, Any]],
    absent: frozenset[str],
    row_keys: Mapping[str, str] | None,
) -> tuple[
    tuple[ExecutionControlInput, ...],
    tuple[DiagnosticCandidate, ...],
    tuple[NeedsInput, ...],
    str | None,
]:
    """Строка debt_service, которую LLCR и PLCR читают не как слагаемое.

    Обе роли у LLCR. У PLCR только допуск тестового периода: горизонт она не режет.
    Нет строки — missing_input. Несколько основных — needs_input, кандидаты в diagnostic.
    """

    if active is not None and metric == "llcr":
        # shortcut: каталог пишет одну ставку и в rate, и в rates, убрать когда форма читает повтор как ту же ставку
        expr = active[0]
        if expr.rate and tuple(expr.rates) == (expr.rate,):
            active = (replace(expr, rates=()), *active[1:])
    if (
        active is None
        or metric not in {"llcr", "plcr"}
        or not _discounted_loan_life(active[0])
    ):
        return (), (), (), None
    roles = (
        ("coverage_test_eligibility", "horizon_boundary")
        if metric == "llcr"
        else ("coverage_test_eligibility",)
    )
    visible = _with_confirmed_paid(bindings, absent)
    primary, missing, ambiguous = _select_primary(visible, "debt_service")
    if ambiguous:
        candidates = tuple(
            DiagnosticCandidate("debt_service", *_row_identity(row, row_keys))
            for row in _debt_service_rows(visible)
        )
        return (
            _control_roles(roles),
            candidates,
            (NeedsInput("concept", "ambiguous", "debt_service"),),
            "needs_input",
        )
    if primary is None:
        reason = _control_absence(missing, visible, absent)
        return (
            _control_roles(roles),
            (),
            (NeedsInput("concept", reason, "debt_service"),),
            "missing_input",
        )
    return _control_roles(roles, *_row_identity(primary, row_keys)), (), (), None


__all__ = [
    "AVERAGE_STOCK_METRICS",
    "FormulaChain",
    "FormulaOrigin",
    "LineageCompleteness",
    "SemanticInput",
    "_visible",
    "active",
    "active_semantic_input",
    "interest_slot",
    "inventory_window_inputs",
    "lineage_completeness",
    "marked",
    "opening_candidate",
    "plans_for",
    "resolve_metric_plan",
    "resolve_semantic_inputs",
    "row_identity",
]
