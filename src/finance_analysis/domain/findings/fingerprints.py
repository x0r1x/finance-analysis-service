"""Отпечаток находки и номер оси на листе."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable

from finance_analysis.domain.book import SEP

_AXIS = re.compile(r"^(?P<sheet>.*)!r(?P<row>\d+)$")


def fingerprint(
    code: str, subject: str, period_key_base: str, marker: str, axis_ordinal: str
) -> str:
    """sha1(code › binding_key › period_key_base › marker › axis_ordinal), §6.1."""

    material = SEP.join([code, subject, period_key_base, marker, axis_ordinal])
    return hashlib.sha1(material.encode("utf-8")).hexdigest()


def axis_ordinals(axis_ids: Iterable[str]) -> dict[str, int]:
    """Номер оси среди осей своего листа по строке шапки.

    `axis_id` = `Лист!rN` смещается при вставке строк выше шапки, а порядок
    осей на листе нет. Ось вне шаблона получает номер по алфавиту.
    """

    by_sheet: dict[str, list[tuple[int, str]]] = {}
    for axis_id in set(axis_ids):
        matched = _AXIS.fullmatch(axis_id)
        sheet, row = (
            (matched.group("sheet"), int(matched.group("row")))
            if matched
            else (axis_id, 0)
        )
        by_sheet.setdefault(sheet, []).append((row, axis_id))
    ordinals = {}
    for items in by_sheet.values():
        for ordinal, (_row, axis_id) in enumerate(sorted(items)):
            ordinals[axis_id] = ordinal
    return ordinals
