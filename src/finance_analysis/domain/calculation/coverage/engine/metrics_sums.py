"""metrics sums."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from finance_analysis.domain.calculation.evidence.calculation_evidence import (
    EvidenceBook,
    FactObservation,
)
from finance_analysis.domain.calculation.plan.fact_note import note_fact
from finance_analysis.domain.mapping import as_decimal as _decimal
from finance_analysis.domain.mapping import figure_taken as _figure_taken
from finance_analysis.domain.mapping import primaries as _primaries
from finance_analysis.domain.mapping.rows.fact_reading import close as _close
from finance_analysis.domain.mapping.rows.fact_reading import groups as _groups
from finance_analysis.domain.mapping.rows.fact_reading import scale as _scale
from finance_analysis.domain.periods import restate_series


def _note(book: EvidenceBook | None, concept: str | None, key) -> dict | None:
    if book is None or concept is None:
        return None
    for item in book.notes or []:
        if item.get("concept") == concept and item.get("key") == key:
            return item
    return None


note = _note


def _scale_mark(
    fact: dict, *, sheet: bool, policy: str
) -> tuple[Decimal | None, str, bool, str]:
    """Решение о масштабе факта. Пустой шаг из него не пишется."""

    scale = _scale(fact.get("scale_factor"))
    if scale is None or policy == "plain":
        return None, "plain", False, "unset"
    if sheet or policy == "sheet":
        return scale, "sheet", False, "sheet"
    raw_dec = _decimal(fact.get("value_dec"))
    raw_val = _decimal(fact.get("value"))
    norm = _decimal(fact.get("normalized_value"))
    sheet_raw = raw_dec if raw_dec is not None else raw_val
    if scale == 1:
        return scale, "apply", True, "unit"
    if sheet_raw is not None and norm is not None and _close(norm, sheet_raw * scale):
        return scale, "apply", True, "normalized_value"
    if sheet_raw is not None and (norm is None or norm == sheet_raw):
        return scale, "apply", True, "multiplied"
    return scale, "apply", True, "normalized_value"


def _duplicate_sum_facts(facts, row_key, aligned, located, sheet):
    buckets: dict[tuple, list[tuple[Decimal, dict]]] = {}
    for fact in facts:
        if fact.get("row_key") != row_key:
            continue
        number, field, raw = _figure_taken(fact, sheet=sheet)
        if number is None or field is None or raw is None:
            continue
        own = (fact["axis_id"], fact["period_id"])
        period = located.get(own) or {}
        start, end = period.get("period_start"), period.get("period_end")
        if start is None or end is None:
            continue
        marker = period.get("period_marker")
        if not isinstance(marker, str) or not marker.strip():
            period_id = period.get("period_id")
            marker = (
                period_id.split("@", 1)[1]
                if isinstance(period_id, str) and "@" in period_id
                else ""
            )
        token = (
            aligned.get(own, own),
            start,
            end,
            period.get("grain"),
            marker.strip().casefold() if isinstance(marker, str) else "",
        )
        buckets.setdefault(token, []).append((Decimal(number), fact))
    drop: set[int] = set()
    for items in buckets.values():
        if len({amount for amount, _fact in items}) > 1:
            drop.update(id(item) for _amount, item in items)
            continue
        if len(items) < 2:
            continue
        kept = min(
            items,
            key=lambda item: (
                "" if item[1].get("cell_id") is None else str(item[1]["cell_id"]),
                str(item[1].get("period_id") or ""),
                str(item[1].get("axis_id") or ""),
            ),
        )
        drop.update(id(item) for _amount, item in items if item is not kept[1])
    return drop


def _sums(
    facts: list[dict],
    binding: Mapping[str, Any],
    aligned: dict | None = None,
    periods: list[dict] | None = None,
    *,
    sheet: bool = False,
    book: EvidenceBook | None = None,
    concept: str | None = None,
    scale_policy: str = "plain",
    considered: str | None = None,
) -> dict[tuple, Decimal]:
    """Сумма строки по ключу шкалы. Нарастающий итог переводится в значение за период.

    Перевод делается только когда у привязки есть календарь и способ показа
    поставлен по заголовку или по формуле. Строка `ltm` здесь не складывается
    и не выбрасывается: окно само берёт её конец.
    """

    totals: dict[tuple, Decimal] = {}
    grouped: dict[tuple, list[dict]] = {}
    row_key = binding["row_key"]
    aligned = aligned or {}
    located = {
        (period.get("axis_id"), period.get("period_id")): period
        for period in periods or []
    }
    # Один физический период на ключе и в сценарии: равные дубли схлопываются
    # в одну цитату, разные числа в сумму не входят.
    drop = _duplicate_sum_facts(facts, row_key, aligned, located, sheet)
    for fact in facts:
        if fact.get("row_key") != row_key:
            continue
        number, field, raw = _figure_taken(fact, sheet=sheet)
        if number is None or field is None or raw is None:
            continue
        if id(fact) in drop:
            continue
        own = (fact["axis_id"], fact["period_id"])
        key = aligned.get(own, own)
        amount = Decimal(number)
        note_fact(fact)
        totals[key] = totals.get(key, Decimal(0)) + amount
        if book is not None:
            book.sums_additions += 1
            # Наблюдение отказа не становится использованием.
            # https://www.w3.org/TR/prov-dm/#term-Usage
            if (
                considered is None
                and concept is not None
                and book.opened_inputs is not None
                and concept not in book.opened_inputs
            ):
                book.opened_inputs.append(concept)
        cell = fact.get("cell_id")
        ref = f"cell:{cell}" if cell else f"fact:{fact['axis_id']}:{fact['period_id']}"
        grouped.setdefault(key, []).append(
            {
                "cell": str(cell) if cell else None,
                "ref": ref,
                "raw": raw,
                "effective": number,
            }
        )
        if book is not None and concept is not None:
            period = located.get(own) or {}
            index = period.get("period_index")
            factor, marked_policy, applied, source = _scale_mark(
                fact, sheet=sheet, policy=scale_policy
            )
            book.observations.append(
                FactObservation(
                    concept=concept,
                    cell_id=str(cell) if cell else None,
                    axis_id=str(fact["axis_id"]),
                    period_id=str(fact["period_id"]),
                    timeline_id=None
                    if period.get("timeline_id") is None
                    else str(period.get("timeline_id")),
                    period_index=None if index is None else int(index),
                    field=field,
                    sheet=sheet,
                    raw_value=raw,
                    effective_value=number,
                    scale_factor=factor,
                    scale_policy=marked_policy,
                    scale_applied=applied,
                    normalization_source=source,
                    considered=considered,
                    binding_key=binding.get("binding_key")
                    if isinstance(binding.get("binding_key"), str)
                    else None,
                )
            )
    origins = {
        key: {
            "cells": tuple(item["cell"] for item in items if item["cell"]),
            "refs": tuple(item["ref"] for item in items),
            "raw": sum((item["raw"] for item in items), Decimal(0)),
            "effective": totals[key],
        }
        for key, items in grouped.items()
    }
    if book is not None and concept is not None:
        book.origins.setdefault(concept, {}).update(origins)
    if periods is None:
        return totals
    journal: list | None = [] if book is not None else None
    restated = restate_series(
        totals, binding, periods, aligned, journal=journal, origins=origins
    )
    if book is not None and journal:
        for note in journal:
            note["concept"] = concept
        book.notes.extend(journal)
    return restated


sums = _sums


def _figure(fact: dict, *, sheet: bool = False) -> Decimal | None:
    """Величина ячейки.

    `sheet` берёт число на листе и не умножает его: так считается коэффициент,
    когда масштаб известен не у каждой стороны. Иначе заданный масштаб применяется,
    если нормализованное значение его ещё не учитывает.
    """

    value, _field, _raw = _figure_taken(fact, sheet=sheet)
    if value is not None:
        note_fact(fact)
    return value


figure = _figure

groups = _groups

primaries = _primaries

figure = _figure

note = _note

scale_mark = _scale_mark

sums = _sums
