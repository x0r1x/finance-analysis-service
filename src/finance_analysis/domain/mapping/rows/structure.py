"""Жёсткий отсев стадии 4. Модуль не импортирует matching."""

from __future__ import annotations

import json
import re

from finance_analysis.domain.periods import label_scan, normalize_label, peel

_NOT_MONEY = frozenset({"%", "percent", "rate", "ratio", "x", "count", "years", "date"})
_MONEY = frozenset({"money", "price"})
_DAY_UNITS = frozenset({"day", "days", "дн", "день", "дня", "дней"})
_TURNOVER_LABEL = re.compile(r"\b(?:оборачиваемост\w*|turnover)\b", re.IGNORECASE)


def structure_failures(row: dict, concept, *, label: str) -> tuple[str, ...]:
    """Коды жёсткого отсева стадии 4. Пустой кортеж — та же проверка, что `structure_pass`.

    Вероятность по-прежнему обнуляется в калибраторе. Здесь только имена причин.
    """

    found: list[str] = []
    unit = str(row.get("unit_decision") or row.get("unit") or "").lower()
    if concept.unit == "money" and ("%" in label or unit in _NOT_MONEY):
        found.append("unit_mismatch")
    if concept.unit == "ratio" and unit in _MONEY:
        found.append("unit_mismatch")
    if concept.id == "inventory":
        failure = _inventory_failure(row, label, unit)
        if failure:
            found.append(failure)
    if (
        concept.id == "working_capital"
        and normalize_label(label) in {"working capital", "оборотный капитал"}
        and "ЧОК" not in peel(label).abbrevs
    ):
        found.append("negative_label")
    scanned = label_scan(label)
    if any(label_scan(item) in scanned for item in concept.negative):
        found.append("negative_label")
    return tuple(found)


def _inventory_failure(row: dict, label: str, unit: str) -> str | None:
    context = " ".join(
        (
            *label_path(row),
            str(row.get("parent_label") or ""),
            str(row.get("label_path_text") or ""),
        )
    )
    if unit.strip(". ") in _DAY_UNITS or _TURNOVER_LABEL.search(f"{label} {context}"):
        return "unit_mismatch"
    return None


def structure_pass(row: dict, concept, *, label: str) -> bool:
    """Стадия 4: единица, отсев %-строк и отрицательных меток понятия."""

    return not structure_failures(row, concept, label=label)


def label_path(row: dict) -> tuple[str, ...]:
    raw = row.get("label_path")
    if isinstance(raw, (list, tuple)):
        return tuple(str(part) for part in raw)
    text = row.get("label_path_json")
    if not isinstance(text, str) or not text:
        return ()
    try:
        found = json.loads(text)
    except json.JSONDecodeError:
        return ()
    if not isinstance(found, list):
        return ()
    return tuple(str(part) for part in found)
