"""Явный реестр шагов очереди. Диспетчер Taskiq не ищет метод по строке."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Mapping
from types import MappingProxyType
from typing import Any, Protocol


class StageRegistryError(Exception):
    """Реестр шагов неполон. Это ошибка сборки, не ответ HTTP."""


type StageHandler = Callable[..., Awaitable[dict[str, Any]]]


class StageHost(Protocol):
    async def perform_glossary_transition(
        self, *args: Any, **kwargs: Any
    ) -> dict[str, Any]: ...

    async def perform_proposal_decision(
        self, *args: Any, **kwargs: Any
    ) -> dict[str, Any]: ...

    async def perform_glossary_remap(
        self, *args: Any, **kwargs: Any
    ) -> dict[str, Any]: ...

    async def perform_mapping_infer(
        self, *args: Any, **kwargs: Any
    ) -> dict[str, Any]: ...

    async def perform_analysis_full(
        self, *args: Any, **kwargs: Any
    ) -> dict[str, Any]: ...

    async def perform_analysis_audit(
        self, *args: Any, **kwargs: Any
    ) -> dict[str, Any]: ...

    async def perform_analysis_ratios(
        self, *args: Any, **kwargs: Any
    ) -> dict[str, Any]: ...

    async def perform_analysis_impact(
        self, *args: Any, **kwargs: Any
    ) -> dict[str, Any]: ...


STAGE_CALLS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "glossary.transition": (
            "version",
            "status",
            "if_match",
            "force",
            "reason",
            "op_id",
        ),
        "glossary.decide": ("decisions", "op_id"),
        "glossary.remap": ("cursor", "op_id"),
        "mapping.infer": ("job_id", "op_id"),
        "analysis.full": (
            "job_id",
            "analysis_id",
            "metrics",
            "body",
            "build_key",
            "state_seq",
            "derive_key",
            "analysis_semantic_model",
            "op_id",
        ),
        "analysis.audit": (
            "job_id",
            "analysis_id",
            "body",
            "build_key",
            "state_seq",
            "derive_key",
            "analysis_semantic_model",
            "op_id",
        ),
        "analysis.ratios": (
            "job_id",
            "analysis_id",
            "body",
            "metrics",
            "build_key",
            "state_seq",
            "derive_key",
            "analysis_semantic_model",
            "op_id",
        ),
        "analysis.impact": (
            "job_id",
            "analysis_id",
            "body",
            "build_key",
            "state_seq",
            "derive_key",
            "analysis_semantic_model",
            "op_id",
        ),
    }
)


def bind_stages(service: StageHost) -> Mapping[str, StageHandler]:
    try:
        bound = {
            "glossary.transition": service.perform_glossary_transition,
            "glossary.decide": service.perform_proposal_decision,
            "glossary.remap": service.perform_glossary_remap,
            "mapping.infer": service.perform_mapping_infer,
            "analysis.full": service.perform_analysis_full,
            "analysis.audit": service.perform_analysis_audit,
            "analysis.ratios": service.perform_analysis_ratios,
            "analysis.impact": service.perform_analysis_impact,
        }
    except AttributeError as exc:
        raise StageRegistryError("в реестре нет метода шага") from exc
    if set(bound) != set(STAGE_CALLS):
        raise StageRegistryError("состав шагов не совпадает с STAGE_CALLS")
    for name, handler in bound.items():
        if not callable(handler) or not inspect.iscoroutinefunction(handler):
            raise StageRegistryError(f"шаг {name} не корутина")
        try:
            inspect.signature(handler).bind(**{arg: None for arg in STAGE_CALLS[name]})
        except TypeError as exc:
            raise StageRegistryError(
                f"шаг {name} не принимает аргументы очереди"
            ) from exc
    return MappingProxyType(bound)
