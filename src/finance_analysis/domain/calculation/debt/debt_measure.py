"""debt measure."""

from __future__ import annotations

import re
from decimal import (
    ROUND_HALF_EVEN,
    Decimal,
    InvalidOperation,
    localcontext,
)

from finance_analysis.domain.book import parse_decimal_text
from finance_analysis.domain.calculation.evidence.measure import metadata_factor
from finance_analysis.domain.mapping import as_decimal as _decimal

from .debt_text import evidence as _evidence

_CURRENCIES = frozenset(
    {"rub", "usd", "eur", "gbp", "cny", "jpy", "chf", "kzt", "byn", "uah"}
)


_RUB_SCALES = {
    "руб": 1,
    "рублей": 1,
    "₽": 1,
    "ruble": 1,
    "rur": 1,
    "384": 1_000,
    "тысруб": 1_000,
    "тысрублей": 1_000,
    "тысячрублей": 1_000,
    "thousand_rub": 1_000,
    "385": 1_000_000,
    "млнруб": 1_000_000,
    "млнрублей": 1_000_000,
    "million_rub": 1_000_000,
    "млрдруб": 1_000_000_000,
    "млрдрублей": 1_000_000_000,
}


_UNIT_CONFLICT = object()


def _scenario(row: dict) -> str:
    """Сценарий из evidence. Пустое значение — базовый, как у выбора маржи."""

    return str(_evidence(row).get("scenario") or "base")


def _basis(row: dict) -> str:
    return str(_evidence(row).get("period_basis") or "period")


def _row_measure(
    row: dict,
    fact: dict | None = None,
    *,
    explicit_currency: bool = False,
) -> tuple[set[str], set[Decimal], bool]:
    """Explicit units must agree; missing metadata is not evidence against money."""

    currencies: set[str] = set()
    scales: set[Decimal] = set()
    valid = True
    for source in (row, row.get("debt_row_metadata") or {}, _evidence(row), fact or {}):
        currency = str(source.get("currency") or "").strip().casefold()
        if currency and not (
            explicit_currency and source.get("currency_source") == "book_single"
        ):
            currencies.add("rub" if currency == "rur" else currency)
        if source.get("unit_per"):
            valid = False
        unit = re.sub(r"[.\s]+", "", str(source.get("unit") or "").casefold())
        if unit in _CURRENCIES:
            currencies.add(unit)
            scales.add(Decimal(1))
        elif unit in _RUB_SCALES:
            currencies.add("rub")
            scales.add(Decimal(_RUB_SCALES[unit]))
        elif unit not in {"", "money"}:
            valid = False
        scale = metadata_factor(source)
        if scale is not None and scale.is_finite() and scale > 0:
            scales.add(scale)
        elif source.get("scale_factor") not in (None, ""):
            valid = False
    return currencies, scales, valid and len(currencies) < 2 and len(scales) < 2


def _currencies(rows: list[dict]) -> set[str]:
    return {currency for row in rows for currency in _row_measure(row)[0]}


def _compatible_units(
    rows: list[dict], disclosed: dict[str, set[str]] | None = None
) -> bool:
    """Сумма только из денежных остатков одной валюты, включая единицы из dim_row."""

    currencies: set[str] = set()
    for row in rows:
        known, _, valid = _row_measure(row)
        currencies.update(known)
        if disclosed is not None:
            row_key = row.get("row_key")
            currencies.update(
                disclosed.get(row_key, ()) if isinstance(row_key, str) else ()
            )
        if not valid or len(currencies) > 1:
            return False
    return True


def _disclosure_raw(fact):
    for field in ("value_dec", "value_raw", "value"):
        if (value := _decimal(fact.get(field))) is not None:
            return value
    return None


def _raw_for_normalization(fact: dict) -> Decimal | None:
    saved = _disclosure_raw(fact)
    original = parse_decimal_text(fact.get("value_raw"))
    if (
        saved is None
        or original is None
        or not saved.is_finite()
        or not original.is_finite()
    ):
        return saved
    if original == saved:
        # No precision was lost; preserve the typed value's published exponent.
        return saved
    # On read from Parquet, value_dec has at most ten fractional digits.
    # Recover additional digits only if the original (including localised
    # decimals) round-trips to that exact typed value.
    with localcontext() as context:
        context.prec = 38
        try:
            return (
                original
                if original.quantize(Decimal("0.0000000001"), rounding=ROUND_HALF_EVEN)
                == saved
                else saved
            )
        except InvalidOperation:
            return saved


def _normalized_amount_agrees(raw, factor, normalized) -> bool:
    if not raw.is_finite() or not normalized.is_finite():
        return False
    # Match decimal128(38,6) storage rounding, not the generic relative tolerance.
    with localcontext() as context:
        context.prec = 38
        try:
            expected = raw * factor
            return normalized == expected or normalized == expected.quantize(
                Decimal("0.000001"),
                rounding=ROUND_HALF_EVEN,
            )
        except InvalidOperation:
            return False


def _is_raw_fallback(fact, raw, normalized) -> bool:
    supplied = fact.get("normalized_value_supplied")
    return supplied is False or (supplied is None and normalized == raw)


