"""ratios cuts."""

from __future__ import annotations

from datetime import date

from finance_analysis.domain.findings import AuditInput

from .ratios_bind import cached as _cached
from .ratios_bind import fact_number as _fact_number
from .ratios_bind import primary as _primary
from .ratios_bind import row_axes as _row_axes
from .ratios_form import STATEMENT_CONCEPTS as _STATEMENT_CONCEPTS
from .ratios_form import form_rows as _form_rows
from .ratios_form import primary_grain as _primary_grain
from .ratios_form import refs_of as _refs_of
from .ratios_periods import order as _order
from .ratios_periods import period_end as _period_end

_CONFLICT = "conflict"


def _remember_cut(grouped: dict[str, list[str]], period: str, cells: list[str]) -> None:
    bucket = grouped.setdefault(period, [])
    for cell in cells:
        if cell not in bucket:
            bucket.append(cell)


def _ordered_cuts(
    data: AuditInput, grouped: dict[str, list[str]]
) -> list[tuple[str, list[str]]]:
    def rank(period_id: str) -> tuple:
        ends = []
        indexes = []
        for period in data.periods:
            if period.get("period_id") != period_id:
                continue
            end = _period_end(period)
            if end is not None:
                ends.append(end)
            index = period.get("period_index")
            if isinstance(index, int) and not isinstance(index, bool):
                indexes.append(index)
        return (
            min(ends) if ends else date.max,
            min(indexes) if indexes else 10**9,
            period_id,
        )

    return [(period, sorted(grouped[period])) for period in sorted(grouped, key=rank)]


def _trace_accepted(
    data: AuditInput, period_id: str, span: str | None, both: bool
) -> bool:
    if span == period_id:
        return True
    if span is not None:
        return False
    if both:
        return True
    return _form_starts_after(data, period_id)


def _all_formula(data: AuditInput, row_key: str | None) -> bool:
    saw = False
    for fact in data.facts:
        if fact.get("row_key") != row_key:
            continue
        if _fact_number(fact) is None and not _fact_formula(data, fact):
            continue
        if not _fact_formula(data, fact):
            return False
        saw = True
    return saw


def _trace_row(data: AuditInput, row_key: str | None) -> list[tuple[str, list[str]]]:
    """Срезы прецедентов, которые реально питают строку. Разные даты не схлопываются."""

    if not row_key:
        return []
    targets = _row_axes(data, row_key)
    found: list[tuple[str, list[str]]] = []
    for other, refs in _precedent_refs(data, row_key).items():
        chosen = _precedent_cut(data, other, refs)
        if chosen is None:
            continue
        cut, cells = chosen
        mapped = next(
            (item for axis in targets if (item := _map_cut(data, other, cut, axis))),
            None,
        )
        if mapped is None:
            continue
        found.append((mapped, cells))
    return found


def _precedent_cut(
    data: AuditInput, row_key: str, refs: list[str]
) -> tuple[str, list[str]] | None:
    """Срез строки прецедента. Чужой период формулы и чужое понятие срез не дают."""

    switched = _row_switch(data, row_key)
    if switched is not None and _formula_periods_match(data, row_key):
        cells = [cell for cell in _input_cells(data, row_key, switched) if cell in refs]
        if cells:
            return switched, cells
    leaf = _latest_hardcoded(data, row_key, refs)
    if leaf is None:
        return None
    return str(leaf.get("period_id")), [str(leaf["cell_id"])]


def _formula_periods_match(data: AuditInput, row_key: str) -> bool:
    """Период формулы в графе совпадает с периодом её факта. Иначе смена ввода ложная."""

    saw = False
    for fact in data.facts:
        if fact.get("row_key") != row_key:
            continue
        cell = fact.get("cell_id")
        link = data.link_cells.get(cell) if cell else None
        if link is None:
            continue
        saw = True
        if not _link_period_on_axis(data, fact, link.period_id, cell):
            return False
    return saw


def _link_period_on_axis(
    data: AuditInput, fact: dict, period_id, cell: str | None
) -> bool:
    """Период формулы — пара оси факта и `period_id`, а не одноимённый период чужой оси."""

    if period_id != fact.get("period_id"):
        return False
    axis = fact.get("axis_id")
    owner = data.facts_by_cell.get(cell) if cell else None
    if owner is not None and owner.get("axis_id") != axis:
        return False
    if axis is None:
        return True
    return any(
        item.get("axis_id") == axis and item.get("period_id") == period_id
        for item in data.periods
    )


