"""period labels."""

from __future__ import annotations

import json
import re
from collections.abc import Callable

from finance_analysis.domain.periods.glossary import (
    label_features,
    label_scan,
)

_YTD = ("нарастающим итогом", "накопленным итогом", "с начала года")


_LTM = ("last 12 months", "за 12 месяцев")


_LTM_WORD = re.compile(r"(?<!\w)ltm(?!\w)")


def _label_forces_period(label: str) -> bool:
    """Хвост «за квартал» или «за период» оставляет `period`. Формула его не отменяет.

    Хвост «за год» таким запретом не является: нарастающий итог по формуле
    при нём сохраняется.
    """

    feature = label_features(label).period
    if not feature or _phrase_ltm(feature):
        return False
    folded = label_scan(feature)
    tails = {
        label_scan(item) for item in ("за кв.", "за кв", "за квартал", "за период")
    }
    return folded in tails


def _label_ltm(label: str) -> bool:
    feature = label_features(label).period
    if feature and _phrase_ltm(feature):
        return True
    return _phrase_ltm(label)


def _phrase_ltm(text: str) -> bool:
    folded = label_scan(text)
    if any(phrase in folded for phrase in _LTM):
        return True
    return _LTM_WORD.search(folded) is not None


def _phrase_ytd(text: str) -> bool:
    """Фраза нарастающего итога заканчивает заголовок. Дальше допустимо только «за год».

    Скобки и слова «указан» или «указаны» перед фразой заголовок не отменяют.
    Продолжение вроде «проекта» фразу не включает.
    """

    folded = label_scan(text)
    for phrase in _YTD:
        start = 0
        while True:
            index = folded.find(phrase, start)
            if index < 0:
                break
            before = index == 0 or not folded[index - 1].isalnum()
            after = _ytd_tail(folded[index + len(phrase) :])
            if before and after in {"", "за год"}:
                return True
            start = index + len(phrase)
    return False


def _ytd_tail(text: str) -> str:
    """Хвост заголовка без скобок и знаков препинания."""

    cleaned = re.sub(r"[()\[\]«»\"'.,;:]", "", text)
    return re.sub(r"\s+", " ", cleaned).strip()


def apply_block_titles(rows: list[dict]) -> None:
    """Пишет заголовок блока в путь fact-строк под ним до следующего заголовка.

    Заголовок стоит отдельной строкой: объединённая ячейка над блоком, текст
    в столбце A или B, первые строки листа. Если в нём есть фраза нарастающего
    итога, она доходит до способа показа каждой fact-строки ниже. Следующий
    заголовок блока эту фразу закрывает. Привязка по `binding_key` не меняется.
    """

    grouped: dict[str, list[dict]] = {}
    for row in rows:
        grouped.setdefault(str(row.get("sheet") or ""), []).append(row)
    for sheet_rows in grouped.values():
        sheet_rows.sort(
            key=lambda item: int(item.get("row_num") or item.get("row") or 0)
        )
        current: str | None = None
        block_id: str | None = None
        for row in sheet_rows:
            if _is_block_title(row) and not _intermediate_heading(row, block_id):
                label = str(row.get("label") or "")
                if _phrase_ytd(label):
                    current = label
                    block_id = str(row.get("block_id") or "") or None
                else:
                    current = None
                    block_id = None
                continue
            if (
                row.get("kind") != "fact"
                or not current
                or _phrase_ytd(_row_header(row))
            ):
                continue
            path = _path(row)
            if any(_phrase_ytd(part) for part in path):
                continue
            extended = [*path, current]
            row["label_path"] = extended
            row["label_path_json"] = json.dumps(extended, ensure_ascii=False)
            if not row.get("parent_label"):
                row["parent_label"] = current


def _is_block_title(row: dict) -> bool:
    """Строка без чисел с подписью открывает или закрывает блок."""

    if row.get("kind") == "fact":
        return False
    return bool(str(row.get("label") or "").strip())


def _intermediate_heading(row: dict, block_id: str | None) -> bool:
    """Промежуточный итог внутри блока не закрывает заголовок блока.

    Свой `label_path` строки на это не влияет: заголовок действует до следующего
    заголовка блока. Вложенный заголовок — это отступ, непустой путь или тот же
    `block_id`, что у открытого блока.
    """

    if _phrase_ytd(str(row.get("label") or "")):
        return False
    if int(row.get("indent") or 0) > 0 or _path(row):
        return True
    own = str(row.get("block_id") or "") or None
    return bool(block_id) and own == block_id


def _header_ytd(row: dict) -> bool:
    """Фраза нарастающего итога ищется в каждой части пути, а не в склеенной строке.

    Хвост после фразы допускается только пустым или «за год». Склейка
    «за год › следующий заголовок» этот хвост ломает, хотя часть пути фразу содержит.
    """

    return any(_phrase_ytd(part) for part in _header_parts(row))


def _header_parts(row: dict) -> list[str]:
    raw = [row.get("sheet"), row.get("parent_label"), *_path(row)]
    parts: list[str] = []
    for item in raw:
        if not item:
            continue
        parts.extend(piece.strip() for piece in str(item).split("›") if piece.strip())
    return parts


def _row_header(row: dict) -> str:
    """Заголовок листа и раздела. Колонка сюда не входит: она относится только к себе."""

    parts = [row.get("sheet"), row.get("parent_label")]
    parts.extend(_path(row))
    return " ".join(str(part) for part in parts if part)


def _column_headers(series: dict | None, calendar: dict | None) -> list[str]:
    headers = []
    for key in series or {}:
        meta = (calendar or {}).get(key) or {}
        headers.append(str(meta.get("header_text") or ""))
    return headers


def _columns_agree(headers: list[str], phrase: Callable[[str], bool]) -> bool:
    """Способ показа колонки ставится строке, только если все числовые колонки совпали."""

    if not headers or any(not text for text in headers):
        return False
    return all(phrase(text) for text in headers)


def _path(row: dict) -> list[str]:
    path = row.get("label_path")
    if isinstance(path, list):
        return [str(item) for item in path]
    raw = row.get("label_path_json")
    if not isinstance(raw, str) or not raw:
        return []
    try:
        loaded = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if isinstance(loaded, list):
        return [str(item) for item in loaded]
    return []


LTM = _LTM


LTM_WORD = _LTM_WORD


YTD = _YTD


column_headers = _column_headers


columns_agree = _columns_agree


header_parts = _header_parts


header_ytd = _header_ytd


intermediate_heading = _intermediate_heading


is_block_title = _is_block_title


label_forces_period = _label_forces_period


label_ltm = _label_ltm


path = _path


phrase_ltm = _phrase_ltm


phrase_ytd = _phrase_ytd


row_header = _row_header


ytd_tail = _ytd_tail

__all__ = [
    "LTM",
    "LTM_WORD",
    "YTD",
    "column_headers",
    "columns_agree",
    "header_parts",
    "header_ytd",
    "intermediate_heading",
    "is_block_title",
    "label_forces_period",
    "label_ltm",
    "path",
    "phrase_ltm",
    "phrase_ytd",
    "row_header",
    "ytd_tail",
]
