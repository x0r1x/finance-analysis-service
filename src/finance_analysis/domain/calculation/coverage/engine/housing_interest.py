"""housing interest."""

from __future__ import annotations

import re
from decimal import Decimal

from finance_analysis.domain.calculation.coverage.engine.metrics import (
    figure as _figure,
)
from finance_analysis.domain.calculation.coverage.engine.metrics import quantize_ratio
from finance_analysis.domain.mapping import BOUND as _BOUND
from finance_analysis.domain.mapping import (
    HUMAN_SOURCES,
    debt_seniority,
    declared_concept,
    marked_line_code,
)
from finance_analysis.domain.mapping import binding_evidence as _binding_evidence
from finance_analysis.domain.mapping.rows.fact_reading import payment as _payment

_CASH_INTEREST = frozenset({"4123", "4224"})


_STATED = frozenset({"senior_principal", "senior_interest_paid"})


_JUNIOR_MARKS = (
    "субордин",
    "акционер",
    "участник",
    "учредител",
    "shareholder",
    "subordinated",
)


_TRANCHE = re.compile(r"(?:транш|tranche)\s*([0-9a-zа-я]+)")


def interest_addback_error(value) -> str | None:
    if value is True or value is False:
        return None
    return "interest_addback: true или false"


def profile_flag_error(name: str, value) -> str | None:
    if value is True or value is False:
        return None
    return f"{name}: true или false"


def _named_flag(profile: dict | None, name: str) -> bool | None:
    """Выключен, когда поля нет. Чужое значение не читается как ложь."""

    if profile is None or name not in profile or profile.get(name) is None:
        return False
    raw = profile.get(name)
    if raw is True or raw is False:
        return raw
    return None


def interest_addback(profile: dict | None) -> bool | None:
    """Выключен, когда поля нет. Чужое значение не читается как ложь."""

    if (
        profile is None
        or "interest_addback" not in profile
        or profile.get("interest_addback") is None
    ):
        return False
    raw = profile.get("interest_addback")
    if raw is True or raw is False:
        return raw
    return None


def _resolve_interest(
    principal_rows, interest_rows, caps, facts, key, aligned, convention
):
    """Ноль процентов подтверждается только у своего транша и только в этом периоде."""

    if not principal_rows:
        if not interest_rows:
            return None, [], True
        amount, cells, hole = _sum_rows(
            interest_rows, facts, key, aligned, True, convention
        )
        return amount, cells, hole or amount is None

    def capped(principal) -> bool:
        for cap in caps:
            if not _same_tranche(cap, principal, principal_rows):
                continue
            amount, _cells, hole = _amount(facts, cap, key, aligned)
            if not hole and amount is not None:
                return True
        return False

    total = Decimal(0)
    used_cells: list[str] = []
    unresolved = False
    specific_any = False
    shared = [row for row in interest_rows if _token(row) is None]
    for principal in principal_rows:
        added, row_cells, specific, unresolved_row = _principal_interest(
            principal,
            interest_rows,
            facts,
            key,
            aligned,
            convention,
            capped,
            shared,
        )
        specific_any = specific_any or specific
        unresolved = unresolved or unresolved_row
        if added is not None:
            total += added
            used_cells.extend(row_cells)

    def is_dependent(principal) -> bool:
        token = _token(principal)
        own = token is not None and any(_token(row) == token for row in interest_rows)
        return not own and not capped(principal)

    dependents = [principal for principal in principal_rows if is_dependent(principal)]
    shared_added, shared_cells, shared_unresolved = _shared_interest(
        shared, dependents, specific_any, facts, key, aligned, convention
    )
    unresolved = unresolved or shared_unresolved
    if shared_added is not None:
        total += shared_added
        used_cells.extend(shared_cells)
    if unresolved:
        return None, used_cells, True
    return total, used_cells, False


def _principal_interest(
    principal, interest_rows, facts, key, aligned, convention, capped, shared
):
    token = _token(principal)
    specific = [
        row for row in interest_rows if token is not None and _token(row) == token
    ]
    if specific:
        amount, row_cells, hole = _sum_rows(
            specific, facts, key, aligned, True, convention
        )
        if not hole and amount is not None:
            return amount, row_cells, True, False
        if capped(principal):
            return None, [], True, False
        return None, [], True, True
    if capped(principal) or shared:
        return None, [], False, False
    return None, [], False, True


def _shared_interest(shared, dependents, specific_any, facts, key, aligned, convention):
    if not shared or not (dependents or not specific_any):
        return None, [], False
    amount, row_cells, hole = _sum_rows(shared, facts, key, aligned, True, convention)
    if dependents and (hole or amount is None):
        return None, [], True
    if not hole and amount is not None:
        return amount, row_cells, False
    return None, [], False


