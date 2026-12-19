"""ratios boundary."""

from __future__ import annotations

from finance_analysis.domain.findings import AuditInput
from finance_analysis.domain.model_types import sheet_name_key

from .ratios_bind import fact_number as _fact_number
from .ratios_bind import primary as _primary
from .ratios_bind import row_axes as _row_axes
from .ratios_cuts import CONFLICT as _CONFLICT
from .ratios_cuts import agreed as _agreed
from .ratios_cuts import all_formula as _all_formula
from .ratios_cuts import fact_formula as _fact_formula
from .ratios_cuts import formula_cuts as _formula_cuts
from .ratios_cuts import input_rank as _input_rank
from .ratios_cuts import map_cut as _map_cut
from .ratios_cuts import ordered_cuts as _ordered_cuts
from .ratios_cuts import precedent_refs as _precedent_refs
from .ratios_cuts import remember_cut as _remember_cut
from .ratios_cuts import span_cuts as _span_cuts
from .ratios_cuts import tied_latest as _tied_latest
from .ratios_cuts import trace_accepted as _trace_accepted
from .ratios_cuts import trace_row as _trace_row
from .ratios_form import STATEMENT_CONCEPTS as _STATEMENT_CONCEPTS
from .ratios_form import form_rows as _form_rows
from .ratios_periods import dedupe as _dedupe
from .ratios_periods import drop_plans as _drop_plans
from .ratios_periods import iso_date as _iso_date
from .ratios_periods import named_window as _named_window
from .ratios_periods import period_end as _period_end
from .ratios_periods import text as _text

_ACTUAL_UNKNOWN = "фактические периоды не определены, сверка с отчётностью не выполнена"


_ACTUAL_AMBIGUOUS = "граница факта «{value}» неоднозначна, сверка с отчётностью не выполнена: {candidates}"


_TRACED_AMBIGUOUS = (
    "граница фактов неоднозначна, сверка с отчётностью не выполнена: {candidates}"
)


_FORECAST_ASSUMPTION = "допущения прогноза, не факт"


_CLASS_REPORTING = frozenset({"reporting", "отчетность"})


_CLASS_ASSUMPTIONS = frozenset({"assumptions", "предпосылки"})


_NO_REPORTING = "на листах reporting нет ввода, который читают формулы"


_AXIS_MISS = "значение границы фактов не попало на ось сверяемой строки"


def _resolve_actuals(data: AuditInput) -> tuple | None:
    """Каскад границы факта: явное решение, маркер, профиль, затем структура.

    `("window", периоды, источник, граница)` — окно сверки. `("ambiguous",
    кандидаты, граница)` — база назвала несколько периодов и фактический не
    один. `None` — граница не определена: значение без периода или окно из одних планов.
    """

    decision = _text(data.actuals_end)
    marked = [
        period for period in data.periods if period.get("marker_class") == "actual"
    ]
    config = _text((data.profile or {}).get("actuals_end"))
    if decision:
        return _named_window(data, decision, "explicit")
    if marked:
        ordered = _drop_plans(_dedupe(marked), None)
        if not ordered:
            return None
        return ("window", ordered, "explicit", str(ordered[-1].get("period_id")))
    if config:
        return _named_window(data, config, "explicit")
    boundary = _structural_boundary(data)
    if boundary is None:
        return None
    if boundary[0] == "traced_ambiguous":
        return boundary
    source, end, cells, *rest = boundary
    resolved = _named_window(data, end, source)
    if resolved is None or resolved[0] != "window":
        return resolved
    return (*resolved, cells, rest[0] if rest else [])


def _structural_boundary(
    data: AuditInput,
) -> tuple[str, str, list[str]] | tuple[str, str, list[str], list[str]] | None:
    """Срез по своей строке или по прослеженному вводу, если строка целиком из формул.

    Ненулевое значение прогноза фактом не считается. Строка целиком из ввода даёт
    последнюю ячейку ввода, которая питает цепочку, без перехода в формулу на ней.
    Несколько настоящих дат не выбираются молча: это «граница фактов неоднозначна».
    """

    formula = _agreed(_formula_cuts(data))
    span = _agreed(_span_cuts(data))
    if (
        formula not in (None, _CONFLICT)
        and span not in (None, _CONFLICT)
        and formula == span
    ):
        return "structural", formula, []
    if formula not in (None, _CONFLICT) or span == _CONFLICT:
        return None
    traced = _traced_boundary(data)
    if traced is None:
        return None
    if traced[0] == "ambiguous":
        return ("traced_ambiguous", traced[1], traced[2] if len(traced) > 2 else [])
    period_id, cells, both = traced[1], traced[2], traced[3]
    diagnostics = traced[4] if len(traced) > 4 else []
    if not _trace_accepted(data, period_id, span, both):
        return None
    return "structural_traced", period_id, cells, diagnostics


