"""debt lease parse."""

from __future__ import annotations

import re
from decimal import Decimal

from .debt_text import evidence as _evidence
from .debt_text import label as _label
from .debt_text import lease_hierarchy as _lease_hierarchy
from .debt_text import report_headings as _report_headings

# Гипотеза 1С требует все четыре субсчёта. Отсутствующий не заменяется нулём: .2 и .9 тоже обязательны.
_REQUIRED_SUBACCOUNTS = ("1", "2", "5", "9")


_LEASE_CURRENT_PREFIX = r"non[-‐‑– ]?current"


_LEASE_CURRENT_NOUN = (
    r"(?:lease\s+|financial\s+|operating\s+)*(?:liabilit(?:y|ies)|obligations?|portion)"
)


_LEASE_CURRENT = re.compile(
    rf"\b(?P<term>{_LEASE_CURRENT_PREFIX}|current)\s+{_LEASE_CURRENT_NOUN}\b",
)


_LEASE_CURRENT_DIVIDER = r"(?:\s+(?:and|or)\s+|\s*[/&,]\s*)"


_LEASE_BOTH_CURRENT = re.compile(
    rf"\b(?:{_LEASE_CURRENT_PREFIX}{_LEASE_CURRENT_DIVIDER}current"
    rf"|current{_LEASE_CURRENT_DIVIDER}{_LEASE_CURRENT_PREFIX})\s+{_LEASE_CURRENT_NOUN}\b",
)


_LEASE_CURRENT_PORTION = re.compile(
    rf"\bcurrent\s+portion\s+of\s+(?:the\s+)?"
    rf"(?:(?:{_LEASE_CURRENT_PREFIX}|long[-‐‑– ]term)\s+)?"
    rf"(?:{_LEASE_CURRENT_NOUN}|(?:lease\s+)?debt|borrowings)\b",
)


_LEASE_MATURITIES = ("long", "short")


_LEASE_EXCLUDED_PORTION = re.compile(
    r"(?:"
    r"\bexcluding\s+current\s+portion\b(?!\s+of\b)"
    r"|за\s+вычетом\s+(?:текущ\w+|краткосрочн\w+)\s+част\w+"
    r")"
)


# «excluding current portion of …» тоже исключает текущую часть, даже когда
# слова long-term стоят только внутри вырезанной фразы.
_LEASE_EXCLUDES_CURRENT = re.compile(
    r"(?:"
    r"\bexcluding\s+(?:the\s+)?current\s+portion\b"
    r"|\bnot\s+including\s+(?:the\s+)?current\s+portion\b"
    r"|за\s+вычетом\s+(?:текущ\w+|краткосрочн\w+)\s+част\w+"
    r")"
)


# После снятия срока и слов «аренда/долг» остаётся предмет строки.
_LEASE_SUBJECT_NOISE = re.compile(
    r"(?:"
    r"\bnot\s+including\b"
    r"|\bof\s+which\b"
    r"|\b(?:including|excluding|o/w)\b"
    r"|\bcurrent\s+portion\b"
    r"|\b(?:long|short)[-‐‑– ]term\b"
    r"|\bnon[-‐‑– ]?current\b"
    r"|\b(?:total|итого|всего|current|the|and|for|of|a)\b"
    r"|\b(?:lease|debt|liabilit(?:y|ies)|obligations?)\b"
    r"|долгосроч\w*|краткосроч\w*|текущ\w*|част\w*"
    r"|обязательств\w*|аренд\w*"
    r"|за\s+вычетом|в\s+том\s+числе|из\s+них|включая"
    r")"
)


_RU_LEASE_PORTION = re.compile(
    r"\b(?P<term>краткосрочн\w*|текущ\w*|долгосрочн\w*)\s+част\w+"
    r"(?:\s+(?:долгосрочн\w+|краткосрочн\w+))?"
    r"(?:\s+обязательств\w+)?"
    r"(?:\s+по\s+аренд\w+)?"
)


# Вводные слова и тире перед названием части не задают её срок и не снимают его.
_LEASE_INTRO = re.compile(
    r"^(?:"
    r"[-‐‑‒–—−]\s*"
    r"|включая\s*:?\s*"
    r"|из\s+них\s*:?\s*"
    r"|в\s+том\s+числе\s*:?\s*"
    r"|в\s+т\.\s*ч\.\s*"
    r"|including\s*:?\s*"
    r"|of\s+which\s*:?\s*"
    r"|o/w\s*"
    r")"
)


