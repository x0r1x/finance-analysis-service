"""Один разбор семантического входа метрики.

След, происхождение формулы и цепь находки читают этот список, а не собирают
его заново. Строка входа — не-stale основная привязка ``_select_primary``.
Полнота физической цепи тоже считается здесь один раз.

OpenLineage записывает входы выхода в одном фасете и запрещает потребителю
достраивать рёбра из общих списков. MetricFlow так же один раз раскрывает
определение метрики в запрос.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from finance_analysis.domain.calculation.cashflow.free_cash_flow import (
    ambiguous_primary as _ambiguous_primary,
)
from finance_analysis.domain.calculation.cashflow.free_cash_flow import basis as _basis
from finance_analysis.domain.calculation.coverage.engine.metrics import (
    choose_one_of,
    confirm_paid_interest,
    dscr_denominator_plan,
    interest_choice,
)
from finance_analysis.domain.calculation.plan.resolved_plan import (
    RESOLUTION_ENGINE_VERSION,
    AppliedFallback,
    DiagnosticCandidate,
    ExecutionControlInput,
    LineageRow,
    NeedsInput,
    PlanWarning,
    RejectedAlternative,
    ResolvedInput,
    ResolvedMetricPlan,
    ShieldDecision,
    recover_row,
    seal,
)
from finance_analysis.domain.mapping import HUMAN_SOURCES, declared_concept
from finance_analysis.domain.mapping import binding_evidence as _binding_evidence
from finance_analysis.domain.mapping import primaries as _primaries
from finance_analysis.domain.mapping import select_primary as _select_primary
from finance_analysis.domain.model_types import MetricExpression, sheet_name_key


@dataclass
class _Selection:
    """Один проход выбора. Поля плана — проекция, а не второй вызов правил."""

    warnings: list[PlanWarning] = field(default_factory=list)
    fallbacks: list[AppliedFallback] = field(default_factory=list)
    shield: ShieldDecision | None = None

# ADSCR и сводки наследуют housing, как housing_cover._FAMILY.
_HOUSING = frozenset({"adscr", "dscr_min", "dscr_avg"})


@dataclass(frozen=True)
class SemanticInput:
    """Понятие, которое расчёт взял, и откуда оно взялось."""

    concept: str
    source: str
    role: str
    row_key: str | None = None
    binding_key: str | None = None
    missing: str | None = None
    ambiguous: bool = False

    def as_origin(self) -> dict[str, str | bool | None]:
        body: dict[str, str | bool | None] = {
            "concept": self.concept,
            "source": self.source,
            "row_key": self.row_key,
        }
        if self.ambiguous:
            body["ambiguous"] = True
            body["confirmed"] = False
        return body


@dataclass(frozen=True)
class LineageCompleteness:
    """Три факта. ``physical_lineage_complete`` не шире двух проверок."""

    graph_available: bool
    graph_truncation_free: bool
    physical_lineage_complete: bool
    truncated_links: int
    note: str | None


@dataclass(frozen=True)
class FormulaOrigin:
    """Пометки формул в зависимостях метрики. Прямые входы — для отчёта."""

    metric: str
    closure: int
    inputs: tuple[SemanticInput, ...]
    counts: tuple[tuple[str, str, int], ...]
    direct: tuple[dict, ...]

    def as_dict(self) -> dict:
        return {
            "metric": self.metric,
            "closure": self.closure,
            "inputs": [item.as_origin() for item in self.inputs if item.row_key],
            "counts": [
                {"code": code, "severity": severity, "count": count}
                for code, severity, count in self.counts
            ],
            "direct": list(self.direct),
        }


@dataclass(frozen=True)
class FormulaChain:
    """Как находка дошла до метрики: глубина, семя и источник семени."""

    metric: str
    code: str
    severity: str
    fingerprint: str
    depth: int
    via: str | None
    input: str | None
    source: str | None
    cells: tuple[str, ...]
    confirmed: bool = True

    def as_dict(self) -> dict:
        body = {
            "metric": self.metric,
            "code": self.code,
            "severity": self.severity,
            "fingerprint": self.fingerprint,
            "depth": self.depth,
            "via": self.via,
            "input": self.input,
            "source": self.source,
            "cells": list(self.cells),
        }
        if not self.confirmed:
            body["confirmed"] = False
            body["ambiguous"] = True
        return body


def lineage_completeness(*, graph_links_available: bool, truncated_links: int) -> LineageCompleteness:
    """Две проверки и их соединение.

    ``graph_available`` — файл ``graph_links`` загружен, в том числе пустой.
    ``graph_truncation_free`` — файл загружен и у этой сборки нет обрезанной
    ссылки. Нет файла — флаг ложен: обрезание не проверялось.
    ``physical_lineage_complete`` истинен только когда оба флага истинны.
    Это не доказательство, что разбор нашёл каждую зависимость Excel.
    """

    available = bool(graph_links_available)
    free = available and truncated_links == 0
    if not available:
        note = "физическая трассировка недоступна: graph_links не загружен"
    elif not free:
        note = f"цепь может быть неполной: обрезано ссылок {truncated_links}"
    else:
        note = None
    return LineageCompleteness(
        graph_available=available,
        graph_truncation_free=free,
        physical_lineage_complete=available and free,
        truncated_links=truncated_links,
        note=note,
    )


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


_PAID_BASES = frozenset({"interest_included", "candidate"})
_SHIELD_REASON = {
    "interest_included": "statement_4100_with_4123",
    "interest_excluded": "financing_without_4123",
    "candidate": "formula_candidate",
    "unknown": "no_basis",
}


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
        expressions = _definition_expressions(definition, metric, chosen_variant, expressions)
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
    rejected = _rejected(metric, items, bindings, expressions, chosen_variant, interest_order, shield)
    status, needs, warnings, fallbacks = _outcome(metric, bindings, items, absent, selection, chosen_variant)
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
        needs = needs + tuple(item for item in control_needs if (item.reason, item.subject) not in seen)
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
        execution_control=controls + _opening_controls(metric, active, bindings, confirmed, absent, row_keys),
    )


def _opening_controls(metric, active, bindings, confirmed, absent, row_keys):
    """Стороны формулы называют остаток. Без выражения остаётся прежний вызов запасов."""

    if active is None:
        return inventory_window_inputs(metric, bindings, confirmed, absent, row_keys)
    expr = active[0]
    return inventory_window_inputs(
        metric,
        bindings,
        confirmed,
        absent,
        row_keys,
        numerator=tuple(expr.numerator_plus),
        denominator=tuple(expr.denominator_plus),
    )


# Метрики со средним остатком. Само понятие остатка берётся из знаменателя формулы.
AVERAGE_STOCK_METRICS = frozenset({
    "asset_turnover",
    "inventory_turnover",
    "receivables_turnover",
    "payables_turnover",
    "working_capital_turnover",
})
_OPENING_SCOPE = ("perimeter", "company", "forecast_version")


def _marked(evidence: Mapping[str, Any], name: str):
    value = evidence.get(name)
    return None if value in (None, "") else value

marked = _marked


def inventory_window_inputs(
    metric: str,
    bindings: Sequence[Mapping[str, Any]],
    confirmed: Sequence[ResolvedInput],
    absent: frozenset[str],
    row_keys: Mapping[str, str] | None = None,
    *,
    numerator: tuple[str, ...] = (),
    denominator: tuple[str, ...] = (),
) -> tuple[ExecutionControlInput, ...]:
    """Неосновные остатки знаменателя. Основная привязка остаётся в inputs.

    Подходит строка того же понятия, единицы, сценария и периметра. Другая
    компания, версия прогноза или часть состава показателя в список не входят.
    Явный выбор основного остатка этот список не открывает.
    """

    if metric not in AVERAGE_STOCK_METRICS:
        return ()
    if not numerator and not denominator and metric == "inventory_turnover":
        numerator, denominator = ("cogs",), ("inventory",)
    if len(numerator) != 1 or len(denominator) != 1:
        return ()
    stock, flow_name = denominator[0], numerator[0]
    if stock in absent or stock == flow_name:
        return ()
    selected = {item.concept: recover_row(bindings, item) for item in confirmed}
    stock_row, flow_row = selected.get(stock), selected.get(flow_name)
    if not stock_row or not flow_row or stock_row.get("source") in HUMAN_SOURCES:
        return ()
    flow_evidence = _binding_evidence(flow_row)
    scenario = flow_evidence.get("scenario")
    primary_key = stock_row.get("row_key")
    return tuple(
        ExecutionControlInput(stock, "earlier_stock", *_row_identity(row, row_keys))
        for row in bindings
        if _opening_candidate(row, stock, scenario, flow_evidence, primary_key)
    )


def _opening_candidate(
    row: Mapping[str, Any], stock: str, scenario, flow_evidence: Mapping[str, Any], primary_key,
) -> bool:
    evidence = _binding_evidence(row)
    # Часть самого выбранного остатка не заменяет его. Часть другого итога
    # остаётся кандидатом: исторический ряд запасов так и читается.
    return bool(
        declared_concept(row) == stock
        and row.get("status") == "bound"
        and not row.get("is_primary")
        and not row.get("stale")
        and row.get("unit") in (None, "money")
        and evidence.get("role") != "reference"
        and evidence.get("component_of") != primary_key
        and evidence.get("scenario") == scenario
        and evidence.get("match_strength") in (None, "exact")
        and all(_marked(evidence, name) == _marked(flow_evidence, name) for name in _OPENING_SCOPE)
    )

opening_candidate = _opening_candidate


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
    if active is None or metric not in {"llcr", "plcr"} or not _discounted_loan_life(active[0]):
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
        return _control_roles(roles), candidates, (NeedsInput("concept", "ambiguous", "debt_service"),), "needs_input"
    if primary is None:
        reason = _control_absence(missing, visible, absent)
        return _control_roles(roles), (), (NeedsInput("concept", reason, "debt_service"),), "missing_input"
    return _control_roles(roles, *_row_identity(primary, row_keys)), (), (), None


def _control_roles(
    roles: tuple[str, ...],
    binding_key: str | None = None,
    row_key: str | None = None,
) -> tuple[ExecutionControlInput, ...]:
    return tuple(ExecutionControlInput("debt_service", role, binding_key, row_key) for role in roles)


def _debt_service_rows(bindings: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [
        row
        for row in bindings
        if row.get("is_primary")
        and row.get("status") in {"bound", "bound_with_warning"}
        and not row.get("stale")
        and declared_concept(row) == "debt_service"
    ]


def _row_identity(
    row: Mapping[str, Any], row_keys: Mapping[str, str] | None
) -> tuple[str | None, str | None]:
    raw = row.get("binding_key")
    binding_key = str(raw) if raw else None
    row_key = str(row.get("row_key") or (row_keys or {}).get(binding_key or "") or "") or None
    return binding_key, row_key

row_identity = _row_identity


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
) -> tuple[str, tuple[NeedsInput, ...], tuple[PlanWarning, ...], tuple[AppliedFallback, ...]]:
    if metric == "fcff":
        return _fcff_outcome(bindings, items, absent)
    warnings = tuple(selection.warnings)
    fallbacks = tuple(selection.fallbacks)
    if metric == "dscr" and variant in {None, "pf"} or metric in {"icr", "icr_ebit"}:
        return _coverage_status(items, bindings, absent, warnings, fallbacks)
    if any(item.ambiguous for item in items):
        return (
            "needs_input",
            tuple(NeedsInput("concept", "ambiguous", item.concept) for item in items if item.ambiguous),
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
) -> tuple[str, tuple[NeedsInput, ...], tuple[PlanWarning, ...], tuple[AppliedFallback, ...]]:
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
        reason = "absent_in_book" if subject in _absent_names(rows, absent) else "concept_unknown"
        return (
            "missing_input",
            tuple(
                NeedsInput("concept", reason if name == subject else "concept_unknown", name)
                for name in missing
            ),
            warnings,
            fallbacks,
        )
    return "resolved", (), warnings, fallbacks


def _absent_names(rows: Sequence[Mapping[str, Any]], absent: frozenset[str]) -> set[str]:
    marked = {
        declared_concept(row)
        for row in rows
        if row.get("source") == "confirmed" and row.get("status") == "unknown" and declared_concept(row)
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
) -> tuple[str, tuple[NeedsInput, ...], tuple[PlanWarning, ...], tuple[AppliedFallback, ...]]:
    clash = _ambiguous_primary([dict(row) for row in bindings], absent)
    if clash:
        return "needs_input", (NeedsInput("concept", "ambiguous", clash),), (), ()
    present = {item.concept for item in items if item.row_key and not item.ambiguous}
    for name in ("operating_cash_flow", "capex"):
        if name not in present:
            return "missing_input", (NeedsInput("concept", "concept_unknown", name),), (), ()
    return "resolved", (), (), ()


def _plan_warning(item: dict) -> PlanWarning:
    params = item.get("params") or {}
    pairs = tuple(sorted((str(key), str(value)) for key, value in params.items()))
    return PlanWarning(str(item["code"]), pairs)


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

    def add(reason: str, concept: str, binding_key: str | None, row_key: str | None) -> None:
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
                add("not_min_binding_key", item.concept, key, str(row.get("row_key") or "") or None)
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


def _named_row(bindings: Sequence[Mapping[str, Any]], concept: str) -> Mapping[str, Any] | None:
    """Свежая строка для диагноза отвергнутого пути. Правило выбора не вызывает."""

    rows = _fresh(bindings, concept)
    if not rows:
        return None
    return min(rows, key=lambda row: str(row.get("binding_key") or ""))


def _fresh(bindings: Sequence[Mapping[str, Any]], concept: str) -> list[Mapping[str, Any]]:
    return [
        row
        for row in bindings
        if row.get("is_primary")
        and row.get("status") in {"bound", "bound_with_warning"}
        and not row.get("stale")
        and declared_concept(row) == concept
    ]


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


def _definition_expressions(
    definition: object,
    metric: str,
    variant: str | None,
    expressions: Mapping[str, MetricExpression] | None,
) -> Mapping[str, MetricExpression] | None:
    """Стороны плана берутся из определения. Чужая карта не может их подменить."""

    if getattr(definition, "metric_id", None) != metric or getattr(definition, "variant", None) != variant:
        return expressions
    from finance_analysis.domain.calculation.plan.execution_contract import (
        ExecutionContractError,
    )

    normalized = getattr(definition, "normalized_expression", None)
    source = getattr(definition, "variant_source", None)
    if normalized is None or not isinstance(source, str):
        raise ExecutionContractError("definition_mismatch")
    defined = _as_metric_expression(normalized)
    if expressions is not None:
        probed = _active(metric, variant, expressions)
        if probed is None or probed[1] != source or not _same_formula(probed[0], defined):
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


def _bound_definition(definition: object | None, metric: str, variant: str | None, variant_source: str) -> str | None:
    """Хеш определения записывается при сборке плана, не заменой готового плана."""

    if definition is None:
        return None
    from finance_analysis.domain.calculation.plan.execution_contract import (
        ExecutionContractError,
    )

    if getattr(definition, "metric_id", None) != metric:
        raise ExecutionContractError("metric_mismatch")
    if getattr(definition, "variant", None) != variant or getattr(definition, "variant_source", None) != variant_source:
        raise ExecutionContractError("variant_mismatch")
    digest = getattr(definition, "definition_hash", None)
    if not isinstance(digest, str) or not digest:
        raise ExecutionContractError("definition_mismatch")
    return digest


def with_profile_dscr(
    metric: str,
    expressions: Mapping[str, MetricExpression] | None,
    variant: str | None,
    dscr_expression: MetricExpression | None,
) -> Mapping[str, MetricExpression] | None:
    """Та же замена, что у ``plans_for``: неименованный состав профиля вместо каталога."""

    if metric == "dscr" and dscr_expression is not None:
        active = dict(expressions or {})
        active[f"dscr.{variant}" if variant else "dscr"] = dscr_expression
        return active
    return expressions


def _implied_variant(metric: str, dscr_variant: str | None) -> str | None:
    if not dscr_variant:
        return None
    if metric == "dscr":
        return dscr_variant
    if metric in _HOUSING and dscr_variant == "housing":
        return "housing"
    return None


def _active(
    metric: str,
    variant: str | None,
    expressions: Mapping[str, MetricExpression],
) -> tuple[MetricExpression, str, str] | None:
    """Выражение, источник варианта и ключ записи, из которой выражение взято."""

    if variant:
        key = f"{metric}.{variant}"
        chosen = expressions.get(key)
        if chosen is not None and not chosen.base:
            return chosen, f"variant:{variant}", key
    expr = expressions.get(metric)
    if expr is None:
        return None
    if expr.base:
        base = expressions.get(expr.base)
        if base is not None:
            return base, f"base:{expr.base}", expr.base
    return expr, "formula", metric

active = _active


def _listed(
    inputs: Mapping[str, Sequence[str]],
    bindings: Sequence[Mapping[str, Any]],
    row_keys: Mapping[str, str] | None,
) -> tuple[SemanticInput, ...]:
    found: list[SemanticInput] = []
    for role in ("all_of", "one_of"):
        for concept in inputs.get(role) or ():
            found.append(_materialize(str(concept), "formula", role, bindings, row_keys))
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
        present = {name for name in members if _select_primary(bindings, name)[0] is not None}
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
            selection.warnings.append(PlanWarning("icr_numerator", (("concept", "ebitda"),)))
    return _fallbacks(metric, variant, specs, bindings, interest_order, row_fallbacks, selection)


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
    if "interest" in names and slot and order.get(slot) and _select_primary(bindings, "interest")[0] is None:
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
                selection.fallbacks.append(AppliedFallback(slot, "interest", chosen, code))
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

    watch = ("cfads", "debt_service", "principal", "interest", "interest_paid", *order.get("pf", ()))
    primaries: dict[str, Mapping[str, Any]] = {}
    for name in dict.fromkeys(watch):
        row, _missing, _ambiguous = _select_primary(bindings, name)
        if row is not None:
            primaries[name] = row
    concepts, _denominator, parts, warnings = dscr_denominator_plan(primaries, order, row_fallbacks)
    if selection is not None:
        selection.warnings.extend(_plan_warning(item) for item in warnings)
        if parts is not None:
            code = warnings[0]["code"] if warnings else None
            selection.fallbacks.append(AppliedFallback("pf", "debt_service", parts[0], code))
    previous = {name: (src, role) for name, src, role in specs}
    names = list(concepts)
    if "cfads" not in previous:
        numerator = next((name for name, _src, _role in specs if name != "debt_service"), None)
        if numerator is not None:
            names = [numerator if name == "cfads" else name for name in names]
    return [
        (name, *previous[name]) if name in previous else (name, "fallback", "all_of")
        for name in names
    ]


def _interest_slot(metric: str, variant: str | None) -> str | None:
    if metric in {"icr", "icr_ebit"}:
        return metric
    if metric == "dscr" and variant in {None, "pf", "corporate_covenant", "ocf_covenant"}:
        return "pf" if variant in {None, "pf"} else variant
    return None

interest_slot = _interest_slot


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
        canonical = getattr(fallback, "canonical", None) if fallback is not None else (
            "interest" if name == "interest_paid" else None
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
        return SemanticInput(concept, source, role, None, None, missing or "no_primary_binding", False)
    raw_key = primary.get("binding_key")
    binding_key = str(raw_key) if raw_key else None
    row_key = str(primary.get("row_key") or (row_keys or {}).get(binding_key or "") or "") or None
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
        (item for item in items if item.concept == "operating_cash_flow" and item.row_key),
        None,
    )
    ocf = recover_row(rows, ocf_item) if ocf_item is not None else None
    if ocf is None:
        basis = "unknown"
    else:
        basis = _basis(dict(ocf), rows, absent, list(facts), list(links), statement)
    if selection is not None:
        selection.shield = ShieldDecision(basis, _SHIELD_REASON[basis])
    if basis not in _PAID_BASES or any(item.concept == "interest_paid" for item in items):
        return items
    return (
        *items,
        _materialize("interest_paid", "paid_interest", "all_of", bindings, row_keys),
    )


def _visible(
    bindings: Sequence[Mapping[str, Any]], absent: frozenset[str]
) -> list[Mapping[str, Any]]:
    if not absent:
        return list(bindings)
    kept: list[Mapping[str, Any]] = []
    for row in bindings:
        concept = declared_concept(row)
        if concept in absent and row.get("source") not in HUMAN_SOURCES:
            continue
        kept.append(row)
    return kept

active_semantic_input = _active
