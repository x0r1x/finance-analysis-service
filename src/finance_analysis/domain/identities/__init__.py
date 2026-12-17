"""Тождества отчётных форм.

Четыре ``TOLERANCE`` импортируются глубоким путём: константа своя в каждом модуле.
Функция ``cash_balance_profile`` тоже глубоким путём: имя модуля её затеняет.
"""

from __future__ import annotations

import importlib

__all__ = (
    "Bridge",
    "CashNote",
    "CashProfileQuery",
    "DebtCheck",
    "ProfitCheck",
    "SectionCheck",
    "check_bridges",
    "check_cash",
    "check_debt_rollforward",
    "check_gross_profit",
    "check_sections",
    "load_noi_difference",
    "reconcile",
    "statement_tie",
)

_EXPORTS = {
    "Bridge": "cfo_bridge",
    "CashNote": "cash_rollforward",
    "CashProfileQuery": "cash_balance_profile",
    "DebtCheck": "debt_rollforward_identity",
    "ProfitCheck": "gross_profit_identity",
    "SectionCheck": "cash_section_identity",
    "check_bridges": "cfo_bridge",
    "check_cash": "cash_rollforward",
    "check_debt_rollforward": "debt_rollforward_identity",
    "check_gross_profit": "gross_profit_identity",
    "check_sections": "cash_section_identity",
    "load_noi_difference": "noi_identity",
    "reconcile": "noi_identity",
    "statement_tie": "cash_rollforward",
}


def __getattr__(name: str):
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(f"{__name__}.{module_name}")
    return getattr(module, name)


def __dir__() -> list[str]:
    return sorted(__all__)
