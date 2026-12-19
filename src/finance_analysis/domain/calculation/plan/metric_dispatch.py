"""Один диспетчер расчёта. Пять маршрутов — тонкие исполнители реестра.

Исполнитель — протокол с одним методом, PEP 544: https://peps.python.org/pep-0544/
Вызов ``execute`` — одна деятельность, не запасной путь:
https://www.w3.org/TR/prov-dm/#term-Activity
Идентичность алгоритма — запись реестра, а не вторая копия на определении:
https://openlineage.io/docs/spec/object-model/
Нет записи в реестре — отказ. Прежняя функция и ветка ``select_ratio`` не вызываются.
"""

from __future__ import annotations

import ast
import inspect
import textwrap
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from finance_analysis.domain.calculation.coverage.engine.cover_metrics import (
    LOAN_LIFE,
    REDUCED,
)
from finance_analysis.domain.calculation.coverage.engine.housing_cover import (
    use_housing_cover,
)
from finance_analysis.domain.calculation.evidence.calculation_evidence import (
    CalculationOutcome,
)
from finance_analysis.domain.calculation.plan.execution_contract import (
    ExecutionContractError,
    MetricExecutionContext,
    execute_bound,
)

_CONFLICT = object()
# ADSCR, dscr_min и dscr_avg читают план DSCR. Их определение — своё.
_DERIVED_ON_DSCR = frozenset({"adscr", "dscr_min", "dscr_avg"})
# (executor_key, executor_id, executor_version) — алгоритм, который маршрут реально вызывает.
_SELECT_RATIO = (
    ("coverage", "calculate_coverage", "calculate_coverage@1"),
    ("composed", "composed_ratio", "composed_ratio@1"),
)


@dataclass(frozen=True)
class CalculationRequest:
    """Финансовые параметры вызова. Определение и план — на контексте исполнения."""

    metric: str
    variant: str | None = None
    metric_variant: str | None = None
    dscr_variant: str | None = None
    common: dict | None = None
    basis: str = "period_end"
    direction: str = "lookback"
    profile: dict | None = None
    profile_ref: str | None = None
    composed: dict | None = None
    concepts: frozenset[str] = frozenset()
    money: frozenset[str] = frozenset()
    aggregations: Mapping[str, str] | None = None
    interest_order: dict | None = None
    row_fallbacks: dict | None = None
    links: list | None = None
    statement_sheets: frozenset[str] | None = None
    collect: list | None = None
    definition: Any = None
    outflows: frozenset[str] | None = None


def route_for(metric: str, *, metric_variant, dscr_variant, profile) -> str:
    """Тот же порядок, что был у ``compute_metrics``. ``None`` от покрытия сюда не входит."""

    if use_housing_cover(metric, metric_variant, dscr_variant, profile):
        return "dispatch_cover"
    if metric in LOAN_LIFE:
        return "loan_life"
    if metric in REDUCED:
        return "reduced"
    if metric == "adscr":
        return "adscr"
    return "select_ratio"


def route_names() -> frozenset[str]:
    """Единственный список маршрутов: ключи реестра."""

    return frozenset(CALCULATION_EXECUTORS)


def _returns_of_route_for() -> frozenset[str]:
    tree = ast.parse(textwrap.dedent(inspect.getsource(route_for)))
    found = {
        node.value.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Return)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    }
    return frozenset(found)


def run_calculation(
    route: str,
    request: CalculationRequest,
    context: MetricExecutionContext,
    *,
    executors: Mapping[str, Any] | None = None,
) -> CalculationOutcome:
    """Одно определение до проверки. Исполнитель получает тот же объект."""

    definition = _resolve_definition(request, context)
    if definition is _CONFLICT:
        return CalculationOutcome(_refusal(request.metric, "definition_mismatch"), None)
    # План сверяется с определением, исполнитель — со своим ключом. Метрика запроса отдельно.
    # Деятельность — запрошенная метрика: https://www.w3.org/TR/prov-dm/#term-Activity
    if definition is not None and definition.metric_id != request.metric:
        return CalculationOutcome(_refusal(request.metric, "metric_mismatch"), None)
    context = replace(context, definition=definition)
    table = CALCULATION_EXECUTORS if executors is None else executors
    factory = table.get(route)
    if factory is None:
        return CalculationOutcome(_refusal(request.metric, "missing_executor"), None)
    executor = factory(request)
    rejected = _rejection(executor, context.definition)
    if rejected is not None:
        return CalculationOutcome(_refusal(request.metric, rejected), None)
    plan = context.plan
    definition = context.definition
    if _uses_todays_calculator(request, plan, definition):
        return executor.execute(context)
    if plan is None or definition is None or not _plan_matches(plan, definition):
        return CalculationOutcome(
            _refusal(request.metric, _integrity_reason(plan, definition)), None
        )
    try:
        return execute_bound(
            executor,
            definition,
            plan,
            calculation_origin=context.calculation_origin,
        )
    except ExecutionContractError as exc:
        # Слот уже отвергнут. Второй slots_for в калькуляторе его не перерешивает.
        # https://www.w3.org/TR/prov-dm/#term-Plan
        return CalculationOutcome(_refusal(request.metric, exc.reason), None)


