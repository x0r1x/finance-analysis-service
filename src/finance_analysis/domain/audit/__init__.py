"""Находки аудита, отпечаток и вход правил (§6.1).

Модуль чистый: без I/O. Правила получают `AuditInput` со строками
проекции и счётчиками R1 и возвращают `Finding`.
"""

from __future__ import annotations

from finance_analysis.domain.audit.actuals import (
    actuals_end_from_journal,
    actuals_end_value_error,
)
from finance_analysis.domain.audit.checks import (
    cash_section_checks,
    cfo_bridges,
    debt_rollforward_checks,
    gross_profit_checks,
)
from finance_analysis.domain.audit.grouping import (
    group_cells,
    grouped_finding,
    promote_needs_findings,
)
from finance_analysis.domain.audit.rule import (
    ROWS,
    ROWS_COUNTERS,
    ROWS_LINKS,
    ROWS_SEMANTICS,
    Rule,
    RuleRunResult,
    default_finding_kind,
    project_finance_dscr,
)

__all__ = (
    "ROWS",
    "ROWS_COUNTERS",
    "ROWS_LINKS",
    "ROWS_SEMANTICS",
    "Rule",
    "RuleRunResult",
    "actuals_end_from_journal",
    "actuals_end_value_error",
    "cash_section_checks",
    "cfo_bridges",
    "debt_rollforward_checks",
    "default_finding_kind",
    "gross_profit_checks",
    "group_cells",
    "grouped_finding",
    "project_finance_dscr",
    "promote_needs_findings",
)
