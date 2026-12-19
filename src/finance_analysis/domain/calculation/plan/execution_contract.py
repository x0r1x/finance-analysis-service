"""Контракт исполнения. Базовые DSCR, DSCR pf, ICR и ICR EBIT берут стороны отсюда.

Идентичность исполнителя — отдельный объект с одним методом, как в PEP 544:
https://peps.python.org/pep-0544/
"""

from __future__ import annotations

from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Protocol

from finance_analysis.domain.calculation.coverage.covenant.profile import (
    resolve_covenant,
)
from finance_analysis.domain.calculation.evidence.calculation_evidence import (
    CalculationOutcome,
)
from finance_analysis.domain.calculation.plan.formula_choice import active as _active
from finance_analysis.domain.calculation.plan.formula_choice import with_profile_dscr
from finance_analysis.domain.calculation.plan.metric_contract import formula_id_of
from finance_analysis.domain.calculation.plan.resolved_plan import (
    ExecutionConfiguration,
    ResolvedMetricPlan,
    content_digest,
)
from finance_analysis.domain.calculation.plan.slots import (
    EffectiveMetricDefinition,
    ExecutionContractError,
    NormalizedExpression,
    ResolvedFormulaSlot,
    slots_for,
)
from finance_analysis.domain.model_types import Composed, MetricExpression

_WINDOWS = frozenset({"LTM", "period"})


@dataclass(frozen=True)
class ProfileDscrRecord:
    """Состав профиля целиком: стороны, окно, версия и ссылка на пункт."""

    expression: MetricExpression
    profile_ref: str | None = None
    window: str | None = None
    basis_ref: str | None = None


@dataclass(frozen=True)
class CatalogMetricRecord:
    """Одна запись каталога: идентичность и выражение вместе, не двумя аргументами."""

    metric_id: str
    expression: MetricExpression
    executor_key: str
    executor_id: str
    executor_version: str
    variant: str | None = None
    formula_id: str | None = None
    definition_version: str | None = None
    window: str | None = None
    applicability: str = "required"


@dataclass(frozen=True)
class ExecutionBranchDefinition:
    branch_id: str
    selection_basis: str
    required_inputs: tuple[str, ...]
    optional_inputs: tuple[str, ...]
    profile_dependencies: tuple[str, ...]


@dataclass(frozen=True)
class ExecutionTrace:
    branch_id: str
    actual_inputs: tuple[str, ...]
    actual_fact_uses: tuple[str, ...]
    actual_periods: tuple[str, ...]
    profile_values: tuple[tuple[str, object], ...]
    actual_period_slots: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class MetricExecutionContext:
    definition: EffectiveMetricDefinition | None = None
    plan: ResolvedMetricPlan | None = None
    # None — слоты не переданы. Пустой кортеж — связанный план без подстановок.
    # https://www.w3.org/TR/prov-dm/#term-Plan
    slots: tuple[ResolvedFormulaSlot, ...] | None = None
    calculation_origin: str = "calculated"
    branch_id: str | None = None
    # Параметры, с которыми этот прогон вызван. Не выбранные факты плана.
    # https://www.w3.org/TR/prov-dm/#term-Activity
    configuration: ExecutionConfiguration | None = None


class MetricExecutor(Protocol):
    def execute(self, context: MetricExecutionContext) -> CalculationOutcome: ...


# Идентификатор ветви, которую сейчас исполняет контекст. Пусто — охранник не сверяет.
_branch_context: ContextVar[str | None] = ContextVar(
    "execution_branch_id", default=None
)


def bind_branch(branch_id: str | None):
    """Привязывает след к ветви контекста на время прогона."""

    return _branch_context.set(branch_id)


def reset_branch(token) -> None:
    _branch_context.reset(token)


