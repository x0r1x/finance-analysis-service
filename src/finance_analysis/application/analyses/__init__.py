"""Анализы книги фазы 1: аудит, история, находки (§3.2, §4.2, §6.1).

Результат пишется в `{build_key}/results/{analysis_id}/`: `findings.parquet`,
`run.parquet`, затем маркер `result.json` (`put_if_absent`, последним). После
маркера — запись индекса `_reports/{analysis_id}.json`: по нему строятся
история анализов и поиск последнего отчёта с находками без листинга папок сборок.
"""

from __future__ import annotations

from finance_analysis.application.analyses.citations import decimal_text
from finance_analysis.application.analyses.evidence import (
    EVIDENCE_AVAILABLE,
    RATIO_METRICS,
    impact_target,
)
from finance_analysis.application.analyses.execution import (
    ANALYSIS_TYPES,
    error_from_operation,
)
from finance_analysis.application.analyses.findings import restore_findings_source
from finance_analysis.application.analyses.service import Analyses
from finance_analysis.application.analyses.target import (
    SCOPE_LISTS,
    SCOPE_TEXT,
    Target,
    pinned,
    scope,
)

__all__ = (
    "ANALYSIS_TYPES",
    "EVIDENCE_AVAILABLE",
    "RATIO_METRICS",
    "SCOPE_LISTS",
    "SCOPE_TEXT",
    "Analyses",
    "Target",
    "decimal_text",
    "error_from_operation",
    "impact_target",
    "pinned",
    "restore_findings_source",
    "scope",
)
