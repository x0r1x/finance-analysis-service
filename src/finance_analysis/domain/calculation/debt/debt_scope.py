"""debt scope."""

from __future__ import annotations

import re
from collections import defaultdict

from finance_analysis.domain.mapping import declared_concept

from .debt_text import evidence as _evidence
from .debt_text import report_headings as _report_headings

_PERIMETER_ALIASES = {
    "group": "consolidated",
    "consolidated": "consolidated",
    "separate": "standalone",
    "individual": "standalone",
    "standalone": "standalone",
}


_EN_REPORT = (
    r"\s+(?:(?:interim|condensed|unaudited|audited)\s+){0,4}"
    r"(?:(?:financial\s+)?statements?|balance\s+sheets?|accounts)\b"
)


_RU_MODIFIER = (
    r"\s+\(?(?:бухгалтерск|финансов|промежуточн|сокращенн|(?:не)?аудированн)\w+\)?"
)


# «Балансовый» — прилагательное, не имя отчёта «баланс». Склонения баланса остаются.
_RU_BALANCE = r"баланс(?:ами|ах|ом|ов|а|у|е|ы)?(?!\w)"


_RU_REPORT_NOUN = (
    rf"(?:отчетност\w*|{_RU_BALANCE}|отчет\w*\s+о\s+финансовом\s+положении)"
)


# Квалификатор стоит перед именем отчёта. Между ними могут быть уточнения.
_RU_REPORT = rf"(?:{_RU_MODIFIER}){{0,4}}\s+{_RU_REPORT_NOUN}"


# Имя отчёта может открывать заголовок, а квалификатор — следовать за ним.
_RU_REPORT_HEAD = rf"(?:{_RU_MODIFIER}){{0,4}}\s*\b{_RU_REPORT_NOUN}"


_RU_GROUP_WORD = r"консолидированн\w*"


# После тире слово задаёт отчёт, только если заголовок на нём кончается.
# «— отдельный балансовый счёт» называет счёт, а не периметр баланса.
_RU_QUALIFIER_TAIL = r"\s*(?:\(\s*{word}\s*\)|(?:[-‐‑‒–—−,:]\s*){word}\b\s*$)"


_NEGATION_JOIN = r"\s*(?:[-‐‑‒–—−]\s*)?"


_EN_NEGATED_GROUP = rf"(?:non{_NEGATION_JOIN}consolidated|unconsolidated)"


_RU_NEGATED_GROUP = rf"не{_NEGATION_JOIN}консолидированн\w*"


_RU_SEPARATE_WORD = rf"(?:отдельн\w+|индивидуальн\w+|{_RU_NEGATED_GROUP})"


_NEGATED_GROUP = re.compile(rf"\b(?:{_EN_NEGATED_GROUP}|{_RU_NEGATED_GROUP})\b")


_GROUP_REPORT = re.compile(
    rf"(?:^consolidated$"
    rf"|\bconsolidated{_EN_REPORT}"
    rf"|\b{_RU_GROUP_WORD}{_RU_REPORT}"
    rf"|{_RU_REPORT_HEAD}{_RU_QUALIFIER_TAIL.format(word=_RU_GROUP_WORD)})"
)


_SEPARATE_REPORT = re.compile(
    rf"(?:^(?:standalone|separate|{_EN_NEGATED_GROUP}|{_RU_NEGATED_GROUP})$"
    rf"|\b(?:standalone|separate|individual|{_EN_NEGATED_GROUP}){_EN_REPORT}"
    rf"|\b{_RU_SEPARATE_WORD}{_RU_REPORT}"
    rf"|{_RU_REPORT_HEAD}{_RU_QUALIFIER_TAIL.format(word=_RU_SEPARATE_WORD)})"
)


# Оба прилагательных относятся к имени отчёта, а не к приложению в том же заголовке.
_EN_SCOPE_WORD = rf"(?:{_EN_NEGATED_GROUP}|consolidated|standalone|separate|individual)"


_RU_SCOPE_WORD = rf"(?:{_RU_NEGATED_GROUP}|{_RU_GROUP_WORD}|отдельн\w+|индивидуальн\w*)"


_MIXED_REPORT = re.compile(
    rf"\b(?:{_EN_SCOPE_WORD}(?:\s+(?:and|or)\s+{_EN_SCOPE_WORD})+{_EN_REPORT}"
    rf"|{_RU_SCOPE_WORD}(?:\s+(?:и|или)\s+{_RU_SCOPE_WORD})+{_RU_REPORT})"
)


_SCOPE_WORD = re.compile(rf"{_EN_SCOPE_WORD}|{_RU_SCOPE_WORD}")


def _scope_kinds(text: str) -> set[str]:
    kinds = set()
    for word in _SCOPE_WORD.findall(text):
        separate = word.startswith(
            (
                "non",
                "unconsolidated",
                "standalone",
                "separate",
                "individual",
                "не",
                "отдельн",
                "индивидуальн",
            )
        )
        kinds.add("standalone" if separate else "consolidated")
    return kinds


def _heading_scope(heading: str) -> str | None:
    """Периметр одного заголовка. Слово относится к отчёту, а не к приложению."""

    folded = heading.strip().casefold().replace("ё", "е")
    mixed = _MIXED_REPORT.search(folded)
    if mixed is not None and _scope_kinds(mixed.group(0)) == {
        "consolidated",
        "standalone",
    }:
        return "mixed"
    cleaned = _NEGATED_GROUP.sub(" ", folded)
    group = bool(_GROUP_REPORT.search(cleaned))
    separate = bool(_SEPARATE_REPORT.search(folded))
    if group and separate:
        return "mixed"
    if group:
        return "consolidated"
    if separate:
        return "standalone"
    return None