def _row_switch(data: AuditInput, row_key: str) -> str | None:
    agreed = _agreed(
        [
            _formula_switch(
                data,
                row_key,
                _order(
                    [period for period in data.periods if period.get("axis_id") == axis]
                ),
            )
            for axis in _row_axes(data, row_key)
        ]
    )
    return None if agreed in (None, _CONFLICT) else agreed


def _map_cut(
    data: AuditInput, source_row: str, period_id: str, target_axis: str
) -> str | None:
    sources = [
        period
        for period in data.periods
        if period.get("period_id") == period_id
        and period.get("axis_id") in _row_axes(data, source_row)
    ]
    targets = [
        period for period in data.periods if period.get("axis_id") == target_axis
    ]
    for source in sources:
        for target in targets:
            if target.get("period_id") == source.get("period_id"):
                return str(target.get("period_id"))
    for source in sources:
        end = _period_end(source)
        if end is None:
            continue
        for target in targets:
            if _period_end(target) == end:
                return str(target.get("period_id"))
    return None


def _input_cells(data: AuditInput, row_key: str, period_id: str) -> list[str]:
    cells = []
    for fact in data.facts:
        if (
            fact.get("row_key") != row_key
            or fact.get("period_id") != period_id
            or _fact_formula(data, fact)
        ):
            continue
        cell = fact.get("cell_id")
        if cell and cell not in cells and _fact_number(fact) is not None:
            cells.append(cell)
    return cells


def _precedent_refs(data: AuditInput, row_key: str) -> dict[str, list[str]]:
    """Ячейки прецедентов, до которых доходит цепочка. Формулы проходятся, ввод — нет."""

    seen: set[str] = set()
    found: dict[str, list[str]] = {}
    stack = [
        fact.get("cell_id")
        for fact in data.facts
        if fact.get("row_key") == row_key and fact.get("cell_id")
    ]
    while stack:
        cell = stack.pop()
        if not cell or cell in seen:
            continue
        seen.add(cell)
        for ref in _refs_of(data, cell):
            other = data.facts_by_cell.get(ref)
            if other is None or not other.get("row_key"):
                continue
            key = str(other.get("row_key"))
            if key != row_key:
                bucket = found.setdefault(key, [])
                if ref not in bucket:
                    bucket.append(ref)
            nxt = other.get("cell_id")
            if nxt and _fact_formula(data, other):
                stack.append(nxt)
    return found


def _latest_hardcoded(data: AuditInput, row_key: str, refs: list[str]) -> dict | None:
    """Последний ввод строки без формул среди ячеек, которые цепочка реально читает."""

    if any(
        fact.get("row_key") == row_key and _fact_formula(data, fact)
        for fact in data.facts
    ):
        return None
    leaves = []
    for ref in refs:
        fact = data.facts_by_cell.get(ref)
        if fact is None or fact.get("row_key") != row_key or not fact.get("cell_id"):
            continue
        if _fact_formula(data, fact) or _fact_number(fact) is None:
            continue
        leaves.append(fact)
    if not leaves:
        return None
    latest = _tied_latest(data, leaves)
    if len(latest) == 1 or len({fact.get("axis_id") for fact in latest}) == 1:
        return latest[-1]
    ends = [_period_end(_fact_period(data, fact) or {}) for fact in latest]
    if any(end is None for end in ends) or len(set(ends)) != 1:
        return None
    return latest[0]


def _fact_period(data: AuditInput, fact: dict) -> dict | None:
    return next(
        (
            item
            for item in data.periods
            if item.get("axis_id") == fact.get("axis_id")
            and item.get("period_id") == fact.get("period_id")
        ),
        None,
    )


def _input_rank(data: AuditInput, fact: dict) -> tuple:
    """Дата конца. Индекс периода сравнивается только внутри одной оси, в `_tied_latest`."""

    end = _period_end(_fact_period(data, fact) or {})
    return (end is not None, end or date.min)


def _tied_latest(data: AuditInput, facts: list[dict]) -> list[dict]:
    """Последние по дате. Номер периода чужой оси эту дату не выбирает."""

    if not facts:
        return []
    best = max(_input_rank(data, fact) for fact in facts)
    latest = [fact for fact in facts if _input_rank(data, fact) == best]
    if len({fact.get("axis_id") for fact in latest}) != 1:
        return latest

    def index(fact: dict) -> int:
        period = _fact_period(data, fact)
        value = period.get("period_index") if period else None
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        return -1

    top = max(index(fact) for fact in latest)
    return [fact for fact in latest if index(fact) == top]


