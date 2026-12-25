"""Валюта строки только из книги (§5.8)."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation, localcontext

# Денежная мера — только явные единицы builder. price — деньги за единицу (EUR/MWh).
# Неизвестная единица и любой другой токен (rate, ratio, %, x, count, years, date)
# деньгами не считаются: валюту книги туда не додумываем.
_MONEY_UNITS = frozenset({"money", "price"})

# Коды FCB из context.series.SCALE_FACTORS, не подписи листа.
_SCALES = {"unit": 1, "k": 1000, "m": 1_000_000, "bn": 1_000_000_000}
_GROUP_SPACES = str.maketrans("", "", " \xa0\u202f")
_HALF_QUANTUM = Decimal("0.0000005")  # normalized_value в Parquet — DECIMAL(38,6)
_HALF_RAW_QUANTUM = Decimal("0.00000000005")  # value_dec — DECIMAL(38,10)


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
    unit_per: str | None = None


def _number(value: object) -> Decimal | None:
    if value is None:
        return None
    try:
        number = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _cached_number(source: object, *, normalized: bool, money: bool) -> Decimal | None:
    if source is None:
        return None
    text = str(source).strip()
    if normalized:
        # Неразрывные разделители и знак процента распознаёт FCB. Без
        # нормализации не превращаем пропущенный им текст в новую сумму.
        text = text.translate(_GROUP_SPACES)
        if not money:
            text = text.removesuffix("%")
    else:
        text = text.replace(" ", "")
    return None if not text or "_" in text else _number(text.replace(",", "."))


def _matches_fcb(raw: Decimal, scale: Decimal | None, norm: Decimal) -> bool:
    """Сверяем с FCB context.series.format_number и записью в DECIMAL(38,6)."""

    # float нужен только для сверки сериализации, суммы остаются Decimal.
    scaled = float(raw) * (1 if scale is None else float(scale))
    if not math.isfinite(scaled):
        return False
    nearest = round(scaled)
    published = (
        Decimal(nearest) if abs(scaled - nearest) < 1e-9 else Decimal(f"{scaled:.10f}")
    )
    try:
        return norm == published or norm == published.quantize(
            Decimal("0.000001"), rounding=ROUND_HALF_EVEN
        )
    except InvalidOperation:
        return False


def read_amount(fact: dict, row: dict | None = None) -> Amount:
    """Читаем старую и текущую проекции без повторного применения масштаба."""

    meta = row or {}
    unit = _unit(fact.get("unit") or meta.get("unit"))
    per = _named(fact.get("unit_per") or meta.get("unit_per"))
    currency = _named(fact.get("currency") or meta.get("currency"))
    factor = fact.get("scale_factor")
    if factor is None:
        factor = meta.get("scale_factor")
    scale_code = fact.get("scale") or meta.get("scale")
    named_scale = _SCALES.get(scale_code) if isinstance(scale_code, str) else None
    if factor in (None, ""):
        factor = named_scale
    scale = _number(factor)
    norm = _number(fact.get("normalized_value"))
    supplied = fact.get("normalized_value_supplied")
    # value_dec округлён до десяти знаков. При ×10⁶ даже ненулевой
    # исходный кэш может выглядеть в нём как ноль.
    source = fact.get("value_raw")
    cached = _cached_number(
        source,
        normalized=norm is not None and supplied is not False,
        money=bool(currency) or unit in _MONEY_UNITS,
    )
    raw = cached
    if raw is None:
        raw = _number(fact.get("value_dec"))
    if raw is None:
        raw = _number(fact.get("value"))
    status = fact.get("value_status")
    if status == "zero_explicit":
        raw = norm = Decimal(0)
    elif (
        status in {"empty", "not_applicable", "missing", "error"}
        or (source is not None and cached is None)
        or (raw is None and (norm is None or supplied is False))
    ):
        return Amount(None, None, unit, currency, scale, "empty_input")
    amount = Amount(raw, raw, unit, currency, scale, unit_per=per)
    if (factor is not None and (scale is None or scale <= 0)) or (
        named_scale is not None and scale != named_scale
    ):
        return replace(amount, value=None, problem="scale_conflict")
    if raw is None:
        # Старые факты без сырого кэша уже содержат итог в базовых единицах.
        return replace(amount, value=norm, factor=Decimal(1))
    with localcontext() as ctx:
        ctx.prec = 57
        copied = norm is None or supplied is False or abs(norm - raw) <= _HALF_QUANTUM
        if scale is None:
            # FCB возвращает нормализованное поле и без множителя. В этом
            # случае числа должны совпасть в пределах точности хранения.
            if not copied and not (
                cached is not None
                and norm is not None
                and _matches_fcb(cached, scale, norm)
            ):
                return replace(amount, value=None, problem="scale_unconfirmed")
            return amount
        product = raw * scale
        if copied:
            return replace(amount, value=product)
        tolerance = _HALF_QUANTUM
        if cached is None:
            tolerance += _HALF_RAW_QUANTUM * scale
        if norm is not None and (
            abs(norm - product) <= tolerance
            or (cached is not None and _matches_fcb(cached, scale, norm))
        ):
            return replace(amount, value=norm)
        return replace(amount, value=None, problem="scale_conflict")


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
    if len({item.unit_per for item in amounts}) > 1:
        return "unit_mismatch"
    named = {item.currency.casefold() for item in amounts if item.currency}
    if len(named) > 1:
        return "currency_conflict"
    if named and any(item.currency is None for item in amounts):
        return "currency_unconfirmed"
    if "scale_conflict" in problems:
        return "scale_conflict"
    if (
        "scale_unconfirmed" in problems
        or len({item.factor is None for item in amounts}) > 1
    ):
        return "scale_unconfirmed"
    return None
