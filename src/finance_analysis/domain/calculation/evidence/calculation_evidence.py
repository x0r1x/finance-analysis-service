"""Улика одного прохода коэффициента. Это не публичный след и не поле находки.

``evidence is None`` значит, что вызов вне объёма следа. Число сюда не считается
второй раз.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any

from finance_analysis.domain.book import canonical_json


@dataclass(frozen=True)
class TransformationStep:
    step_id: int
    operation: str
    input_refs: tuple[str, ...]
    output_value: Decimal | None
    parameters: Mapping[str, Any]


@dataclass(frozen=True)
class PeriodResult:
    axis_id: str | None
    period_id: str | None
    status: str
    reason: str | None
    value: Decimal | None
    numerator: Decimal | None
    denominator: Decimal | None
    steps: tuple[TransformationStep, ...]
    window_periods: tuple[str, ...] = ()
    window_missing: tuple[str, ...] = ()
    missing_concepts: tuple[tuple[str, tuple[str, ...]], ...] = ()
    node_id: str | None = None


@dataclass(frozen=True)
class FactObservation:
    """Факт, прочитанный при сборке ряда. В операнд периода он ещё не входил."""

    concept: str
    cell_id: str | None
    axis_id: str
    period_id: str
    timeline_id: str | None
    period_index: int | None
    field: str
    sheet: bool
    raw_value: Decimal
    effective_value: Decimal
    scale_factor: Decimal | None
    scale_policy: str
    scale_applied: bool
    normalization_source: str
    considered: str | None = None
    binding_key: str | None = None


@dataclass(frozen=True)
class BasisSide:
    """Сторона проверки способа показа. Источник — header, formula или label."""

    concept: str
    period_basis: str
    source: str


@dataclass(frozen=True)
class FactUse:
    """Факт, который вошёл в операнд конкретного периода. Решение о масштабе лежит здесь, не в пустом шаге."""

    concept: str
    cell_id: str | None
    axis_id: str
    period_id: str
    timeline_id: str | None
    period_index: int | None
    field: str
    sheet: bool
    raw_value: Decimal
    effective_value: Decimal
    scale_factor: Decimal | None
    scale_policy: str
    scale_applied: bool
    normalization_source: str
    result_axis_id: str | None
    result_period_id: str | None
    operand: str
    binding_key: str | None = None


@dataclass(frozen=True)
class CalculationEvidence:
    metric: str
    execution_status: str
    implementation: str
    plan_content_sha256: str | None
    sign_convention: str
    marker_class: str | None
    explicit_phases: bool
    sheet: bool
    fact_observations: tuple[FactObservation, ...]
    fact_uses: tuple[FactUse, ...]
    period_results: tuple[PeriodResult, ...]
    basis_sides: tuple[BasisSide, ...] = ()
    sums_additions: int = 0
    evidence_status: str = "evidence_available"
    published_read: str | None = None
    definition_version: str | None = None
    executor_id: str | None = None
    executor_version: str | None = None
    definition_source: str | None = None
    definition_ref: Mapping[str, Any] | None = None
    definition_hash: str | None = None
    branch_id: str | None = None
    actual_inputs: tuple[str, ...] = ()
    actual_fact_uses: tuple[str, ...] = ()
    actual_periods: tuple[str, ...] = ()
    actual_period_slots: tuple[tuple[str, str], ...] = ()
    profile_values: tuple[tuple[str, Any], ...] = ()
    parent_evidence_ids: tuple[str, ...] = ()
    parent_period_ids: tuple[str, ...] = ()
    calculation_origin: str | None = None
    evidence_id: str | None = None
    # Версия семантической модели, на которой посчитан проход. Входит в evidence_id.
    semantic_model_version: str | None = None


def seal(evidence: CalculationEvidence) -> CalculationEvidence:
    """Идентификатор канонического тела улики. Поля, дописанные после freeze, входят в хеш.

    evidence_id identifies the canonical calculation evidence content.
    Identical evidence bodies share the same identifier. It is not a unique
    execution-attempt identifier. Смена кода расчёта это тело не двигает.
    Идентичность плана остаётся plan_content_sha256.

    https://csrc.nist.gov/publications/detail/fips/180/4/final
    """

    return replace(evidence, evidence_id=_identity(evidence))


def _identity(evidence: CalculationEvidence) -> str:
    """SHA-256 канонического тела. Версия исполнителя сюда не входит."""

    body = {
        "actual_fact_uses": list(evidence.actual_fact_uses),
        "actual_inputs": list(evidence.actual_inputs),
        "actual_period_slots": [list(pair) for pair in evidence.actual_period_slots],
        "actual_periods": list(evidence.actual_periods),
        "basis_sides": [_basis(item) for item in evidence.basis_sides],
        "branch_id": evidence.branch_id or "",
        "definition_hash": evidence.definition_hash or "",
        "execution": evidence.execution_status,
        "fact_observations": [_observed(item) for item in evidence.fact_observations],
        "fact_uses": [_used_fact(item) for item in evidence.fact_uses],
        "implementation": evidence.implementation,
        "marker_class": evidence.marker_class or "",
        "metric": evidence.metric,
        "parent_evidence_ids": list(evidence.parent_evidence_ids),
        "parent_period_ids": list(evidence.parent_period_ids),
        "period_results": [_period_body(item) for item in evidence.period_results],
        "plan_hash": evidence.plan_content_sha256 or "",
        "profile_values": [
            [name, _plain(value)] for name, value in evidence.profile_values
        ],
        "semantic_model_version": evidence.semantic_model_version or "",
        "sign_convention": evidence.sign_convention,
    }
    return hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()


def _basis(item: BasisSide) -> dict[str, str]:
    return {
        "concept": item.concept,
        "period_basis": item.period_basis,
        "source": item.source,
    }


def _reading(item: FactUse | FactObservation) -> dict[str, Any]:
    """Сырое число и путь нормализации. Эффективное число одно, история чтения другая."""

    return {
        "axis_id": item.axis_id,
        "binding_key": item.binding_key or "",
        "cell_id": item.cell_id or "",
        "concept": item.concept,
        "effective_value": format(item.effective_value, "f"),
        "field": item.field,
        "normalization_source": item.normalization_source,
        "period_id": item.period_id,
        "period_index": "" if item.period_index is None else str(item.period_index),
        "raw_value": format(item.raw_value, "f"),
        "scale_applied": item.scale_applied,
        "scale_factor": ""
        if item.scale_factor is None
        else format(item.scale_factor, "f"),
        "scale_policy": item.scale_policy,
        "sheet": item.sheet,
        "timeline_id": item.timeline_id or "",
    }


def _used_fact(item: FactUse) -> dict[str, Any]:
    body = _reading(item)
    body["operand"] = item.operand
    body["result_axis_id"] = item.result_axis_id or ""
    body["result_period_id"] = item.result_period_id or ""
    return body


def _observed(item: FactObservation) -> dict[str, Any]:
    body = _reading(item)
    body["considered"] = item.considered or ""
    return body


def _period_body(item: PeriodResult) -> dict[str, Any]:
    return {
        "axis_id": item.axis_id or "",
        "denominator": _plain(item.denominator),
        "missing_concepts": [
            [label, list(subjects)] for label, subjects in item.missing_concepts
        ],
        "node_id": item.node_id or "",
        "numerator": _plain(item.numerator),
        "period_id": item.period_id or "",
        "reason": item.reason or "",
        "status": item.status,
        "steps": [
            {
                "input_refs": list(step.input_refs),
                "operation": step.operation,
                "output_value": _plain(step.output_value),
                "parameters": _plain(step.parameters),
            }
            for step in item.steps
        ],
        "value": _plain(item.value),
        "window_missing": list(item.window_missing),
        "window_periods": list(item.window_periods),
    }


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value, "f")
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, tuple | list):
        return [_plain(item) for item in value]
    return str(value)


def definition_fields(definition) -> dict[str, Any]:
    """Поля определения. Пустая версия остаётся пустой и не берётся у исполнителя."""

    if definition is None:
        return {}
    return {
        "definition_version": definition.definition_version,
        "definition_source": definition.definition_source,
        "definition_ref": definition.definition_ref,
        "definition_hash": definition.definition_hash,
        "executor_id": definition.executor_id,
        "executor_version": definition.executor_version,
    }


def trace_fields(trace) -> dict[str, Any]:
    """След выбранной ветви. Нет следа — поля не выдумываются."""

    if trace is None:
        return {}
    return {
        "branch_id": trace.branch_id,
        "actual_inputs": trace.actual_inputs,
        "actual_fact_uses": trace.actual_fact_uses,
        "actual_periods": trace.actual_periods,
        "actual_period_slots": trace.actual_period_slots,
        "profile_values": trace.profile_values,
    }


@dataclass(frozen=True)
class CalculationOutcome:
    result: dict
    evidence: CalculationEvidence | None
    trace: object | None = None
    # Хеш плана и параметров, которые прогон применил. Не номер попытки.
    execution_identity: str | None = None


# Книга, которую калькулятор отдал диспетчеру. Это не второй формат улики.
_staged: ContextVar[CalculationEvidence | None] = ContextVar(
    "staged_calculation_evidence", default=None
)


def stage_evidence(evidence: CalculationEvidence | None) -> None:
    """Кладёт улику для текущего прогона. Пустая запись стирает предыдущую."""

    _staged.set(evidence)


def take_staged_evidence() -> CalculationEvidence | None:
    """Забирает улику прогона. Повторный вызов её уже не видит."""

    found = _staged.get()
    _staged.set(None)
    return found


@dataclass
class EvidenceBook:
    """Черновик одного прохода. В результат коэффициента не кладётся."""

    metric: str
    sign_convention: str
    marker_class: str | None
    explicit_phases: bool
    plan_content_sha256: str | None
    semantic_model_version: str | None = None
    sheet: bool = False
    observations: list[FactObservation] = field(default_factory=list)
    fact_uses: list[FactUse] = field(default_factory=list)
    notes: list[dict] = field(default_factory=list)
    origins: dict = field(default_factory=dict)
    periods: list[PeriodResult] = field(default_factory=list)
    fallback: dict = field(default_factory=dict)
    basis_sides: list[BasisSide] = field(default_factory=list)
    sums_additions: int = 0
    bound_definition: Any = None
    opened_inputs: list[str] | None = None

    def __post_init__(self) -> None:
        self.observations = [] if self.observations is None else self.observations
        self.fact_uses = [] if self.fact_uses is None else self.fact_uses
        self.notes = [] if self.notes is None else self.notes
        self.origins = {} if self.origins is None else self.origins
        self.periods = [] if self.periods is None else self.periods
        self.fallback = {} if self.fallback is None else self.fallback
        self.basis_sides = [] if self.basis_sides is None else self.basis_sides

    def freeze(
        self,
        execution: str,
        implementation: str,
        *,
        definition_version: str | None = None,
        executor_id: str | None = None,
        executor_version: str | None = None,
        definition_source: str | None = None,
        definition_ref: Mapping[str, Any] | None = None,
        definition_hash: str | None = None,
        branch_id: str | None = None,
        actual_inputs: tuple[str, ...] = (),
        actual_fact_uses: tuple[str, ...] = (),
        actual_periods: tuple[str, ...] = (),
        actual_period_slots: tuple[tuple[str, str], ...] = (),
        profile_values: tuple[tuple[str, Any], ...] = (),
        parent_evidence_ids: tuple[str, ...] = (),
        parent_period_ids: tuple[str, ...] = (),
        calculation_origin: str | None = None,
        evidence_status: str = "evidence_available",
    ) -> CalculationEvidence:
        uses = tuple(self.fact_uses or ())
        return seal(
            CalculationEvidence(
                metric=self.metric,
                execution_status=execution,
                implementation=implementation,
                plan_content_sha256=self.plan_content_sha256,
                sign_convention=self.sign_convention,
                semantic_model_version=self.semantic_model_version,
                marker_class=self.marker_class,
                explicit_phases=self.explicit_phases,
                sheet=self.sheet,
                fact_observations=tuple(self.observations or ()),
                fact_uses=uses,
                period_results=tuple(self.periods or ()),
                basis_sides=tuple(self.basis_sides or ()),
                sums_additions=self.sums_additions,
                evidence_status=evidence_status,
                definition_version=definition_version,
                executor_id=executor_id,
                executor_version=executor_version,
                definition_source=definition_source,
                definition_ref=definition_ref,
                definition_hash=definition_hash,
                branch_id=branch_id,
                actual_inputs=tuple(actual_inputs),
                actual_fact_uses=tuple(actual_fact_uses),
                actual_periods=tuple(actual_periods),
                actual_period_slots=tuple(actual_period_slots),
                profile_values=tuple(profile_values),
                parent_evidence_ids=tuple(parent_evidence_ids),
                parent_period_ids=tuple(parent_period_ids),
                calculation_origin=calculation_origin,
                evidence_id=None,
            )
        )