def _sheet_classes(data: AuditInput) -> dict[str, str]:
    """Класс листа из профиля `sheet_class`. Пустой словарь — класс по имени не угадывается."""

    raw = (data.profile or {}).get("sheet_class")
    if not isinstance(raw, dict):
        return {}
    found = {}
    for name, klass in raw.items():
        if not isinstance(name, str) or not name.strip():
            continue
        token = str(klass or "").casefold().replace("ё", "е").strip()
        if token in _CLASS_REPORTING:
            found[sheet_name_key(name)] = "reporting"
        elif token in _CLASS_ASSUMPTIONS:
            found[sheet_name_key(name)] = "assumptions"
    return found


def _cell_sheet(cell: str) -> str:
    return cell.split("!", 1)[0] if "!" in cell else ""


def _reporting_traced(data: AuditInput, classes: dict[str, str]) -> tuple | None:
    """Общая граница книги: последний ввод отчётности, который формулы реально читают.

    Более ранний ввод отчётности не спорит. Ввод допущений границу не двигает.
    """

    reporting, assumptions, targets, saw = _reporting_inputs(data, classes)
    if not saw:
        return None
    notes = _assumption_notes(data, assumptions)
    if not reporting:
        return ("ambiguous", [], notes)
    return _reporting_cut(data, reporting, targets, notes)


def _reporting_inputs(
    data: AuditInput, classes: dict[str, str]
) -> tuple[list[dict], list[dict], list[str], bool]:
    reporting: list[dict] = []
    assumptions: list[dict] = []
    seen: set[str] = set()
    targets: list[str] = []
    saw = False
    for concept in _STATEMENT_CONCEPTS:
        primary = _primary(data, concept)
        primary_row = None if primary is None else primary.get("row_key")
        if (
            primary is None
            or not isinstance(primary_row, str)
            or not _all_formula(data, primary_row)
        ):
            continue
        saw = True
        targets.extend(_row_axes(data, primary_row))
        keys = [primary.get("row_key")]
        keys.extend(ref.get("row_key") for ref in _form_rows(data, concept, primary))
        for key in keys:
            if isinstance(key, str):
                _collect_reporting_facts(
                    data, key, classes, seen, reporting, assumptions
                )
    return reporting, assumptions, targets, saw


def _collect_reporting_facts(
    data: AuditInput,
    key,
    classes: dict[str, str],
    seen: set[str],
    reporting: list[dict],
    assumptions: list[dict],
) -> None:
    if not key:
        return
    for refs in _precedent_refs(data, key).values():
        for ref in refs:
            if not ref or ref in seen:
                continue
            fact = data.facts_by_cell.get(ref)
            if fact is None or not fact.get("cell_id"):
                continue
            if _fact_formula(data, fact) or _fact_number(fact) is None:
                continue
            seen.add(ref)
            kind = classes.get(sheet_name_key(_cell_sheet(ref)))
            if kind == "reporting":
                reporting.append(fact)
            elif kind == "assumptions":
                assumptions.append(fact)


def _reporting_cut(
    data: AuditInput, reporting: list[dict], targets: list[str], notes: list[dict]
) -> tuple:
    latest = _tied_latest(data, reporting)
    mapped: list[str] = []
    cells: list[str] = []
    for fact in latest:
        boundary = _one_boundary(data, fact, targets)
        cell = str(fact.get("cell_id"))
        if boundary is None:
            return ("ambiguous", _cuts_of(data, latest), notes)
        mapped.append(boundary)
        if cell not in cells:
            cells.append(cell)
    agreed = _agree_boundaries(data, mapped)
    if agreed is None:
        grouped: dict[str, list[str]] = {}
        for period, cell in zip(mapped, cells, strict=True):
            _remember_cut(grouped, period, [cell])
        return ("ambiguous", _ordered_cuts(data, grouped), notes)
    return ("cut", agreed, cells, True, notes)


