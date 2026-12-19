"""Ряд FCFF по периодам операционного потока."""

from __future__ import annotations

from decimal import Decimal

from .fcf_formula import candidate_block as _candidate_block
from .fcf_rates import PAID_BASES as _PAID_BASES
from .fcf_rates import rate_for as _rate_for
from .fcf_rows import at as _at
from .fcf_rows import blank as _blank
from .fcf_rows import components as _components
from .fcf_rows import money as _money
from .fcf_rows import ocf_periods as _ocf_periods
from .fcf_rows import once as _once
from .fcf_rows import outflow as _outflow

_EXCLUDED = (
    "Операционный поток не уменьшен на проценты. "
    "FCFF посчитан как OCF − capex, без добавки процентов после налога."
)


def fcff_rows(
    *,
    facts,
    periods,
    aligned,
    ocf,
    capex,
    paid,
    accrued,
    rate_row,
    ocf_flow,
    capex_flow,
    paid_flow,
    accrued_flow,
    table,
    rate_periods,
    basis: str,
    sign_convention: str,
) -> tuple[list[dict], list[dict]]:
    """Один период — одна строка. Пустой вход не становится нулём."""

    warnings: list[dict] = []
    seen: set[str] = set()
    rows: list[dict] = []
    for period in _ocf_periods(facts, ocf, periods):
        ocf_value = _at(ocf_flow, period, aligned)
        capex_value = _at(capex_flow, period, aligned)
        if ocf_value is None or capex_value is None:
            rows.append(
                _blank(
                    period,
                    "missing_capex" if ocf_value is not None else "missing_input",
                )
            )
            continue
        capex_mag, capex_bad = _outflow(capex_value, sign_convention)
        shield = Decimal(0)
        used_paid = False
        paid_bad = False
        if basis == "unknown":
            rows.append(_blank(period, "ocf_basis_unknown"))
            continue
        if basis in _PAID_BASES:
            if basis == "candidate":
                blocked = _candidate_block(
                    accrued_flow, paid_flow, accrued, paid, period, aligned
                )
                if blocked:
                    rows.append(_blank(period, blocked))
                    continue
            if paid is None:
                rows.append(_blank(period, "interest_paid_unconfirmed"))
                continue
            paid_value = _at(paid_flow, period, aligned)
            if paid_value is None:
                rows.append(_blank(period, "interest_paid_unconfirmed"))
                continue
            paid_mag, paid_bad = _outflow(paid_value, sign_convention)
            rate = _rate_for(table, aligned, period)
            if rate is None:
                rows.append(_blank(period, "missing_tax_rate"))
                continue
            shield = paid_mag * (Decimal(1) - rate)
            used_paid = True
        if basis == "interest_excluded":
            _once(
                warnings,
                seen,
                "fcff_interest_excluded",
                {"metric": "fcff", "message": _EXCLUDED},
            )
        if capex_bad:
            _once(
                warnings, seen, "sign_mismatch", {"concept": "capex", "metric": "fcff"}
            )
        if paid_bad:
            _once(
                warnings,
                seen,
                "sign_mismatch",
                {"concept": "interest_paid", "metric": "fcff"},
            )
        inputs = ["operating_cash_flow", "capex"]
        if used_paid:
            inputs.extend(("income_tax_rate", "interest_paid"))
        row = _blank(period, None)
        row["value"] = _money(ocf_value + shield - capex_mag)
        row["status"] = "computed"
        row["inputs"] = inputs
        row["components"] = _components(
            facts,
            period,
            aligned,
            ocf,
            capex,
            rate_row if used_paid else None,
            paid if used_paid else None,
            rate_periods if used_paid and "*" in table else None,
        )
        rows.append(row)
    return rows, warnings
