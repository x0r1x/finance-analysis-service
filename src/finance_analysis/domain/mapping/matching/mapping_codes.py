"""mapping codes."""

from __future__ import annotations

import re

from finance_analysis.domain.mapping.rows.structure import structure_pass
from finance_analysis.domain.periods import (
    GlossaryPackage,
    normalize_label,
)

from .mapping_types import Assignment

MATERIAL_SHARE = 0.05


# Белый список форм, коды баланса из каталога и подпись «стр. NNNN». Голое число вне каталога кодом не является.
_MARKED_LINE_CODE = re.compile(r"(?i)^ф\.\s*(\d+)\s*\(\s*(\d+)\s*\)$")


_MARKED_LINE_CODES = {
    ("5", "740"): "ф.5 (740)",
    ("2", "2330"): "ф.2 (2330)",
    ("2", "070"): "ф.2 (070)",
}


_STATED_LINE_CODE = re.compile(r"(?i)^(?:стр\.?|код|строка)\s*(\d{3,4})$")


_BALANCE_LINE_CODES = frozenset({"1400", "1410", "1500", "1510", "1520", "510", "610"})


# Коды сальдо и поступлений ОДДС. Голые 4123, 4224 и 4323 кодом не становятся:
# их узнаёт только явная подпись «стр. NNNN». Сальдо 4300 и платежи 4320 в каталог не входят.
_CASHFLOW_LINE_CODES = frozenset(
    {"4100", "4200", "4310", "4311", "4312", "4313", "4314", "4319"}
)


_STATEMENT_CODE = {
    "4100": ("cfo_statement", "total"),
    "4200": ("cfi_statement", "total"),
    "4310": ("financing_inflows", "total"),
    "4311": ("financing_inflows", "part"),
    "4312": ("financing_inflows", "part"),
    "4313": ("financing_inflows", "part"),
    "4314": ("financing_inflows", "part"),
    "4319": ("financing_inflows", "part"),
}


_SENIOR_CASH_CODE = {
    "4224": "senior_interest_paid",
    "4123": "senior_interest_paid",
    "4323": "senior_principal",
}


# Голые 4123, 4224, 4323 и внутренний номер формы (2330) кодом строки не становятся.
_PAGE_MARK_ONLY = frozenset(_SENIOR_CASH_CODE) | frozenset(
    digits for _form, digits in _MARKED_LINE_CODES
)


_SENIOR_MARKS = ("несубордин", "старш", "senior")


_JUNIOR_MARKS = (
    "субордин",
    "акционер",
    "участник",
    "учредител",
    "shareholder",
    "subordinated",
)


_LOCAL_CONCEPTS = frozenset({"opening_balance", "closing_balance", "ppe_purchases"})


_SENIOR_ADDITIVE = frozenset(
    {"senior_principal", "senior_interest_paid", "senior_fees", "senior_swaps"}
)


_SPECIAL_PRIMARY = (
    _LOCAL_CONCEPTS | _SENIOR_ADDITIVE | {"lease_liability", "financing_inflows"}
)


# Итог баланса живёт на листе баланса. Соседний отчёт с той же подписью его не забирает.
_BALANCE_HOME = frozenset(
    {"current_assets_total", "current_liabilities_total", "inventory"}
)


_FINANCING_TOTAL_LABELS = frozenset(
    {
        normalize_label("Financing inflows"),
        normalize_label("Gross financing inflows"),
        normalize_label("Поступления по финансовой деятельности"),
    }
)


_FINANCING_PART_LABELS = frozenset(
    {
        normalize_label("Proceeds from borrowings"),
        normalize_label("Получение кредитов и займов"),
    }
)


# Подпись, которая называет вид строки, а не статью. Точное совпадение после нормализации.
_HEADING_LABELS = frozenset(
    {
        "расчетный показатель",
        "финансовый показатель",
        "коэффициент",
        "показатель",
        "внеоборотные активы",
        "оборотные активы",
        "капитал и резервы",
        "долгосрочные обязательства",
        "краткосрочные обязательства",
        "обязательства краткосрочные",
        "рентабельность",
        "оборачиваемость",
        "ликвидность",
        "долговая нагрузка",
        "покрытие",
        "динамика выручки",
        "calculated indicator",
        "financial indicator",
        "ratio",
    }
)