def _reporting_scope(row: dict) -> tuple[str, str]:
    """Явный охват отчётности; произвольное имя листа не является периметром."""

    evidence = _evidence(row)
    perimeter = (
        str(row.get("perimeter") or evidence.get("perimeter") or "").strip().casefold()
    )
    company = (
        str(row.get("company") or evidence.get("company") or "").strip().casefold()
    )
    if perimeter:
        return _PERIMETER_ALIASES.get(perimeter, perimeter), company
    metadata = row.get("debt_row_metadata")
    hierarchy = {**row, **metadata} if metadata else row
    for heading in reversed(_report_headings(hierarchy)):
        kind = _heading_scope(heading)
        if kind:
            return kind, company
    return "", company


def _mixed_scope_heading(row: dict) -> str | None:
    metadata = row.get("debt_row_metadata")
    hierarchy = {**row, **metadata} if metadata else row
    for heading in reversed(_report_headings(hierarchy)):
        if _heading_scope(heading) == "mixed":
            return heading.strip().casefold().replace("ё", "е")
    return None


def _representative_debt_rows(
    bindings: list[dict], active: frozenset[str]
) -> list[dict]:
    """Один представитель на роль; при дублях берётся строка с доказанным охватом."""

    by_concept: dict[str, list[dict]] = defaultdict(list)
    for row in bindings:
        concept = declared_concept(row)
        if concept in active:
            by_concept[concept].append(row)
    reps: list[dict] = []
    for group in by_concept.values():
        if len(group) == 1:
            reps.append(group[0])
            continue
        proven = [row for row in group if _reporting_scope(row)[0] not in ("", "mixed")]
        if len(proven) == 1:
            reps.append(proven[0])
    return reps


def _unproven_mixed_composition_reason(
    bindings: list[dict], active: frozenset[str]
) -> str | None:
    """Смешанный охват не доказывает один отчёт и не склеивает разные смешанные заголовки."""

    reps = _representative_debt_rows(bindings, active)
    if not reps:
        return None
    mixed_heads = {
        heading
        for row in reps
        if (heading := _mixed_scope_heading(row)) is not None
        and _reporting_scope(row)[0] == "mixed"
    }
    if len(mixed_heads) > 1:
        return "ambiguous_composition"
    kinds = {kind for row in reps if (kind := _reporting_scope(row)[0])}
    if "mixed" in kinds and kinds - {"mixed"}:
        return "ambiguous_composition"
    if kinds == {"mixed"} and len(reps) >= 2:
        return "ambiguous_composition"
    return None


def _scope_matches(row: dict, scope: tuple[str, str]) -> bool:
    value, company = _reporting_scope(row)
    expected, expected_company = scope
    # Смешанный охват не доказывает периметр и не совместим ни с пустым, ни с другим отчётом.
    if value == "mixed" or expected == "mixed":
        return False
    if value and expected and value != expected:
        return False
    return not (company and expected_company and company != expected_company)


EN_NEGATED_GROUP = _EN_NEGATED_GROUP


EN_REPORT = _EN_REPORT


EN_SCOPE_WORD = _EN_SCOPE_WORD


GROUP_REPORT = _GROUP_REPORT


MIXED_REPORT = _MIXED_REPORT


NEGATED_GROUP = _NEGATED_GROUP


NEGATION_JOIN = _NEGATION_JOIN


PERIMETER_ALIASES = _PERIMETER_ALIASES


RU_BALANCE = _RU_BALANCE


RU_GROUP_WORD = _RU_GROUP_WORD


RU_MODIFIER = _RU_MODIFIER


RU_NEGATED_GROUP = _RU_NEGATED_GROUP


RU_QUALIFIER_TAIL = _RU_QUALIFIER_TAIL


RU_REPORT = _RU_REPORT


RU_REPORT_HEAD = _RU_REPORT_HEAD


RU_REPORT_NOUN = _RU_REPORT_NOUN


RU_SCOPE_WORD = _RU_SCOPE_WORD


RU_SEPARATE_WORD = _RU_SEPARATE_WORD


SCOPE_WORD = _SCOPE_WORD


SEPARATE_REPORT = _SEPARATE_REPORT


heading_scope = _heading_scope


mixed_scope_heading = _mixed_scope_heading


reporting_scope = _reporting_scope


representative_debt_rows = _representative_debt_rows


scope_kinds = _scope_kinds


scope_matches = _scope_matches


unproven_mixed_composition_reason = _unproven_mixed_composition_reason

__all__ = [
    "EN_NEGATED_GROUP",
    "EN_REPORT",
    "EN_SCOPE_WORD",
    "GROUP_REPORT",
    "MIXED_REPORT",
    "NEGATED_GROUP",
    "NEGATION_JOIN",
    "PERIMETER_ALIASES",
    "RU_BALANCE",
    "RU_GROUP_WORD",
    "RU_MODIFIER",
    "RU_NEGATED_GROUP",
    "RU_QUALIFIER_TAIL",
    "RU_REPORT",
    "RU_REPORT_HEAD",
    "RU_REPORT_NOUN",
    "RU_SCOPE_WORD",
    "RU_SEPARATE_WORD",
    "SCOPE_WORD",
    "SEPARATE_REPORT",
    "heading_scope",
    "mixed_scope_heading",
    "reporting_scope",
    "representative_debt_rows",
    "scope_kinds",
    "scope_matches",
    "unproven_mixed_composition_reason",
]