def _verified_disclosure_amount(fact, factor, *, locally_unscaled=False):
    raw = _raw_for_normalization(fact)
    if raw is None or not raw.is_finite():
        return None
    normalized = _decimal(fact.get("normalized_value"))
    factor = factor or Decimal(1)
    # FCB also publishes an identity value for a row with no denomination.
    # It becomes a normalized amount only once this copy proves a factor.
    identity = (
        locally_unscaled
        and normalized is not None
        and _normalized_amount_agrees(
            raw,
            Decimal(1),
            normalized,
        )
    )
    if (
        normalized is not None
        and not identity
        and not _is_raw_fallback(fact, _disclosure_raw(fact), normalized)
        and not _normalized_amount_agrees(raw, factor, normalized)
    ):
        return None
    if normalized is None and fact.get("normalized_value_supplied") is True:
        return None
    with localcontext() as context:
        context.prec = 38
        return raw * factor


def _mixed_units(components: list[dict]) -> bool:
    flags = [
        part["scaled"]
        for part in components
        if "scaled" in part
        and part.get("included", True) is not False
        and part.get("value") is not None
        and Decimal(part["value"]) != 0
        and part.get("source") not in {"inferred_zero", "confirmed_zero"}
    ]
    return bool(flags) and any(flags) and not all(flags)


def _scaled(rows: list[dict]) -> bool:
    return bool(rows) and all(_has_known_amount_unit(row) for row in rows)


def _has_known_amount_unit(row: dict, fact: dict | None = None) -> bool:
    _, scales, valid = _row_measure(row, fact)
    scale = next(iter(scales)) if valid and scales else None
    if scale is None:
        return False
    if scale != 1:
        return True
    if _explicit_base_money(row):
        return True
    metadata = row.get("debt_row_metadata") or {}
    return any(
        str(source.get("unit") or "").strip().casefold() not in {"", "money"}
        for source in (row, metadata, _evidence(row), fact or {})
    )


def _explicit_base_money(row: dict) -> bool:
    # FCB "unit" means a denomination named in text, not the arithmetic
    # identity used when no scale is known. Do not rely on book-wide currency.
    return any(
        source.get("unit") == "money"
        and str(source.get("currency") or "").strip().casefold()
        in (_CURRENCIES | {"rur"})
        and source.get("currency_source") != "book_single"
        and source.get("scale") == "unit"
        and (factor := metadata_factor(source)) is not None
        and factor.is_finite()
        and factor == 1
        for source in (row, row.get("debt_row_metadata") or {}, _evidence(row))
    )


def _invalid_normalized_amount(row: dict, fact: dict) -> bool:
    _, scales, valid = _row_measure(row, fact)
    if not valid:
        # Nonmonetary fallback rows are filtered by the component selector.
        # A selected monetary row with conflicting fact metadata is not usable.
        return _row_measure(row)[2]
    if not scales:
        return False
    normalized = _decimal(fact.get("normalized_value"))
    raw = _raw_for_normalization(fact)
    # Legacy direct fixtures/inputs may contain only a sheet value. Once
    # projection declares the supplied normalization, missing raw is not proof.
    if raw is None or normalized is None:
        return fact.get("normalized_value_supplied") is True
    return not (
        raw.is_finite()
        and normalized.is_finite()
        and (
            _is_raw_fallback(fact, _disclosure_raw(fact), normalized)
            or _normalized_amount_agrees(raw, next(iter(scales)), normalized)
        )
    )


def _any_unit(rows: list[dict]) -> bool:
    return any(_has_known_amount_unit(row) for row in rows)


def _unit_scale(row: dict) -> Decimal | None:
    _, scales, valid = _row_measure(row)
    return next(iter(scales)) if valid and scales else None


def _measurement_fact(fact: dict, scale: Decimal | None) -> dict:
    """Treat a unit scale like a projected multiplier, never as a second conversion."""

    if scale is None:
        return fact
    if (
        fact.get("normalized_value_supplied") is False
        and (raw := _raw_for_normalization(fact)) is not None
    ):
        return {
            **fact,
            "scale_factor": scale,
            "value_dec": raw,
            "normalized_value": None,
        }
    if fact.get("scale_factor") not in (None, ""):
        return fact
    if fact.get("value_dec") in (None, "") and fact.get("value") in (None, ""):
        # Historical direct inputs may supply only the number on the sheet.
        return {
            **fact,
            "scale_factor": scale,
            "value_dec": fact.get("normalized_value"),
        }
    return {**fact, "scale_factor": scale}


CURRENCIES = _CURRENCIES


RUB_SCALES = _RUB_SCALES


UNIT_CONFLICT = _UNIT_CONFLICT


any_unit = _any_unit


basis = _basis


compatible_units = _compatible_units


currencies = _currencies


disclosure_raw = _disclosure_raw


explicit_base_money = _explicit_base_money


has_known_amount_unit = _has_known_amount_unit


invalid_normalized_amount = _invalid_normalized_amount


is_raw_fallback = _is_raw_fallback


measurement_fact = _measurement_fact


mixed_units = _mixed_units


normalized_amount_agrees = _normalized_amount_agrees


raw_for_normalization = _raw_for_normalization


row_measure = _row_measure


scaled = _scaled


scenario = _scenario


unit_scale = _unit_scale


verified_disclosure_amount = _verified_disclosure_amount

__all__ = [
    "CURRENCIES",
    "RUB_SCALES",
    "UNIT_CONFLICT",
    "any_unit",
    "basis",
    "compatible_units",
    "currencies",
    "disclosure_raw",
    "explicit_base_money",
    "has_known_amount_unit",
    "invalid_normalized_amount",
    "is_raw_fallback",
    "measurement_fact",
    "mixed_units",
    "normalized_amount_agrees",
    "raw_for_normalization",
    "row_measure",
    "scaled",
    "scenario",
    "unit_scale",
    "verified_disclosure_amount",
]