def compile_definition(
    record: CatalogMetricRecord,
    catalog: Mapping[str, CatalogMetricRecord] | None = None,
    *,
    profile: ProfileDscrRecord | None = None,
    covenant: Mapping[str, object] | None = None,
    outflows: frozenset[str] | None = None,
    semantic_model_version: str | None = None,
) -> EffectiveMetricDefinition:
    """Сборка из одной записи, ``_active``, замены ``plans_for`` и ``resolve_covenant``.

    Профиль передаётся одной записью. Окно и пункт не достраиваются из второго объекта.
    База наследует выражение и окно своей записи, не окна потомка.
    """

    expressions = _expression_map(record, catalog)
    override = profile.expression if profile is not None else None
    active_map = with_profile_dscr(
        record.metric_id, expressions, record.variant, override
    )
    chosen = _active(record.metric_id, record.variant, active_map or {})
    if chosen is None:
        raise ExecutionContractError("unknown_metric")
    expression, variant_source, source_key = chosen
    source_record = _record_map(record, catalog).get(source_key, record)
    window = (
        profile.window
        if profile is not None and expression is profile.expression
        else source_record.window
    )
    normalized = _from_expression(expression, window)
    source = (
        "profile"
        if profile is not None
        and record.metric_id == "dscr"
        and expression is profile.expression
        else "catalog"
    )
    ref = (
        _profile_ref(profile.profile_ref, profile.basis_ref)
        if source == "profile" and profile is not None
        else None
    )
    if covenant is not None:
        profile_raw = covenant.get("profile")
        profile_ref_raw = covenant.get("profile_ref")
        composed_raw = covenant.get("composed")
        composed, covenant_source, covenant_ref, _notes = resolve_covenant(
            profile_raw if isinstance(profile_raw, dict) else None,
            profile_ref_raw if isinstance(profile_ref_raw, str) else None,
            _default_composed(covenant),
            concepts=_frozen(covenant.get("concepts")),
            money=_frozen(covenant.get("money")),
            composed=composed_raw if isinstance(composed_raw, dict) else None,
        )
        normalized = _overlay(normalized, composed)
        source = covenant_source
        ref = None if covenant_ref is None else MappingProxyType(dict(covenant_ref))
    version = record.definition_version
    definition_version = version if isinstance(version, str) and version else None
    body: dict[str, object] = {}
    if isinstance(record.formula_id, str) and record.formula_id:
        body["formula_id"] = record.formula_id
    formula_id = formula_id_of(record.metric_id, record.variant, body)
    if not record.executor_key or not record.executor_id or not record.executor_version:
        raise ExecutionContractError("executor_identity")
    payment_terms = _sign_policy(normalized, outflows)
    hashed = _definition_body(
        metric_id=record.metric_id,
        formula_id=formula_id,
        definition_version=definition_version,
        variant=record.variant,
        variant_source=variant_source,
        definition_source=source,
        definition_ref=None if ref is None else dict(ref),
        expression=normalized,
        applicability=record.applicability,
        executor_key=record.executor_key,
        executor_id=record.executor_id,
        executor_version=record.executor_version,
    )
    return EffectiveMetricDefinition(
        metric_id=record.metric_id,
        formula_id=formula_id,
        definition_version=definition_version,
        variant=record.variant,
        variant_source=variant_source,
        definition_source=source,
        definition_ref=ref,
        definition_hash=content_digest(hashed),
        normalized_expression=normalized,
        applicability=record.applicability,
        executor_key=record.executor_key,
        executor_id=record.executor_id,
        executor_version=record.executor_version,
        payment_terms=payment_terms,
        semantic_model_version=semantic_model_version,
    )


def _sign_policy(
    expression: NormalizedExpression, outflows: frozenset[str] | None
) -> frozenset[str]:
    """Плюс-термы с expected_sign outflow. Имя метрики не выбирает знак.

    Признак живёт на понятии каталога. SKOS описывает понятие, не показатель:
    https://www.w3.org/TR/skos-reference/#concepts
    """

    if not outflows:
        return frozenset()
    names = (*expression.numerator_plus, *expression.denominator_plus)
    return frozenset(name for name in names if name in outflows)


def trace_for(
    branch: ExecutionBranchDefinition,
    profile_values: Mapping[str, object],
) -> ExecutionTrace:
    """Значение каждой профильной зависимости. Пропуск имени — отказ, не дырка в следе."""

    missing = [
        name for name in branch.profile_dependencies if name not in profile_values
    ]
    if missing:
        raise ExecutionContractError("missing_profile")
    values = tuple((name, profile_values[name]) for name in branch.profile_dependencies)
    return ExecutionTrace(branch.branch_id, (), (), (), values)


def read_input(
    branch: ExecutionBranchDefinition,
    trace: ExecutionTrace,
    name: str,
) -> ExecutionTrace:
    """Чтение входа ветви. Чужое имя и чужой контекст отказываются здесь, не после прогона."""

    expected = _branch_context.get()
    if expected is not None and expected != branch.branch_id:
        raise ExecutionContractError("branch_mismatch")
    if trace.branch_id != branch.branch_id:
        raise ExecutionContractError("branch_mismatch")
    allowed = set(branch.required_inputs) | set(branch.optional_inputs)
    if name not in allowed:
        raise ExecutionContractError("forbidden_input")
    return replace(trace, actual_inputs=(*trace.actual_inputs, name))


def execute_bound(
    executor: MetricExecutor,
    definition: EffectiveMetricDefinition,
    plan: ResolvedMetricPlan,
    *,
    calculation_origin: str = "calculated",
) -> CalculationOutcome:
    """Проверка до вызова. Статус кроме resolved — отказ здесь, не внутри исполнителя.

    Слоты собираются один раз и передаются исполнителю.
    """

    if plan.metric_id != definition.metric_id:
        raise ExecutionContractError("metric_mismatch")
    if (
        plan.variant != definition.variant
        or plan.variant_source != definition.variant_source
    ):
        raise ExecutionContractError("variant_mismatch")
    if plan.definition_hash != definition.definition_hash:
        raise ExecutionContractError("definition_mismatch")
    # Смена expected_sign меняет SMV понятия, не хеш формулы.
    # https://www.w3.org/TR/skos-reference/#concepts
    if (plan.semantic_model_version or "") != (definition.semantic_model_version or ""):
        raise ExecutionContractError("semantic_mismatch")
    if plan.status != "resolved":
        raise ExecutionContractError("plan_not_resolved")
    # Слоты — уже решённый план, в том числе пустой кортеж. Исполнитель их не выбирает заново.
    # https://www.w3.org/TR/prov-dm/#term-Plan
    slots = slots_for(definition, plan)
    if definition.executor_key in {"coverage", "composed"}:
        from finance_analysis.domain.calculation.coverage.engine.metrics import (
            guard_declared as _guard_declared,
        )
        from finance_analysis.domain.calculation.plan.metric_contract import (
            UndeclaredInput,
        )

        # UndeclaredInput — это KeyError. Отказ деятельности должен остаться исходом.
        # https://www.w3.org/TR/prov-dm/#term-Activity
        try:
            _guard_declared(definition, plan, slots)
        except UndeclaredInput:
            raise ExecutionContractError("undeclared_input") from None
    context = MetricExecutionContext(
        definition=definition,
        plan=plan,
        slots=slots,
        calculation_origin=calculation_origin,
    )
    return executor.execute(context)