def marked_line_code(value: object) -> str | None:
    """Код из белого списка форм, подписи «стр. NNNN» или кода баланса из каталога.

    Форма вне белого списка — не код, даже если число совпало с балансом.
    Голое число вне каталога кодом не является. Канон «стр. NNNN» снова проходит эту функцию.
    """

    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        text = str(value)
    elif isinstance(value, str):
        text = value.strip()
    else:
        return None
    match = _MARKED_LINE_CODE.match(text)
    if match is not None:
        return _MARKED_LINE_CODES.get((match.group(1), match.group(2)))
    stated = _STATED_LINE_CODE.match(text)
    if stated is not None:
        return f"стр. {stated.group(1)}"
    if text in _BALANCE_LINE_CODES or text in _CASHFLOW_LINE_CODES:
        return text
    return None


def is_local_binding(concept: str) -> bool:
    return concept in _LOCAL_CONCEPTS


def many_primaries_ok(concept: str, evidence: list[dict]) -> bool:
    """Старшие транши и доказанные части валового притока допускают суммирование."""

    if concept in _SENIOR_ADDITIVE:
        return True
    if concept != "financing_inflows":
        return False
    parts = {_financing_part(item) for item in evidence}
    return None not in parts and len(parts) == len(evidence)


def debt_seniority(row: dict) -> str:
    """Старший долг читается раньше субординированного: «несубординированный» содержит тот же корень."""

    text = _blob(row)
    if any(mark in text for mark in _SENIOR_MARKS):
        return "senior"
    if any(mark in text for mark in _JUNIOR_MARKS):
        return "subordinated"
    return "unknown"


def _stated_digits(code: str | None) -> str | None:
    if not code:
        return None
    if code.startswith("стр. "):
        digits = code.removeprefix("стр. ")
        return digits if digits.isdigit() else None
    return code if code.isdigit() else None


def _line_code_assignment(row: dict, glossary: GlossaryPackage) -> Assignment | None:
    """Код формы выбирает роль ОДДС. 4323 и 4224 без признака старшинства роль не получают.

    Голые 4100 и 4200 остаются сальдо отчёта. Явная подпись «стр.», «код» или
    «строка» этой таблицей не забирается: её читает глоссарий раздела.
    """

    raw = row.get("line_code")
    code = marked_line_code(raw)
    digits = _stated_digits(code)
    stated = isinstance(raw, str) and _STATED_LINE_CODE.match(raw.strip()) is not None
    if digits in _STATEMENT_CODE and not stated:
        concept, role = _STATEMENT_CODE[digits]
        return _coded_assignment(row, glossary, concept, code or digits, role)
    if digits in _SENIOR_CASH_CODE and debt_seniority(row) == "senior":
        return _coded_assignment(
            row, glossary, _SENIOR_CASH_CODE[digits], code or digits, "part"
        )
    return None


def _coded_assignment(
    row: dict, glossary: GlossaryPackage, concept: str, code: str, role: str
) -> Assignment | None:
    spec = glossary.concepts.get(concept)
    if spec is None:
        return None
    label = str(row.get("label") or "")
    if not structure_pass(row, spec, label=label or code):
        return None
    return Assignment(
        concept,
        "bound",
        "inferred",
        True,
        label or code,
        "normal",
        None,
        {"line_code": code, "flow_role": role, "match_strength": "line_code"},
    )


def _financing_part(evidence: dict) -> str | None:
    if evidence.get("flow_role") != "part":
        return None
    digits = _stated_digits(
        marked_line_code(evidence.get("line_code") or evidence.get("flow_part_code"))
    )
    if digits is not None and _STATEMENT_CODE.get(digits) == (
        "financing_inflows",
        "part",
    ):
        return digits
    return None


def _financing_role_evidence(row: dict) -> dict:
    label = str(row.get("label") or "")
    code = marked_line_code(row.get("line_code")) or marked_line_code(label)
    digits = _stated_digits(code)
    if digits in _STATEMENT_CODE and _STATEMENT_CODE[digits][0] == "financing_inflows":
        return {"flow_role": _STATEMENT_CODE[digits][1], "line_code": code}
    name = normalize_label(label)
    if name in _FINANCING_TOTAL_LABELS:
        return {"flow_role": "total"}
    if name in _FINANCING_PART_LABELS:
        return {"flow_role": "part", "flow_part_code": "4311"}
    return {}


