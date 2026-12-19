"""Контракты `self` для mixin-ов Analyses. В рантайм не входят."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from finance_analysis.application.book_reader import BookRead
from finance_analysis.application.ports import OperationPort
from finance_analysis.domain.book import Actor


class AnalysesHost(Protocol):
    """Поля, которые Analyses собирает в __init__ и в свойстве store."""

    books: BookRead
    host: Any
    ops: OperationPort
    rules: Any

    @property
    def store(self) -> Any: ...


class ExecutionContract(AnalysesHost, Protocol):
    """Что ExecutionMixin читает у собранного Analyses."""

    async def _absent(self, job_id: str, target: Any) -> frozenset[str]: ...

    async def _actuals_end(self, job_id: str, target: Any) -> str | None: ...

    async def _bound_keys(
        self,
        job_id: str,
        target: Any,
        derive: str | None,
        concepts: set[str],
    ) -> set[str]: ...

    async def _last_findings_report(self, job_id: str, target: Any) -> dict: ...

    async def _profile(self, head: Any) -> dict: ...

    async def _publish_ready(
        self, op_id: str | None, job_id: str, analysis_id: str, actor: Actor
    ) -> dict | None: ...

    async def _publish_ruled(
        self,
        analysis_id: str,
        ruled: Any,
        *,
        actor: Actor | None,
        state_seq: int | None,
        bindings: Any,
    ) -> list: ...

    async def _publish_traces(
        self,
        analysis_id: str,
        evidences: list,
        metrics: list | None = None,
        *,
        execution_source: str = "ratios",
        actor: Actor | None = None,
        state_seq: int | None = None,
        bindings: Any = None,
        branch_traces: Any = None,
    ) -> list: ...

    async def _save(
        self,
        job_id: Any,
        target: Any,
        analysis_id: Any,
        rules: Any,
        findings: Any,
        envelope: Any,
        actor: Any,
        started: Any,
        op_id: str | None = None,
    ) -> bool: ...

    async def _save_tables(
        self,
        job_id: Any,
        target: Any,
        analysis_id: Any,
        kind: Any,
        tables: Any,
        envelope: Any,
        actor: Any,
        started: Any,
        op_id: str | None = None,
        body: dict | None = None,
    ) -> bool: ...

    async def _seal_before_publish(self, op_id: str | None) -> bool: ...

    async def _trace(
        self,
        job_id: Any,
        target: Any,
        data: Any,
        locations: Any,
        *,
        direction: str,
        depth: int,
    ) -> dict: ...

    async def result(self, job_id: str, analysis_id: str) -> dict: ...

    async def target(
        self,
        job_id: str,
        actor: Actor,
        build_key: str | None,
        *,
        wait_sec: float,
        require_published: bool = False,
        min_state_seq: int | None = None,
    ) -> Any: ...


class PublicationContract(AnalysesHost, Protocol):
    """Что PublicationMixin читает у собранного Analyses."""

    async def _cancelled(self, op_id: str) -> bool: ...

    async def _publish_traces(
        self,
        analysis_id: str,
        evidences: list,
        metrics: list | None = None,
        *,
        execution_source: str = "ratios",
        actor: Actor | None = None,
        state_seq: int | None = None,
        bindings: Any = None,
        branch_traces: Any = None,
    ) -> list: ...

    def _recorded_findings(self, body: dict) -> tuple[bool, dict]: ...


class FindingsContract(AnalysesHost, Protocol):
    """Что FindingsMixin читает у собранного Analyses."""

    async def _bound_keys(
        self,
        job_id: str,
        target: Any,
        derive: str | None,
        concepts: set[str],
    ) -> set[str]: ...

    async def _marker(self, job_id: str, report: dict) -> dict: ...

    async def _reports(self, job_id: str) -> list[dict]: ...

    async def _trace(
        self,
        job_id: Any,
        target: Any,
        data: Any,
        locations: Any,
        *,
        direction: str,
        depth: int,
    ) -> dict: ...

    async def input(self, job_id: str, target: Any, needed: frozenset[str]) -> Any: ...

    async def target(
        self,
        job_id: str,
        actor: Actor,
        build_key: str | None,
        *,
        wait_sec: float,
        require_published: bool = False,
        min_state_seq: int | None = None,
    ) -> Any: ...


class HistoryContract(AnalysesHost, Protocol):
    """Что HistoryMixin читает у собранного Analyses."""

    async def _claim_publish(self, op_id: str | None) -> bool: ...

    async def _commit_one_set(
        self,
        job_id: str,
        build: str,
        analysis_id: str,
        tables: dict,
        marker: dict,
        actor: Actor,
        started: datetime,
        finished: datetime,
        op_id: str | None,
        *,
        finding_count: int,
        rules: list,
    ) -> None: ...

    async def _marker(self, job_id: str, report: dict) -> dict: ...


class TracesContract(AnalysesHost, Protocol):
    """TracesMixin читает у Analyses только поля хоста."""


class TargetContract(AnalysesHost, Protocol):
    """TargetMixin читает у Analyses только поля хоста."""


class AnalysesSelf(
    ExecutionContract,
    PublicationContract,
    FindingsContract,
    HistoryContract,
    TracesContract,
    TargetContract,
    Protocol,
):
    """Собранный Analyses: mixin-ы после разреза читают методы соседних mixin-ов."""

    async def compute_metrics(
        self, job_id: str, target: Any, metrics: list[str]
    ) -> dict: ...

    async def _metric_findings(self, *args: Any, **kwargs: Any) -> Any: ...

    async def _annotate(self, envelope: dict) -> None: ...

    async def _impact_of(
        self,
        job_id: str,
        target: Any,
        spec: dict,
        body: dict,
        findings: list[dict] | None = None,
    ) -> tuple[dict, list[dict]]: ...

    def _formula_origin(self, data: Any, findings: Any) -> dict: ...

    def _trace_plans(self, data: Any, metrics: list[str]) -> None: ...
