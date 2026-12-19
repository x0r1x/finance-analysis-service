"""glossary labels."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

# Хвостовые куски сравнения (§5.2). Список замкнутый: новая форма — новое правило и тест.
_PERIODS = (
    re.compile(r"(?i)[\s,]+(за\s+кв\.?)$"),
    re.compile(r"(?i)[\s,]+(за\s+квартал)$"),
    re.compile(r"(?i)[\s,]+(за\s+год)$"),
    re.compile(r"(?i)[\s,]+(за\s+период)$"),
    re.compile(r"(?i)[\s,]+(last\s+12\s+months)$"),
    re.compile(r"(?i)[\s,]+(ltm)$"),
)


# Хвост итога. Текст после маркера — расшифровка, его этот шаблон не снимает.
_INCLUSION = (
    re.compile(
        r"(?i)[\s,;:]+((?:в\s+т\s*\.?\s*ч\s*\.?|в\s+том\s+числе|из\s+них)(?:\s*[,:;.]+\s*)*)$"
    ),
)


_UNITS = (
    re.compile(r"(?i)[\s,]+((?:тыс|млн|млрд)\.?\s*руб\.?)$"),
    re.compile(r"(?i),\s*(руб\.?)$"),
    re.compile(r"(?i)[\s,]+(%)$"),
    re.compile(r"(?i)\s*(\$\s*'?\s*0{3})$"),
    re.compile(r"(?i)[\s,]+((?:usd|eur|gbp|rub)\s*'?\s*(?:k|000))$"),
    re.compile(r"(?i)[\s,]+(k[£€$])$"),
    re.compile(r"(?i)\s*([£€]\s*'?\s*0{3})$"),
)


_PAREN = re.compile(r"\s*\(([^()]*)\)\s*$")


_INSTRUCTION = re.compile(r"(?i)[,;]?\s*(?:укажите|введите)\b.*$")


_PERIOD_INNER = re.compile(
    r"(?i)^(?:last\s+12\s+months|ltm|за\s+кв\.?|за\s+квартал|за\s+год|за\s+период)$"
)


_UNIT_INNER = re.compile(
    r"(?i)^(?:(?:тыс|млн|млрд)\.?\s*руб\.?|руб\.?|%|\$\s*'?\s*0{3}|(?:usd|eur|gbp|rub)\s*'?\s*(?:k|000)|k[£€$]|[£€$]\s*'?\s*0{3})$"
)


_ABBREV = re.compile(r"^[A-ZА-ЯЁ][A-ZА-ЯЁ0-9.]{1,14}$")


_CODE = re.compile(r"^\d{3,4}$")


_TOKEN = re.compile(r"[^\W\d_]+|\d+|%")


# Код формы в начале или в конце подписи. Год и чужое число кодом не становятся:
# их нет среди скрытых меток ровно одного понятия.
_LEADING_LINE = re.compile(r"(?i)^(?:стр\.?\s+)?(\d{4})(?:\s+|\.\s*)(\S.*)$")


_TRAILING_LINE = re.compile(r"(?i)^(\S.*?)(?:\s+|\.\s*)(?:стр\.?\s+)?(\d{4})$")


_LINE_FILLER = frozenset({"строка", "код", "стр", "line", "code"})


@dataclass(frozen=True)
class _Peeled:
    body: str
    unit: str | None
    period: str | None
    abbrevs: tuple[str, ...]
    codes: tuple[str, ...] = ()
    stem: bool = False


@dataclass(frozen=True)
class LabelFeatures:
    """Единица и период, снятые с хвоста подписи. Пусто, если хвоста не было."""

    unit: str | None = None
    period: str | None = None


def _clean(fragment: str) -> str:
    return re.sub(r"\s+", " ", fragment).strip(" ,")


def _suffix(
    body: str, patterns: tuple[re.Pattern[str], ...], kind: str
) -> tuple[str, str, str] | None:
    for pattern in patterns:
        match = pattern.search(body)
        if match is None:
            continue
        fragment = _clean(match.group(1))
        rest = body[: match.start()].rstrip(" ,")
        if fragment and len(rest) < len(body):
            return kind, fragment, rest
    return None


def _paren(body: str) -> tuple[str, str, str] | None:
    match = _PAREN.search(body)
    if match is None:
        return None
    inner = _clean(match.group(1))
    rest = body[: match.start()].rstrip(" ,")
    if not inner or len(rest) >= len(body):
        return None
    if _PERIOD_INNER.match(inner):
        return "period", inner, rest
    if _UNIT_INNER.match(inner):
        return "unit", inner, rest
    if _ABBREV.match(inner):
        return "abbrev", inner, rest
    if _CODE.match(inner):
        return "code", inner, rest
    return "drop", inner, rest


def inclusion_total_head(text: str) -> str | None:
    """Голова итога перед хвостовым «в т.ч.», «в том числе» или «из них».

    Маркер в начале или текст после него — расшифровка, не итог. Пустая
    голова тоже не итог.
    """

    body = unicodedata.normalize("NFC", text or "").strip()
    cut = _suffix(body, _INCLUSION, "inclusion")
    if cut is None:
        return None
    _kind, _fragment, rest = cut
    return rest or None


def _strip_instruction(text: str) -> str:
    """Снимает хвост «укажите …» или «введите …». Подпись целиком не стирает."""

    match = _INSTRUCTION.search(text)
    if match is None or match.start() == 0:
        return text
    return text[: match.start()].strip(" ,;")


def _peel(text: str) -> _Peeled:
    body = unicodedata.normalize("NFC", _strip_instruction(text)).strip()
    units: list[str] = []
    periods: list[str] = []
    abbrevs: list[str] = []
    codes: list[str] = []
    stem = False
    while body:
        cut = (
            _suffix(body, _PERIODS, "period")
            or _suffix(body, _UNITS, "unit")
            or _paren(body)
        )
        if cut is None:
            break
        kind, fragment, rest = cut
        if kind == "period":
            periods.append(fragment)
        elif kind == "unit":
            units.append(fragment)
        elif kind == "abbrev":
            abbrevs.append(fragment)
        elif kind == "code":
            codes.append(fragment)
        elif kind == "drop":
            stem = True
        body = rest
    return _Peeled(
        body,
        " ".join(reversed(units)) or None,
        " ".join(reversed(periods)) or None,
        tuple(reversed(abbrevs)),
        tuple(reversed(codes)),
        stem,
    )


peel = _peel


def _plural(word: str) -> str:
    # Простое -s. Аббревиатура из заглавных и короткое слово без двух гласных не режутся (CFADS).
    folded = word.casefold()
    if (
        len(word) < 5
        or not folded.endswith("s")
        or folded.endswith("ss")
        or word.isupper()
    ):
        return word
    if sum(char in "aeiouy" for char in folded) < 2:
        return word
    return word[:-1]


def _fold(text: str) -> str:
    parts = []
    for token in _TOKEN.findall(unicodedata.normalize("NFC", text)):
        if token.isascii() and token.isalpha():
            token = _plural(token)
        parts.append(token)
    return " ".join(parts).casefold().replace("ё", "е")


fold = _fold


def label_keys(text: str) -> tuple[str, ...]:
    """Ключи точного сравнения: тело метки и аббревиатуры из хвостовых скобок."""

    peeled = _peel(text)
    keys: list[str] = []
    body = _fold(peeled.body)
    if body:
        keys.append(body)
    for abbrev in peeled.abbrevs:
        key = _fold(abbrev)
        if key and key not in keys:
            keys.append(key)
    for code in peeled.codes:
        key = _fold(code)
        if key and key not in keys:
            keys.append(key)
    return tuple(keys)


def normalize_label(text: str) -> str:
    """Поле сравнения. Исходная метка хранится как ввели."""

    keys = label_keys(text)
    return keys[0] if keys else ""


def label_surface(text: str) -> str:
    """Идентичность метки и поиск: NFC и casefold, без среза хвоста."""

    return unicodedata.normalize("NFC", text).strip().casefold()


def label_phrase(item: object) -> str | None:
    """Текст метки. Строка остаётся собой. Объект `{text, ambiguous}` отдаёт фразу."""

    if isinstance(item, str) and item:
        return item
    if isinstance(item, dict):
        text = item.get("text")
        if isinstance(text, str) and text:
            return text
    return None


def label_scan(text: str) -> str:
    """Сырой текст для negative: NFC, casefold, ё→е. Хвост не срезается."""

    return label_surface(text).replace("ё", "е")


def label_features(text: str) -> LabelFeatures:
    peeled = _peel(text)
    return LabelFeatures(peeled.unit, peeled.period)


# Основа цены — свойство привязки, не отдельное понятие. Список замкнутый.
_PRICE_TERM = {
    "real": "real",
    "real terms": "real",
    "nominal": "nominal",
    "nominal terms": "nominal",
}


_ANY_PAREN = re.compile(r"\(([^()]*)\)")


# Общая метка кейса. Слово вне списка метку общей не делает.
_CASE_WORD = frozenset(
    {
        "mid",
        "low",
        "high",
        "base",
        "central",
        "upside",
        "downside",
        "applied",
        "case",
        "scenario",
    }
)


def stated_price_terms(text: str) -> str | None:
    """Возвращает `real` или `nominal`, если скобки называют одну основу.

    `text` — метка строки или заголовок раздела. Смотрятся только скобки.
    `real`, `real terms`, `nominal` и `nominal terms` — закрытый список.
    Две разные основы в одной подписи ничего не выбирают.
    """

    found: list[str] = []
    for match in _ANY_PAREN.finditer(text or ""):
        key = " ".join(label_scan(match.group(1)).split())
        term = _PRICE_TERM.get(key)
        if term and term not in found:
            found.append(term)
    if len(found) == 1:
        return found[0]
    return None


def generic_case_label(text: str) -> bool:
    """Сообщает, что метка — только слова кейса, без своего экономического имени.

    `text` — подпись строки. Хвост в скобках, единица и период снимаются.
    Остаток должен целиком состоять из `mid`, `low`, `high`, `base`, `central`,
    `upside`, `downside`, `applied`, `case` или `scenario`. Пустая метка и
    слово вроде «inflation» сюда не входят.
    """

    words = [label_scan(token) for token in _TOKEN.findall(_peel(text or "").body)]
    return bool(words) and all(word in _CASE_WORD for word in words)


ABBREV = _ABBREV


ANY_PAREN = _ANY_PAREN


CASE_WORD = _CASE_WORD


CODE = _CODE


INCLUSION = _INCLUSION


INSTRUCTION = _INSTRUCTION


LEADING_LINE = _LEADING_LINE


LINE_FILLER = _LINE_FILLER


PAREN = _PAREN


PERIODS = _PERIODS


PERIOD_INNER = _PERIOD_INNER


PRICE_TERM = _PRICE_TERM


Peeled = _Peeled


TOKEN = _TOKEN


TRAILING_LINE = _TRAILING_LINE


UNITS = _UNITS


UNIT_INNER = _UNIT_INNER


clean = _clean


fold = _fold


paren = _paren


peel = _peel


plural = _plural


strip_instruction = _strip_instruction


suffix = _suffix

__all__ = [
    "ABBREV",
    "ANY_PAREN",
    "CASE_WORD",
    "CODE",
    "INCLUSION",
    "INSTRUCTION",
    "LEADING_LINE",
    "LINE_FILLER",
    "PAREN",
    "PERIODS",
    "PERIOD_INNER",
    "PRICE_TERM",
    "TOKEN",
    "TRAILING_LINE",
    "UNITS",
    "UNIT_INNER",
    "Peeled",
    "clean",
    "fold",
    "paren",
    "peel",
    "plural",
    "strip_instruction",
    "suffix",
]
