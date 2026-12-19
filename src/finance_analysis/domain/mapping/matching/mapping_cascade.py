"""mapping cascade."""

from __future__ import annotations

from dataclasses import replace

from finance_analysis.domain.mapping.rows.components import (
    component_records,
    scenario_of,
)
from finance_analysis.domain.mapping.rows.references import (
    blank_series,
    link_target,
    values_match,
)
from finance_analysis.domain.mapping.rows.structure import label_path
from finance_analysis.domain.model_types import sheet_name_key
from finance_analysis.domain.periods import (
    PeriodBasisResolver,
    covered_months,
    grain_span,
)

from .mapping_types import ROLE_RANK as _ROLE_RANK
from .mapping_types import SheetRoles
from .mapping_types import abbrev_only as _abbrev_only
from .mapping_types import drop_primary as _drop_primary
from .mapping_types import sheet_role as _sheet_role


def _mark_references(draft, links, periods, roles: SheetRoles | None) -> None:
    """Помечает строки, которые только повторяют другую строку того же понятия.

    Сначала берётся формула: одна ссылка на ячейку, в том числе на другой
    лист, и та же ссылка с умножением или делением на 1, 1000 или 1 000 000.
    Затем строка без формулы, чьи периоды строго входят в периоды другого
    кандидата и чьи значения на них совпали. Более длинный ряд остаётся итогом.
    В `evidence` пишутся `role` со значением `reference` и `reference_of` с
    `row_key` источника. Статус строки здесь не меняется.
    """

    cells = _reference_cells(draft)
    grouped = _links_by_row(links)
    targets = _formula_targets(draft, grouped, cells)
    _copy_targets(draft, periods, roles, targets)
    _write_references(draft, targets)


def _reference_cells(draft) -> dict[tuple[str, int], str]:
    cells: dict[tuple[str, int], str] = {}
    for row, _item in draft:
        number = row.get("row_num")
        sheet = row.get("sheet")
        if (
            isinstance(number, int)
            and not isinstance(number, bool)
            and sheet
            and row.get("row_key")
        ):
            cells[(sheet_name_key(str(sheet)), number)] = str(row["row_key"])
    return cells


def _links_by_row(links) -> dict[str, list]:
    grouped: dict[str, list] = {}
    for link in links or []:
        key = link.get("row_key")
        if key:
            grouped.setdefault(str(key), []).append(link)
    return grouped


def _formula_targets(
    draft, grouped: dict[str, list], cells: dict[tuple[str, int], str]
):
    targets: dict[str, str] = {}
    for row, _item in draft:
        key = row.get("row_key")
        if not key:
            continue
        target = link_target(row, grouped.get(str(key)), cells)
        if target:
            targets[str(key)] = target
    return targets


def _copy_targets(
    draft, periods, roles: SheetRoles | None, targets: dict[str, str]
) -> None:
    groups: dict[str, list] = {}
    for row, item in draft:
        if (
            item.concept
            and item.is_primary
            and item.status in {"bound", "bound_with_warning"}
        ):
            groups.setdefault(item.concept, []).append(row)
    for rows in groups.values():
        for row in rows:
            key = row.get("row_key")
            if not key:
                continue
            key = str(key)
            if key in targets or row.get("formula") or row.get("has_formula"):
                continue
            target = _copy_target(row, rows, periods, targets, roles)
            if target:
                targets[key] = target


def _write_references(draft, targets: dict[str, str]) -> None:
    for index, (row, item) in enumerate(draft):
        target = targets.get(str(row.get("row_key") or ""))
        if not target:
            continue
        draft[index] = (
            row,
            replace(
                item,
                evidence={**item.evidence, "role": "reference", "reference_of": target},
            ),
        )


def _mark_facets(draft, links) -> None:
    """Ставит роль component и сценарий до выбора основной строки.

    `draft` — пары строки и привязки. `links` — рёбра графа формул. Часть
    итога того же понятия теряет право быть единственным фактом: в `evidence`
    пишутся `role`, `member`, `component_of` и, если это доказала формула,
    `total_row`. Сценарий `alt` или `base` пишется каждой строке с понятием.
    Статус здесь не меняется.
    """

    concepts: dict[str, str] = {}
    skip: set[str] = set()
    for row, item in draft:
        key = str(row.get("row_key") or "")
        if not key:
            continue
        if item.evidence.get("role") == "reference" or _abbrev_only(item):
            skip.add(key)
            continue
        if item.concept and item.status in {"bound", "bound_with_warning", "ambiguous"}:
            concepts[key] = item.concept
    records = component_records(
        [row for row, _item in draft],
        concepts,
        links,
        skip=skip,
    )
    for index, (row, item) in enumerate(draft):
        evidence = dict(item.evidence)
        scenario = scenario_of(row)
        if item.concept or scenario == "alt":
            evidence["scenario"] = scenario
        extra = records.get(str(row.get("row_key") or ""))
        if extra and evidence.get("role") != "reference":
            evidence.update(extra)
        if evidence != item.evidence:
            draft[index] = (row, replace(item, evidence=evidence))