def _lease_subaccount_net(pieces) -> Decimal:
    long, short, deferred, adjustment = pieces
    return long + short - abs(deferred) - abs(adjustment)


def _historical_lease_kind(row: dict) -> str:
    key = _lease_kind(row)
    if key in _REQUIRED_SUBACCOUNTS:
        return key
    metadata = row.get("debt_row_metadata") or {}
    label = str(row.get("label") or metadata.get("label") or "").casefold()
    maturity = _lease_maturity(label)
    if maturity in _LEASE_MATURITIES:
        return maturity
    if _evidence(row).get("role") == "total" or re.search(
        r"\b(?:итог[о]?|всего|total)\b",
        label,
    ):
        return "total"
    if maturity == "ambiguous":
        return maturity
    hierarchy = {**row, **metadata} if metadata else row
    ancestor = _ancestor_lease_maturity(hierarchy)
    if ancestor in _LEASE_MATURITIES:
        return ancestor
    return "total"


def _without_lease_intro(text: str) -> str:
    current = text.lstrip()
    while True:
        cleared = _LEASE_INTRO.sub("", current, count=1)
        if cleared == current:
            return current
        current = cleared.lstrip()


def _ancestor_lease_maturity(row: dict) -> str | None:
    """Срок аренды по заголовку над строкой, а не по совпадающей подписи."""

    label = str(row.get("label") or "").casefold().strip()
    parent = row.get("parent_label")
    ancestors = _report_headings(row)
    if parent:
        ancestors = (*ancestors, str(parent))
    for heading in reversed(ancestors):
        folded = heading.casefold().strip()
        if not folded or folded == label:
            continue
        maturity = _lease_maturity(folded)
        if maturity in _LEASE_MATURITIES:
            return maturity
        if maturity is None and _LEASE_EXCLUDES_CURRENT.search(folded):
            return "long"
    return None


def _lease_maturity(text: str) -> str | None:
    # «Долгосрочные» в имени исходного обязательства не задают срок части.
    # «За вычетом текущей части» и excluding current portion — вторичные упоминания.
    # Вводный префикс снимаем до срока: иначе фраза части не с начала строки.
    # Фразу части вырезаем только когда она сама классифицировала строку.
    text = _without_lease_intro(text)
    text = _LEASE_EXCLUDED_PORTION.sub(" ", text)
    if _LEASE_BOTH_CURRENT.search(text):
        return "ambiguous"
    portion = _LEASE_CURRENT_PORTION.match(text.lstrip())
    text = _LEASE_CURRENT_PORTION.sub(" ", text)
    text = _without_lease_intro(text)
    russian = _RU_LEASE_PORTION.match(text.lstrip())
    if russian:
        text = _RU_LEASE_PORTION.sub(" ", text)
    portion_long = bool(russian and russian["term"].startswith("долгосроч"))
    liability_terms = {
        "long" if match["term"].startswith("non") else "short"
        for match in _LEASE_CURRENT.finditer(text)
    }
    long = (
        portion_long
        or "long" in liability_terms
        or "долгосроч" in text
        or re.search(r"\blong[-‐‑– ]term\b", text)
    )
    short = (
        bool(portion)
        or bool(russian and not portion_long)
        or "short" in liability_terms
        or "краткосроч" in text
        or re.search(r"\bshort[-‐‑– ]term\b", text)
    )
    if long and short:
        return "ambiguous"
    if long:
        return "long"
    return "short" if short else None


def _lease_subject(row: dict) -> str:
    """Предмет аренды без срока и без слов итога. Пустой предмет — та же аренда."""

    text = _LEASE_SUBJECT_NOISE.sub(" ", _label(_lease_hierarchy(row)))
    return " ".join(re.sub(r"[^0-9a-zа-я]+", " ", text).split())


def _lease_path(row: dict) -> tuple[str, ...]:
    hierarchy = _lease_hierarchy(row)
    text = str(hierarchy.get("label_path_text") or "")
    parts = [part.strip().casefold() for part in text.split("›") if part.strip()]
    if parts:
        return tuple(parts)
    label = str(hierarchy.get("label") or "").strip().casefold()
    parent = str(hierarchy.get("parent_label") or "").strip().casefold()
    if parent and label:
        return (parent, label)
    return (label,) if label else ()


