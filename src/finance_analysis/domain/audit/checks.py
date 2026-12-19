"""Кешированные проверки тождеств на экземпляре AuditInput."""

from __future__ import annotations

from finance_analysis.domain.findings import AuditInput as _AuditInput
from finance_analysis.domain.identities import (
    check_bridges,
    check_debt_rollforward,
    check_gross_profit,
    check_sections,
)


def _memo(data: _AuditInput, key: str, build):
    """Кеш на экземпляре по наличию ключа.

    Занятые ключи `__dict__`: `selected_rule_codes`, `_formula_shapes`,
    `_audit_cash_section_checks`, `_audit_cfo_bridges`,
    `_audit_gross_profit_checks`, `_audit_debt_rollforward_checks`.
    """

    if key not in data.__dict__:
        data.__dict__[key] = build()
    return data.__dict__[key]


def cash_section_checks(data: _AuditInput):
    return _memo(data, "_audit_cash_section_checks", lambda: check_sections(data))


def cfo_bridges(data: _AuditInput):
    return _memo(data, "_audit_cfo_bridges", lambda: check_bridges(data))


def gross_profit_checks(data: _AuditInput):
    return _memo(data, "_audit_gross_profit_checks", lambda: check_gross_profit(data))


def debt_rollforward_checks(data: _AuditInput):
    return _memo(
        data, "_audit_debt_rollforward_checks", lambda: check_debt_rollforward(data)
    )
