"""Сценарии `…/analyses` и `…/findings`."""

from __future__ import annotations

from finance_analysis.application.analyses.execution import ExecutionMixin
from finance_analysis.application.analyses.execution_audit import AuditMixin
from finance_analysis.application.analyses.execution_full import FullMixin
from finance_analysis.application.analyses.execution_impact import ImpactMixin
from finance_analysis.application.analyses.execution_input import InputMixin
from finance_analysis.application.analyses.execution_metrics import MetricsMixin
from finance_analysis.application.analyses.execution_ratios import RatiosMixin
from finance_analysis.application.analyses.execution_runs import RunsMixin
from finance_analysis.application.analyses.findings import FindingsMixin
from finance_analysis.application.analyses.history import HistoryMixin
from finance_analysis.application.analyses.publication import PublicationMixin
from finance_analysis.application.analyses.target import TargetMixin
from finance_analysis.application.analyses.traces import TracesMixin
from finance_analysis.application.book_reader import BookRead
from finance_analysis.application.ports import OperationPort
from finance_analysis.application.report import render_json, render_markdown
from finance_analysis.application.rule_engine import load_rules
from finance_analysis.domain.kernel import NotAcceptable


class Analyses(
    ExecutionMixin,
    FullMixin,
    RunsMixin,
    RatiosMixin,
    ImpactMixin,
    AuditMixin,
    MetricsMixin,
    InputMixin,
    PublicationMixin,
    FindingsMixin,
    TracesMixin,
    HistoryMixin,
    TargetMixin,
):
    """Сценарии `…/analyses` и `…/findings`. Чтение книги — через `BookReader`."""

    def __init__(self, books: BookRead, host, ops: OperationPort | None = None) -> None:
        self.books = books
        self.host = host
        self.ops = host if ops is None else ops
        self.rules = load_rules()

    @property
    def store(self):
        return self.host.store

    def capabilities(self) -> list[dict]:
        return [rule.describe() for rule in self.rules.values()]

    async def report(
        self, job_id: str, analysis_id: str, fmt: str
    ) -> tuple[bytes, str]:
        result = await self.result(job_id, analysis_id)
        if fmt == "md":
            return render_markdown(result).encode(), "text/markdown; charset=utf-8"
        if fmt == "json":
            return render_json(result), "application/json"
        raise NotAcceptable("формат json или md", extra={"formats": ["json", "md"]})
