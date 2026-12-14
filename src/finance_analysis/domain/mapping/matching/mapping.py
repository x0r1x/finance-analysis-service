"""Привязка строки к понятию: правила, признаки моделей, калибровка и NIL (§5.5, §5.6, §5.10.1)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from decimal import Decimal

from finance_analysis.domain.mapping.matching.calibration import (
    Calibrator,
    Thresholds,
    heuristic_probability,
)
from finance_analysis.domain.mapping.matching.candidates import Candidate, RowEvidence
from finance_analysis.domain.mapping.rows.binding_evidence import (
    depreciation_evidence_error,
    stamped_depreciation_evidence,
)
from finance_analysis.domain.mapping.rows.components import (
    component_records,
    debt_instrument,
    scenario_of,
)
from finance_analysis.domain.mapping.rows.references import (
    blank_series,
    link_target,
    values_match,
)
from finance_analysis.domain.model_types import sheet_name_key
from finance_analysis.domain.periods import (
    GlossaryPackage,
    LabelHit,
    PeriodBasisResolver,
    apply_block_titles,
    covered_months,
    generic_case_label,
    grain_span,
    inclusion_total_head,
    label_scan,
    label_surface,
    normalize_label,
    stated_price_terms,
)
from finance_analysis.domain.periods import fold as _fold
from finance_analysis.domain.periods import peel as _peel

MATERIAL_SHARE = 0.05
_NOT_MONEY = frozenset({"%", "percent", "rate", "ratio", "x", "count", "years", "date"})
_MONEY = frozenset({"money", "price"})
_DAY_UNITS = frozenset({"day", "days", "дн", "день", "дня", "дней"})
_TURNOVER_LABEL = re.compile(r"\b(?:оборачиваемост\w*|turnover)\b", re.IGNORECASE)
MODEL_LABEL = "model:"
AGREE_SHARE = Decimal("0.8")
_HUMAN = frozenset({"concept.set", "concept.confirmed"})
OPERATING_PROFIT_MEANING = "model"
_OPERATING_PROFIT_REVIEW = (
    "needs review: привязка operating_profit сделана при прежнем смысле. "
    "Она сохраняется и не переносится на другое понятие. "
    "Подтверждение текущего смысла снимает пометку."
)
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
_CASHFLOW_LINE_CODES = frozenset({"4100", "4200", "4310", "4311", "4312", "4313", "4314", "4319"})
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
_SENIOR_CASH_CODE = {"4224": "senior_interest_paid", "4123": "senior_interest_paid", "4323": "senior_principal"}
# Голые 4123, 4224, 4323 и внутренний номер формы (2330) кодом строки не становятся.
_PAGE_MARK_ONLY = frozenset(_SENIOR_CASH_CODE) | frozenset(digits for _form, digits in _MARKED_LINE_CODES)
_SENIOR_MARKS = ("несубордин", "старш", "senior")
_JUNIOR_MARKS = ("субордин", "акционер", "участник", "учредител", "shareholder", "subordinated")
_LOCAL_CONCEPTS = frozenset({"opening_balance", "closing_balance", "ppe_purchases"})
_SENIOR_ADDITIVE = frozenset({"senior_principal", "senior_interest_paid", "senior_fees", "senior_swaps"})
_SPECIAL_PRIMARY = _LOCAL_CONCEPTS | _SENIOR_ADDITIVE | {"lease_liability", "financing_inflows"}
# Итог баланса живёт на листе баланса. Соседний отчёт с той же подписью его не забирает.
_BALANCE_HOME = frozenset({"current_assets_total", "current_liabilities_total", "inventory"})
_FINANCING_TOTAL_LABELS = frozenset(
    {
        normalize_label("Financing inflows"),
        normalize_label("Gross financing inflows"),
        normalize_label("Поступления по финансовой деятельности"),
    }
)
_FINANCING_PART_LABELS = frozenset(
    {normalize_label("Proceeds from borrowings"), normalize_label("Получение кредитов и займов")}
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
        return _coded_assignment(row, glossary, _SENIOR_CASH_CODE[digits], code or digits, "part")
    return None


def _coded_assignment(row: dict, glossary: GlossaryPackage, concept: str, code: str, role: str) -> Assignment | None:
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
    digits = _stated_digits(marked_line_code(evidence.get("line_code") or evidence.get("flow_part_code")))
    if _STATEMENT_CODE.get(digits) == ("financing_inflows", "part"):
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


# Короткие роли графика. Точное тело подписи, не подстрока. Глоссарий их не публикует.
_SCHEDULE_LABELS = {
    "начальный остаток": ("opening_balance", "opening"),
    "остаток на начало": ("opening_balance", "opening"),
    "входящий остаток": ("opening_balance", "opening"),
    "конечный остаток": ("closing_balance", "closing"),
    "остаток на конец": ("closing_balance", "closing"),
    "исходящий остаток": ("closing_balance", "closing"),
    "привлечение": ("financing_inflows", "draw"),
    "выборка": ("financing_inflows", "draw"),
    "drawdown": ("financing_inflows", "draw"),
    "disbursement": ("financing_inflows", "draw"),
    "погашение": ("principal", "repayment"),
    "repayment": ("principal", "repayment"),
}
_DEBT_SHEET_WORDS = frozenset({"debt", "долг"})


def _schedule_label(label: str) -> tuple[str, str] | None:
    body = normalize_label(label)
    found = _SCHEDULE_LABELS.get(body)
    if found is not None:
        return found
    return _schedule_inside(body)


def _schedule_inside(body: str) -> tuple[str, str] | None:
    """Остаток и получение внутри длинной подписи. Точное тело по-прежнему выше.

    «Остаток … на начало периода» и «остаток … на конец периода» — роли графика.
    Денежный остаток отчёта сюда не входит. Получение займов или кредитов —
    привлечение. Погашение этим правилом не становится.
    """

    if not body or "денежн" in body:
        return None
    for tail, concept, role in (
        ("на начало периода", "opening_balance", "opening"),
        ("на конец периода", "closing_balance", "closing"),
    ):
        at = f" {body} ".find(f" {tail} ")
        if at < 0:
            continue
        head = body[:at]
        if any(word.startswith("остат") for word in re.findall(r"[^\W\d_]+", head)):
            return concept, role
    words = re.findall(r"[^\W\d_]+", body)
    receipt = any(word.startswith("получен") for word in words)
    borrowing = any(
        not word.startswith(("кредитор", "kreditor"))
        and word.startswith(("заем", "займ", "кредит"))
        for word in words
    )
    if receipt and borrowing and not _interest_amount(words) and not _charge_object(words):
        return "financing_inflows", "draw"
    return None


def _debt_named_sheet(name: str) -> bool:
    if debt_instrument(name):
        return True
    words = {word for word in re.findall(r"[^\W\d_]+", label_scan(name))}
    return bool(words & _DEBT_SHEET_WORDS)


def _schedule_home(row: dict) -> bool:
    """Лист долга или родитель-инструмент. Чужой отчёт эти короткие роли не берёт."""

    if debt_instrument(str(row.get("parent_label") or "")):
        return True
    path = row.get("label_path")
    if isinstance(path, (list, tuple)) and any(debt_instrument(str(part)) for part in path):
        return True
    text = row.get("label_path_text")
    if isinstance(text, str) and any(debt_instrument(part.strip()) for part in text.split("›")):
        return True
    return _debt_named_sheet(str(row.get("sheet") or ""))


def _schedule_block(row: dict) -> tuple[str, str, str]:
    """Лист, блок и путь. Общий parent_label соседнего блока роль не выдаёт."""

    path = row.get("label_path")
    if isinstance(path, (list, tuple)) and path:
        group = " › ".join(str(part).strip() for part in path if str(part).strip())
    else:
        group = normalize_label(str(row.get("parent_label") or ""))
    return sheet_name_key(str(row.get("sheet") or "")), str(row.get("block_id") or "").strip(), group


def _schedule_assignment(row: dict, glossary: GlossaryPackage, *, home: bool) -> Assignment | None:
    if not home and not _schedule_home(row):
        return None
    found = _schedule_label(str(row.get("label") or ""))
    if found is None:
        return None
    concept, role = found
    spec = glossary.concepts.get(concept)
    label = str(row.get("label") or "")
    if spec is None or not structure_pass(row, spec, label=label):
        return None
    evidence = _stamp_compatibility(
        row,
        glossary,
        concept,
        {
            "schedule_role": role,
            "match_strength": "schedule",
            "label": {"kind": "schedule", "text": label},
        },
        probability=None,
        lexical=True,
    )
    return Assignment(concept, "bound", "inferred", False, label, "normal", None, evidence)


def _interest_amount(words: list[str]) -> bool:
    """Проценты как объект движения. «Процентная ставка» сюда не входит."""

    for index, word in enumerate(words):
        if word.startswith("беспроцент"):
            continue
        if word.startswith("процент") and not word.startswith("процентн"):
            return True
        if word in {"interest", "interests"}:
            nxt = words[index + 1] if index + 1 < len(words) else ""
            if not nxt.startswith("rate"):
                return True
    return False


def _charge_word(word: str) -> bool:
    return word.startswith(("комисс", "штраф")) or word in {"fee", "fees", "commission", "commissions"}


def _set_aside(word: str) -> bool:
    return word in {"без", "excluding", "without"} or word.startswith("исключа")


def _modifier(word: str) -> bool:
    """Определение при комиссии. Следующее существительное «без» уже не покрывает."""

    if word in {"a", "an", "the"}:
        return True
    # «ий» не берём: так кончается и «банковский», и родительный «гарантий».
    return word.endswith((
        "ый", "ой", "ая", "яя", "ое", "ее", "ые", "ие",
        "ого", "его", "ую", "юю", "ым", "им", "ых", "их", "ому", "ему", "ою", "ею",
    ))


def _charge_set_aside(words: list[str], index: int) -> bool:
    """«Без» покрывает ближайшее слово и однородное через «и», не позднюю комиссию."""

    nxt = words[index + 1] if index + 1 < len(words) else ""
    if nxt.startswith(("включ", "includ", "оплач", "paid")):
        return False
    linked = False
    for back in range(index - 1, -1, -1):
        word = words[back]
        if _set_aside(word):
            return True
        if word in {"и", "или", "and", "or"}:
            linked = True
            continue
        if _modifier(word):
            continue
        if linked:
            linked = False
            continue
        return False
    return False


def _charge_object(words: list[str]) -> bool:
    """Комиссия или штраф как объект движения. «Без … комиссии» сюда не входит."""

    for index, word in enumerate(words):
        if not _charge_word(word):
            continue
        if _charge_set_aside(words, index):
            continue
        return True
    return False


def _repaid_borrowings(label: str) -> bool:
    """Погашение займов или кредитов внутри длинной подписи. Точное «погашение» — отдельно."""

    body = normalize_label(label)
    if not body or body in _SCHEDULE_LABELS:
        return False
    words = re.findall(r"[^\W\d_]+", body)
    if _interest_amount(words) or _charge_object(words):
        return False
    repaid = any(word.startswith("погаш") for word in words)
    borrowing = any(
        not word.startswith(("кредитор", "kreditor"))
        and word.startswith(("заем", "займ", "кредит"))
        for word in words
    )
    return repaid and borrowing


def _bind_schedule_repayments(draft: list[tuple[dict, Assignment]], glossary: GlossaryPackage) -> None:
    """Погашение займов между остатками своего блока. Отрицательная метка глоссария роль не снимает."""

    blocks: dict[tuple[str, str, str], set[str]] = {}
    for row, item in draft:
        if item.status not in {"bound", "bound_with_warning"}:
            continue
        kind = {"opening_balance": "opening", "closing_balance": "closing"}.get(item.concept or "")
        if kind:
            blocks.setdefault(_schedule_block(row), set()).add(kind)
    for index, (row, item) in enumerate(draft):
        if item.status != "unknown":
            continue
        label = str(row.get("label") or "")
        if not _repaid_borrowings(label):
            continue
        if {"opening", "closing"} <= blocks.get(_schedule_block(row), set()):
            assigned = _schedule_repayment(row, glossary)
            if assigned is not None:
                draft[index] = (row, assigned)


def _schedule_repayment(row: dict, glossary: GlossaryPackage) -> Assignment | None:
    spec = glossary.concepts.get("principal")
    label = str(row.get("label") or "")
    if spec is None:
        return None
    failures = structure_failures(row, spec, label=label)
    if any(code != "negative_label" for code in failures):
        return None
    evidence = _stamp_compatibility(
        row,
        glossary,
        "principal",
        {
            "schedule_role": "repayment",
            "match_strength": "schedule",
            "label": {"kind": "schedule", "text": label},
        },
        probability=None,
        lexical=True,
    )
    return Assignment("principal", "bound", "inferred", False, label, "normal", None, evidence)


def _bind_schedule_draws(draft: list[tuple[dict, Assignment]], glossary: GlossaryPackage) -> None:
    """Привлечение между остатками своего блока, даже без инструмента в родителе."""

    blocks: dict[tuple[str, str, str], set[str]] = {}
    for row, item in draft:
        if item.status not in {"bound", "bound_with_warning"}:
            continue
        kind = {"opening_balance": "opening", "closing_balance": "closing"}.get(item.concept or "")
        if kind:
            blocks.setdefault(_schedule_block(row), set()).add(kind)
    for index, (row, item) in enumerate(draft):
        if item.status != "unknown":
            continue
        if _schedule_label(str(row.get("label") or "")) != ("financing_inflows", "draw"):
            continue
        if {"opening", "closing"} <= blocks.get(_schedule_block(row), set()):
            assigned = _schedule_assignment(row, glossary, home=True)
            if assigned is not None:
                draft[index] = (row, assigned)


@dataclass(frozen=True)
class SheetRoles:
    """Роли листа для каскада. Формы приходят из групп corporate.yaml, не копируются.

    `groups` — те же группы `sheets_any`, по одной на отчёт. Пустой кортеж
    оставляет прежний каскад: соседние формы одного ранга не разделяются.
    """

    statement: tuple[str, ...]
    outputs: tuple[str, ...]
    assumptions: tuple[str, ...]
    groups: tuple[tuple[str, ...], ...] = ()


@dataclass(frozen=True)
class Assignment:
    concept: str | None
    status: str
    source: str
    is_primary: bool
    matched_label: str | None
    importance: str
    confidence: float | None = None
    evidence: dict = field(default_factory=dict, compare=False)


# shortcut: scope=profile и прецеденты графа dscr не смотрятся (стадии 0 и 5–6)
def assign_rows(
    rows: list[dict],
    events: list[dict],
    glossary: GlossaryPackage,
    *,
    abs_by_row: dict[str, float] | None = None,
    evidence: dict[str, RowEvidence] | None = None,
    calibrator: Calibrator | None = None,
    roles: SheetRoles | None = None,
    periods: dict[str, dict[tuple[str, str], Decimal]] | None = None,
    links: list[dict] | None = None,
    calendar: dict | None = None,
    facts: list[dict] | None = None,
) -> dict[str, Assignment]:
    apply_block_titles(rows)
    human, ignored, absent, accepted, marks, automatic = _decisions(events)
    sheet_codes: dict[str, set[str]] = {}
    for row in rows:
        code = marked_line_code(row.get("line_code"))
        if code:
            sheet_codes.setdefault(str(row.get("sheet") or ""), set()).add(code)
    draft: list[tuple[dict, Assignment]] = []
    filtered: dict[str, list[dict]] = {}
    for row in rows:
        if row.get("kind") != "fact":
            continue
        item = _one(
            row,
            human,
            ignored,
            absent,
            glossary,
            accepted,
            sheet_codes.get(str(row.get("sheet") or ""), set()),
            marks,
            automatic,
        )
        # Заголовок раздела без чисел не становится итогом, даже если подпись есть в глоссарии.
        if item.source == "inferred" and _not_a_line(row, periods):
            item = Assignment(
                None,
                "not_applicable",
                "inferred",
                False,
                None,
                "peripheral",
                evidence={"exclusion": "not_a_line"},
            )
        missed = _statement_filtered(row, glossary, roles)
        if missed:
            filtered.setdefault(missed, []).append(row)
        found = (evidence or {}).get(row["binding_key"])
        if item.source == "inferred" and item.status == "unknown" and found is not None and not row.get("excluded"):
            item = decide(row, found, glossary, calibrator)
        elif found is not None and found.degraded:
            item = replace(item, evidence={**item.evidence, "degraded": list(found.degraded)})
        if item.concept == "financing_inflows" and "flow_role" not in item.evidence:
            flow = _financing_role_evidence(row)
            if flow:
                item = replace(item, evidence={**item.evidence, **flow})
        draft.append((row, item))
    _bind_schedule_draws(draft, glossary)
    _bind_schedule_repayments(draft, glossary)
    _mark_references(draft, links, periods, roles)
    _mark_facets(draft, links)
    _mark_basis(draft, periods, calendar, links, facts)
    _one_primary(draft, roles, periods, filtered, calendar)
    total = sum((abs_by_row or {}).values()) or 0
    assigned = {}
    for row, item in draft:
        importance = item.importance
        if item.status == "unknown" and total:
            share = (abs_by_row or {}).get(row["row_key"], 0) / total
            importance = "material" if share >= MATERIAL_SHARE else "peripheral"
        assigned[row["binding_key"]] = replace(item, importance=importance)
    return assigned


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
        and "ЧОК" not in _peel(label).abbrevs
    ):
        found.append("negative_label")
    scanned = label_scan(label)
    if any(label_scan(item) in scanned for item in concept.negative):
        found.append("negative_label")
    return tuple(found)


def _inventory_failure(row: dict, label: str, unit: str) -> str | None:
    context = " ".join(
        (*_label_path(row), str(row.get("parent_label") or ""), str(row.get("label_path_text") or ""))
    )
    if unit.strip(". ") in _DAY_UNITS or _TURNOVER_LABEL.search(f"{label} {context}"):
        return "unit_mismatch"
    return None


def _detail_under_inclusion_total(row: dict, glossary: GlossaryPackage, concept: str) -> bool:
    """Расшифровка под итогом «…, в т.ч.» не получает понятие этого итога.

    Сама строка с хвостовым маркером — итог. Строка под таким заголовком
    остаётся собой, даже если её подпись совпала с тем же понятием.
    """

    label = str(row.get("label") or "")
    if inclusion_total_head(_peel(label).body) or inclusion_total_head(label):
        return False
    for heading in (*_label_path(row), str(row.get("parent_label") or "")):
        head = inclusion_total_head(_peel(heading).body) or inclusion_total_head(heading)
        if not head:
            continue
        found = glossary.resolve(head)
        if found is not None and found.concept == concept:
            return True
    return False


def structure_pass(row: dict, concept, *, label: str) -> bool:
    """Стадия 4: единица, отсев %-строк и отрицательных меток понятия."""

    return not structure_failures(row, concept, label=label)


def _stamp_compatibility(
    row: dict,
    glossary: GlossaryPackage,
    name: str | None,
    evidence: dict,
    *,
    probability: float | None,
    candidate: Candidate | None = None,
    lexical: bool = False,
    notes: tuple[str, ...] = (),
) -> dict:
    """Кладёт likelihood и compatibility в evidence. Статус и понятие не меняет.

    `uses` сюда не входит: формула на привязке ещё не выбрана. Ожидаемый тип
    модели и ожидаемый способ показа тоже. Их даст расчёт метрики.
    """

    concept = glossary.concepts.get(name) if name else None
    if concept is None:
        return evidence
    from finance_analysis.domain.mapping.matching.semantic_compatibility import (
        assess,
        basis_of,
    )

    basis = ("lexical",) if lexical else basis_of(candidate) if candidate is not None else ()
    report = assess(
        concept,
        row=row,
        label=str(row.get("label") or ""),
        probability=probability,
        basis=basis,
        notes=notes,
    )
    body = report.as_dict()
    body.pop("uses", None)
    return {**evidence, "compatibility": body}


def decide(
    row: dict,
    found: RowEvidence,
    glossary: GlossaryPackage,
    calibrator: Calibrator | None,
) -> Assignment:
    """Стадии 4, 7b и 9: структура, вероятность, NIL. source всегда inferred (§5.5)."""

    thresholds = calibrator.thresholds if calibrator else Thresholds()
    label = str(row.get("label") or "")
    scored: list[tuple[float, Candidate]] = []
    for item in found.candidates:
        concept = glossary.concepts.get(item.concept)
        if concept is None:
            continue
        passed = item.structure_pass and structure_pass(row, concept, label=label)
        candidate = replace(item, structure_pass=passed)
        p = calibrator.probability(candidate) if calibrator else heuristic_probability(candidate)
        scored.append((p, candidate))
    scored.sort(key=lambda pair: (-pair[0], pair[1].concept))
    evidence = {
        **found.as_dict(),
        "candidates": [{**candidate.as_dict(), "p": round(p, 6)} for p, candidate in scored],
        "calibrator_version": calibrator.version if calibrator else "none",
    }
    alive = [(p, candidate) for p, candidate in scored if candidate.structure_pass]
    if not alive:
        reason = "structure_filtered" if scored else "no_candidates"
        if scored:
            dropped_p, dropped = scored[0]
            evidence = _stamp_compatibility(
                row, glossary, dropped.concept, evidence, probability=dropped_p, candidate=dropped
            )
        return Assignment(None, "unknown", "inferred", False, None, "peripheral", None, {**evidence, "nil": reason})
    top_p, top = alive[0]
    second_p = alive[1][0] if len(alive) > 1 else 0.0
    evidence = _stamp_compatibility(row, glossary, top.concept, evidence, probability=top_p, candidate=top)
    if found.clm_choice == "none" and (found.clm_none_prob or 0.0) >= thresholds.clm_none:
        return Assignment(None, "unknown", "inferred", False, None, "peripheral", top_p, {**evidence, "nil": "clm_none"})
    nil_p = calibrator.nil_probability(found, top_p) if calibrator else None
    if nil_p is not None:
        if nil_p >= 0.5:
            return Assignment(None, "unknown", "inferred", False, None, "peripheral", top_p, {**evidence, "nil": "classifier", "nil_p": round(nil_p, 6)})
    else:
        nearest = max(found.nearest_concept_cos or 0.0, found.nearest_example_cos or 0.0)
        if top_p < thresholds.tau_nil and nearest < thresholds.delta_nil:
            return Assignment(None, "unknown", "inferred", False, None, "peripheral", top_p, {**evidence, "nil": "threshold"})
    gap = top_p - second_p
    if top_p < thresholds.accept or gap < thresholds.gap:
        return Assignment(top.concept, "ambiguous", "inferred", False, None, "normal", top_p, evidence)
    concept = glossary.concepts[top.concept]
    warnings = []
    if concept.sign_conflict(row.get("sign")):
        warnings.append("sign")
    if gap < thresholds.weak_gap:
        warnings.append("weak_gap")
    status = "bound_with_warning" if warnings else "bound"
    if warnings:
        evidence["warnings"] = warnings
    # Модельная привязка тоже попадает в индекс меток: при правке понятия её найдёт glossary.remap.
    matched = f"{MODEL_LABEL}{top.concept}"
    evidence["label"] = {"id": matched, "kind": "model", "text": None}
    return Assignment(top.concept, status, "inferred", True, matched, "normal", top_p, evidence)


def _one(
    row,
    human,
    ignored,
    absent,
    glossary: GlossaryPackage,
    accepted: dict[str, str],
    sheet_codes: set[str] | None = None,
    marks: dict[str, dict] | None = None,
    automatic: dict[str, str] | None = None,
) -> Assignment:
    key = row["binding_key"]
    if key in ignored:
        return Assignment(None, "ignored", "confirmed", False, None, "normal")
    if key in human:
        concept = human[key]
        if concept in absent:
            return Assignment(concept, "unknown", "confirmed", False, None, "normal")
        evidence = _operating_profit_review(concept, accepted.get(key))
        mark = (marks or {}).get(key)
        if mark:
            evidence = {**evidence, **mark}
        return Assignment(
            concept,
            "bound",
            "confirmed",
            True,
            None,
            "normal",
            evidence=evidence,
        )
    if key in (automatic or {}):
        concept = automatic[key]
        if concept in absent:
            return Assignment(concept, "unknown", "auto_confirmed", False, None, "normal")
        return Assignment(concept, "bound", "auto_confirmed", True, None, "normal")
    if row.get("excluded"):
        return Assignment(None, "not_applicable", "inferred", False, None, "normal")
    coded = _line_code_assignment(row, glossary)
    if coded is not None:
        return coded
    shared = _ambiguous_label(row, glossary, sheet_codes or set())
    if shared is not None:
        return shared
    found = lexical_hit(row, glossary)
    if found is None:
        scheduled = _schedule_assignment(row, glossary, home=False)
        if scheduled is not None:
            return scheduled
        digits = None if _needs_page_mark(row.get("line_code")) else _registry_digits(row.get("line_code"))
        if digits and len(glossary.concepts_for_code(digits)) > 1:
            return Assignment(
                None,
                "ambiguous",
                "inferred",
                False,
                None,
                "normal",
                None,
                {"match_strength": "ambiguous", "line_code": digits},
            )
        return Assignment(None, "unknown", "inferred", False, None, "peripheral")
    hit, strength, origin = found
    concept = glossary.concepts[hit.concept]
    warning = concept.sign_conflict(row.get("sign"))
    status = "bound_with_warning" if warning else "bound"
    evidence = {
        "label": {"id": label_id(hit.concept, hit.kind, hit.text), "kind": hit.kind, "text": hit.text},
        "match_strength": strength,
    }
    code = marked_line_code(row.get("line_code"))
    if code:
        evidence["line_code"] = code
    if hit.concept == "depreciation_notes":
        if origin == "line_code":
            evidence["depreciation_match"] = "line_code_fallback"
        elif origin == "row_label":
            label = hit.text.strip()
            evidence["depreciation_match"] = (
                "code_alias" if label.isdecimal() or marked_line_code(label) else "disclosure_label"
            )
    if hit.concept == "borrowings_total":
        evidence["granularity"] = "total"
    notes: tuple[str, ...] = ()
    if strength == "section_heading":
        evidence["match_provenance"] = "section_heading"
        evidence["section_heading"] = _nearest_heading(row)
        notes = ("section",)
    terms, source = _price_terms(row, strength)
    if terms and source:
        evidence["price_terms"] = terms
        evidence["price_terms_source"] = source
    evidence = _stamp_compatibility(
        row, glossary, hit.concept, evidence, probability=None, lexical=True, notes=notes
    )
    return Assignment(hit.concept, status, "inferred", True, hit.text, "normal", None, evidence)


def _blob(row: dict) -> str:
    parts = [str(row.get("label") or ""), str(row.get("parent_label") or ""), str(row.get("label_path_text") or "")]
    path = row.get("label_path")
    if isinstance(path, (list, tuple)):
        parts.extend(str(item) for item in path)
    return " ".join(parts).casefold().replace("ё", "е")


def _mentions(blob: str, needles: tuple[str, ...]) -> bool:
    return any(needle in blob for needle in needles)


def _debt_context(row: dict, sheet_codes: set[str]) -> str | None:
    """Код, раздел или лист модели выбирают одно понятие общей подписи."""

    label = str(row.get("label") or "")
    peeled = _peel(label)
    folded = _fold(peeled.body)
    if folded not in {"заемные средства", "займы и кредиты"}:
        return None
    surface = label.casefold().replace("ё", "е")
    blob = _blob(row)
    long_term = _mentions(blob, ("раздел iv", "iv. долгосроч", "долгосрочные обязательства", "non-current", "long-term"))
    short_term = _mentions(blob, ("раздел v", "v. краткосроч", "краткосрочные обязательства", "short-term"))
    codes = [marked_line_code(row.get("line_code"))]
    codes.extend(peeled.codes)
    legacy = not ({"1410", "1510"} & sheet_codes)
    for code in codes:
        if code in {"1410"} or (code == "510" and legacy):
            return "borrowings_lt"
        if code in {"1510"} or (code == "610" and legacy):
            return "borrowings_st"
    if long_term and not short_term:
        return "borrowings_lt"
    if short_term and not long_term:
        return "borrowings_st"
    if "итого" in surface:
        return "borrowings_total"
    sheet = str(row.get("sheet") or "").casefold().replace("ё", "е")
    if folded == "займы и кредиты" and ("модель долга" in sheet or "debt model" in sheet):
        return "debt_outstanding"
    return None


def _lease_breakdown(row: dict) -> bool:
    """Субсчет аренды: код 76.07 или счет 76 вместе с «Арендные обязательства»."""

    blob = _blob(row)
    if re.search(r"76\s*\.\s*07", blob):
        return True
    return "арендные обязательства" in blob and re.search(r"(?<!\d)76(?!\d)", blob) is not None


def _drop_borrowings_total(draft: list[tuple[dict, Assignment]]) -> None:
    """Итог заемных средств не входит в сумму, если на листе уже есть 1410 или 1510."""

    lined: set[str] = set()
    for row, item in draft:
        if item.concept in {"borrowings_lt", "borrowings_st"} and item.is_primary and item.status in {"bound", "bound_with_warning"}:
            lined.add(str(row.get("sheet") or ""))
    for index, (row, item) in enumerate(draft):
        if item.concept == "borrowings_total" and str(row.get("sheet") or "") in lined:
            draft[index] = (row, _drop_primary(item))


def _ambiguous_label(row: dict, glossary: GlossaryPackage, sheet_codes: set[str] | None = None) -> Assignment | None:
    """Метка нескольких понятий не выбирает одно. Кандидаты остаются в evidence.

    «Заемные средства» и «Займы и кредиты» разрешаются по коду строки, заголовку
    раздела или листу модели. Без этого контекста победителя нет.
    """

    label = str(row.get("label") or "")
    hits = glossary.ambiguous_hits(label)
    if len(hits) < 2:
        return None
    chosen = _debt_context(row, sheet_codes or set())
    if chosen is not None:
        evidence = {"match_strength": "exact", "label": {"kind": "alt", "text": label}}
        code = marked_line_code(row.get("line_code"))
        if code:
            evidence["line_code"] = code
        if chosen == "borrowings_total":
            evidence["granularity"] = "total"
        return Assignment(chosen, "bound", "inferred", True, label, "normal", None, evidence)
    candidates = []
    for hit in hits:
        concept = glossary.concepts.get(hit.concept)
        if concept is None:
            continue
        candidates.append(
            {
                "concept": hit.concept,
                "reasons": ["ambiguous_label"],
                "structure_pass": structure_pass(row, concept, label=label),
                "lexical": True,
                "match_strength": "exact",
                "text": hit.text,
                "kind": hit.kind,
            }
        )
    if len(candidates) < 2:
        return None
    evidence = {"candidates": candidates, "match_strength": "ambiguous"}
    if not any(item["structure_pass"] for item in candidates):
        return Assignment(None, "unknown", "inferred", False, None, "peripheral", None, {**evidence, "nil": "structure_filtered"})
    return Assignment(None, "ambiguous", "inferred", False, None, "normal", None, evidence)


def operating_profit_stamp(event_type: str, value) -> str | None:
    """Новая запись текущего смысла. У старых записей этого поля нет."""

    if event_type in _HUMAN and value == "operating_profit":
        return OPERATING_PROFIT_MEANING
    return None


def _operating_profit_review(concept: str, meaning: str | None) -> dict:
    """Старая ручная привязка остаётся. Пометка — только у записи без текущего смысла."""

    if concept != "operating_profit" or meaning == OPERATING_PROFIT_MEANING:
        return {}
    return {"needs_review": _OPERATING_PROFIT_REVIEW}


def lexical_hit(row: dict, glossary: GlossaryPackage) -> tuple[LabelHit, str, str] | None:
    """Стадия 1: точная метка глоссария, если её не отсеяли % и отрицательные метки.

    Своя метка важнее заголовка. Заголовок смотрится, только когда метка сама
    не разобрана. Метка нескольких понятий заголовком не выбирается.
    """

    label = str(row.get("label") or "")
    if _lease_breakdown(row) and glossary.concepts.get("lease_liability") is not None:
        return LabelHit("lease_liability", "alt", label), "exact", "row_label"
    found = glossary.resolve_match(label)
    if found is not None:
        hit, strength = found
        # Та же стадия 4, что у модельных кандидатов: единица (unit.set приоритетнее), % и negative.
        if not structure_pass(row, glossary.concepts[hit.concept], label=label):
            return None
        if _detail_under_inclusion_total(row, glossary, hit.concept):
            return None
        return hit, strength, "row_label"
    code = marked_line_code(row.get("line_code"))
    digits = None if code or _needs_page_mark(row.get("line_code")) else _registry_digits(row.get("line_code"))
    if digits and digits != label:
        owners = glossary.concepts_for_code(digits)
        if len(owners) == 1:
            hit = glossary.resolve(digits) or glossary.resolve(f"стр. {digits}")
            if (
                hit is not None
                and hit.kind == "hidden"
                and structure_pass(row, glossary.concepts[hit.concept], label=label)
                and not _detail_under_inclusion_total(row, glossary, hit.concept)
            ):
                return hit, "exact", "line_code"
    if code and code != label:
        coded = glossary.resolve_match(code)
        if coded is not None:
            hit, strength = coded
            if structure_pass(row, glossary.concepts[hit.concept], label=label) and not _detail_under_inclusion_total(
                row, glossary, hit.concept
            ):
                return hit, strength, "line_code"
    heading = _heading_hit(row, glossary, label)
    return (*heading, "section_heading") if heading else None


def _heading_hit(row: dict, glossary: GlossaryPackage, label: str):
    """Одно понятие ближайшего заголовка, если метка строки — общий кейс.

    Ближайший заголовок — последняя часть пути, иначе родитель. Предок дальше
    не читается. Заголовок должен дать ровно одно понятие точным совпадением.
    Аббревиатура и метка нескольких понятий строку не привязывают.
    """

    if len(glossary.ambiguous_hits(label)) >= 2 or not generic_case_label(label):
        return None
    heading = _nearest_heading(row)
    if not heading or glossary.ambiguous_hits(heading):
        return None
    found = glossary.resolve_match(heading)
    if found is None:
        return None
    hit, strength = found
    if strength != "exact":
        return None
    if not structure_pass(row, glossary.concepts[hit.concept], label=label):
        return None
    if _detail_under_inclusion_total(row, glossary, hit.concept):
        return None
    return hit, "section_heading"


def _nearest_heading(row: dict) -> str | None:
    """Последняя часть пути метки. Без пути — родитель. Дальше предки не идут."""

    path = _label_path(row)
    if path:
        text = path[-1].strip()
        return text or None
    parent = row.get("parent_label")
    if isinstance(parent, str) and parent.strip():
        return parent.strip()
    return None


def _price_terms(row: dict, strength: str) -> tuple[str | None, str | None]:
    """Основа цены строки. Своя метка сильнее заголовка, который дал понятие."""

    own = stated_price_terms(str(row.get("label") or ""))
    if own:
        return own, "label"
    if strength != "section_heading":
        return None, None
    via = stated_price_terms(_nearest_heading(row) or "")
    if via:
        return via, "section_heading"
    return None, None


def _terms_key(item: Assignment) -> str | None:
    terms = item.evidence.get("price_terms")
    if terms in {"real", "nominal"}:
        return str(terms)
    return None


def _via_heading(item: Assignment) -> bool:
    return item.evidence.get("match_provenance") == "section_heading"


def label_id(concept: str, kind: str, text: str) -> str:
    """Идентификатор метки для провенанса (§5.11.3): понятие, вид, исходный текст."""

    return f"{concept}/{kind}/{label_surface(text)}"


def _blank_home(draft, indexes: list[int], periods: dict | None) -> bool:
    if periods is None:
        return False
    return all(
        blank_series(periods.get(str(draft[index][0].get("row_key"))))
        for index in indexes
    )


def _on_home_statement(draft, exact: list[int], roles: SheetRoles | None, periods: dict | None = None) -> list[int]:
    """Оставляет итог на листе «Баланс», если та же подпись есть на другом листе.

    Две строки одного листа этот шаг не делит. Лист без имени не участвует.
    Групп нет — каскад идёт как раньше.
    """

    if roles is None or not roles.groups or draft[exact[0]][1].concept not in _BALANCE_HOME:
        return exact
    home = next(
        (group for group in roles.groups if any(sheet_name_key(name) == "баланс" for name in group)),
        None,
    )
    if home is None:
        return exact
    home_names = {sheet_name_key(name) for name in home}

    on_home = [
        index
        for index in exact
        if sheet_name_key(str(draft[index][0].get("sheet") or "")) in home_names
    ]
    elsewhere = [
        index
        for index in exact
        if index not in on_home and str(draft[index][0].get("sheet") or "").strip()
    ]
    if not on_home or not elsewhere:
        return exact
    # Нулевой итог на «Балансе» не забирает ненулевой ряд другого листа.
    if _blank_home(draft, on_home, periods) and not _blank_home(draft, elsewhere, periods):
        return exact
    for index in elsewhere:
        row, item = draft[index]
        draft[index] = (row, _drop_primary(item))
    return on_home


def _one_primary(
    draft: list[tuple[dict, Assignment]],
    roles: SheetRoles | None = None,
    periods: dict | None = None,
    filtered: dict[str, list[dict]] | None = None,
    calendar: dict | None = None,
) -> None:
    owners: dict[tuple[str, str | None], list[int]] = {}
    for index, (_row, item) in enumerate(draft):
        if item.is_primary and item.concept and item.status in {"bound", "bound_with_warning"}:
            # Разная основа цены — не одна величина. Пул основной строки у каждой свой.
            owners.setdefault((item.concept, _terms_key(item)), []).append(index)
    for key, indexes in list(owners.items()):
        if key[0] in _SPECIAL_PRIMARY:
            continue
        headed = [index for index in indexes if _via_heading(draft[index][1])]
        labeled = [index for index in indexes if index not in headed]
        if labeled and headed:
            for index in headed:
                row, item = draft[index]
                draft[index] = (row, _drop_primary(item))
            indexes = labeled
        # Аббревиатура в скобке не спорит с телом той же метки (§5.5).
        # Её снимаем до частей и сценария, чтобы слабое совпадение не стало bound.
        if len(indexes) >= 2:
            weak = [index for index in indexes if _abbrev_only(draft[index][1])]
            strong = [index for index in indexes if index not in weak]
            if strong and weak:
                for index in weak:
                    row, item = draft[index]
                    draft[index] = (row, _abbrev_aside(item))
                indexes = strong
        indexes = _without_parts(draft, indexes)
        if len(indexes) < 2:
            _veto_assumptions(draft, indexes, roles, filtered or {})
            continue
        confirmed = [index for index in indexes if draft[index][1].source == "confirmed"]
        if not confirmed:
            # Точная метка глоссария сильнее кандидата модели того же понятия.
            lexical = [index for index in indexes if _lexical(draft[index][1])]
            if len(lexical) == 1:
                confirmed = lexical
        if len(confirmed) == 1:
            for index in indexes:
                if index in confirmed:
                    continue
                row, item = draft[index]
                draft[index] = (row, _drop_primary(item, ambiguous=not _lexical(item) and item.source != "confirmed"))
            continue
        exact = [index for index in indexes if _exact_lexical(draft[index][1])]
        if len(exact) >= 2:
            for index in indexes:
                if index in exact:
                    continue
                row, item = draft[index]
                draft[index] = (row, _drop_primary(item, ambiguous=True))
            home = _on_home_statement(draft, exact, roles, periods)
            if len(home) == 1:
                _keep(draft, exact, home[0], "home_statement")
                continue
            exact = home
            concept = draft[exact[0]][1].concept
            # Три итога разделов одной подписи — вход NCF, не ничья одной строки.
            if concept in {"cash_inflow", "cash_outflow"}:
                _keep(draft, exact, exact[0], "ncf_aggregate")
                continue
            if concept == "depreciation_notes":
                # Один код формы может стоять у раскрытия и у расчётного ряда.
                disclosures = [
                    index
                    for index in exact
                    if draft[index][1].evidence.get("depreciation_match") == "disclosure_label"
                ]
                if len(disclosures) == 1:
                    _keep(draft, exact, disclosures[0], "disclosure_label")
                    continue
                if disclosures:
                    for index in set(exact) - set(disclosures):
                        row, item = draft[index]
                        draft[index] = (row, _drop_primary(item))
                    exact = disclosures
            marks = {
                str(draft[index][0].get("row_key")): {
                    "role": draft[index][1].evidence.get("role"),
                    "zero": periods is not None and blank_series(periods.get(str(draft[index][0].get("row_key")))),
                }
                for index in exact
            }
            winner, reason, tie, left = _cascade(
                [draft[index][0] for index in exact], roles, periods, marks, calendar
            )
            concept = draft[exact[0]][1].concept
            if winner is not None and _blocked_assumptions(winner, roles, concept, filtered or {}):
                winner, reason, tie = None, None, ["sheet_role"]
            if winner is not None and reason:
                chosen = next(index for index in exact if draft[index][0] is winner)
                _keep(draft, exact, chosen, reason)
                continue
            kept = [index for index in exact if any(draft[index][0] is row for row in left)]
            for index in exact:
                if index in kept:
                    continue
                row, item = draft[index]
                draft[index] = (row, _drop_primary(item))
            # Каскад уже вернул бы единственный источник или доказанную копию.
            # Порядок списка победителем не является.
            _tie(draft, kept, tie)
            continue
        drop = confirmed or indexes
        for index in drop:
            row, item = draft[index]
            draft[index] = (row, _drop_primary(item, ambiguous=True))
    _drop_borrowings_total(draft)
    _release_split_terms(draft)
    _settle_remaining_primaries(draft)


def _settle_remaining_primaries(draft: list[tuple[dict, Assignment]]) -> None:
    """Сохраняет локальные привязки и разрешает несколько основных строк после каскада."""

    groups: dict[str, list[int]] = {}
    for index, (row, item) in enumerate(draft):
        if not item.is_primary or not item.concept or item.status not in {"bound", "bound_with_warning"}:
            continue
        if is_local_binding(item.concept):
            draft[index] = (row, replace(item, is_primary=False, evidence={**item.evidence, "selection": "local_scope"}))
        else:
            groups.setdefault(item.concept, []).append(index)
    for concept, indexes in groups.items():
        if concept == "financing_inflows" and len(indexes) > 1:
            indexes = _without_financing_copies(draft, indexes)
        if len(indexes) < 2:
            continue
        confirmed = [index for index in indexes if draft[index][1].source == "confirmed"]
        evidence = [draft[index][1].evidence for index in indexes]
        totals = [
            index
            for index, entry in zip(indexes, evidence, strict=True)
            if entry.get("flow_role") == "total"
        ]
        if len(confirmed) == 1:
            winner, reason = confirmed[0], "confirmed"
        elif len(confirmed) < 2 and len(totals) == 1:
            winner, reason = totals[0], "flow_total"
        elif many_primaries_ok(concept, evidence):
            continue
        else:
            winner, reason = None, "duplicate_primary"
        for index in indexes:
            if index == winner:
                continue
            row, item = draft[index]
            status = "ambiguous" if winner is None and concept != "lease_liability" else item.status
            draft[index] = (
                row,
                replace(item, status=status, is_primary=False, evidence={**item.evidence, "selection": reason}),
            )


def _without_financing_copies(draft: list[tuple[dict, Assignment]], indexes: list[int]) -> list[int]:
    sources = {str(draft[index][0]["row_key"]): draft[index][1].evidence for index in indexes}
    kept = []
    for index in indexes:
        row, item = draft[index]
        evidence = item.evidence
        target = sources.get(evidence.get("reference_of"))
        if (
            item.source != "confirmed"
            and target is not None
            and evidence.get("flow_role") == target.get("flow_role")
            and _financing_part(evidence) == _financing_part(target)
        ):
            draft[index] = (row, _drop_primary(item))
        else:
            kept.append(index)
    return kept


def _release_split_terms(draft: list[tuple[dict, Assignment]]) -> None:
    """Две основы одного понятия не выбирают одну основную строку и не становятся ничьей.

    `draft` — пары строки и привязки. Если у понятия две основные строки с разной
    `price_terms`, обе остаются `bound`, но ни одна не основная. Выбор реальной
    цены вместо номинальной здесь не делается. В `evidence` пишется
    `selection: price_terms`. Строки одной основы этот шаг не трогает.
    """

    primaries: dict[str, list[int]] = {}
    for index, (_row, item) in enumerate(draft):
        if item.is_primary and item.concept and item.status in {"bound", "bound_with_warning"}:
            primaries.setdefault(item.concept, []).append(index)
    for indexes in primaries.values():
        if len(indexes) < 2:
            continue
        terms = {_terms_key(draft[index][1]) for index in indexes}
        if len(terms) < 2:
            continue
        for index in indexes:
            row, item = draft[index]
            draft[index] = (
                row,
                replace(item, is_primary=False, evidence={**item.evidence, "selection": "price_terms"}),
            )


def _drop_primary(item: Assignment, *, ambiguous: bool = False) -> Assignment:
    """Снимает признак основной строки у кандидата, которого человек не подтвердил.

    `item` — привязка строки. Если источник равен `confirmed`, метод возвращает
    ту же привязку: пересчёт не снимает `is_primary`. Иначе признак снимается.
    При `ambiguous` статус становится `ambiguous`. Метод ничего не записывает.
    """

    if item.source == "confirmed":
        return item
    if ambiguous:
        return replace(item, status="ambiguous", is_primary=False)
    return replace(item, is_primary=False)


def _lexical(item: Assignment) -> bool:
    return bool(item.matched_label) and not str(item.matched_label).startswith(MODEL_LABEL)


def _exact_lexical(item: Assignment) -> bool:
    return _lexical(item) and not _abbrev_only(item)


def _abbrev_only(item: Assignment) -> bool:
    return item.evidence.get("match_strength") == "abbrev" and item.source != "confirmed"


def _abbrev_aside(item: Assignment) -> Assignment:
    """Слабая строка не bound и не ambiguous: остаётся кандидатом вопроса с пометкой."""

    evidence = {
        **item.evidence,
        "match_strength": "abbrev",
        "candidates": [
            {
                "concept": item.concept,
                "reasons": ["abbrev"],
                "match_strength": "abbrev",
                "structure_pass": True,
            }
        ],
    }
    return replace(item, concept=None, status="unknown", is_primary=False, matched_label=None, evidence=evidence)


_ROLE_RANK = {"statement": 0, "outputs": 1, "unranked": 2, "assumptions": 3}


def _statement_filtered(row: dict, glossary: GlossaryPackage, roles: SheetRoles | None) -> str | None:
    """Точная метка на листе формы, которую стадия 4 сняла единицей или знаком."""

    if roles is None or row.get("excluded") or _sheet_role(row, roles) != "statement":
        return None
    label = str(row.get("label") or "")
    found = glossary.resolve_match(label)
    if found is None:
        return None
    hit, strength = found
    if strength != "exact":
        return None
    if structure_pass(row, glossary.concepts[hit.concept], label=label):
        return None
    return hit.concept


def _sheet_role(row: dict, roles: SheetRoles) -> str:
    name = str(row.get("sheet") or "")
    if _named(name, roles.statement):
        return "statement"
    if _named(name, roles.outputs):
        return "outputs"
    if _named(name, roles.assumptions):
        return "assumptions"
    return "unranked"


def _named(name: str, aliases: tuple[str, ...]) -> bool:
    folded = sheet_name_key(name)
    return any(folded == sheet_name_key(alias) for alias in aliases)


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
    series = (periods or {}).get(row.get("row_key")) or (periods or {}).get(row.get("binding_key"))
    if series:
        return False
    return normalize_label(str(row.get("label") or "")) in _HEADING_LABELS


def _mark_references(draft, links, periods, roles: SheetRoles | None) -> None:
    """Помечает строки, которые только повторяют другую строку того же понятия.

    Сначала берётся формула: одна ссылка на ячейку, в том числе на другой
    лист, и та же ссылка с умножением или делением на 1, 1000 или 1 000 000.
    Затем строка без формулы, чьи периоды строго входят в периоды другого
    кандидата и чьи значения на них совпали. Более длинный ряд остаётся итогом.
    В `evidence` пишутся `role` со значением `reference` и `reference_of` с
    `row_key` источника. Статус строки здесь не меняется.
    """

    cells: dict[tuple[str, int], str] = {}
    for row, _item in draft:
        number = row.get("row_num")
        sheet = row.get("sheet")
        if isinstance(number, int) and not isinstance(number, bool) and sheet and row.get("row_key"):
            cells[(sheet_name_key(str(sheet)), number)] = str(row["row_key"])
    grouped: dict[str, list] = {}
    for link in links or []:
        key = link.get("row_key")
        if key:
            grouped.setdefault(str(key), []).append(link)
    targets: dict[str, str] = {}
    for row, _item in draft:
        key = row.get("row_key")
        if not key:
            continue
        target = link_target(row, grouped.get(str(key)), cells)
        if target:
            targets[str(key)] = target
    groups: dict[str, list] = {}
    for row, item in draft:
        if item.concept and item.is_primary and item.status in {"bound", "bound_with_warning"}:
            groups.setdefault(item.concept, []).append(row)
    for rows in groups.values():
        for row in rows:
            key = row.get("row_key")
            if not key:
                continue
            key = str(key)
            if key in targets or row.get("formula") or row.get("has_formula"):
                continue
            target = _copy_target(row, rows, periods, targets, roles)
            if target:
                targets[key] = target
    for index, (row, item) in enumerate(draft):
        target = targets.get(str(row.get("row_key") or ""))
        if not target:
            continue
        draft[index] = (
            row,
            replace(item, evidence={**item.evidence, "role": "reference", "reference_of": target}),
        )


def _mark_facets(draft, links) -> None:
    """Ставит роль component и сценарий до выбора основной строки.

    `draft` — пары строки и привязки. `links` — рёбра графа формул. Часть
    итога того же понятия теряет право быть единственным фактом: в `evidence`
    пишутся `role`, `member`, `component_of` и, если это доказала формула,
    `total_row`. Сценарий `alt` или `base` пишется каждой строке с понятием.
    Статус здесь не меняется.
    """

    concepts: dict[str, str] = {}
    skip: set[str] = set()
    for row, item in draft:
        key = str(row.get("row_key") or "")
        if not key:
            continue
        if item.evidence.get("role") == "reference" or _abbrev_only(item):
            skip.add(key)
            continue
        if item.concept and item.status in {"bound", "bound_with_warning", "ambiguous"}:
            concepts[key] = item.concept
    records = component_records(
        [row for row, _item in draft],
        concepts,
        links,
        skip=skip,
    )
    for index, (row, item) in enumerate(draft):
        evidence = dict(item.evidence)
        scenario = scenario_of(row)
        if item.concept or scenario == "alt":
            evidence["scenario"] = scenario
        extra = records.get(str(row.get("row_key") or ""))
        if extra and evidence.get("role") != "reference":
            evidence.update(extra)
        if evidence != item.evidence:
            draft[index] = (row, replace(item, evidence=evidence))


def _without_parts(draft, indexes: list[int]) -> list[int]:
    """Убирает части итога и сценарий alt из пула основной строки.

    `indexes` — кандидаты одного понятия, которые сейчас основные.
    Строка с ролью `component` или со сценарием `alt` теряет `is_primary`.
    Подтверждённая строка остаётся. Если подтверждена часть и итог того же
    понятия найден, в `evidence` добавляется предупреждение
    `component_over_total`. Статус не меняется. Если после отсечения осталась
    одна неподтверждённая строка, причина пишется в `selection`.
    """

    if not indexes:
        return indexes
    concept = draft[indexes[0]][1].concept
    total = _has_total(draft, concept)
    dropped_component = False
    dropped_scenario = False
    # Единственная квартальная часть остаётся в пуле, если итоги — только ytd.
    # Иначе каскад не видит period и оставляет нарастающий итог.
    rescue = _period_component(draft, indexes)
    kept: list[int] = []
    for index in indexes:
        row, item = draft[index]
        part = item.evidence.get("role") == "component"
        alt = item.evidence.get("scenario") == "alt"
        if index in rescue:
            kept.append(index)
            continue
        if not part and not alt:
            kept.append(index)
            continue
        if item.source == "confirmed":
            if part and total:
                warnings = [code for code in item.evidence.get("warnings") or [] if code != "component_over_total"]
                warnings.append("component_over_total")
                draft[index] = (row, replace(item, evidence={**item.evidence, "warnings": warnings}))
            kept.append(index)
            continue
        dropped_component = dropped_component or part
        dropped_scenario = dropped_scenario or alt
        draft[index] = (row, _drop_primary(item))
    if len(kept) == 1 and (dropped_component or dropped_scenario):
        row, item = draft[kept[0]]
        if item.source != "confirmed" and "selection" not in item.evidence:
            reason = "component" if dropped_component else "scenario"
            draft[kept[0]] = (row, replace(item, evidence={**item.evidence, "selection": reason}))
    return kept


def _period_component(draft, indexes: list[int]) -> set[int]:
    """Одна часть со способом `period`, если итог рядом только нарастающий.

    `draft` — пары строки и привязки. `indexes` — кандидаты одного понятия.
    Часть возвращается в пул, только когда она одна несёт способ `period`,
    а остальные итоги — `ytd`. Подтверждённый итог со способом `period` часть
    не возвращает. Пустой ответ оставляет прежнее отсечение частей.
    """

    def basis(index: int) -> str:
        return str(draft[index][0].get("period_basis") or "")

    def role(index: int) -> str:
        return str(draft[index][1].evidence.get("role") or "")

    parts = [index for index in indexes if role(index) == "component" and basis(index) == "period"]
    period_total = [
        index
        for index in indexes
        if role(index) not in {"component", "reference"} and basis(index) == "period"
    ]
    if len(parts) == 1 and not period_total:
        return {parts[0]}
    return set()


def _has_total(draft, concept: str | None) -> bool:
    """Есть ли у понятия итог, который не является частью или ссылкой."""

    if not concept:
        return False
    for _row, item in draft:
        if item.concept != concept or item.status not in {"bound", "bound_with_warning"}:
            continue
        if item.evidence.get("role") in {"component", "reference"}:
            continue
        return True
    return False


def _copy_target(row, rows, periods, targets: dict[str, str], roles: SheetRoles | None) -> str | None:
    """Возвращает источник вставленной копии или `None`.

    `row` — строка без формулы. `rows` — другие кандидаты того же понятия.
    `periods` — значения по периодам. Копией считается только ряд, чьи периоды
    строго входят в периоды другого ряда и чья роль листа не лучше роли
    источника. Строка формы поэтому не прячется за более длинным листом без
    роли. Более длинный ряд остаётся итогом. Одинаковый набор периодов копией
    не считается.
    """

    if not periods:
        return None
    own_key = str(row["row_key"])
    own = periods.get(own_key) or {}
    if blank_series(own):
        return None
    found = []
    for other in rows:
        other_key = str(other["row_key"])
        if other_key == own_key:
            continue
        source = periods.get(other_key) or {}
        if not values_match(source, own):
            continue
        if set(own) < set(source) and not _better_sheet(row, other, roles):
            found.append(other_key)
    if not found:
        return None
    plain = [key for key in found if key not in targets]
    chosen = min(plain or found)
    followed = targets.get(chosen)
    if followed and followed != own_key:
        return followed
    return chosen


def _better_sheet(copy: dict, source: dict, roles: SheetRoles | None) -> bool:
    """Строка-копия лежит на листе, который каскад предпочитает листу источника.

    `copy` и `source` — строки книги. `roles` — роли листов. Метод возвращает
    истину, если у копии роль лучше: форма лучше листа без роли, а лист без
    роли лучше допущений. Без ролей метод возвращает ложь.
    """

    if roles is None:
        return False
    return _ROLE_RANK[_sheet_role(copy, roles)] < _ROLE_RANK[_sheet_role(source, roles)]


def _cascade(
    rows: list[dict],
    roles: SheetRoles | None,
    periods: dict | None,
    marks: dict | None = None,
    calendar: dict | None = None,
):
    """Оставшиеся строки, причина единственного победителя и причины ничьей.

    Сначала снимается нулевая строка, но только если остаётся другой ненулевой
    итог. Единственный нулевой итог и нулевая строка рядом с одной ссылкой
    остаются. Затем снимаются ссылки `reference`, если осталась строка, которая
    не является ссылкой. Дальше идут роль листа, формула и итог. Способ показа
    снимает `ytd`, если рядом есть `period` или `unknown`. Затем покрытие
    сравнивает месяцы у строк одного зерна.
    """

    current = list(rows)
    tie: list[str] = []
    steps = (
        ("zero", lambda items: _by_zero(items, marks)),
        ("reference", lambda items: _by_reference(items, marks)),
        ("sheet_role", lambda items: _by_role(items, roles)),
        ("formula", lambda items: _by_formula(items, roles)),
        ("aggregate", lambda items: _by_aggregate(items)),
        ("period_basis", lambda items: _by_basis(items)),
        ("period_coverage", lambda items: _by_period(items, periods, calendar)),
    )
    for name, step in steps:
        nxt, ran = step(current)
        if not ran or len(current) < 2:
            continue
        if len(nxt) < len(current):
            current = nxt
            if len(current) == 1:
                return current[0], name, tie, current
            tie.append(name)
    return None, None, tie, current


def _by_zero(rows: list[dict], marks: dict | None):
    """Оставляет нулевую строку, если другого ненулевого итога нет.

    `rows` — кандидаты одного понятия. `marks` хранит `zero` и `role`.
    Строка-ссылка не заменяет итог. Метод возвращает оставшиеся строки и
    признак, что шаг применился. Если ненулевого итога нет, состав не меняется.
    """

    if not marks:
        return rows, False

    def mark(row: dict) -> dict:
        return marks.get(str(row.get("row_key"))) or {}

    base = [row for row in rows if mark(row).get("role") != "reference" and not mark(row).get("zero")]
    if not base:
        return rows, False
    alive = [row for row in rows if not mark(row).get("zero")]
    if alive and len(alive) < len(rows):
        return alive, True
    return rows, False


def _by_reference(rows: list[dict], marks: dict | None):
    if not marks:
        return rows, False
    plain = [row for row in rows if (marks.get(str(row.get("row_key"))) or {}).get("role") != "reference"]
    if plain and len(plain) < len(rows):
        return plain, True
    return rows, False


def _by_role(rows: list[dict], roles: SheetRoles | None):
    if roles is None:
        return rows, False
    best = min(_ROLE_RANK[_sheet_role(row, roles)] for row in rows)
    kept = []
    for row in rows:
        role = _sheet_role(row, roles)
        # Лист без роли остаётся рядом с формой: список алиасов неполный (CFS не «Cash flow»).
        if _ROLE_RANK[role] == best or (role == "unranked" and best == _ROLE_RANK["statement"]):
            kept.append(row)
    return kept, True


def _by_formula(rows: list[dict], roles: SheetRoles | None):
    if roles is None or not any(_sheet_role(row, roles) == "statement" for row in rows):
        return rows, False
    form = [row for row in rows if _sheet_role(row, roles) == "statement"]
    formulated = [row for row in form if row.get("has_formula")]
    if formulated:
        peers = [row for row in rows if _sheet_role(row, roles) == "unranked"]
        return formulated + peers, True
    return form, True


def _by_aggregate(rows: list[dict]):
    pool = [row for row in rows if row.get("aggregation") == "aggregate" or _is_parent(row, rows)]
    if not pool:
        return rows, False
    best = min(_indent(row) for row in pool)
    return [row for row in pool if _indent(row) == best], True


def _by_basis(rows: list[dict]):
    """Снимает `ytd`, если рядом есть строка `period` или `unknown`.

    Строка `ltm` этим шагом не снимается. Без `ytd` или без более сильного
    способа показа состав кандидатов не меняется.
    """

    def basis(row: dict) -> str:
        return str(row.get("period_basis") or "unknown")

    if not any(basis(row) == "ytd" for row in rows):
        return rows, False
    if not any(basis(row) in {"period", "unknown"} for row in rows):
        return rows, False
    kept = [row for row in rows if basis(row) != "ytd"]
    return kept, len(kept) < len(rows)


def _by_period(rows: list[dict], periods: dict | None, calendar: dict | None = None):
    """Сравнивает число покрытых месяцев у строк одного зерна.

    Ось в сравнении не участвует: квартальные строки разных осей сравниваются.
    Восемь кварталов и шесть лет не сравниваются. Разница меньше одного периода
    этого зерна победителя не даёт. Совпадение значений шаг не читает, поэтому
    оно само по себе ничью не создаёт.
    """

    if not periods or not calendar:
        return rows, False
    scored = []
    for row in rows:
        series = periods.get(str(row.get("row_key") or "")) or {}
        grain, months = covered_months(series, calendar)
        scored.append((grain, months, row))
    drop: set[int] = set()
    groups: dict[str, list[tuple[int, dict]]] = {}
    for grain, months, row in scored:
        if grain:
            groups.setdefault(grain, []).append((months, row))
    for grain, items in groups.items():
        if len(items) < 2:
            continue
        span = grain_span(grain)
        if span is None:
            continue
        best = max(months for months, _row in items)
        for months, row in items:
            if best - months >= span:
                drop.add(id(row))
    if not drop:
        return rows, False
    return [row for row in rows if id(row) not in drop], True


def _mark_basis(
    draft,
    periods: dict | None,
    calendar: dict | None,
    links: list[dict] | None,
    facts: list[dict] | None = None,
) -> None:
    """Пишет способ показа в строку и в evidence. Fact-строка без ytd и ltm получает period."""

    resolver = PeriodBasisResolver(links, facts)
    for index, (row, item) in enumerate(draft):
        series = (periods or {}).get(str(row.get("row_key") or ""))
        basis, source = resolver.classify(row, calendar=calendar, series=series)
        row["period_basis"] = basis
        row["period_basis_source"] = source
        evidence = {**item.evidence, "period_basis": basis, "period_basis_source": source}
        draft[index] = (row, replace(item, evidence=evidence))


def _is_parent(row: dict, rows: list[dict]) -> bool:
    label = sheet_name_key(str(row.get("label") or ""))
    if not label:
        return False
    for other in rows:
        if other is row:
            continue
        if any(sheet_name_key(part) == label for part in _label_path(other)):
            return True
    return False


def _label_path(row: dict) -> tuple[str, ...]:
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


def _indent(row: dict) -> int:
    value = row.get("indent")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(value)


def _blocked_assumptions(row: dict, roles: SheetRoles | None, concept: str | None, filtered: dict) -> bool:
    if roles is None or not concept or concept not in filtered:
        return False
    return _sheet_role(row, roles) == "assumptions"


def _veto_assumptions(draft, indexes, roles, filtered) -> None:
    if len(indexes) != 1:
        return
    index = indexes[0]
    row, item = draft[index]
    if item.source == "confirmed" or not item.is_primary:
        return
    if not _blocked_assumptions(row, roles, item.concept, filtered):
        return
    _tie(draft, [index], ["sheet_role"])


def _keep(draft, indexes, chosen: int, reason: str) -> None:
    for index in indexes:
        row, item = draft[index]
        if index == chosen:
            draft[index] = (row, replace(item, evidence={**item.evidence, "selection": reason}))
            continue
        draft[index] = (row, _drop_primary(item))


def _tie(draft, indexes, reasons: list[str]) -> None:
    for index in indexes:
        row, item = draft[index]
        if item.source == "confirmed":
            continue
        evidence = item.evidence
        if reasons and item.concept:
            evidence = {
                **item.evidence,
                "candidates": [
                    {
                        "concept": item.concept,
                        "reasons": list(reasons),
                        "structure_pass": True,
                        "match_strength": item.evidence.get("match_strength", "exact"),
                    }
                ],
            }
        draft[index] = (row, replace(item, status="ambiguous", is_primary=False, evidence=evidence))


def verify_numeric(
    assigned: dict[str, Assignment],
    rows: list[dict],
    values: dict[str, dict[tuple[str, str], Decimal]],
) -> dict[str, Assignment]:
    """Стадия 6: арифметика книги сошлась → source verified (§5.5).

    cfads / |debt_service| ≈ dscr и |debt_service| ≈ |interest| + |principal| по ≥ 80 % периодов
    с ненулевым обслуживанием долга. Меняется только source у inferred-привязок; статус и понятие — нет.
    """

    row_of = {row["binding_key"]: row["row_key"] for row in rows}
    primary: dict[str, list[str]] = {}
    for key, item in assigned.items():
        if item.is_primary and item.concept and item.status in {"bound", "bound_with_warning"}:
            primary.setdefault(item.concept, []).append(key)
    one = {concept: keys[0] for concept, keys in primary.items() if len(keys) == 1}

    def series(concept: str) -> dict[tuple[str, str], Decimal]:
        return values.get(row_of.get(one.get(concept, ""), ""), {})

    checks: list[tuple[str, tuple[str, ...]]] = []
    if {"cfads", "debt_service", "dscr"} <= set(one):
        cash, service, ratio = series("cfads"), series("debt_service"), series("dscr")
        pairs = [(cash[p] / abs(service[p]), abs(ratio[p])) for p in service if service[p] != 0 and p in cash and p in ratio]
        if _agree(pairs):
            checks.append(("dscr_identity", ("cfads", "debt_service")))
    if {"debt_service", "interest", "principal"} <= set(one):
        service, interest, principal = series("debt_service"), series("interest"), series("principal")
        pairs = [
            (abs(service[p]), abs(interest[p]) + abs(principal[p]))
            for p in service
            if service[p] != 0 and p in interest and p in principal
        ]
        if _agree(pairs):
            checks.append(("ds_composition", ("debt_service", "interest", "principal")))
    out = dict(assigned)
    for reason, concepts in checks:
        for concept in concepts:
            key = one[concept]
            item = out[key]
            if item.source not in {"inferred", "verified"}:
                continue
            evidence = {**item.evidence, "verified": sorted({*item.evidence.get("verified", []), reason})}
            out[key] = replace(item, source="verified", evidence=evidence)
    return out


def _agree(pairs: list[tuple[Decimal, Decimal]]) -> bool:
    if len(pairs) < 2:
        return False
    hits = sum(1 for left, right in pairs if abs(left - right) <= max(Decimal("0.005"), abs(right) * Decimal("0.005")))
    return Decimal(hits) / Decimal(len(pairs)) >= AGREE_SHARE


def absent_in_journal(events: list[dict]) -> frozenset[str]:
    """Понятия с действующей записью `concept.absent` в журнале книги (§5.10.5)."""

    return frozenset(_decisions(events)[2])


def _service_confirmation(event: dict) -> bool:
    return event.get("source") == "auto_confirmed" or event.get("actor_type") == "service"


def _decisions(events: list[dict]):
    from finance_analysis.domain.kernel import fold

    human: dict[str, str] = {}
    automatic: dict[str, str] = {}
    accepted: dict[str, str] = {}
    marks: dict[str, dict] = {}
    for event in sorted(events, key=lambda item: int(item["seq"])):
        kind = event.get("type")
        binding = str(event.get("binding_key") or event.get("target") or "")
        value = event.get("value")
        if kind not in _HUMAN or not isinstance(value, str) or binding == "book":
            continue
        if _service_confirmation(event):
            if binding not in human:
                automatic[binding] = value
            continue
        human[binding] = value
        automatic.pop(binding, None)
        raw = event.get("evidence")
        if isinstance(raw, dict) and depreciation_evidence_error(value, raw) is None:
            marks[binding] = stamped_depreciation_evidence(raw, event)
        else:
            marks.pop(binding, None)
        if event.get("meaning") == OPERATING_PROFIT_MEANING and value == "operating_profit":
            accepted[binding] = OPERATING_PROFIT_MEANING
        else:
            accepted.pop(binding, None)
    ignored: set[str] = set()
    absent: set[str] = set()
    for event in sorted(fold(events).values(), key=lambda item: int(item["seq"])):
        kind = event.get("type")
        binding = str(event.get("binding_key") or event.get("target") or "")
        value = event.get("value")
        if kind == "concept.ignored":
            ignored.add(binding)
        elif kind == "concept.absent" and isinstance(value, str):
            absent.add(value)
    return human, ignored, absent, accepted, marks, automatic
