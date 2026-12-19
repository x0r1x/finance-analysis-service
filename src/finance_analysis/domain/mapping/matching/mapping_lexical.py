"""mapping lexical."""

from __future__ import annotations

import re

from finance_analysis.domain.mapping.rows.structure import (
    label_path,
    structure_pass,
)
from finance_analysis.domain.periods import (
    GlossaryPackage,
    LabelHit,
    generic_case_label,
    inclusion_total_head,
    label_surface,
    stated_price_terms,
)
from finance_analysis.domain.periods import fold as _fold
from finance_analysis.domain.periods import peel as _peel

from .mapping_codes import blob as _blob
from .mapping_codes import marked_line_code
from .mapping_codes import needs_page_mark as _needs_page_mark
from .mapping_codes import registry_digits as _registry_digits
from .mapping_types import Assignment

_HUMAN = frozenset({"concept.set", "concept.confirmed"})


OPERATING_PROFIT_MEANING = "model"


_OPERATING_PROFIT_REVIEW = (
    "needs review: привязка operating_profit сделана при прежнем смысле. "
    "Она сохраняется и не переносится на другое понятие. "
    "Подтверждение текущего смысла снимает пометку."
)


def _detail_under_inclusion_total(
    row: dict, glossary: GlossaryPackage, concept: str
) -> bool:
    """Расшифровка под итогом «…, в т.ч.» не получает понятие этого итога.

    Сама строка с хвостовым маркером — итог. Строка под таким заголовком
    остаётся собой, даже если её подпись совпала с тем же понятием.
    """

    label = str(row.get("label") or "")
    if inclusion_total_head(_peel(label).body) or inclusion_total_head(label):
        return False
    for heading in (*label_path(row), str(row.get("parent_label") or "")):
        head = inclusion_total_head(_peel(heading).body) or inclusion_total_head(
            heading
        )
        if not head:
            continue
        found = glossary.resolve(head)
        if found is not None and found.concept == concept:
            return True
    return False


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
    long_term = _mentions(
        blob,
        (
            "раздел iv",
            "iv. долгосроч",
            "долгосрочные обязательства",
            "non-current",
            "long-term",
        ),
    )
    short_term = _mentions(
        blob, ("раздел v", "v. краткосроч", "краткосрочные обязательства", "short-term")
    )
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
    if folded == "займы и кредиты" and (
        "модель долга" in sheet or "debt model" in sheet
    ):
        return "debt_outstanding"
    return None


def _lease_breakdown(row: dict) -> bool:
    """Субсчет аренды: код 76.07 или счет 76 вместе с «Арендные обязательства»."""

    blob = _blob(row)
    if re.search(r"76\s*\.\s*07", blob):
        return True
    return (
        "арендные обязательства" in blob
        and re.search(r"(?<!\d)76(?!\d)", blob) is not None
    )


def _ambiguous_label(
    row: dict, glossary: GlossaryPackage, sheet_codes: set[str] | None = None
) -> Assignment | None:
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
        return Assignment(
            chosen, "bound", "inferred", True, label, "normal", None, evidence
        )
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
    packed: dict[str, object] = {
        "candidates": candidates,
        "match_strength": "ambiguous",
    }
    if not any(item["structure_pass"] for item in candidates):
        return Assignment(
            None,
            "unknown",
            "inferred",
            False,
            None,
            "peripheral",
            None,
            {**packed, "nil": "structure_filtered"},
        )
    return Assignment(
        None, "ambiguous", "inferred", False, None, "normal", None, packed
    )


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


def lexical_hit(
    row: dict, glossary: GlossaryPackage
) -> tuple[LabelHit, str, str] | None:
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
    digits = (
        None
        if code or _needs_page_mark(row.get("line_code"))
        else _registry_digits(row.get("line_code"))
    )
    if digits and digits != label:
        owners = glossary.concepts_for_code(digits)
        if len(owners) == 1:
            resolved = glossary.resolve(digits) or glossary.resolve(f"стр. {digits}")
            if (
                resolved is not None
                and resolved.kind == "hidden"
                and structure_pass(
                    row, glossary.concepts[resolved.concept], label=label
                )
                and not _detail_under_inclusion_total(row, glossary, resolved.concept)
            ):
                return resolved, "exact", "line_code"
    if code and code != label:
        coded = glossary.resolve_match(code)
        if coded is not None:
            hit, strength = coded
            if structure_pass(
                row, glossary.concepts[hit.concept], label=label
            ) and not _detail_under_inclusion_total(row, glossary, hit.concept):
                return hit, strength, "line_code"
    heading = _heading_hit(row, glossary, label)
    if heading is None:
        return None
    hit, strength = heading
    return hit, strength, "section_heading"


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

    path = label_path(row)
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


HUMAN = _HUMAN


OPERATING_PROFIT_REVIEW = _OPERATING_PROFIT_REVIEW


ambiguous_label = _ambiguous_label


debt_context = _debt_context


detail_under_inclusion_total = _detail_under_inclusion_total


heading_hit = _heading_hit


lease_breakdown = _lease_breakdown


mentions = _mentions


nearest_heading = _nearest_heading


operating_profit_review = _operating_profit_review


price_terms = _price_terms


terms_key = _terms_key


via_heading = _via_heading

__all__ = [
    "HUMAN",
    "OPERATING_PROFIT_MEANING",
    "OPERATING_PROFIT_REVIEW",
    "ambiguous_label",
    "debt_context",
    "detail_under_inclusion_total",
    "heading_hit",
    "lease_breakdown",
    "mentions",
    "nearest_heading",
    "operating_profit_review",
    "price_terms",
    "terms_key",
    "via_heading",
]
