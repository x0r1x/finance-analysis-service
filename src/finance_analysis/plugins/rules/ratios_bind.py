"""ratios bind."""

from __future__ import annotations

from decimal import Decimal

from finance_analysis.domain.calculation import stamp_facts
from finance_analysis.domain.findings import AuditInput
from finance_analysis.domain.mapping import declared_concept

_TOLERANCE = Decimal("0.005")


_BOUND = frozenset({"bound", "bound_with_warning"})


def _legacy_bound_row(data: AuditInput, concept: str) -> dict | None:
    """Старый просмотр, только когда плана нет.

    Единственная bound-строка, включая stale. Это не правило разрешения:
    анализ план передаёт, и тогда вход берётся только из него.
    Калькулятор без плана stale уже отбрасывает. Здесь фильтр не добавляется:
    у golden-аудита привязок нет, а прямой тест этой строки ожидание не двигает
    счётчики книг.
    """

    found = [
        row
        for row in data.bindings
        if row.get("is_primary")
        and row.get("status") in _BOUND
        and declared_concept(row) == concept
    ]
    return found[0] if len(found) == 1 else None


def _primary(data: AuditInput, concept: str, metric: str | None = None) -> dict | None:
    """Строка входа метрики. План подтверждает её или отказывает.

    Без плана остаётся `_legacy_bound_row`. Понятие, которого нет в плане, не
    добирается из привязок.
    """

    plan = (data.plans or {}).get(metric or "")
    if plan is None:
        return _legacy_bound_row(data, concept)
    item = next((row for row in plan.inputs if row.concept == concept), None)
    if item is None:
        return None
    from finance_analysis.domain.calculation import recover_row

    found = recover_row(data.bindings, item)
    return found if isinstance(found, dict) else None


def _cached_model_row(data: AuditInput, concept: str) -> dict | None:
    """Кэш модели, не вход формулы. В plan.inputs это понятие не добавляется."""

    return _legacy_bound_row(data, concept)


def _cached(data: AuditInput, row_key: str) -> dict[tuple[str, str], Decimal]:
    values = {}
    for fact in data.facts:
        if fact.get("row_key") != row_key:
            continue
        number = fact.get("normalized_value")
        if number is None:
            number = fact.get("value_dec")
        if number is None:
            continue
        values[(fact["axis_id"], fact["period_id"])] = Decimal(str(number))
    return values


def _scaled_facts(data: AuditInput) -> list[dict]:
    """Масштаб строки из проекции, как в расчёте коэффициентов.

    В факте масштаба нет: он лежит в строке. Без него нормализованная EBITDA
    делится на проценты в единицах листа, и справочный ICR расходится в тысячу раз.
    Конкретная единица строки копируется на факт тем же шагом. Обход формулы
    остаётся у правила размерности и у масштаба формы, а не у каждого факта.
    """

    return stamp_facts(data.facts, data.rows, data.unit_dimensions)


def _row_axes(data: AuditInput, row_key: str) -> set[str]:
    return {
        axis_id
        for fact in data.facts
        if fact.get("row_key") == row_key
        and isinstance(axis_id := fact.get("axis_id"), str)
    }


def _bound_rows(data: AuditInput, concept: str) -> list[str]:
    found = []
    for row in data.bindings:
        if row.get("status") not in _BOUND:
            continue
        if declared_concept(row) != concept or not row.get("row_key"):
            continue
        if row["row_key"] not in found:
            found.append(row["row_key"])
    return found


def _same_period(
    values: dict[tuple[str, str], Decimal], key: tuple[str, str]
) -> Decimal | None:
    if key in values:
        return values[key]
    return next(
        (
            item
            for (axis, period), item in values.items()
            if period == key[1] and axis != key[0]
        ),
        None,
    )


def _fact_number(fact: dict) -> Decimal | None:
    number = fact.get("normalized_value")
    if number is None:
        number = fact.get("value_dec")
    if number is None:
        return None
    return Decimal(str(number))


def _named_cells(
    data: AuditInput,
    ratio_row: str,
    ebitda_row: str,
    numerator_rows: list[str],
    period_id: str,
) -> list[str]:
    cells = []
    for fact in data.facts:
        if fact.get("period_id") != period_id or not fact.get("cell_id"):
            continue
        if fact.get("row_key") == ebitda_row or fact.get("row_key") in numerator_rows:
            cells.append(fact["cell_id"])
    watched = {ratio_row, *numerator_rows}
    for link in data.links:
        ref = link.get("ref_cell")
        if link.get("row_key") in watched and ref and ref not in cells:
            cells.append(ref)
    return cells


BOUND = _BOUND


TOLERANCE = _TOLERANCE


bound_rows = _bound_rows


cached = _cached


cached_model_row = _cached_model_row


fact_number = _fact_number


legacy_bound_row = _legacy_bound_row


named_cells = _named_cells


primary = _primary


row_axes = _row_axes


same_period = _same_period


scaled_facts = _scaled_facts

__all__ = [
    "BOUND",
    "TOLERANCE",
    "bound_rows",
    "cached",
    "cached_model_row",
    "fact_number",
    "legacy_bound_row",
    "named_cells",
    "primary",
    "row_axes",
    "same_period",
    "scaled_facts",
]
