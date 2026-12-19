"""mapping schedule."""

from __future__ import annotations

import re

from finance_analysis.domain.mapping.rows.components import debt_instrument
from finance_analysis.domain.mapping.rows.structure import (
    structure_failures,
    structure_pass,
)
from finance_analysis.domain.model_types import sheet_name_key
from finance_analysis.domain.periods import (
    GlossaryPackage,
    label_scan,
    normalize_label,
)

from .mapping_types import Assignment
from .mapping_types import stamp_compatibility as _stamp_compatibility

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
    if (
        receipt
        and borrowing
        and not _interest_amount(words)
        and not _charge_object(words)
    ):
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
    if isinstance(path, (list, tuple)) and any(
        debt_instrument(str(part)) for part in path
    ):
        return True
    text = row.get("label_path_text")
    if isinstance(text, str) and any(
        debt_instrument(part.strip()) for part in text.split("›")
    ):
        return True
    return _debt_named_sheet(str(row.get("sheet") or ""))


def _schedule_block(row: dict) -> tuple[str, str, str]:
    """Лист, блок и путь. Общий parent_label соседнего блока роль не выдаёт."""

    path = row.get("label_path")
    if isinstance(path, (list, tuple)) and path:
        group = " › ".join(str(part).strip() for part in path if str(part).strip())
    else:
        group = normalize_label(str(row.get("parent_label") or ""))
    return (
        sheet_name_key(str(row.get("sheet") or "")),
        str(row.get("block_id") or "").strip(),
        group,
    )


def _schedule_assignment(
    row: dict, glossary: GlossaryPackage, *, home: bool
) -> Assignment | None:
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
    return Assignment(
        concept, "bound", "inferred", False, label, "normal", None, evidence
    )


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
    return word.startswith(("комисс", "штраф")) or word in {
        "fee",
        "fees",
        "commission",
        "commissions",
    }


def _set_aside(word: str) -> bool:
    return word in {"без", "excluding", "without"} or word.startswith("исключа")


def _modifier(word: str) -> bool:
    """Определение при комиссии. Следующее существительное «без» уже не покрывает."""

    if word in {"a", "an", "the"}:
        return True
    # «ий» не берём: так кончается и «банковский», и родительный «гарантий».
    return word.endswith(
        (
            "ый",
            "ой",
            "ая",
            "яя",
            "ое",
            "ее",
            "ые",
            "ие",
            "ого",
            "его",
            "ую",
            "юю",
            "ым",
            "им",
            "ых",
            "их",
            "ому",
            "ему",
            "ою",
            "ею",
        )
    )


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


def _bind_schedule_repayments(
    draft: list[tuple[dict, Assignment]], glossary: GlossaryPackage
) -> None:
    """Погашение займов между остатками своего блока. Отрицательная метка глоссария роль не снимает."""

    blocks: dict[tuple[str, str, str], set[str]] = {}
    for row, item in draft:
        if item.status not in {"bound", "bound_with_warning"}:
            continue
        kind = {"opening_balance": "opening", "closing_balance": "closing"}.get(
            item.concept or ""
        )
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
    return Assignment(
        "principal", "bound", "inferred", False, label, "normal", None, evidence
    )


def _bind_schedule_draws(
    draft: list[tuple[dict, Assignment]], glossary: GlossaryPackage
) -> None:
    """Привлечение между остатками своего блока, даже без инструмента в родителе."""

    blocks: dict[tuple[str, str, str], set[str]] = {}
    for row, item in draft:
        if item.status not in {"bound", "bound_with_warning"}:
            continue
        kind = {"opening_balance": "opening", "closing_balance": "closing"}.get(
            item.concept or ""
        )
        if kind:
            blocks.setdefault(_schedule_block(row), set()).add(kind)
    for index, (row, item) in enumerate(draft):
        if item.status != "unknown":
            continue
        if _schedule_label(str(row.get("label") or "")) != (
            "financing_inflows",
            "draw",
        ):
            continue
        if {"opening", "closing"} <= blocks.get(_schedule_block(row), set()):
            assigned = _schedule_assignment(row, glossary, home=True)
            if assigned is not None:
                draft[index] = (row, assigned)


DEBT_SHEET_WORDS = _DEBT_SHEET_WORDS


SCHEDULE_LABELS = _SCHEDULE_LABELS


bind_schedule_draws = _bind_schedule_draws


bind_schedule_repayments = _bind_schedule_repayments


charge_object = _charge_object


charge_set_aside = _charge_set_aside


charge_word = _charge_word


debt_named_sheet = _debt_named_sheet


interest_amount = _interest_amount


modifier = _modifier


repaid_borrowings = _repaid_borrowings


schedule_assignment = _schedule_assignment


schedule_block = _schedule_block


schedule_home = _schedule_home


schedule_inside = _schedule_inside


schedule_label = _schedule_label


schedule_repayment = _schedule_repayment


set_aside = _set_aside

__all__ = [
    "DEBT_SHEET_WORDS",
    "SCHEDULE_LABELS",
    "bind_schedule_draws",
    "bind_schedule_repayments",
    "charge_object",
    "charge_set_aside",
    "charge_word",
    "debt_named_sheet",
    "interest_amount",
    "modifier",
    "repaid_borrowings",
    "schedule_assignment",
    "schedule_block",
    "schedule_home",
    "schedule_inside",
    "schedule_label",
    "schedule_repayment",
    "set_aside",
]