def _form_starts_after(data: AuditInput, period_id: str) -> bool:
    saw = False
    for concept in _STATEMENT_CONCEPTS:
        primary = _primary(data, concept)
        if primary is None:
            continue
        primary_row = primary.get("row_key")
        if not isinstance(primary_row, str):
            continue
        boundary = next(
            (
                period
                for period in data.periods
                if period.get("period_id") == period_id
                and period.get("axis_id") in _row_axes(data, primary_row)
            ),
            None,
        )
        for ref in _form_rows(data, concept, primary):
            row_key = ref.get("row_key")
            first = _first_filled(data, row_key if isinstance(row_key, str) else None)
            if first is None or boundary is None:
                continue
            saw = True
            if not _immediately_before(data, boundary, first):
                return False
    return saw


def _first_filled(data: AuditInput, row_key: str | None) -> dict | None:
    if not row_key:
        return None
    values = _cached(data, row_key)
    axes = _row_axes(data, row_key)
    for period in _order(
        [item for item in data.periods if item.get("axis_id") in axes]
    ):
        if (period.get("axis_id"), period.get("period_id")) in values:
            return period
    return None


def _immediately_before(data: AuditInput, earlier: dict, later: dict) -> bool:
    left = _period_end(earlier)
    right = _period_end(later)
    grain = str(earlier.get("grain") or later.get("grain") or "").lower()
    if left is not None and right is not None and left < right:
        for period in data.periods:
            if grain and str(period.get("grain") or "").lower() not in ("", grain):
                continue
            end = _period_end(period)
            if end is not None and left < end < right:
                return False
        return True
    if earlier.get("axis_id") != later.get("axis_id"):
        return False
    ordered = [
        item.get("period_id")
        for item in _order(
            [
                item
                for item in data.periods
                if item.get("axis_id") == earlier.get("axis_id")
            ]
        )
    ]
    if earlier.get("period_id") not in ordered or later.get("period_id") not in ordered:
        return False
    return (
        ordered.index(later.get("period_id"))
        == ordered.index(earlier.get("period_id")) + 1
    )


def _boundary_hits_axis(data: AuditInput, primary: dict, actual: list[dict]) -> bool:
    """Граница лежит на оси сверяемой строки. Тот же `period_id` чужой оси не считается."""

    axes = _row_axes(data, primary.get("row_key") or "")
    if not axes:
        return False
    owned = {
        (period.get("axis_id"), period.get("period_id"))
        for period in data.periods
        if period.get("axis_id") in axes
    }
    return any(
        (period.get("axis_id"), period.get("period_id")) in owned for period in actual
    )


def _agreed(cuts: list[str | None]) -> str | None:
    present = [cut for cut in cuts if cut]
    if not present:
        return None
    if len(set(present)) != 1:
        return _CONFLICT
    return present[0]


def _formula_cuts(data: AuditInput) -> list[str | None]:
    cuts = []
    for concept in _STATEMENT_CONCEPTS:
        primary = _primary(data, concept)
        if primary is None:
            continue
        cuts.append(_formula_cut(data, primary))
    return cuts


def _formula_cut(data: AuditInput, primary: dict) -> str | None:
    """Последний ввод перед формулами на оси основной строки. Смешанный ряд границу не даёт."""

    grain = _primary_grain(data, primary)
    row_key = primary.get("row_key")
    if not row_key:
        return None
    agreed = _agreed(
        [
            _formula_switch(data, row_key, _axis_periods(data, axis, grain))
            for axis in _row_axes(data, row_key)
        ]
    )
    return None if agreed in (None, _CONFLICT) else agreed


def _formula_switch(
    data: AuditInput, row_key: str | None, timeline: list[dict]
) -> str | None:
    kinds = [_cell_kind(data, row_key, period) for period in timeline]
    compact = [
        (period, kind)
        for period, kind in zip(timeline, kinds, strict=True)
        if kind != "blank"
    ]
    if not compact:
        return None
    labels = [kind for _, kind in compact]
    inputs = labels.count("input")
    if inputs == 0 or "formula" not in labels:
        return None
    if labels != ["input"] * inputs + ["formula"] * (len(labels) - inputs):
        return None
    return str(compact[inputs - 1][0].get("period_id"))