def _without_parts(draft, indexes: list[int]) -> list[int]:
    """Убирает части итога и сценарий alt из пула основной строки.

    `indexes` — кандидаты одного понятия, которые сейчас основные.
    Строка с ролью `component` или со сценарием `alt` теряет `is_primary`.
    Подтверждённая строка остаётся. Если подтверждена часть и итог того же
    понятия найден, в `evidence` добавляется предупреждение
    `component_over_total`. Статус не меняется. Если после отсечения осталась
    одна неподтверждённая строка, причина пишется в `selection`.
    """

    if not indexes:
        return indexes
    concept = draft[indexes[0]][1].concept
    total = _has_total(draft, concept)
    dropped_component = False
    dropped_scenario = False
    # Единственная квартальная часть остаётся в пуле, если итоги — только ytd.
    # Иначе каскад не видит period и оставляет нарастающий итог.
    rescue = _period_component(draft, indexes)
    kept: list[int] = []
    for index in indexes:
        row, item = draft[index]
        part = item.evidence.get("role") == "component"
        alt = item.evidence.get("scenario") == "alt"
        if index in rescue:
            kept.append(index)
            continue
        if not part and not alt:
            kept.append(index)
            continue
        if item.source == "confirmed":
            if part and total:
                warnings = [
                    code
                    for code in item.evidence.get("warnings") or []
                    if code != "component_over_total"
                ]
                warnings.append("component_over_total")
                draft[index] = (
                    row,
                    replace(item, evidence={**item.evidence, "warnings": warnings}),
                )
            kept.append(index)
            continue
        dropped_component = dropped_component or part
        dropped_scenario = dropped_scenario or alt
        draft[index] = (row, _drop_primary(item))
    if len(kept) == 1 and (dropped_component or dropped_scenario):
        row, item = draft[kept[0]]
        if item.source != "confirmed" and "selection" not in item.evidence:
            reason = "component" if dropped_component else "scenario"
            draft[kept[0]] = (
                row,
                replace(item, evidence={**item.evidence, "selection": reason}),
            )
    return kept


def _period_component(draft, indexes: list[int]) -> set[int]:
    """Одна часть со способом `period`, если итог рядом только нарастающий.

    `draft` — пары строки и привязки. `indexes` — кандидаты одного понятия.
    Часть возвращается в пул, только когда она одна несёт способ `period`,
    а остальные итоги — `ytd`. Подтверждённый итог со способом `period` часть
    не возвращает. Пустой ответ оставляет прежнее отсечение частей.
    """

    def basis(index: int) -> str:
        return str(draft[index][0].get("period_basis") or "")

    def role(index: int) -> str:
        return str(draft[index][1].evidence.get("role") or "")

    parts = [
        index
        for index in indexes
        if role(index) == "component" and basis(index) == "period"
    ]
    period_total = [
        index
        for index in indexes
        if role(index) not in {"component", "reference"} and basis(index) == "period"
    ]
    if len(parts) == 1 and not period_total:
        return {parts[0]}
    return set()


def _has_total(draft, concept: str | None) -> bool:
    """Есть ли у понятия итог, который не является частью или ссылкой."""

    if not concept:
        return False
    for _row, item in draft:
        if item.concept != concept or item.status not in {
            "bound",
            "bound_with_warning",
        }:
            continue
        if item.evidence.get("role") in {"component", "reference"}:
            continue
        return True
    return False