def _part_of_total(part: dict, total: dict) -> bool:
    """Часть принадлежит итогу, если предмет тот же или строка лежит под ним."""

    if _lease_subject(part) == _lease_subject(total):
        return True
    part_path = _lease_path(part)
    total_path = _lease_path(total)
    return (
        len(part_path) > len(total_path) and part_path[: len(total_path)] == total_path
    )


def _lease_kind(row: dict) -> str:
    hierarchy = _lease_hierarchy(row)
    text = _label(hierarchy)
    for key, pattern in (
        ("1", r"76\s*\.\s*07\s*\.\s*1"),
        ("2", r"76\s*\.\s*07\s*\.\s*2"),
        ("5", r"76\s*\.\s*07\s*\.\s*5"),
        ("9", r"76\s*\.\s*07\s*\.\s*9"),
    ):
        if re.search(pattern, text):
            return key
    if _ancestor_lease_maturity(hierarchy) in _LEASE_MATURITIES:
        return "part"
    if "долгосроч" in text or "краткосроч" in text:
        return "part"
    return "total"


def _lease_source(rows: list[dict]) -> str:
    text = " ".join(_label(row) for row in rows)
    if "76" in text:
        return "76"
    if "8.1" in text or "наличие и движение обязательств" in text:
        return "note_8_1"
    return "balance_line"


def _confirmed_zero(bindings: list[dict]) -> bool:
    text = " ".join(_label(row) for row in bindings)
    note = "4.2" in text and "пользован" in text and "отсутств" in text
    exempt = "пункт 11" in text or "упрощен" in text
    return note and exempt


LEASE_BOTH_CURRENT = _LEASE_BOTH_CURRENT


LEASE_CURRENT = _LEASE_CURRENT


LEASE_CURRENT_DIVIDER = _LEASE_CURRENT_DIVIDER


LEASE_CURRENT_NOUN = _LEASE_CURRENT_NOUN


LEASE_CURRENT_PORTION = _LEASE_CURRENT_PORTION


LEASE_CURRENT_PREFIX = _LEASE_CURRENT_PREFIX


LEASE_EXCLUDED_PORTION = _LEASE_EXCLUDED_PORTION


LEASE_EXCLUDES_CURRENT = _LEASE_EXCLUDES_CURRENT


LEASE_INTRO = _LEASE_INTRO


LEASE_MATURITIES = _LEASE_MATURITIES


LEASE_SUBJECT_NOISE = _LEASE_SUBJECT_NOISE


REQUIRED_SUBACCOUNTS = _REQUIRED_SUBACCOUNTS


RU_LEASE_PORTION = _RU_LEASE_PORTION


ancestor_lease_maturity = _ancestor_lease_maturity


confirmed_zero = _confirmed_zero


historical_lease_kind = _historical_lease_kind


lease_kind = _lease_kind


lease_maturity = _lease_maturity


lease_path = _lease_path


lease_source = _lease_source


lease_subaccount_net = _lease_subaccount_net


lease_subject = _lease_subject


part_of_total = _part_of_total


without_lease_intro = _without_lease_intro

__all__ = [
    "LEASE_BOTH_CURRENT",
    "LEASE_CURRENT",
    "LEASE_CURRENT_DIVIDER",
    "LEASE_CURRENT_NOUN",
    "LEASE_CURRENT_PORTION",
    "LEASE_CURRENT_PREFIX",
    "LEASE_EXCLUDED_PORTION",
    "LEASE_EXCLUDES_CURRENT",
    "LEASE_INTRO",
    "LEASE_MATURITIES",
    "LEASE_SUBJECT_NOISE",
    "REQUIRED_SUBACCOUNTS",
    "RU_LEASE_PORTION",
    "ancestor_lease_maturity",
    "confirmed_zero",
    "historical_lease_kind",
    "lease_kind",
    "lease_maturity",
    "lease_path",
    "lease_source",
    "lease_subaccount_net",
    "lease_subject",
    "part_of_total",
    "without_lease_intro",
]