class DispatchCoverExecutor:
    compatible = frozenset({"dispatch_cover"})

    def __init__(self, request: CalculationRequest) -> None:
        self.request = request

    def execute(self, context: MetricExecutionContext) -> CalculationOutcome:
        result = _guarded_call(
            self.request, context, lambda: _call_dispatch_cover(self.request, context)
        )
        if result is None:
            return CalculationOutcome(
                _refusal(self.request.metric, "missing_executor"), None
            )
        return _outcome(result)


class LoanLifeExecutor:
    compatible = frozenset({"loan_life"})

    def __init__(self, request: CalculationRequest) -> None:
        self.request = request

    def execute(self, context: MetricExecutionContext) -> CalculationOutcome:
        configuration = configuration_for(self.request)
        context = replace(context, configuration=configuration)
        result = _guarded_call(
            self.request, context, lambda: _call_loan_life(self.request, context)
        )
        identity = None
        digest = getattr(context.plan, "content_sha256", None)
        if digest and context.configuration is not None:
            from finance_analysis.domain.calculation.plan.resolved_plan import (
                run_identity,
            )

            identity = run_identity(digest, context.configuration)
        return _outcome(result, identity)


class ReducedExecutor:
    compatible = frozenset({"reduced"})

    def __init__(self, request: CalculationRequest) -> None:
        self.request = request

    def execute(self, context: MetricExecutionContext) -> CalculationOutcome:
        return _outcome(
            _guarded_call(
                self.request, context, lambda: _call_reduced(self.request, context)
            )
        )


class AdscrExecutor:
    compatible = frozenset({"adscr"})

    def __init__(self, request: CalculationRequest) -> None:
        self.request = request

    def execute(self, context: MetricExecutionContext) -> CalculationOutcome:
        return _outcome(
            _guarded_call(
                self.request, context, lambda: _call_adscr(self.request, context)
            )
        )


class SelectRatioExecutor:
    identities = _SELECT_RATIO
    compatible = frozenset(item[0] for item in identities)

    def __init__(self, request: CalculationRequest) -> None:
        self.request = request

    def execute(self, context: MetricExecutionContext) -> CalculationOutcome:
        from finance_analysis.domain.calculation.plan.execution_branches import (
            clear_trace,
            take_trace,
        )

        clear_trace()
        return CalculationOutcome(
            _call_select_ratio(self.request, context), None, take_trace()
        )


CALCULATION_EXECUTORS: dict[str, type] = {
    "dispatch_cover": DispatchCoverExecutor,
    "loan_life": LoanLifeExecutor,
    "reduced": ReducedExecutor,
    "adscr": AdscrExecutor,
    "select_ratio": SelectRatioExecutor,
}


def _require_one_registry() -> None:
    returned = _returns_of_route_for()
    registered = frozenset(CALCULATION_EXECUTORS)
    if returned != registered:
        raise RuntimeError(f"маршруты разошлись: {sorted(returned ^ registered)}")


_require_one_registry()


def _resolve_definition(request: CalculationRequest, context: MetricExecutionContext):
    """Один definition_hash. Два разных содержания — отказ, а не выбор одного из них.

    Хеш — sha256 канонического тела, FIPS 180-4:
    https://csrc.nist.gov/publications/detail/fips/180/4/final
    """

    supplied = request.definition
    bound = context.definition
    if (
        supplied is not None
        and bound is not None
        and supplied.definition_hash != bound.definition_hash
    ):
        return _CONFLICT
    if bound is not None:
        return bound
    return supplied


def _uses_todays_calculator(request: CalculationRequest, plan, definition) -> bool:
    """Плана нет, он не решён, определения нет, либо производная метрика читает план DSCR.

    У ADSCR, dscr_min и dscr_avg определение своё, а план — ``dscr``. Метрики
    различаются, поэтому связанный путь здесь был бы ``metric_mismatch``.
    Определение DSCR на их место не ставится.
    Чужой план не становится использованием этого определения:
    https://www.w3.org/TR/prov-dm/#term-Usage
    """

    if (
        plan is None
        or getattr(plan, "status", None) != "resolved"
        or definition is None
    ):
        return True
    return (
        request.metric in _DERIVED_ON_DSCR
        and definition.metric_id == request.metric
        and getattr(plan, "metric_id", None) == "dscr"
    )


def _plan_matches(plan, definition) -> bool:
    return (
        plan.metric_id == definition.metric_id
        and plan.variant == definition.variant
        and plan.variant_source == definition.variant_source
        and plan.definition_hash == definition.definition_hash
    )


def _integrity_reason(plan, definition) -> str:
    if plan.metric_id != definition.metric_id:
        return "metric_mismatch"
    if (
        plan.variant != definition.variant
        or plan.variant_source != definition.variant_source
    ):
        return "variant_mismatch"
    return "definition_mismatch"