def _copy_target(
    row, rows, periods, targets: dict[str, str], roles: SheetRoles | None
) -> str | None:
    """Возвращает источник вставленной копии или `None`.

    `row` — строка без формулы. `rows` — другие кандидаты того же понятия.
    `periods` — значения по периодам. Копией считается только ряд, чьи периоды
    строго входят в периоды другого ряда и чья роль листа не лучше роли
    источника. Строка формы поэтому не прячется за более длинным листом без
    роли. Более длинный ряд остаётся итогом. Одинаковый набор периодов копией
    не считается.
    """

    if not periods:
        return None
    own_key = str(row["row_key"])
    own = periods.get(own_key) or {}
    if blank_series(own):
        return None
    found = []
    for other in rows:
        other_key = str(other["row_key"])
        if other_key == own_key:
            continue
        source = periods.get(other_key) or {}
        if not values_match(source, own):
            continue
        if set(own) < set(source) and not _better_sheet(row, other, roles):
            found.append(other_key)
    if not found:
        return None
    plain = [key for key in found if key not in targets]
    chosen = min(plain or found)
    followed = targets.get(chosen)
    if followed and followed != own_key:
        return followed
    return chosen


def _better_sheet(copy: dict, source: dict, roles: SheetRoles | None) -> bool:
    """Строка-копия лежит на листе, который каскад предпочитает листу источника.

    `copy` и `source` — строки книги. `roles` — роли листов. Метод возвращает
    истину, если у копии роль лучше: форма лучше листа без роли, а лист без
    роли лучше допущений. Без ролей метод возвращает ложь.
    """

    if roles is None:
        return False
    return _ROLE_RANK[_sheet_role(copy, roles)] < _ROLE_RANK[_sheet_role(source, roles)]


def _cascade(
    rows: list[dict],
    roles: SheetRoles | None,
    periods: dict | None,
    marks: dict | None = None,
    calendar: dict | None = None,
):
    """Оставшиеся строки, причина единственного победителя и причины ничьей.

    Сначала снимается нулевая строка, но только если остаётся другой ненулевой
    итог. Единственный нулевой итог и нулевая строка рядом с одной ссылкой
    остаются. Затем снимаются ссылки `reference`, если осталась строка, которая
    не является ссылкой. Дальше идут роль листа, формула и итог. Способ показа
    снимает `ytd`, если рядом есть `period` или `unknown`. Затем покрытие
    сравнивает месяцы у строк одного зерна.
    """

    current = list(rows)
    tie: list[str] = []
    steps = (
        ("zero", lambda items: _by_zero(items, marks)),
        ("reference", lambda items: _by_reference(items, marks)),
        ("sheet_role", lambda items: _by_role(items, roles)),
        ("formula", lambda items: _by_formula(items, roles)),
        ("aggregate", lambda items: _by_aggregate(items)),
        ("period_basis", lambda items: _by_basis(items)),
        ("period_coverage", lambda items: _by_period(items, periods, calendar)),
    )
    for name, step in steps:
        nxt, ran = step(current)
        if not ran or len(current) < 2:
            continue
        if len(nxt) < len(current):
            current = nxt
            if len(current) == 1:
                return current[0], name, tie, current
            tie.append(name)
    return None, None, tie, current


def _by_zero(rows: list[dict], marks: dict | None):
    """Оставляет нулевую строку, если другого ненулевого итога нет.

    `rows` — кандидаты одного понятия. `marks` хранит `zero` и `role`.
    Строка-ссылка не заменяет итог. Метод возвращает оставшиеся строки и
    признак, что шаг применился. Если ненулевого итога нет, состав не меняется.
    """

    if not marks:
        return rows, False

    def mark(row: dict) -> dict:
        return marks.get(str(row.get("row_key"))) or {}

    base = [
        row
        for row in rows
        if mark(row).get("role") != "reference" and not mark(row).get("zero")
    ]
    if not base:
        return rows, False
    alive = [row for row in rows if not mark(row).get("zero")]
    if alive and len(alive) < len(rows):
        return alive, True
    return rows, False


def _by_reference(rows: list[dict], marks: dict | None):
    if not marks:
        return rows, False
    plain = [
        row
        for row in rows
        if (marks.get(str(row.get("row_key"))) or {}).get("role") != "reference"
    ]
    if plain and len(plain) < len(rows):
        return plain, True
    return rows, False


def _by_role(rows: list[dict], roles: SheetRoles | None):
    if roles is None:
        return rows, False
    best = min(_ROLE_RANK[_sheet_role(row, roles)] for row in rows)
    kept = []
    for row in rows:
        role = _sheet_role(row, roles)
        # Лист без роли остаётся рядом с формой: список алиасов неполный (CFS не «Cash flow»).
        if _ROLE_RANK[role] == best or (
            role == "unranked" and best == _ROLE_RANK["statement"]
        ):
            kept.append(row)
    return kept, True


