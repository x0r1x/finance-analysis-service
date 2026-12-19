"""Сообщения и наборы понятий составного коэффициента."""

from __future__ import annotations

from finance_analysis.domain.calculation.coverage.engine.metrics import (
    SCALE_UNCONFIRMED,
)
from finance_analysis.domain.calculation.plan.semantic_input import (
    AVERAGE_STOCK_METRICS,
)

_MARGIN_NUMERATOR = {
    "gross_margin": "gross_profit",
    "operating_margin": "profit_from_sales",
    "net_margin": "net_income",
}

_FLOW_DISAGREE = (
    "Несколько рядов себестоимости покрывают окно и не дают одну сумму. "
    "Коэффициент не рассчитан."
)
_STOCK_DISAGREE = (
    "Несколько рядов остатка закрывают окно и не дают одни и те же остатки. "
    "Коэффициент не рассчитан."
)
_FLOW_BASIS = (
    "Способ показа выбранной себестоимости не сходится с окном. "
    "Коэффициент не рассчитан."
)
_FLOW_DATES = "Годовой период не совпадает с датами окна. Коэффициент не рассчитан."
_FLOW_CURRENCY = (
    "Валюта себестоимости и остатка не совпадает. Коэффициент не рассчитан."
)
_FLOW_CURRENCY_UNKNOWN = (
    "Валюта себестоимости или остатка не указана. Коэффициент не рассчитан."
)
_FLOW_REASONS = {
    "incomparable_inputs": _FLOW_DISAGREE,
    "unit_mismatch": _FLOW_CURRENCY,
    "unit_unknown": _FLOW_CURRENCY_UNKNOWN,
    "scale_unconfirmed": SCALE_UNCONFIRMED,
    "basis_mismatch": _FLOW_BASIS,
    "window_dates": _FLOW_DATES,
}

_AVERAGE_STOCK_METRICS = AVERAGE_STOCK_METRICS

_POSITIVE_DENOMINATOR_METRICS = frozenset(
    {
        "debt_to_equity",
        "gross_margin",
        "operating_margin",
        "net_margin",
        "cfo_margin",
        "working_capital_turnover",
    }
)

POSITIVE_DENOMINATOR_METRICS = _POSITIVE_DENOMINATOR_METRICS


def _stock_message(names: tuple[str, ...]) -> str:
    if "off_balance_obligations" in names:
        return _OFF_BALANCE_ABSENT
    if names == ("net_debt",):
        return _NET_DEBT_ABSENT
    return _STOCK_ABSENT


_AMBIGUOUS_STOCK = (
    "На одну дату конца периода приходится несколько остатков одной зернистости. "
    "Остаток не выбран, коэффициент не рассчитан."
)


def _same_end(periods: list[dict], period: dict) -> list[dict]:
    """Периоды с той же датой конца, включая период оси коэффициента.

    Остаток на другой оси цитируется по этой дате. Период без даты остаётся один.
    """

    end = period.get("period_end")
    found = []
    seen = set()
    for item in periods:
        own = (item.get("axis_id"), item.get("period_id"))
        if own in seen:
            continue
        if own == (period.get("axis_id"), period.get("period_id")) or (
            end is not None and item.get("period_end") == end
        ):
            seen.add(own)
            found.append(item)
    return found or [period]


_NET_DEBT_ABSENT = (
    "Чистый долг не содержит значений на оси, по которой считается отношение к EBITDA. "
    "Коэффициент не рассчитан."
)
EBITDA_STOCK = frozenset(
    {"net_debt_ebitda", "total_debt_ebitda", "debt_off_balance_ebitda"}
)
_OFF_BALANCE_ABSENT = (
    "Забалансовые обязательства не привязаны. "
    "Показатель долговой нагрузки с их учётом не рассчитан."
)
_STOCK_ABSENT = (
    "Остаток долга не содержит значений на оси, по которой считается отношение к EBITDA. "
    "Коэффициент не рассчитан."
)


MARGIN_NUMERATOR = _MARGIN_NUMERATOR
FLOW_REASONS = _FLOW_REASONS
STOCK_DISAGREE = _STOCK_DISAGREE
AMBIGUOUS_STOCK = _AMBIGUOUS_STOCK
OFF_BALANCE_ABSENT = _OFF_BALANCE_ABSENT
AVERAGE_STOCK = _AVERAGE_STOCK_METRICS
POSITIVE_DENOMINATOR = _POSITIVE_DENOMINATOR_METRICS

stock_message = _stock_message
same_end = _same_end

__all__ = [
    "AMBIGUOUS_STOCK",
    "AVERAGE_STOCK",
    "AVERAGE_STOCK_METRICS",
    "EBITDA_STOCK",
    "FLOW_REASONS",
    "MARGIN_NUMERATOR",
    "OFF_BALANCE_ABSENT",
    "POSITIVE_DENOMINATOR",
    "POSITIVE_DENOMINATOR_METRICS",
    "STOCK_DISAGREE",
    "same_end",
    "stock_message",
]