def _same_tranche(row, principal, principals) -> bool:
    row_token = _token(row)
    principal_token = _token(principal)
    if row_token is not None and principal_token is not None:
        return row_token == principal_token
    # Строка без имени транша подтверждает ноль только единственному кредиту.
    return row_token is None and len(principals) == 1


def _token(row: dict) -> str | None:
    found = _TRANCHE.search(_text(row))
    return found.group(1) if found else None


def _is_cap(row: dict) -> bool:
    return "капитализ" in _text(row)


def _mixed(row: dict) -> bool:
    """Старший и младший долг в одной строке. «Несубординированный» само по себе не смесь."""

    text = _text(row)
    if not any(mark in text for mark in ("несубордин", "старш", "senior")):
        return False
    stripped = text.replace("несубординированн", " ").replace("несубордин", " ")
    return any(mark in stripped for mark in _JUNIOR_MARKS)


def _seniority(row: dict) -> str:
    found = debt_seniority(row)
    if found != "unknown":
        return found
    if declared_concept(row) in _STATED:
        return "senior"
    return "unknown"


def _role(row: dict) -> str | None:
    concept = declared_concept(row)
    code = _code(row)
    if concept == "senior_principal" or code == "4323":
        return "principal"
    if concept == "senior_interest_paid" or (
        concept == "interest" and code in _CASH_INTEREST
    ):
        return "interest"
    if concept == "principal":
        return "principal"
    if concept == "debt_service":
        return "total"
    if code in _CASH_INTEREST:
        return "interest"
    return None


def _concept_amount(rows, facts, key, aligned, *, payment: bool, convention: str):
    totals = [row for row in rows if _binding_evidence(row).get("flow_role") == "total"]
    return _sum_rows(totals or rows, facts, key, aligned, payment, convention)


def _sum_rows(rows, facts, key, aligned, payment: bool, convention: str):
    if not rows:
        return None, [], True
    total = Decimal(0)
    cells: list[str] = []
    for row in rows:
        amount, found, hole = _amount(facts, row, key, aligned)
        if hole or amount is None:
            return None, cells, True
        total += _payment(amount, convention) if payment else amount
        cells.extend(found)
    return total, cells, False


def _amount(facts, row, key, aligned):
    total = Decimal(0)
    cells = []
    seen = False
    for fact in facts:
        if fact.get("row_key") != row.get("row_key"):
            continue
        own = (fact.get("axis_id"), fact.get("period_id"))
        if aligned.get(own, own) != key:
            continue
        number = _figure(fact)
        if number is None:
            continue
        seen = True
        total += number
        cell = fact.get("cell_id")
        if cell:
            cells.append(cell)
    if not seen:
        return None, cells, True
    return total, cells, False


amount = _amount


def _bound(bindings, concept, absent, *, primary: bool = True) -> list[dict]:
    found = []
    for row in bindings:
        if declared_concept(row) != concept or (primary and not row.get("is_primary")):
            continue
        if row.get("status") not in _BOUND:
            continue
        if concept in absent and row.get("source") not in HUMAN_SOURCES:
            continue
        found.append(row)
    return found


def _code(row: dict) -> str | None:
    evidence = _binding_evidence(row)
    raw = evidence.get("line_code") or row.get("line_code")
    code = marked_line_code(raw)
    if not code:
        return None
    if code.startswith("стр. "):
        digits = code.removeprefix("стр. ")
        return digits if digits.isdigit() else None
    return code if code.isdigit() else None


def _text(row: dict) -> str:
    evidence = _binding_evidence(row)
    parts = [
        str(row.get("label") or ""),
        str(row.get("label_path_text") or ""),
        str(evidence.get("line_code") or ""),
    ]
    path = row.get("label_path")
    if isinstance(path, (list, tuple)):
        parts.extend(str(item) for item in path)
    return " ".join(parts).casefold().replace("ё", "е")


def _cash_interest_rows(bindings) -> list[dict]:
    return [
        row
        for row in bindings
        if _code(row) in _CASH_INTEREST and row.get("status", "bound") in _BOUND
    ]


def _cash_interest(bindings, facts, key, aligned, convention, absent):
    """Вернуть только основную строку с подтверждённым старшим процентом.

    Смешанная или безымянная строка 4123/4224 целиком не прибавляется. Если разбивки нет,
    причина `interest_addback_unattributed`: число с таким флагом не выпускается.
    """

    rows = []
    seen = set()
    for row in _cash_interest_rows(bindings):
        identity = row.get("row_key")
        if identity in seen:
            continue
        if declared_concept(row) in absent and row.get("source") not in HUMAN_SOURCES:
            continue
        seen.add(identity)
        rows.append(row)
    clean = []
    blocked = False
    for row in rows:
        if _senior_cash(row):
            clean.append(row)
            continue
        if _seniority(row) == "subordinated" and not _mixed(row):
            continue
        blocked = True
    if blocked and not clean:
        return None, [], "interest_addback_unattributed"
    if not clean:
        return None, [], None
    amount, cells, hole = _sum_rows(clean, facts, key, aligned, True, convention)
    if hole or amount is None:
        return None, cells, "interest_addback_unattributed"
    return amount, cells, None


