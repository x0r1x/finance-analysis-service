"""metrics methodology."""

from __future__ import annotations

import json

from finance_analysis.domain.mapping import BOUND as _BOUND
from finance_analysis.domain.mapping import (
    HUMAN_SOURCES,
    declared_concept,
    marked_line_code,
)
from finance_analysis.domain.mapping import output_sheet as _output_sheet

_PAID_INTEREST_CODE = "4123"


def confirm_paid_interest(
    primaries: dict, bindings: list[dict], absent: frozenset[str] = frozenset()
) -> dict | None:
    """Единственная строка interest с кодом 4123 занимает пустой ключ interest_paid.

    Основную interest не заменяет. Уже занятый interest_paid не переписывает.
    Ноль или несколько таких строк ничего не добавляют. Лист Outputs не доказательство.
    """

    if "interest_paid" in primaries:
        return None
    paid = [row for row in bindings if paid_interest_row(row, absent)]
    if len(paid) != 1:
        return None
    injected = {**paid[0], "effective_concept": "interest_paid", "is_primary": True}
    primaries["interest_paid"] = injected
    return injected


def paid_interest_row(row: dict, absent: frozenset[str]) -> bool:
    """Строка interest с явной подписью 4123. Основную interest эта функция не меняет."""

    if declared_concept(row) != "interest" or row.get("status") not in _BOUND:
        return False
    if "interest" in absent and row.get("source") not in HUMAN_SOURCES:
        return False
    if _output_sheet(row):
        return False
    return _stated_digits(row) == _PAID_INTEREST_CODE


def _stated_digits(row: dict) -> str | None:
    raw = row.get("line_code")
    if not isinstance(raw, str) or not raw:
        evidence = row.get("evidence")
        if not isinstance(evidence, dict):
            packed = row.get("evidence_json")
            if isinstance(packed, str) and packed:
                try:
                    evidence = json.loads(packed)
                except json.JSONDecodeError:
                    evidence = None
        raw = evidence.get("line_code") if isinstance(evidence, dict) else None
    code = marked_line_code(raw)
    if code is None or not code.startswith("стр. "):
        return None
    digits = code.removeprefix("стр. ")
    return digits if digits.isdigit() else None


stated_digits = _stated_digits

_EBITDA_DEFINITION = frozenset({"book", "ras", "ifrs", "gaap"})

_RAS_UNPUBLISHED = (
    "Коэффициент не посчитан: выбрана EBITDA (РСБУ), а она ещё не собрана. "
    "Нужны прибыль от продаж и амортизация за тот же период. "
    "Прочие доходы и расходы входят только после удаления курсовых разниц, резервов, "
    "продажи и переоценки имущества, штрафов и других статей не обычной работы. "
    "Строка EBITDA из модели сюда не подставляется."
)

_IFRS_UNPUBLISHED = (
    "Коэффициент не посчитан: выбрана EBITDA (МСФО), а она ещё не собрана. "
    "Нужны операционная прибыль и амортизация за тот же период. "
    "Продажу активов, переоценку, курсовые разницы и участие в других организациях убирают "
    "только если они внутри этой операционной прибыли и человек их отметил. "
    "Строка EBITDA из модели сюда не подставляется."
)


def ebitda_definition_error(value) -> str | None:
    """None — значение можно сохранить. Чисел и свободной формулы нет."""

    if isinstance(value, str) and value in _EBITDA_DEFINITION:
        return None
    return "ebitda_definition: book, ras, ifrs или gaap"


def ebitda_definition(profile: dict | None) -> str:
    """Пустая пометка равна book. Чужое значение не читается как книжная строка."""

    raw = (profile or {}).get("ebitda_definition")
    if raw in (None, ""):
        return "book"
    if isinstance(raw, str) and raw in _EBITDA_DEFINITION:
        return raw
    return "invalid"


def methodology_block(
    profile: dict | None,
    bindings: list[dict],
    *,
    metric: str,
    names: tuple[str, ...] | None = None,
) -> dict | None:
    """Книжная EBITDA остаётся у пометки book. Остальные пометки эту строку не подставляют.

    EBITDA по отчётности считает только профиль icr.bank. Для прочих коэффициентов
    методика расчёта не выпускается.
    """

    kind = ebitda_definition(profile)
    if kind == "book":
        return None
    if names is not None and "ebitda" not in names and "ebit" not in names:
        return None
    # Одна фраза на ICR, чистый долг к EBITDA и корпоративный DSCR. Найденные строки её не меняют.
    del bindings
    message = _methodology_message(kind)
    return {
        "metric": metric,
        "rows": [],
        "needs_input": [],
        "missing_inputs": [],
        "warnings": [
            {"code": "ebitda_methodology_unpublished", "params": {"message": message}}
        ],
        "status": "not_computed",
        "message": message,
    }


_GAAP_UNPUBLISHED = (
    "Коэффициент не посчитан: выбрана отчётность GAAP, а отдельная методика расчёта EBITDA ещё не утверждена. "
    "Методика МСФО сюда не подставляется."
)


def _methodology_message(kind: str) -> str:
    if kind == "ras":
        return _RAS_UNPUBLISHED
    if kind == "ifrs":
        return _IFRS_UNPUBLISHED
    if kind == "gaap":
        return _GAAP_UNPUBLISHED
    return "Пометка определения: book, ras, ifrs или gaap."


EBITDA_DEFINITION = _EBITDA_DEFINITION

GAAP_UNPUBLISHED = _GAAP_UNPUBLISHED

IFRS_UNPUBLISHED = _IFRS_UNPUBLISHED

PAID_INTEREST_CODE = _PAID_INTEREST_CODE

RAS_UNPUBLISHED = _RAS_UNPUBLISHED

methodology_message = _methodology_message

stated_digits = _stated_digits