def _by_formula(rows: list[dict], roles: SheetRoles | None):
    if roles is None or not any(_sheet_role(row, roles) == "statement" for row in rows):
        return rows, False
    form = [row for row in rows if _sheet_role(row, roles) == "statement"]
    formulated = [row for row in form if row.get("has_formula")]
    if formulated:
        peers = [row for row in rows if _sheet_role(row, roles) == "unranked"]
        return formulated + peers, True
    return form, True


def _by_aggregate(rows: list[dict]):
    pool = [
        row
        for row in rows
        if row.get("aggregation") == "aggregate" or _is_parent(row, rows)
    ]
    if not pool:
        return rows, False
    best = min(_indent(row) for row in pool)
    return [row for row in pool if _indent(row) == best], True


def _by_basis(rows: list[dict]):
    """Снимает `ytd`, если рядом есть строка `period` или `unknown`.

    Строка `ltm` этим шагом не снимается. Без `ytd` или без более сильного
    способа показа состав кандидатов не меняется.
    """

    def basis(row: dict) -> str:
        return str(row.get("period_basis") or "unknown")

    if not any(basis(row) == "ytd" for row in rows):
        return rows, False
    if not any(basis(row) in {"period", "unknown"} for row in rows):
        return rows, False
    kept = [row for row in rows if basis(row) != "ytd"]
    return kept, len(kept) < len(rows)


def _by_period(rows: list[dict], periods: dict | None, calendar: dict | None = None):
    """Сравнивает число покрытых месяцев у строк одного зерна.

    Ось в сравнении не участвует: квартальные строки разных осей сравниваются.
    Восемь кварталов и шесть лет не сравниваются. Разница меньше одного периода
    этого зерна победителя не даёт. Совпадение значений шаг не читает, поэтому
    оно само по себе ничью не создаёт.
    """

    if not periods or not calendar:
        return rows, False
    scored = []
    for row in rows:
        series = periods.get(str(row.get("row_key") or "")) or {}
        grain, months = covered_months(series, calendar)
        scored.append((grain, months, row))
    drop: set[int] = set()
    groups: dict[str, list[tuple[int, dict]]] = {}
    for grain, months, row in scored:
        if grain:
            groups.setdefault(grain, []).append((months, row))
    for grain, items in groups.items():
        if len(items) < 2:
            continue
        span = grain_span(grain)
        if span is None:
            continue
        best = max(months for months, _row in items)
        for months, row in items:
            if best - months >= span:
                drop.add(id(row))
    if not drop:
        return rows, False
    return [row for row in rows if id(row) not in drop], True


def _mark_basis(
    draft,
    periods: dict | None,
    calendar: dict | None,
    links: list[dict] | None,
    facts: list[dict] | None = None,
) -> None:
    """Пишет способ показа в строку и в evidence. Fact-строка без ytd и ltm получает period."""

    resolver = PeriodBasisResolver(links, facts)
    for index, (row, item) in enumerate(draft):
        series = (periods or {}).get(str(row.get("row_key") or ""))
        basis, source = resolver.classify(row, calendar=calendar, series=series)
        row["period_basis"] = basis
        row["period_basis_source"] = source
        evidence = {
            **item.evidence,
            "period_basis": basis,
            "period_basis_source": source,
        }
        draft[index] = (row, replace(item, evidence=evidence))


def _is_parent(row: dict, rows: list[dict]) -> bool:
    label = sheet_name_key(str(row.get("label") or ""))
    if not label:
        return False
    for other in rows:
        if other is row:
            continue
        if any(sheet_name_key(part) == label for part in label_path(other)):
            return True
    return False


def _indent(row: dict) -> int:
    value = row.get("indent")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(value)


better_sheet = _better_sheet


by_aggregate = _by_aggregate


by_basis = _by_basis


by_formula = _by_formula


by_period = _by_period


by_reference = _by_reference


by_role = _by_role


by_zero = _by_zero


cascade = _cascade


copy_target = _copy_target


has_total = _has_total


indent = _indent


is_parent = _is_parent


mark_basis = _mark_basis


mark_facets = _mark_facets


mark_references = _mark_references


period_component = _period_component


without_parts = _without_parts

__all__ = [
    "better_sheet",
    "by_aggregate",
    "by_basis",
    "by_formula",
    "by_period",
    "by_reference",
    "by_role",
    "by_zero",
    "cascade",
    "copy_target",
    "has_total",
    "indent",
    "is_parent",
    "mark_basis",
    "mark_facets",
    "mark_references",
    "period_component",
    "without_parts",
]