def _rejection(executor: Any, definition: Any) -> str | None:
    if definition is None:
        return None
    rows = tuple(getattr(executor, "identities", ()))
    if rows:
        for key, executor_id, executor_version in rows:
            if (
                key == definition.executor_key
                and executor_id == definition.executor_id
                and executor_version == definition.executor_version
            ):
                return None
        return "incompatible_executor"
    if definition.executor_key not in executor.compatible:
        return "incompatible_executor"
    return None


def _guarded_call(request: CalculationRequest, context: MetricExecutionContext, call):
    from finance_analysis.domain.calculation.evidence.calculation_evidence import (
        stage_evidence,
    )
    from finance_analysis.domain.calculation.plan.execution_branches import (
        branch_for,
        guarded,
    )

    stage_evidence(None)
    variant = request.metric_variant or request.variant
    if request.metric in {"adscr", "dscr_min", "dscr_avg"} and (
        request.metric_variant == "housing" or request.dscr_variant == "housing"
    ):
        variant = "housing"
    return guarded(
        request.metric,
        branch_for(request.metric, variant=variant, profile=request.profile),
        context.definition,
        context.plan,
        call,
    )


def _outcome(result, execution_identity: str | None = None) -> CalculationOutcome:
    from finance_analysis.domain.calculation.evidence.calculation_evidence import (
        take_staged_evidence,
    )
    from finance_analysis.domain.calculation.plan.execution_branches import take_trace

    return CalculationOutcome(
        result, take_staged_evidence(), take_trace(), execution_identity
    )


def _refusal(metric: str, reason: str) -> dict:
    return {
        "metric": metric,
        "rows": [],
        "needs_input": [],
        "missing_inputs": [],
        "warnings": [],
        "status": "not_computed",
        "reason": reason,
        "message": reason,
    }


def _common(request: CalculationRequest) -> dict:
    return request.common if request.common is not None else {}


def _call_dispatch_cover(request: CalculationRequest, context: MetricExecutionContext):
    from finance_analysis.domain.calculation.coverage.engine.housing_cover import (
        dispatch_cover,
    )

    return dispatch_cover(
        request.metric,
        metric_variant=request.metric_variant,
        dscr_variant=request.dscr_variant,
        profile=request.profile,
        basis=request.basis,
        direction=request.direction,
        common=_common(request),
        plan=context.plan,
    )


def _call_loan_life(request: CalculationRequest, context: MetricExecutionContext):
    from finance_analysis.domain.calculation.coverage.engine.cover_metrics import (
        loan_life_ratio,
    )

    configuration = context.configuration or configuration_for(request)
    common = dict(_common(request))
    common["explicit_phases"] = configuration.explicit_phases
    common["sign_convention"] = configuration.sign_convention
    common["marker_class"] = configuration.marker_class
    return loan_life_ratio(
        request.metric,
        basis=configuration.basis,
        plan=context.plan,
        **common,
    )


# Профиль, который ветвь читает, только если явный variant не задан.
# branch_for берёт request.metric_variant или request.variant раньше профиля.
_PROFILE_READ = {"llcr": ("llcr_definition",)}


def configuration_for(request: CalculationRequest):
    """Параметры, которые этот вызов передаёт в расчёт. Не соседний черновик."""

    from finance_analysis.domain.calculation.plan.resolved_plan import (
        ExecutionConfiguration,
    )

    common = request.common or {}
    profile = request.profile or {}
    explicit = request.metric_variant or request.variant
    keys = () if explicit else _PROFILE_READ.get(request.metric, ())
    kept = tuple(
        (key, str(profile[key]))
        for key in keys
        if key in profile and profile[key] is not None
    )
    marker = common.get("marker_class")
    return ExecutionConfiguration(
        basis=request.basis,
        marker_class=None if marker is None else str(marker),
        explicit_phases=bool(common.get("explicit_phases", False)),
        sign_convention=str(common.get("sign_convention") or "outflow_negative"),
        profile=kept,
    )


def _call_reduced(request: CalculationRequest, context: MetricExecutionContext):
    from finance_analysis.domain.calculation.coverage.engine.cover_metrics import (
        dscr_reductions,
    )

    return dscr_reductions(
        request.metric, plan=context.plan, collect=request.collect, **_common(request)
    )


def _call_adscr(request: CalculationRequest, context: MetricExecutionContext):
    from finance_analysis.domain.calculation.coverage.engine.cover_metrics import adscr

    return adscr(
        direction=request.direction,
        plan=context.plan,
        collect=request.collect,
        **_common(request),
    )


def _call_select_ratio(request: CalculationRequest, context: MetricExecutionContext):
    from finance_analysis.domain.calculation.coverage.covenant.selection import (
        select_ratio,
    )

    return select_ratio(
        request.metric,
        request.variant,
        _common(request),
        profile=request.profile,
        profile_ref=request.profile_ref,
        composed=request.composed,
        concepts=request.concepts,
        money=request.money,
        interest_order=request.interest_order,
        row_fallbacks=request.row_fallbacks,
        links=request.links,
        statement_sheets=request.statement_sheets,
        aggregations=request.aggregations,
        plan=context.plan,
        collect=request.collect,
        definition=context.definition,
        outflows=request.outflows,
        slots=context.slots,
    )