def _blob(row: dict) -> str:
    parts = [
        str(row.get("label") or ""),
        str(row.get("parent_label") or ""),
        str(row.get("label_path_text") or ""),
    ]
    path = row.get("label_path")
    if isinstance(path, (list, tuple)):
        parts.extend(str(item) for item in path)
    return " ".join(parts).casefold().replace("ё", "е")


def _needs_page_mark(value: object) -> bool:
    digits = _registry_digits(value)
    return bool(digits and digits in _PAGE_MARK_ONLY)


def _registry_digits(value: object) -> str | None:
    """Цифры кода строки: число, «1170» или «стр. 1170». Чужой текст — не код."""

    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        text = str(value)
    elif isinstance(value, str):
        text = value.strip()
    else:
        return None
    stated = _STATED_LINE_CODE.match(text)
    if stated is not None:
        return stated.group(1)
    if text.isdigit() and 3 <= len(text) <= 4:
        return text
    return None


def _not_a_line(row: dict, periods: dict | None) -> bool:
    """Структурный заголовок без числа, формулы и периода.

    Имя листа предпосылок строку не снимает: иначе модельный кандидат
    её уже не видит.
    """

    if row.get("formula") or row.get("has_formula"):
        return False
    series = (periods or {}).get(row.get("row_key")) or (periods or {}).get(
        row.get("binding_key")
    )
    if series:
        return False
    return normalize_label(str(row.get("label") or "")) in _HEADING_LABELS


BALANCE_HOME = _BALANCE_HOME


BALANCE_LINE_CODES = _BALANCE_LINE_CODES


CASHFLOW_LINE_CODES = _CASHFLOW_LINE_CODES


FINANCING_PART_LABELS = _FINANCING_PART_LABELS


FINANCING_TOTAL_LABELS = _FINANCING_TOTAL_LABELS


HEADING_LABELS = _HEADING_LABELS


JUNIOR_MARKS = _JUNIOR_MARKS


LOCAL_CONCEPTS = _LOCAL_CONCEPTS


MARKED_LINE_CODE = _MARKED_LINE_CODE


MARKED_LINE_CODES = _MARKED_LINE_CODES


PAGE_MARK_ONLY = _PAGE_MARK_ONLY


SENIOR_ADDITIVE = _SENIOR_ADDITIVE


SENIOR_CASH_CODE = _SENIOR_CASH_CODE


SENIOR_MARKS = _SENIOR_MARKS


SPECIAL_PRIMARY = _SPECIAL_PRIMARY


STATED_LINE_CODE = _STATED_LINE_CODE


STATEMENT_CODE = _STATEMENT_CODE


blob = _blob


coded_assignment = _coded_assignment


financing_part = _financing_part


financing_role_evidence = _financing_role_evidence


line_code_assignment = _line_code_assignment


needs_page_mark = _needs_page_mark


not_a_line = _not_a_line


registry_digits = _registry_digits


stated_digits = _stated_digits

__all__ = [
    "BALANCE_HOME",
    "BALANCE_LINE_CODES",
    "CASHFLOW_LINE_CODES",
    "FINANCING_PART_LABELS",
    "FINANCING_TOTAL_LABELS",
    "HEADING_LABELS",
    "JUNIOR_MARKS",
    "LOCAL_CONCEPTS",
    "MARKED_LINE_CODE",
    "MARKED_LINE_CODES",
    "MATERIAL_SHARE",
    "PAGE_MARK_ONLY",
    "SENIOR_ADDITIVE",
    "SENIOR_CASH_CODE",
    "SENIOR_MARKS",
    "SPECIAL_PRIMARY",
    "STATED_LINE_CODE",
    "STATEMENT_CODE",
    "blob",
    "coded_assignment",
    "financing_part",
    "financing_role_evidence",
    "line_code_assignment",
    "needs_page_mark",
    "not_a_line",
    "registry_digits",
    "stated_digits",
]
