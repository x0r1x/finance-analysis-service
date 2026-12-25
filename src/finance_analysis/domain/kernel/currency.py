"""Валюта строки только из книги (§5.8)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, localcontext

# Денежная мера — только явные единицы builder. price — деньги за единицу (EUR/MWh).
# Неизвестная единица и любой другой токен (rate, ratio, %, x, count, years, date)
# деньгами не считаются: валюту книги туда не додумываем.
_MONEY_UNITS = frozenset({"money", "price"})


def _named(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _unit(value: str | None) -> str | None:
    named = _named(value)
    return named.casefold() if named is not None else None


def monetary_fact(kind: str, unit: str | None) -> bool:
    """Fact-строка с явной денежной единицей. Пустая и неденежная мера — нет."""

    return kind == "fact" and _unit(unit) in _MONEY_UNITS


def resolve_currencies(
    rows: list[tuple[str, str | None, str | None]],
) -> list[tuple[str | None, str | None]]:
    """`(kind, hints.currency, unit)` → `(currency, currency_source)`.

    `hints` сохраняется как есть. Единственная валюта среди строк `kind: fact`
    переносится только на денежные fact-строки без своей валюты (`book_single`).
    Флаги, abstract, helper, ставки, проценты, коэффициенты и строки с неизвестной
    единицей без своей валюты остаются пустыми.
    """

    named = {_named(currency) for kind, currency, _unit_name in rows if kind == "fact"}
    named.discard(None)
    single = next(iter(named)) if len(named) == 1 else None
    resolved: list[tuple[str | None, str | None]] = []
    for kind, currency, unit in rows:
        own = _named(currency)
        if own is not None:
            resolved.append((own, "hints"))
        elif single is not None and monetary_fact(kind, unit):
            resolved.append((single, "book_single"))
        else:
            resolved.append((None, None))
    return resolved


@dataclass(frozen=True)
class Amount:
    """Число на листе и величина для сравнения. Пустая шкала не означает ×1."""

    raw: Decimal | None
    value: Decimal | None
    unit: str | None
    currency: str | None
    factor: Decimal | None
    problem: str | None = None


def _number(value) -> Decimal | None:
    if value is None:
        return None
    try:
        number = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def read_amount(fact: dict, row: dict | None = None) -> Amount:
    """Читаем старую и текущую проекции без повторного применения масштаба."""

    meta = row or {}
    unit = _unit(fact.get("unit") or meta.get("unit"))
    currency = _named(fact.get("currency") or meta.get("currency"))
    factor = fact.get("scale_factor")
    if factor is None:
        factor = meta.get("scale_factor")
    scale = _number(factor)
    raw = _number(fact.get("value_dec"))
    if raw is None:
        raw = _number(fact.get("value"))
    norm = _number(fact.get("normalized_value"))
    supplied = fact.get("normalized_value_supplied")
    status = fact.get("value_status")
    if status == "zero_explicit":
        raw = norm = Decimal(0)
    elif status in {"empty", "not_applicable", "missing", "error"} or (
        raw is None and (norm is None or supplied is False)
    ):
        return Amount(None, None, unit, currency, scale, "empty_input")
    if factor not in (None, "") and (scale is None or scale <= 0):
        return Amount(raw, None, unit, currency, scale, "scale_conflict")
    if raw is None:
        return Amount(None, norm, unit, currency, scale)
    if scale is None:
        value = norm if supplied is not False and norm is not None else raw
        return Amount(raw, value, unit, currency, scale)
    with localcontext() as ctx:
        ctx.prec = 56
        product = raw * scale
        # В Parquet value_dec имеет 10 знаков, normalized_value только 6.
        if norm is not None and supplied is not False:
            if abs(norm - product) <= Decimal("0.0000005"):
                return Amount(raw, norm, unit, currency, scale)
            if abs(norm - raw) > Decimal("0.0000005"):
                return Amount(raw, None, unit, currency, scale, "scale_conflict")
    return Amount(raw, product, unit, currency, scale)


def incompatible(amounts: Sequence[Amount], *, money_only: bool = False) -> str | None:
    """Валюта book_single уже подставлена при проекции. FX здесь нет."""

    if not amounts:
        return None
    problems = {item.problem for item in amounts}
    if "empty_input" in problems:
        return "empty_input"
    units = {item.unit for item in amounts}
    if len(units) > 1 or (money_only and not units <= {None, "money"}):
        return "unit_mismatch"
    named = {item.currency.casefold() for item in amounts if item.currency}
    if len(named) > 1:
        return "currency_conflict"
    if named and any(item.currency is None for item in amounts):
        return "currency_unconfirmed"
    if "scale_conflict" in problems:
        return "scale_conflict"
    if len({item.factor is None and item.raw is not None for item in amounts}) > 1:
        return "scale_unconfirmed"
    return None
