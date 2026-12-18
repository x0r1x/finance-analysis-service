"""Анализы книги фазы 1: аудит, история, находки (§3.2, §4.2, §6.1).

Результат пишется в `{build_key}/results/{analysis_id}/`: `findings.parquet`,
`run.parquet`, затем маркер `result.json` (`put_if_absent`, последним). После
маркера — запись индекса `_reports/{analysis_id}.json`: по нему строятся
история анализов и поиск последнего отчёта с находками без листинга папок сборок.
"""

from __future__ import annotations

from finance_analysis.application.analyses.citations import (
    attach_book_rows,
    citations,
    decimal_text,
    ratio_rows,
)
from finance_analysis.application.analyses.definitions import (
    absent_params,
    composed_definitions,
    coverage_catalog,
    coverage_definitions,
    dscr_variant,
)
from finance_analysis.application.analyses.evidence import (
    EVIDENCE_AVAILABLE,
    RATIO_METRICS,
    evidence_matrix,
    full_metrics,
    impact_target,
    origins,
)
from finance_analysis.application.analyses.execution import (
    ANALYSIS_TYPES,
    ExecutionMixin,
    error_from_operation,
)
from finance_analysis.application.analyses.findings import (
    FindingsMixin,
    findings_complete,
    findings_request,
    restoration_from_operation,
    restore_findings_source,
)
from finance_analysis.application.analyses.history import HistoryMixin
from finance_analysis.application.analyses.publication import (
    PublicationMixin,
    index_counts,
    report_index,
)
from finance_analysis.application.analyses.target import (
    SCOPE_LISTS,
    SCOPE_TEXT,
    Target,
    TargetMixin,
    in_scope,
    pinned,
    prepare_analysis_body,
    scope,
    stamp,
)
from finance_analysis.application.analyses.traces import TracesMixin
from finance_analysis.application.book_reader import BookRead
from finance_analysis.application.ports import OperationPort
from finance_analysis.application.report import render_json, render_markdown
from finance_analysis.application.rule_engine import load_rules
from finance_analysis.domain.kernel import NotAcceptable

__all__ = (
    "ANALYSIS_TYPES",
    "EVIDENCE_AVAILABLE",
    "RATIO_METRICS",
    "SCOPE_LISTS",
    "SCOPE_TEXT",
    "Analyses",
    "Target",
    "absent_params",
    "attach_book_rows",
    "citations",
    "composed_definitions",
    "coverage_catalog",
    "coverage_definitions",
    "decimal_text",
    "dscr_variant",
    "error_from_operation",
    "evidence_matrix",
    "findings_complete",
    "findings_request",
    "full_metrics",
    "impact_target",
    "in_scope",
    "index_counts",
    "origins",
    "pinned",
    "prepare_analysis_body",
    "ratio_rows",
    "report_index",
    "restoration_from_operation",
    "restore_findings_source",
    "scope",
    "stamp",
)


class Analyses(
    ExecutionMixin,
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