def _senior_cash(row: dict) -> bool:
    return (
        bool(row.get("is_primary"))
        and _seniority(row) == "senior"
        and not _mixed(row)
        and not _is_cap(row)
    )


def _attributed_cash(bindings, facts, key, aligned, convention, absent, concept):
    """Старшая кассовая сумма. Младшая строка не доказывает, что старшей суммы нет."""

    rows = _bound(bindings, concept, absent)
    if any(_mixed(row) for row in rows):
        return None, "seniority_unsplit", []
    senior = [row for row in rows if _seniority(row) == "senior"]
    if not senior:
        return None, "missing", []
    amount, cells, hole = _sum_rows(senior, facts, key, aligned, True, convention)
    if hole or amount is None:
        return None, "missing", cells
    return amount, None, cells


def _draw_and_repay(bindings, facts, key, aligned, absent, denominator) -> bool:
    if denominator is None or denominator == 0:
        return False
    principal = Decimal(0)
    for row in _bound(bindings, "senior_principal", absent) + _bound(
        bindings, "principal", absent
    ):
        if _seniority(row) != "senior" or _role(row) != "principal":
            continue
        amount, _cells, hole = _amount(facts, row, key, aligned)
        if hole or amount is None:
            continue
        principal += _payment(amount, "outflow_negative")
    if principal == 0:
        return False
    for row in _bound(bindings, "financing_inflows", absent, primary=False):
        evidence = _binding_evidence(row)
        if not row.get("is_primary") and (
            evidence.get("flow_role") != "part"
            or evidence.get("selection") != "flow_total"
        ):
            continue
        if not _draw(row):
            continue
        amount, _cells, hole = _amount(facts, row, key, aligned)
        if amount is not None and not hole and amount != 0:
            return True
    return False


def _draw(row: dict) -> bool:
    if _code(row) == "4311":
        return True
    text = _text(row)
    return any(token in text for token in ("кредит", "займ", "заем", "loan", "draw"))


def _escrow_outside(bindings, facts, key, aligned, absent, cfo) -> bool:
    if cfo is None or Decimal(cfo) != 0:
        return False
    for row in _bound(bindings, "escrow_disclosure", absent):
        amount, _cells, hole = _amount(facts, row, key, aligned)
        if amount is not None and not hole and amount != 0:
            return True
    return False


def _compare_book(
    notes, numerator, ratio, bindings, facts, key, aligned, absent
) -> None:
    """Строка книги сверяется и не подменяет расчёт. Нет строки — нет предупреждения."""

    if numerator is not None:
        book = _one_amount(bindings, "cfads", facts, key, aligned, absent)
        if book is not None and abs(book - numerator) > Decimal("0.005"):
            notes.append("housing_book_mismatch")
    if ratio is not None and "housing_book_mismatch" not in notes:
        book = _one_amount(bindings, "dscr", facts, key, aligned, absent)
        if book is not None and abs(quantize_ratio(book) - ratio) > Decimal("0.005"):
            notes.append("housing_book_mismatch")


def _one_amount(bindings, concept, facts, key, aligned, absent):
    rows = _bound(bindings, concept, absent)
    if not rows:
        return None
    amount, _cells, hole = _amount(facts, rows[0], key, aligned)
    if hole or amount is None:
        return None
    return amount


CASH_INTEREST = _CASH_INTEREST


JUNIOR_MARKS = _JUNIOR_MARKS


STATED = _STATED


TRANCHE = _TRANCHE


amount = _amount


attributed_cash = _attributed_cash


bound = _bound


cash_interest = _cash_interest


cash_interest_rows = _cash_interest_rows


code = _code


compare_book = _compare_book


concept_amount = _concept_amount


draw = _draw


draw_and_repay = _draw_and_repay


escrow_outside = _escrow_outside


is_cap = _is_cap


mixed = _mixed


named_flag = _named_flag


one_amount = _one_amount


resolve_interest = _resolve_interest


role = _role


same_tranche = _same_tranche


senior_cash = _senior_cash


seniority = _seniority


sum_rows = _sum_rows


text = _text


token = _token

__all__ = [
    "CASH_INTEREST",
    "JUNIOR_MARKS",
    "STATED",
    "TRANCHE",
    "amount",
    "attributed_cash",
    "bound",
    "cash_interest",
    "cash_interest_rows",
    "code",
    "compare_book",
    "concept_amount",
    "draw",
    "draw_and_repay",
    "escrow_outside",
    "is_cap",
    "mixed",
    "named_flag",
    "one_amount",
    "resolve_interest",
    "role",
    "same_tranche",
    "senior_cash",
    "seniority",
    "sum_rows",
    "text",
    "token",
]
