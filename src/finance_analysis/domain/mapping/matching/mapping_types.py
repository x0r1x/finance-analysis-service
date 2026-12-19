"""mapping types."""

from __future__ import annotations

from dataclasses import (
    dataclass,
    field,
    replace,
)

from finance_analysis.domain.mapping.matching.candidates import Candidate
from finance_analysis.domain.mapping.rows.references import blank_series
from finance_analysis.domain.mapping.rows.structure import structure_pass
from finance_analysis.domain.model_types import sheet_name_key
from finance_analysis.domain.periods import GlossaryPackage

MODEL_LABEL = "model:"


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

    basis = (
        ("lexical",)
        if lexical
        else basis_of(candidate)
        if candidate is not None
        else ()
    )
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


def _blank_home(draft, indexes: list[int], periods: dict | None) -> bool:
    if periods is None:
        return False
    return all(
        blank_series(periods.get(str(draft[index][0].get("row_key"))))
        for index in indexes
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


def _abbrev_only(item: Assignment) -> bool:
    return (
        item.evidence.get("match_strength") == "abbrev" and item.source != "confirmed"
    )


_ROLE_RANK = {"statement": 0, "outputs": 1, "unranked": 2, "assumptions": 3}


def _statement_filtered(
    row: dict, glossary: GlossaryPackage, roles: SheetRoles | None
) -> str | None:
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


ROLE_RANK = _ROLE_RANK


abbrev_only = _abbrev_only


blank_home = _blank_home


drop_primary = _drop_primary


named = _named


sheet_role = _sheet_role


stamp_compatibility = _stamp_compatibility


statement_filtered = _statement_filtered

__all__ = [
    "MODEL_LABEL",
    "ROLE_RANK",
    "abbrev_only",
    "blank_home",
    "drop_primary",
    "named",
    "sheet_role",
    "stamp_compatibility",
    "statement_filtered",
]
