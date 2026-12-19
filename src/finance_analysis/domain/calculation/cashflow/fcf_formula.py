"""fcf formula."""

from __future__ import annotations

from finance_analysis.domain.mapping import (
    HUMAN_SOURCES,
    declared_concept,
)
from finance_analysis.domain.mapping.rows.fact_reading import close as _close
from finance_analysis.domain.model_types import sheet_name_key

from .fcf_rows import BOUND as _BOUND
from .fcf_rows import at as _at

_ADD_BACK = frozenset({"interest", "interest_paid"})


_FINANCING_SECTION = (
    "финансовая деятельность",
    "финансовой деятельности",
    "financing",
)


def _on_statement(row: dict, statement: frozenset[str]) -> bool:
    if not statement:
        return False
    sheet = row.get("sheet")
    if not isinstance(sheet, str) or not sheet.strip():
        key = row.get("row_key")
        sheet = key.split("|", 1)[0] if isinstance(key, str) and "|" in key else ""
    return bool(sheet) and sheet_name_key(str(sheet)) in statement


def _financing(row: dict) -> bool:
    text = _section(row).casefold()
    return any(phrase in text for phrase in _FINANCING_SECTION)


def _section(row: dict) -> str:
    # shortcut: раздел ОДДС — только родитель в label_path_text. Заголовок выше родителя не виден. Поднять, когда привязка хранит раздел отчёта.
    path = row.get("label_path_text")
    if not isinstance(path, str):
        return ""
    parts = [part.strip() for part in path.split(" › ") if part.strip()]
    return parts[-2] if len(parts) > 1 else ""


def _formula_candidate(
    ocf: dict,
    bindings: list[dict],
    absent: frozenset[str],
    facts: list[dict],
    links: list[dict],
) -> bool:
    # shortcut: ссылка без привязанного предшественника базис не задаёт и не отменяет. Поднять, когда у каждой ссылки есть строка.
    concepts = _precedent_concepts(ocf, bindings, absent, facts, links)
    if concepts:
        return "net_income" in concepts and not concepts & _ADD_BACK
    return _named_in_formula(ocf)


def _precedent_concepts(
    ocf: dict,
    bindings: list[dict],
    absent: frozenset[str],
    facts: list[dict],
    links: list[dict],
) -> set[str]:
    row_key = ocf.get("row_key")
    if not isinstance(row_key, str) or not links:
        return set()
    cell_row: dict[str, str] = {}
    for link in links:
        cell = link.get("cell")
        key = link.get("row_key")
        if isinstance(cell, str) and cell and isinstance(key, str) and key:
            cell_row.setdefault(cell, key)
    for fact in facts:
        cell = fact.get("cell_id")
        key = fact.get("row_key")
        if isinstance(cell, str) and cell and isinstance(key, str) and key:
            cell_row.setdefault(cell, key)
    bound: dict[str, set[str]] = {}
    for row in bindings:
        if row.get("status") not in _BOUND:
            continue
        key = row.get("row_key")
        concept = declared_concept(row)
        if not isinstance(key, str) or not concept:
            continue
        if concept in absent and row.get("source") not in HUMAN_SOURCES:
            continue
        bound.setdefault(key, set()).add(concept)
    found: set[str] = set()
    for link in links:
        if link.get("row_key") != row_key:
            continue
        ref = link.get("ref_cell")
        if not isinstance(ref, str) or not ref:
            continue
        target = cell_row.get(ref)
        if not target or target == row_key:
            continue
        found |= bound.get(target, set())
    return found


def _named_in_formula(ocf: dict) -> bool:
    text = ocf.get("formula")
    if not isinstance(text, str) or not text.strip():
        return False
    folded = text.casefold()
    mentions_income = (
        "net_income" in folded
        or "чистая прибыль" in folded
        or "чистой прибыли" in folded
    )
    mentions_interest = "interest" in folded or "процент" in folded
    return mentions_income and not mentions_interest


def _candidate_block(
    accrued_flow, paid_flow, accrued, paid, period, aligned
) -> str | None:
    if paid is None or accrued is None:
        return (
            "interest_paid_unconfirmed" if paid is None else "interest_accrual_cash_gap"
        )
    paid_value = _at(paid_flow, period, aligned)
    accrued_value = _at(accrued_flow, period, aligned)
    if (
        paid_value is None
        or accrued_value is None
        or not _close(abs(paid_value), abs(accrued_value))
    ):
        return "interest_accrual_cash_gap"
    return None


ADD_BACK = _ADD_BACK


FINANCING_SECTION = _FINANCING_SECTION


candidate_block = _candidate_block


financing = _financing


formula_candidate = _formula_candidate


named_in_formula = _named_in_formula


on_statement = _on_statement


precedent_concepts = _precedent_concepts


section = _section

__all__ = [
    "ADD_BACK",
    "FINANCING_SECTION",
    "candidate_block",
    "financing",
    "formula_candidate",
    "named_in_formula",
    "on_statement",
    "precedent_concepts",
    "section",
]
