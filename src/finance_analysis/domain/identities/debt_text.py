"""debt text."""

from __future__ import annotations

import re
from datetime import (
    date,
    datetime,
)

from finance_analysis.domain.mapping import debt_instrument
from finance_analysis.domain.periods import label_scan


def _exclusion_word(word: str) -> bool:
    """«Без» и «за исключением». «Исключительно» сюда не входит."""

    if word in {"без", "excluding"} or word.startswith("исключа"):
        return True
    return word.startswith("исключени") and not word.startswith("исключитель")


def _interest_set_aside(words: list[str]) -> bool:
    """«Без начисленных процентов» оставляет в подписи остаток тела."""

    for index, word in enumerate(words):
        if not _exclusion_word(word):
            continue
        tail = words[index + 1 : index + 6]
        if any(
            item.startswith(("начислен", "accrued", "процент", "interest"))
            and not item.startswith("беспроцент")
            for item in tail
        ):
            return True
    return False


def _interest_label(row: dict) -> bool:
    """Остаток начисленных процентов. Ставка, беспроцентный заём и исключение процентов сюда не входят."""

    words = re.findall(r"[^\W\d_]+", str(row.get("label") or "").casefold())
    if _interest_set_aside(words):
        return False
    accrued = any(word.startswith(("начислен", "accrued")) for word in words)
    interest = any(
        word.startswith(("процент", "interest")) and not word.startswith("беспроцент")
        for word in words
    )
    return accrued and interest


def _fixed_asset_text(text: str) -> bool:
    folded = label_scan(text)
    if "fixed asset" in folded:
        return True
    words = re.findall(r"[^\W\d_]+", folded)
    if "ppe" in words:
        return True
    return any(word.startswith("основн") for word in words) and any(
        word.startswith("средств") for word in words
    )


def _blank_unit(row: dict) -> bool:
    return row.get("unit") in (None, "")


def _debt_text(text: str) -> bool:
    if debt_instrument(text):
        return True
    words = re.findall(r"[^\W\d_]+", label_scan(text))
    if set(words) & {"debt", "долг"}:
        return True
    return any(word.startswith("долгов") for word in words)


def _lease_text(text: str) -> bool:
    words = re.findall(r"[^\W\d_]+", label_scan(text))
    return any(word.startswith(("лизинг", "lease")) for word in words)


def _currency(row: dict) -> str | None:
    currency = row.get("currency")
    return str(currency).strip().upper() if currency else None


def _as_date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value:
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


as_date = _as_date


blank_unit = _blank_unit


currency = _currency


debt_text = _debt_text


exclusion_word = _exclusion_word


fixed_asset_text = _fixed_asset_text


interest_label = _interest_label


interest_set_aside = _interest_set_aside


lease_text = _lease_text

__all__ = [
    "as_date",
    "blank_unit",
    "currency",
    "debt_text",
    "exclusion_word",
    "fixed_asset_text",
    "interest_label",
    "interest_set_aside",
    "lease_text",
]
