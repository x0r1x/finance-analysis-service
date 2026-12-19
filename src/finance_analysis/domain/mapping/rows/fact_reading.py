"""Чтение фактов книги: сумма строки, масштаб, привязка и ключ периода.

``_figure`` и ``_sums`` остаются в ``metrics``: их тела импортируют ``note_fact``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from finance_analysis.domain.mapping.rows.binding_resolution import declared_concept
from finance_analysis.domain.model_types import sheet_name_key
from finance_analysis.domain.periods import basis_of

SCALE_ASSUMED = (
    "Масштаб одной стороны не подтверждён. Принято, что обе стороны выражены в единицах книги, "
    "и коэффициент рассчитан по числам на листе."
)

_BOUND = frozenset({"bound", "bound_with_warning"})

# Источники привязки от человека: только они отменяют `concept.absent` (§5.10.5).
HUMAN_SOURCES = frozenset({"confirmed", "profile"})

# shortcut: имена листов Outputs скопированы из sheet_roles.yaml. У привязки нет колонки листа: имя берётся из sheet, иначе из первого сегмента row_key. Поднять, когда привязка хранит лист.
_OUTPUT_SHEETS = frozenset({"outputs", "output", "итоги", "сводка"})


def _output_sheet(row: dict) -> bool:
    sheet = row.get("sheet")
    if not isinstance(sheet, str) or not sheet.strip():
        key = row.get("row_key")
        sheet = key.split("|", 1)[0] if isinstance(key, str) and "|" in key else ""
    return bool(sheet) and sheet_name_key(str(sheet)) in _OUTPUT_SHEETS


def _binding_evidence(binding: Mapping[str, Any]) -> dict:
    evidence = binding.get("evidence")
    if isinstance(evidence, dict):
        return evidence
    raw = binding.get("evidence_json")
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw:
        import json

        try:
            loaded = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return loaded if isinstance(loaded, dict) else {}
    return {}


def _dated_periods(periods: list[dict]) -> list[dict]:
    found = []
    for period in periods:
        start = _as_date(period.get("period_start"))
        end = _as_date(period.get("period_end"))
        found.append({**period, "period_start": start, "period_end": end})
    return sorted(
        found,
        key=lambda item: (
            item["period_end"] or date.min,
            int(item.get("period_index") or 0),
        ),
    )


def _as_date(value) -> date | None:
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value:
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _bound_name(binding: dict, default: str) -> str:
    """Имя понятия основной строки: ``effective_concept``, иначе ``concept``."""

    return declared_concept(binding) or default


def _flow_basis(binding: Mapping[str, Any]) -> str:
    basis, source = basis_of(binding)
    if basis == "ytd" and source in {"header", "formula"}:
        return "period"
    return basis


def _primaries(
    bindings: list[dict], absent: frozenset[str] = frozenset()
) -> dict[str, dict]:
    found = {}
    for row in bindings:
        concept = declared_concept(row)
        if not (row.get("is_primary") and row.get("status") in _BOUND and concept):
            continue
        # Устаревшая основная строка не входит в расчёт: её отбрасывает и резолвер входа.
        if row.get("stale"):
            continue
        if concept in absent and row.get("source") not in HUMAN_SOURCES:
            continue
        found[concept] = row
    return found


def absent_concepts(
    bindings: list[dict], absent: frozenset[str] = frozenset()
) -> set[str]:
    """`concept.absent` из журнала и строки, которые человек снял с отсутствующего понятия."""

    marked = {
        declared_concept(row)
        for row in bindings
        if row.get("source") == "confirmed"
        and row.get("status") == "unknown"
        and declared_concept(row)
    }
    restored = {
        concept
        for concept, row in _primaries(bindings).items()
        if row.get("source") in HUMAN_SOURCES
    }
    return (marked | set(absent)) - restored


def _groups(bindings: list[dict]) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {}
    for row in bindings:
        concept = declared_concept(row)
        if row.get("is_primary") and concept and not row.get("stale"):
            grouped.setdefault(concept, []).append(row)
    return grouped


def aligned_keys(periods: list[dict]) -> dict[tuple[str, str], tuple]:
    """(axis_id, period_id) → ключ шкалы: (`timeline_id`, `period_index`), иначе свой."""

    found = {}
    for period in periods:
        timeline = period.get("timeline_id")
        index = period.get("period_index")
        if timeline and index is not None:
            found[(period["axis_id"], period["period_id"])] = (timeline, int(index))
    return found


def _axes_of(facts: list[dict], binding: Mapping[str, Any]) -> set[str]:
    return {
        fact["axis_id"] for fact in facts if fact.get("row_key") == binding["row_key"]
    }


def _component_cells(
    facts: list[dict], binding: dict, periods: list[dict]
) -> list[str]:
    """Ячейки строки понятия за указанные периоды. Пустой список, если ячеек нет."""

    wanted = {(item.get("axis_id"), item.get("period_id")) for item in periods}
    found = []
    for fact in facts:
        if fact.get("row_key") != binding.get("row_key"):
            continue
        if (fact.get("axis_id"), fact.get("period_id")) not in wanted:
            continue
        cell = fact.get("cell_id")
        if cell and cell not in found:
            found.append(str(cell))
    return found


def unconfirmed_scale(facts: list[dict], bindings: Sequence[Mapping[str, Any]]) -> bool:
    """Число строки спорит с её масштабом.

    Отсутствие масштаба у одной стороны отказом не является: тогда обе стороны
    берутся числами на листе.
    """

    return any(_scale_kind(facts, binding) == "unconfirmed" for binding in bindings)


def _assume_sheet_units(
    facts: list[dict], bindings: Sequence[Mapping[str, Any]], warnings: list[dict]
) -> bool:
    """Масштаб умножает коэффициент, только если он есть у каждой стороны.

    Иначе стороны считаются в единицах книги. Предупреждение одно на расчёт.
    """

    if _scale_policy(facts, bindings) != "sheet":
        return False
    warnings.append({"code": "scale_assumed", "params": {"message": SCALE_ASSUMED}})
    return True


def _scale_policy(facts: list[dict], bindings: Sequence[Mapping[str, Any]]) -> str:
    known = sum(_stored_scale(facts, binding) is not None for binding in bindings)
    if known == 0 or known == len(bindings):
        return "plain" if known == 0 else "apply"
    return "sheet"


def _home_period(facts: list[dict], binding: dict, periods: list[dict]) -> dict | None:
    """Первый период оси числителя. Чужая ось в начале списка периодов не годится."""

    axes = {
        fact.get("axis_id")
        for fact in facts
        if fact.get("row_key") == binding.get("row_key")
    }
    for period in periods:
        if period.get("axis_id") in axes:
            return period
    return None


def _scale_bundle(facts: list[dict], named: dict[str, dict]) -> tuple[dict, dict]:
    components = {}
    scales = {}
    for name, binding in named.items():
        cells: list[str] = []
        for fact in facts:
            if fact.get("row_key") != binding.get("row_key"):
                continue
            cell = fact.get("cell_id")
            if cell and str(cell) not in cells:
                cells.append(str(cell))
        components[name] = cells
        scales[name] = _stored_scale(facts, binding)
    return components, scales


def _stored_scale(facts: list[dict], binding: Mapping[str, Any]):
    for fact in facts:
        if fact.get("row_key") != binding.get("row_key"):
            continue
        scale = fact.get("scale_factor")
        if scale not in (None, ""):
            return scale
    return None


def _scale_kind(facts: list[dict], binding: Mapping[str, Any]) -> str:
    kinds = {
        _one_scale(fact)
        for fact in facts
        if fact.get("row_key") == binding.get("row_key")
    }
    if not kinds:
        return "raw"
    if kinds == {"raw"} or kinds == {"base"}:
        return next(iter(kinds))
    return "unconfirmed"


def _one_scale(fact: dict) -> str:
    raw = _decimal(fact.get("value_dec"))
    if raw is None:
        raw = _decimal(fact.get("value"))
    norm = _decimal(fact.get("normalized_value"))
    scale = _scale(fact.get("scale_factor"))
    if scale is None:
        return "raw"
    if scale == 1:
        return "base"
    if raw is not None and norm is not None and _close(norm, raw * scale):
        return "base"
    if raw is not None and (norm is None or norm == raw):
        return "base"
    return "unconfirmed"


def _figure_taken(
    fact: dict, *, sheet: bool = False
) -> tuple[Decimal | None, str | None, Decimal | None]:
    """Эффективное значение, поле, из которого оно взято, и сырое значение этого поля."""

    raw_dec = _decimal(fact.get("value_dec"))
    raw_val = _decimal(fact.get("value"))
    norm = _decimal(fact.get("normalized_value"))
    sheet_field = (
        "value_dec"
        if raw_dec is not None
        else ("value" if raw_val is not None else None)
    )
    sheet_raw = raw_dec if raw_dec is not None else raw_val
    if sheet:
        if sheet_raw is not None:
            return sheet_raw, sheet_field, sheet_raw
        if norm is not None:
            return norm, "normalized_value", norm
        return None, None, None
    scale = _scale(fact.get("scale_factor"))
    if scale is None or scale == 1:
        if norm is not None:
            return norm, "normalized_value", norm
        if sheet_raw is not None:
            return sheet_raw, sheet_field, sheet_raw
        return None, None, None
    if sheet_raw is not None and norm is not None and _close(norm, sheet_raw * scale):
        return norm, "normalized_value", norm
    if sheet_raw is not None and (norm is None or norm == sheet_raw):
        return sheet_raw * scale, sheet_field, sheet_raw
    if norm is not None:
        return norm, "normalized_value", norm
    return None, None, None


def _decimal(value) -> Decimal | None:
    if value is None or value == "":
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _scale(value) -> Decimal | None:
    number = _decimal(value)
    if number is None or number == 0:
        return None
    return number


def _close(left: Decimal, right: Decimal) -> bool:
    return abs(left - right) <= max(abs(right) * Decimal("0.0001"), Decimal("0.01"))


def _payment(value: Decimal, convention: str) -> Decimal:
    if convention == "outflow_positive":
        return value
    return -value if value < 0 else value


def _row(metric, period, value, status, reason) -> dict:
    return {
        "metric": metric,
        "axis_id": period["axis_id"],
        "period_id": period["period_id"],
        "period_key_base": period.get("period_key_base"),
        "period_marker": period.get("period_marker"),
        "value": value,
        "status": status,
        "reason": reason,
    }


BOUND = _BOUND
as_date = _as_date
assume_sheet_units = _assume_sheet_units
axes_of = _axes_of
binding_evidence = _binding_evidence
bound_name = _bound_name
close = _close
component_cells = _component_cells
dated_periods = _dated_periods
as_decimal = _decimal
figure_taken = _figure_taken
flow_basis = _flow_basis
groups = _groups
home_period = _home_period
one_scale = _one_scale
output_sheet = _output_sheet
payment = _payment
primaries = _primaries
row = _row
scale = _scale
scale_bundle = _scale_bundle
scale_kind = _scale_kind
scale_policy = _scale_policy
stored_scale = _stored_scale