def _cuts_of(data: AuditInput, facts: list[dict]) -> list[tuple[str, list[str]]]:
    grouped: dict[str, list[str]] = {}
    for fact in facts:
        _remember_cut(grouped, str(fact.get("period_id")), [str(fact.get("cell_id"))])
    return _ordered_cuts(data, grouped)


def _one_boundary(data: AuditInput, fact: dict, targets: list[str]) -> str | None:
    """Один логический период на осях сверки. Разные `period_id` одной даты конца — не две границы."""

    periods = []
    seen: set[tuple] = set()
    for axis in dict.fromkeys(targets):
        item = _map_cut(
            data, str(fact.get("row_key")), str(fact.get("period_id")), axis
        )
        if not item or (axis, item) in seen:
            continue
        seen.add((axis, item))
        period = next(
            (
                row
                for row in data.periods
                if row.get("axis_id") == axis and str(row.get("period_id")) == str(item)
            ),
            None,
        )
        if period is not None:
            periods.append(period)
    if not periods:
        return None
    ids = list(dict.fromkeys(str(period.get("period_id")) for period in periods))
    if len(ids) == 1:
        return ids[0]
    ends = [_period_end(period) for period in periods]
    if all(end is not None for end in ends) and len(set(ends)) == 1:
        end = ends[0]
        return None if end is None else end.isoformat()
    return None


def _agree_boundaries(data: AuditInput, values: list[str]) -> str | None:
    if not values:
        return None
    if len(set(values)) == 1:
        return values[0]
    ends = []
    for value in values:
        parsed = _iso_date(value)
        if parsed is not None:
            ends.append(parsed)
            continue
        found = {
            end
            for period in data.periods
            if str(period.get("period_id")) == value
            and (end := _period_end(period)) is not None
        }
        if len(found) != 1:
            return None
        ends.append(next(iter(found)))
    if len(set(ends)) != 1:
        return None
    return ends[0].isoformat()


def _assumption_notes(data: AuditInput, facts: list[dict]) -> list[dict]:
    notes = []
    seen: set[str] = set()
    for fact in sorted(
        facts,
        key=lambda item: (*_input_rank(data, item), str(item.get("cell_id") or "")),
    ):
        cell = str(fact.get("cell_id"))
        if cell in seen:
            continue
        seen.add(cell)
        notes.append(
            {
                "cell": cell,
                "period": str(fact.get("period_id")),
                "message": _FORECAST_ASSUMPTION,
            }
        )
    return notes


def _traced_boundary(data: AuditInput) -> tuple | None:
    classes = _sheet_classes(data)
    if classes:
        return _reporting_traced(data, classes)
    grouped: dict[str, list[str]] = {}
    main_ids: set[str] = set()
    form_ids: set[str] = set()
    saw = False
    for concept in _STATEMENT_CONCEPTS:
        primary = _primary(data, concept)
        if primary is None or not _all_formula(data, primary.get("row_key")):
            continue
        saw = True
        for period, group in _trace_row(data, primary.get("row_key")):
            main_ids.add(period)
            _remember_cut(grouped, period, group)
        for ref in _form_rows(data, concept, primary):
            for period, group in _trace_row(data, ref.get("row_key")):
                form_ids.add(period)
                _remember_cut(grouped, period, group)
    if not saw or not grouped:
        return None
    ordered = _ordered_cuts(data, grouped)
    if len(ordered) > 1:
        return ("ambiguous", ordered, [])
    period, cells = ordered[0]
    both = period in main_ids and form_ids == {period}
    return ("cut", period, cells, both, [])


ACTUAL_AMBIGUOUS = _ACTUAL_AMBIGUOUS
ACTUAL_UNKNOWN = _ACTUAL_UNKNOWN
AXIS_MISS = _AXIS_MISS
NO_REPORTING = _NO_REPORTING
TRACED_AMBIGUOUS = _TRACED_AMBIGUOUS
resolve_actuals = _resolve_actuals

__all__ = [
    "ACTUAL_AMBIGUOUS",
    "ACTUAL_UNKNOWN",
    "AXIS_MISS",
    "NO_REPORTING",
    "TRACED_AMBIGUOUS",
    "resolve_actuals",
]
