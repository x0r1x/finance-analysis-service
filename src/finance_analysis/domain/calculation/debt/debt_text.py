"""debt text."""

from __future__ import annotations

import json
from decimal import Decimal

_FORM_CODES = frozenset({"1400", "1410", "1500", "1510", "1520", "510", "610"})


_BOUND = frozenset({"bound", "bound_with_warning"})


# Запас на дату. Нарастающий итог и чужая размерность в этот состав не входят.
_DATED_CONCEPTS = frozenset(
    {
        "borrowings_lt",
        "borrowings_st",
        "borrowings_total",
        "lease_liability",
        "finance_lease_liability",
        "operating_lease_liability",
    }
)


_LEASE_CONCEPTS = frozenset(
    {"lease_liability", "finance_lease_liability", "operating_lease_liability"}
)


def _period_record(ends: dict, axis, period_id=None) -> dict | None:
    """Период по оси. Старый вызов передавал только дату окончания."""

    if period_id is None:
        key = (axis.get("axis_id"), axis.get("period_id"))
    else:
        key = (axis, period_id)
    if key not in ends:
        return None
    found = ends[key]
    if isinstance(found, dict):
        return found
    return {"axis_id": key[0], "period_id": key[1], "period_end": found}


def _period_end(ends: dict, axis, period_id):
    record = _period_record(ends, axis, period_id)
    return None if record is None else record.get("period_end")


def _report_headings(row: dict) -> tuple[str, ...]:
    raw = row.get("label_path")
    if isinstance(raw, (list, tuple)) and all(isinstance(part, str) for part in raw):
        return tuple(raw)
    structured = row.get("label_path_json")
    if isinstance(structured, str):
        try:
            raw = json.loads(structured)
        except json.JSONDecodeError:
            raw = None
        if isinstance(raw, list) and all(isinstance(part, str) for part in raw):
            return tuple(raw)
    # В плоской проекции подпись может сама содержать разделитель.
    # Сначала удалить её целиком, и только потом делить путь предков.
    path = str(row.get("label_path_text") or "").rstrip()
    label = str(row.get("label") or "").rstrip()
    if not label or not path.endswith(label):
        return ()
    prefix = path[: -len(label)].rstrip()
    return tuple(prefix[:-1].split("›")) if prefix.endswith("›") else ()


def _lease_hierarchy(row: dict) -> dict:
    metadata = row.get("debt_row_metadata") or {}
    return {**row, **metadata} if metadata else row


def _label(row: dict) -> str:
    return (
        " ".join(
            str(row.get(key) or "")
            for key in ("label", "label_path_text", "parent_label")
        )
        .casefold()
        .replace("ё", "е")
    )


def _code(rows: list[dict]) -> str | None:
    for row in rows:
        evidence = _evidence(row)
        code = evidence.get("line_code")
        if code:
            return str(code)
    return None


def _evidence(row: dict) -> dict:
    raw = row.get("evidence")
    if isinstance(raw, dict):
        return raw
    text = row.get("evidence_json")
    if isinstance(text, str) and text:
        try:
            loaded = json.loads(text)
        except json.JSONDecodeError:
            return {}
        return loaded if isinstance(loaded, dict) else {}
    return {}


def _text(value: Decimal) -> str:
    return format(value, "f")


BOUND = _BOUND


DATED_CONCEPTS = _DATED_CONCEPTS


FORM_CODES = _FORM_CODES


LEASE_CONCEPTS = _LEASE_CONCEPTS


code = _code


evidence = _evidence


label = _label


lease_hierarchy = _lease_hierarchy


period_end = _period_end


period_record = _period_record


report_headings = _report_headings


text = _text

__all__ = [
    "BOUND",
    "DATED_CONCEPTS",
    "FORM_CODES",
    "LEASE_CONCEPTS",
    "code",
    "evidence",
    "label",
    "lease_hierarchy",
    "period_end",
    "period_record",
    "report_headings",
    "text",
]