def _cell_kind(data: AuditInput, row_key: str | None, period: dict) -> str:
    facts = [
        fact
        for fact in data.facts
        if fact.get("row_key") == row_key
        and fact.get("period_id") == period.get("period_id")
        and fact.get("axis_id") == period.get("axis_id")
    ]
    if not facts:
        return "blank"
    if any(_fact_formula(data, fact) for fact in facts):
        return "formula"
    if any(_fact_number(fact) is not None for fact in facts):
        return "input"
    return "blank"


def _fact_formula(data: AuditInput, fact: dict) -> bool:
    cell = fact.get("cell_id")
    if cell and cell in data.link_cells:
        return True
    axis = fact.get("axis_id")
    for link in data.links:
        if link.get("row_key") != fact.get("row_key") or link.get(
            "period_id"
        ) != fact.get("period_id"):
            continue
        if not (link.get("formula") or link.get("cell")):
            continue
        owner = data.facts_by_cell.get(link.get("cell") or "")
        if owner is not None and owner.get("axis_id") != axis:
            continue
        if owner is None and link.get("cell") not in (None, cell):
            continue
        return True
    return False


def _span_cuts(data: AuditInput) -> list[str | None]:
    cuts = []
    for concept in _STATEMENT_CONCEPTS:
        primary = _primary(data, concept)
        if primary is None:
            continue
        grain = _primary_grain(data, primary)
        for ref in _form_rows(data, concept, primary):
            for axis in _row_axes(data, ref["row_key"]):
                cuts.append(
                    _span_cut(data, _axis_periods(data, axis, grain), ref["row_key"])
                )
    return cuts


def _span_cut(data: AuditInput, timeline: list[dict], row_key: str) -> str | None:
    """Последний заполненный период формы перед пустым хвостом. Только ось этой строки."""

    if not timeline:
        return None
    values = _cached(data, row_key)
    filled = [
        (period.get("axis_id"), period.get("period_id")) in values
        for period in timeline
    ]
    if not any(filled) or all(filled):
        return None
    gap = filled.index(False)
    if any(filled[gap:]):
        return None
    return str(timeline[gap - 1].get("period_id"))


def _axis_periods(data: AuditInput, axis_id: str, grain: str | None) -> list[dict]:
    return _order(
        [
            period
            for period in data.periods
            if period.get("axis_id") == axis_id and _grain_ok(period, grain)
        ]
    )


def _grain_ok(period: dict, grain: str | None) -> bool:
    if grain is None:
        return True
    return str(period.get("grain") or grain).lower() == grain


CONFLICT = _CONFLICT


agreed = _agreed


all_formula = _all_formula


axis_periods = _axis_periods


boundary_hits_axis = _boundary_hits_axis


cell_kind = _cell_kind


fact_formula = _fact_formula


fact_period = _fact_period


first_filled = _first_filled


form_starts_after = _form_starts_after


formula_cut = _formula_cut


formula_cuts = _formula_cuts


formula_periods_match = _formula_periods_match


formula_switch = _formula_switch


grain_ok = _grain_ok


immediately_before = _immediately_before


input_cells = _input_cells


input_rank = _input_rank


latest_hardcoded = _latest_hardcoded


link_period_on_axis = _link_period_on_axis


map_cut = _map_cut


ordered_cuts = _ordered_cuts


precedent_cut = _precedent_cut


precedent_refs = _precedent_refs


remember_cut = _remember_cut


row_switch = _row_switch


span_cut = _span_cut


span_cuts = _span_cuts


tied_latest = _tied_latest


trace_accepted = _trace_accepted


trace_row = _trace_row

__all__ = [
    "CONFLICT",
    "agreed",
    "all_formula",
    "axis_periods",
    "boundary_hits_axis",
    "cell_kind",
    "fact_formula",
    "fact_period",
    "first_filled",
    "form_starts_after",
    "formula_cut",
    "formula_cuts",
    "formula_periods_match",
    "formula_switch",
    "grain_ok",
    "immediately_before",
    "input_cells",
    "input_rank",
    "latest_hardcoded",
    "link_period_on_axis",
    "map_cut",
    "ordered_cuts",
    "precedent_cut",
    "precedent_refs",
    "remember_cut",
    "row_switch",
    "span_cut",
    "span_cuts",
    "tied_latest",
    "trace_accepted",
    "trace_row",
]