def _expression_map(
    record: CatalogMetricRecord,
    catalog: Mapping[str, CatalogMetricRecord] | None,
) -> dict[str, MetricExpression]:
    found = {_record_key(item): item.expression for item in (catalog or {}).values()}
    found[_record_key(record)] = record.expression
    return found


def _record_map(
    record: CatalogMetricRecord,
    catalog: Mapping[str, CatalogMetricRecord] | None,
) -> dict[str, CatalogMetricRecord]:
    found = {_record_key(item): item for item in (catalog or {}).values()}
    found[_record_key(record)] = record
    return found


def _record_key(record: CatalogMetricRecord) -> str:
    if record.variant:
        return f"{record.metric_id}.{record.variant}"
    return record.metric_id


def _from_expression(
    expression: MetricExpression, window: str | None
) -> NormalizedExpression:
    return NormalizedExpression(
        numerator_plus=expression.numerator_plus,
        numerator_minus=expression.numerator_minus,
        denominator_plus=expression.denominator_plus,
        denominator_minus=expression.denominator_minus,
        one_of=expression.one_of_order or tuple(sorted(expression.one_of)),
        window=window if isinstance(window, str) and window in _WINDOWS else None,
        base=expression.base,
        rate=expression.rate,
        rates=expression.rates,
        aggregate=expression.aggregate,
        terminal=expression.terminal,
        compare_with=expression.compare_with,
        add_back=expression.add_back,
    )


from_expression = _from_expression


def _overlay(
    expression: NormalizedExpression, composed: Composed
) -> NormalizedExpression:
    return replace(
        expression,
        numerator_plus=composed.numerator.plus,
        numerator_minus=composed.numerator.minus,
        denominator_plus=composed.denominator.plus,
        denominator_minus=composed.denominator.minus,
        one_of=(),
        window=composed.window,
    )


def _profile_ref(
    profile_ref: str | None, basis_ref: str | None = None
) -> Mapping[str, str | None]:
    """Версия профиля, если она есть. Пустая строка не становится именем ``profile``."""

    version = profile_ref if isinstance(profile_ref, str) and profile_ref else None
    basis = basis_ref if isinstance(basis_ref, str) and basis_ref else None
    profile_id = version.split("@", 1)[0] if version and "@" in version else version
    return MappingProxyType(
        {"profile_id": profile_id, "profile_version": version, "basis_ref": basis}
    )


def _default_composed(covenant: Mapping[str, object]) -> Composed:
    default = covenant.get("default")
    if not isinstance(default, Composed):
        raise ExecutionContractError("covenant_default")
    return default


def _frozen(value: object) -> frozenset[str]:
    if isinstance(value, frozenset):
        return value
    return frozenset()


def _definition_body(
    *,
    metric_id: str,
    formula_id: str,
    definition_version: str | None,
    variant: str | None,
    variant_source: str,
    definition_source: str,
    definition_ref: dict | None,
    expression: NormalizedExpression,
    applicability: str,
    executor_key: str,
    executor_id: str,
    executor_version: str,
) -> dict:
    add_back = list(expression.add_back) if expression.add_back else []
    return {
        "applicability": applicability,
        "definition_ref": definition_ref,
        "definition_source": definition_source,
        "definition_version": definition_version or "",
        "executor_id": executor_id,
        "executor_key": executor_key,
        "executor_version": executor_version,
        "expression": {
            "add_back": add_back,
            "aggregate": expression.aggregate or "",
            "base": expression.base or "",
            "compare_with": expression.compare_with or "",
            "denominator_minus": list(expression.denominator_minus),
            "denominator_plus": list(expression.denominator_plus),
            "numerator_minus": list(expression.numerator_minus),
            "numerator_plus": list(expression.numerator_plus),
            "one_of": list(expression.one_of),
            "rate": expression.rate or "",
            "rates": list(expression.rates),
            "terminal": expression.terminal or "",
            "window": expression.window or "",
        },
        "formula_id": formula_id,
        "metric_id": metric_id,
        "variant": variant or "",
        "variant_source": variant_source,
    }


contract_from_expression = _from_expression
