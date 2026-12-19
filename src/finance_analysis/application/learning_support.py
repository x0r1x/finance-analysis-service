"""Общие сигналы, метки и нарезка фактов для обучения глоссария."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal

from ulid import ULID

from finance_analysis.application.catalog import load_dimensions
from finance_analysis.domain.mapping import (
    SIGNAL_WEIGHTS,
    LabelingInput,
    lexical_hit,
)
from finance_analysis.domain.periods import normalize_label

IMPORTANCE_WEIGHT = {
    "critical": 4.0,
    "component": 2.0,
    "material": 1.5,
    "peripheral": 1.0,
    "normal": 1.0,
}
_CYRILLIC = re.compile(r"[а-яё]", re.IGNORECASE)
HUMAN_KINDS = {
    "concept.confirmed": "confirmed",
    "concept.set": "set",
    "concept.rejected": "rejected",
    "concept.ignored": "ignored",
    "concept.absent": "absent",
}

FACT_SLICE = 20_000


def lang_of(text: str) -> str:
    return "ru" if _CYRILLIC.search(text or "") else "en"


def signal(
    job_id: str,
    profile: str | None,
    key: str | None,
    label: str,
    concept: str | None,
    polarity: str,
    kind: str,
    **extra,
) -> dict | None:
    """Сигнал с обязательным label_norm. Подпись из одних знаков не пишется."""

    label_norm = normalize_label(label).strip()
    if not label_norm:
        return None
    return {
        "signal_id": str(ULID()),
        "job_id": job_id,
        "profile_id": profile,
        "binding_key": key,
        "label_norm": label_norm,
        "label_text": label,
        "lang": lang_of(label),
        "concept": concept,
        "polarity": polarity,
        "kind": kind,
        "weight": SIGNAL_WEIGHTS[kind],
        "at_utc": datetime.now(UTC),
        **extra,
    }


def add_signal(rows: list[dict], row: dict | None) -> None:
    if row is not None:
        rows.append(row)


def label_is_known(package, label: str) -> bool:
    """Метка есть в глоссарии. Общая метка нескольких понятий тоже известна: resolve её не отдаёт."""

    text = label.strip()
    if not text:
        return False
    return package.resolve(text) is not None or bool(package.ambiguous_hits(text))


def still_unmapped(row: dict, package) -> bool:
    """Уже привязанная строка не идёт в предложения. Решение — по исходной метке, не по очищенному телу."""

    path = str(row.get("path_text") or "")
    label = path.split(" › ")[-1].strip() if path else ""
    if not label:
        label = str(row.get("label_norm") or "")
    probe = {"label": label, "unit": row.get("unit") or ""}
    if len(package.ambiguous_hits(label)) >= 2:
        return False
    return lexical_hit(probe, package) is None


def auto_scope(row: dict) -> str | None:
    """Куда класть авто-метку. Без профиля alt не публикуется: он остаётся предложением."""

    scope = str(row.get("scope") or "")
    kind = row.get("label_kind")
    if kind == "hidden":
        return scope if scope.startswith("profile:") else None
    if kind != "alt":
        return None
    if (
        int(row.get("profiles") or 0) >= 2
        and not row.get("conflicts")
        and scope == "global"
    ):
        return "global"
    return scope if scope.startswith("profile:") else None


def glossary_labels(
    package, documents: list[dict]
) -> tuple[dict[str, str], dict[str, set[str]], dict[str, list[str]]]:
    owned: dict[str, str] = {}
    negatives: dict[str, set[str]] = {}
    known: dict[str, list[str]] = {}
    for concept_id, concept in package.concepts.items():
        negatives[concept_id] = set(concept.negative)
        texts = list(concept.pref.values())
        for document in documents:
            glossary = (document.get("glossaries") or {}).get(concept_id) or {}
            for kind in ("alt", "hidden"):
                for values in (glossary.get(kind) or {}).values():
                    texts.extend(
                        [values] if isinstance(values, str) else list(values or [])
                    )
            for block in (glossary.get("scoped") or {}).values():
                if not isinstance(block, dict):
                    continue
                for kind in ("alt", "hidden"):
                    bucket = block.get(kind) or {}
                    if not isinstance(bucket, dict):
                        continue
                    for values in bucket.values():
                        texts.extend(
                            [values] if isinstance(values, str) else list(values or [])
                        )
        known[concept_id] = [text for text in texts if isinstance(text, str)]
        for text in known[concept_id]:
            owned[normalize_label(text).strip()] = concept_id
    return owned, negatives, known


def stamp(value) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    return datetime.strptime(str(value)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=UTC)


def absorb_facts(facts, order, cell_row, values) -> None:
    for fact in facts or []:
        # Проекция пишет факты строки по index периода оси: первый порядок появления и есть порядок оси.
        order.setdefault((fact["axis_id"], fact["period_id"]), len(order))
        if fact.get("cell_id"):
            cell_row[fact["cell_id"]] = fact["row_key"]
        # normalized_value — поле builder, если оно есть. Иначе это копия value_dec.
        # scale_factor приходит на строке dim_row и здесь не умножается.
        number = fact.get("normalized_value")
        if number is None:
            number = fact.get("value_dec")
        if number is not None and fact.get("row_key"):
            values[fact["row_key"]][(fact["axis_id"], fact["period_id"])] = Decimal(
                str(number)
            )


def labeling_input(
    prepared, bindings, facts, links, package, identities
) -> LabelingInput:
    values: dict[str, dict[tuple[str, str], Decimal]] = defaultdict(dict)
    cell_row: dict[str, str] = {}
    order: dict[tuple[str, str], int] = {}
    absorb_facts(facts, order, cell_row, values)
    return labeling_from(
        prepared, bindings, links, package, identities, values, cell_row, order
    )


def labeling_from(
    prepared, bindings, links, package, identities, values, cell_row, order
) -> LabelingInput:
    precedents: dict[str, set[str]] = defaultdict(set)
    for link in links or []:
        parent = link.get("row_key")
        child = cell_row.get(link.get("ref_cell"))
        if parent and child:
            precedents[parent].add(child)
    return LabelingInput(
        rows=list(prepared),
        values=dict(values),
        precedents=dict(precedents),
        bindings={row["binding_key"]: row for row in bindings},
        concepts=dict(package.concepts),
        identities=identities,
        order=order,
        units=dict(load_dimensions().unit_specs),
    )
