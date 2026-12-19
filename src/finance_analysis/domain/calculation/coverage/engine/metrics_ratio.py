"""metrics ratio."""

from __future__ import annotations

from decimal import (
    Decimal,
    localcontext,
)

MONEY = Decimal("0.000001")

RATIO = Decimal("0.0000000001")

# То же двенадцатимесячное окно, что у чистого долга к EBITDA. Привязка строки не меняется.
PARTIAL_DENOMINATOR = (
    "Окно знаменателя неполное: нет двенадцати месяцев подряд до конца периода числителя. "
    "Коэффициент не рассчитан."
)

SCALE_UNCONFIRMED = (
    "Масштаб числителя и знаменателя не подтверждён. Коэффициент не рассчитан."
)

INTEREST_BASIS_FALLBACK = (
    "В знаменателе взяты уплаченные проценты: строки начисленных процентов нет."
)

MIXED_BASIS = (
    "Способ показа числителя и знаменателя различается. Коэффициент не рассчитан."
)


def quantize_ratio(value: Decimal) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 38
        ctx.rounding = "ROUND_HALF_EVEN"
        return value.quantize(RATIO)
