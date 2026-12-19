"""ratios form."""

from __future__ import annotations

import json

from finance_analysis.domain.findings import AuditInput
from finance_analysis.domain.mapping import declared_concept
from finance_analysis.domain.model_types import sheet_name_key

from .ratios_bind import BOUND as _BOUND
from .ratios_bind import primary as _primary

# Проценты не сверяются: начисление и уплата — разные основания, это сравнение отложено.
_STATEMENT_CONCEPTS = ("revenue", "operating_profit", "net_income")


def _refs_of(data: AuditInput, cell: str) -> list[str]:
    found: list[str] = []
    link = data.link_cells.get(cell)
    if link is not None:
        found.extend(link.refs)
    for row in data.links:
        ref = row.get("ref_cell")
        if row.get("cell") == cell and ref and ref not in found:
            found.append(ref)
    return found


def _form_rows(data: AuditInput, concept: str, primary: dict) -> list[dict]:
    """Строки формы того же понятия, которые остались привязанными и не стали основными.

    Роль `reference` тоже принимается: это копия, и расхождение с ней всё ещё находка.
    Лист формы узнаётся по именам, которые передал аудит. Роль строке не назначается.
    """

    found = []
    for row in data.bindings:
        if not row.get("row_key") or row.get("row_key") == primary.get("row_key"):
            continue
        if declared_concept(row) != concept:
            continue
        if row.get("status") not in _BOUND:
            continue
        if _role(row) == "reference" or _on_statement_sheet(data, row["row_key"]):
            found.append(row)
    return found


def _has_statement_pair(data: AuditInput) -> bool:
    """Есть основная строка и строка формы одного понятия отчётности."""

    for concept in _STATEMENT_CONCEPTS:
        primary = _primary(data, concept)
        if primary is not None and _form_rows(data, concept, primary):
            return True
    return False


def _on_statement_sheet(data: AuditInput, row_key: str) -> bool:
    sheet = str((data.rows_by_key.get(row_key) or {}).get("sheet") or "")
    if not sheet:
        return False
    folded = sheet_name_key(sheet)
    return any(folded == sheet_name_key(name) for name in data.statement_sheets)


def _primary_grain(data: AuditInput, primary: dict) -> str | None:
    """Зернистость основной строки. Несколько зерён или их отсутствие не угадываются."""

    axes = {
        fact.get("axis_id")
        for fact in data.facts
        if fact.get("row_key") == primary.get("row_key")
    }
    grains = {
        str(period.get("grain")).lower()
        for period in data.periods
        if period.get("axis_id") in axes and period.get("grain")
    }
    if len(grains) == 1:
        return next(iter(grains))
    return None


def _role(row: dict) -> str | None:
    raw_evidence = row.get("evidence")
    evidence = raw_evidence if isinstance(raw_evidence, dict) else {}
    if not evidence:
        raw = row.get("evidence_json")
        if isinstance(raw, str) and raw:
            try:
                loaded = json.loads(raw)
            except json.JSONDecodeError:
                loaded = {}
            evidence = loaded if isinstance(loaded, dict) else {}
    role = evidence.get("role") or row.get("role")
    return role if isinstance(role, str) else None


STATEMENT_CONCEPTS = _STATEMENT_CONCEPTS


form_rows = _form_rows


has_statement_pair = _has_statement_pair


on_statement_sheet = _on_statement_sheet


primary_grain = _primary_grain


refs_of = _refs_of


role = _role

__all__ = [
    "STATEMENT_CONCEPTS",
    "form_rows",
    "has_statement_pair",
    "on_statement_sheet",
    "primary_grain",
    "refs_of",
    "role",
]
