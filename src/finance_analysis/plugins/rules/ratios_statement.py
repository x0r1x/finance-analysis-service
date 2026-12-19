"""ratios statement."""

from __future__ import annotations

from datetime import (
    date,
    datetime,
)
from decimal import Decimal

from finance_analysis.domain.audit import (
    ROWS,
    Rule,
)
from finance_analysis.domain.calculation import (
    dependency_measure,
    metadata_factor,
)
from finance_analysis.domain.findings import (
    AuditInput,
    Finding,
    Location,
)
from finance_analysis.domain.mapping import declared_concept
from finance_analysis.domain.periods import basis_of

from .ratios_bind import BOUND as _BOUND
from .ratios_bind import TOLERANCE as _TOLERANCE
from .ratios_bind import cached as _cached
from .ratios_bind import named_cells as _named_cells
from .ratios_bind import primary as _primary
from .ratios_bind import row_axes as _row_axes
from .ratios_bind import same_period as _same_period
from .ratios_boundary import ACTUAL_AMBIGUOUS as _ACTUAL_AMBIGUOUS
from .ratios_boundary import ACTUAL_UNKNOWN as _ACTUAL_UNKNOWN
from .ratios_boundary import AXIS_MISS as _AXIS_MISS
from .ratios_boundary import NO_REPORTING as _NO_REPORTING
from .ratios_boundary import TRACED_AMBIGUOUS as _TRACED_AMBIGUOUS
from .ratios_boundary import resolve_actuals as _resolve_actuals
from .ratios_cuts import boundary_hits_axis as _boundary_hits_axis
from .ratios_cuts import first_filled as _first_filled
from .ratios_form import STATEMENT_CONCEPTS as _STATEMENT_CONCEPTS
from .ratios_form import form_rows as _form_rows
from .ratios_form import has_statement_pair as _has_statement_pair
from .ratios_form import primary_grain as _primary_grain
from .ratios_periods import NO_YEAR as _NO_YEAR
from .ratios_periods import iso_date as _iso_date
from .ratios_periods import order as _order

_STATEMENT_DIVERGENCE = (
    "Строка модели расходится с отчётной формой на фактическом {grain}."
)


_YTD_GAP = "для сверки нарастающего итога на {period} не хватает значения модели за {missing}, период пропущен"


_YTD_NO_YEAR = (
    "для сверки нарастающего итога на {period} год не определён, период пропущен"
)


_NO_OVERLAP = "факт заканчивается на {end}, форма начинается с {start}, общих периодов для сверки нет"


_GRAIN_WORD = {"quarter": "квартале", "month": "месяце", "year": "году"}


class StatementReference(Rule):
    """Сверяет основную строку модели со строкой отчётной формы.

    Строка формы — привязанная строка того же понятия на листе формы. Роль
    `reference` по решению 40 остаётся только у копии, чьи значения уже совпали,
    и здесь заново не назначается. Сверяются фактические периоды той же
    зернистости, что у основной строки. Граница факта — каскад `actuals_end`:
    решение, маркер или профиль, иначе согласованный структурный срез.
    Проценты в сверку не входят. Правило не переносит основную строку.
    """

    def check(self, data: AuditInput) -> list[Finding]:
        resolved = _resolve_actuals(data)
        early = _statement_early(self, data, resolved)
        if early is not None:
            return early
        if resolved is None:
            return []
        _kind, actual, source, end, *extra = resolved
        traced = extra[0] if extra and extra[0] is not None else []
        notes = extra[1] if len(extra) > 1 else []
        noted = {"forecast_assumptions": notes} if notes else {}
        findings = []
        axis_miss = False
        compared = False
        for concept in _STATEMENT_CONCEPTS:
            found, missed, saw = _compare_statement_concept(
                self, data, concept, actual, source, end, traced, noted
            )
            findings.extend(found)
            axis_miss = axis_miss or missed
            compared = compared or saw
        if axis_miss and not compared and _has_statement_pair(data):
            findings.append(
                self.finding(
                    data, params={"cause": "actual_unknown", "message": _ACTUAL_UNKNOWN}
                )
            )
        return findings


def _statement_early(rule: StatementReference, data: AuditInput, resolved):
    if resolved is None:
        if data.periods and _has_statement_pair(data):
            return [
                rule.finding(
                    data,
                    params={"cause": "actual_unknown", "message": _ACTUAL_UNKNOWN},
                )
            ]
        return []
    if resolved[0] == "ambiguous":
        if not _has_statement_pair(data):
            return []
        return [_ambiguous_boundary(rule, data, resolved[1], resolved[2])]
    if resolved[0] == "traced_ambiguous":
        if not _has_statement_pair(data):
            return []
        return [
            _traced_ambiguous(
                rule, data, resolved[1], resolved[2] if len(resolved) > 2 else []
            )
        ]
    return None


def _compare_statement_concept(
    rule, data, concept, actual, source, end, traced, noted
) -> tuple[list[Finding], bool, bool]:
    primary = _primary(data, concept)
    if primary is None:
        return [], False, False
    grain = _primary_grain(data, primary)
    comparable = _on_row_axis(data, primary, _same_grain(actual, grain))
    if source == "explicit" and not _boundary_hits_axis(data, primary, actual):
        return (
            [
                rule.finding(
                    data,
                    row_key=primary["row_key"],
                    params={
                        "cause": "actuals_end_axis_miss",
                        "message": _AXIS_MISS,
                        "actuals_end": end,
                        "grain": grain or "",
                        "axis_id": ",".join(
                            sorted(_row_axes(data, primary.get("row_key") or ""))
                        ),
                    },
                )
            ],
            True,
            False,
        )
    message = _STATEMENT_DIVERGENCE.format(grain=_grain_word(grain))
    model_values = _cached(data, primary["row_key"])
    findings: list[Finding] = []
    compared = False
    for ref in _form_rows(data, concept, primary):
        found, saw = _compare_statement_form(
            rule,
            data,
            concept,
            primary,
            ref,
            comparable,
            model_values,
            message,
            source,
            end,
            traced,
            noted,
        )
        findings.extend(found)
        compared = compared or saw
    return findings, False, compared


def _compare_statement_form(
    rule,
    data,
    concept,
    primary,
    ref,
    comparable,
    model_values,
    message,
    source,
    end,
    traced,
    noted,
) -> tuple[list[Finding], bool]:
    reported, scale_source = _reported_values(data, concept, ref)
    findings: list[Finding] = []
    overlap = False
    gaps = False
    compared = False
    for period in comparable:
        left, right, missing = _aligned_values(
            data, primary, ref, period, model_values, reported
        )
        if missing:
            findings.append(
                _ytd_gap_finding(
                    rule,
                    data,
                    concept,
                    primary,
                    period,
                    missing,
                    source,
                    end,
                    scale_source,
                    traced,
                    noted,
                )
            )
            gaps = True
            compared = True
            continue
        if left is None or right is None:
            continue
        overlap = True
        compared = True
        if _within(left, right):
            continue
        findings.append(
            _statement_mismatch_finding(
                rule,
                data,
                concept,
                primary,
                ref,
                period,
                left,
                right,
                message,
                source,
                end,
                scale_source,
                traced,
                noted,
            )
        )
    if not overlap and not gaps:
        start = _first_filled(data, ref.get("row_key"))
        finish = _order(comparable)[-1] if comparable else None
        if start is not None and finish is not None:
            findings.append(
                rule.finding(
                    data,
                    row_key=primary["row_key"],
                    params={
                        "cause": "actuals_no_overlap",
                        "message": _NO_OVERLAP.format(
                            end=finish.get("period_id"),
                            start=start.get("period_id"),
                        ),
                        "actuals_source": source,
                        "actuals_end": end,
                        "fact_end": finish.get("period_id"),
                        "form_start": start.get("period_id"),
                        **({"traced_cells": list(traced)} if traced else {}),
                        **noted,
                    },
                )
            )
            compared = True
    return findings, compared


def _ytd_gap_finding(
    rule,
    data,
    concept,
    primary,
    period,
    missing,
    source,
    end,
    scale_source,
    traced,
    noted,
) -> Finding:
    unknown_year = missing == [_NO_YEAR]
    return rule.finding(
        data,
        row_key=primary["row_key"],
        axis_id=period["axis_id"],
        period_id=period["period_id"],
        params={
            "cause": "ytd_incomplete",
            "concept": concept,
            "message": (
                _YTD_NO_YEAR.format(period=period["period_id"])
                if unknown_year
                else _YTD_GAP.format(
                    period=period["period_id"],
                    missing=", ".join(missing),
                )
            ),
            "missing": [] if unknown_year else missing,
            "actuals_source": source,
            "actuals_end": end,
            **({"scale_source": scale_source} if scale_source else {}),
            **({"traced_cells": list(traced)} if traced else {}),
            **noted,
        },
    )


def _statement_mismatch_finding(
    rule,
    data,
    concept,
    primary,
    ref,
    period,
    left,
    right,
    message,
    source,
    end,
    scale_source,
    traced,
    noted,
) -> Finding:
    return rule.finding(
        data,
        row_key=primary["row_key"],
        axis_id=period["axis_id"],
        period_id=period["period_id"],
        params={
            "concept": concept,
            "message": message,
            "model": str(left),
            "reported": str(right),
            "actuals_source": source,
            "actuals_end": end,
            **({"traced_cells": list(traced)} if traced else {}),
            "cells": _named_cells(
                data,
                primary["row_key"],
                ref["row_key"],
                [],
                period["period_id"],
            ),
            **({"scale_source": scale_source} if scale_source else {}),
            **noted,
        },
    )


def _reported_values(
    data: AuditInput, concept: str, ref: dict
) -> tuple[dict[tuple[str, str], Decimal], str | None]:
    """Числа формы. Пустой масштаб строки берётся у строки-источника, если он один и тот же."""

    values = _cached(data, ref["row_key"])
    factor, source = _scale_for_form(data, concept, ref)
    if factor is None:
        return values, source
    return {key: value * factor for key, value in values.items()}, source


def _scale_for_form(
    data: AuditInput, concept: str, ref: dict
) -> tuple[Decimal | None, str | None]:
    if _has_scale_hint(data, ref["row_key"]):
        return None, "given"
    factor = _dependency_scale(data, ref["row_key"])
    if factor is None or _scale_conflicts(data, concept, ref["row_key"], factor):
        return None, None
    return factor, "inferred_from_dependencies"


def _has_scale_hint(data: AuditInput, row_key: str) -> bool:
    row = data.rows_by_key.get(row_key) or {}
    if row.get("unit") or row.get("scale"):
        return True
    return _row_factor(data, row_key) is not None


def _row_factor(data: AuditInput, row_key: str) -> Decimal | None:
    """Масштаб строки: множитель строки важнее пустого множителя факта."""

    own = _metadata_factor(data.rows_by_key.get(row_key) or {})
    if own is not None:
        return own
    factors = []
    for fact in data.facts:
        if fact.get("row_key") != row_key:
            continue
        scale = _metadata_factor(fact)
        if scale is not None:
            factors.append(scale)
    if len(set(factors)) != 1:
        return None
    return factors[0]


def _metadata_factor(row: dict) -> Decimal | None:
    return metadata_factor(row)


def _dependency_scale(data: AuditInput, row_key: str) -> Decimal | None:
    """Общий масштаб строк, на которые ссылаются формулы. Разные масштабы не угадываются.

    Множитель лежит в строке-источнике. Пустой scale_factor факта его не отменяет,
    и формульная строка с известным масштабом дальше не разворачивается.
    Конкретная единица снимается тем же обходом (`dependency_measure`).
    """

    return dependency_measure(data, row_key, data.unit_dimensions)[0]


def _scale_conflicts(
    data: AuditInput, concept: str, row_key: str, factor: Decimal
) -> bool:
    """Другой множитель того же понятия отвергает масштаб. Без конфликта масштаб принимается."""

    for binding in data.bindings:
        other = binding.get("row_key")
        if not other or other == row_key or binding.get("status") not in _BOUND:
            continue
        if declared_concept(binding) != concept:
            continue
        own = _row_factor(data, other)
        if own is not None and own != factor:
            return True
    return False


def _aligned_values(
    data: AuditInput,
    primary: dict,
    ref: dict,
    period: dict,
    model_values: dict[tuple[str, str], Decimal],
    reported: dict[tuple[str, str], Decimal],
) -> tuple[Decimal | None, Decimal | None, list[str]]:
    """Пара для сверки. Нарастающий итог сравнивается с суммой модели с начала календарного года."""

    axis_id = period.get("axis_id")
    period_id = period.get("period_id")
    if not isinstance(axis_id, str) or not isinstance(period_id, str):
        return None, None, []
    key = (axis_id, period_id)
    right = _same_period(reported, key)
    if basis_of(ref)[0] == "ytd" and basis_of(primary)[0] == "period":
        total, missing = _year_to_date(
            data, primary.get("row_key"), model_values, period
        )
        if missing:
            return None, None, missing
        if total is not None:
            return total, right, []
    return _same_period(model_values, key), right, []


def _year_to_date(
    data: AuditInput,
    row_key: str | None,
    values: dict[tuple[str, str], Decimal],
    period: dict,
) -> tuple[Decimal | None, list[str]]:
    """Сумма модели с начала календарного года. Без года пара пропускается, а не сравнивается с кварталом."""

    axes = set(_row_axes(data, row_key or ""))
    home = next(
        (
            item
            for item in data.periods
            if item.get("axis_id") in axes
            and item.get("period_id") == period.get("period_id")
        ),
        None,
    )
    if home is None:
        return None, []
    year = _calendar_year(home)
    if year is None:
        return None, [_NO_YEAR]
    ordered = _order(
        [
            item
            for item in data.periods
            if item.get("axis_id") == home.get("axis_id")
            and _calendar_year(item) == year
        ]
    )
    index = next(
        (
            pos
            for pos, item in enumerate(ordered)
            if item.get("period_id") == home.get("period_id")
        ),
        None,
    )
    if index is None:
        return None, []
    missing = []
    total = Decimal(0)
    for item in ordered[: index + 1]:
        key = (item.get("axis_id"), item.get("period_id"))
        if key not in values:
            missing.append(str(item.get("period_id")))
            continue
        total += values[key]
    if missing:
        return None, missing
    return total, []


def _calendar_year(period: dict) -> int | None:
    year = period.get("calendar_year")
    if isinstance(year, int) and not isinstance(year, bool):
        return year
    for key in ("period_start", "period_end"):
        raw = period.get(key)
        if isinstance(raw, datetime):
            return raw.year
        if isinstance(raw, date):
            return raw.year
        if isinstance(raw, str):
            parsed = _iso_date(raw[:10])
            if parsed is not None:
                return parsed.year
    return None


def _traced_ambiguous(
    rule: StatementReference,
    data: AuditInput,
    cuts: list[tuple[str, list[str]]],
    notes: list[dict] | None = None,
) -> Finding:
    """Несколько настоящих дат прослеженного ввода. Ни одну не выбираем и сверку не глушим общей фразой."""

    cells = [cell for _period, group in cuts for cell in group]
    if cuts:
        labels = [
            f"{period} ({', '.join(group)})" if group else period
            for period, group in cuts
        ]
        message = _TRACED_AMBIGUOUS.format(candidates=", ".join(labels))
    else:
        message = _NO_REPORTING
    return rule.finding(
        data,
        locations=[_cell_location(data, cell) for cell in cells],
        params={
            "cause": "structural_traced_ambiguous",
            "message": message,
            "candidates": [period for period, _cells in cuts],
            "cells": cells,
            **({"forecast_assumptions": notes} if notes else {}),
        },
        finding_kind="ambiguity",
    )


def _cell_location(data: AuditInput, cell: str) -> Location:
    fact = data.facts_by_cell.get(cell) or {}
    return Location(
        cell, fact.get("row_key"), fact.get("axis_id"), fact.get("period_id")
    )


def _ambiguous_boundary(
    rule: StatementReference, data: AuditInput, periods: list[dict], value: str
) -> Finding:
    """Одна находка: база назвала несколько периодов, и фактический среди них не один."""

    labels = [_candidate_label(data, period) for period in periods]
    cells = [cell for period in periods for cell in _period_cells(data, period)]
    return rule.finding(
        data,
        locations=_candidate_locations(data, periods),
        params={
            "cause": "actuals_end_ambiguous",
            "message": _ACTUAL_AMBIGUOUS.format(
                value=value, candidates=", ".join(labels)
            ),
            "actuals_end": value,
            "candidates": [str(period.get("period_id")) for period in periods],
            "cells": cells,
        },
        finding_kind="ambiguity",
    )


def _candidate_label(data: AuditInput, period: dict) -> str:
    pid = str(period.get("period_id"))
    cells = _period_cells(data, period)
    if not cells:
        return pid
    return f"{pid} ({', '.join(cells)})"


def _period_cells(data: AuditInput, period: dict) -> list[str]:
    cells = []
    for fact in data.facts:
        cell = fact.get("cell_id")
        if (
            cell
            and fact.get("axis_id") == period.get("axis_id")
            and fact.get("period_id") == period.get("period_id")
            and cell not in cells
        ):
            cells.append(cell)
    return cells


def _candidate_locations(data: AuditInput, periods: list[dict]) -> list[Location]:
    found = []
    seen = set()
    for period in periods:
        axis = period.get("axis_id")
        pid = period.get("period_id")
        placed = False
        for fact in data.facts:
            cell = fact.get("cell_id")
            key = (cell, fact.get("row_key"), axis, pid)
            if (
                fact.get("axis_id") != axis
                or fact.get("period_id") != pid
                or not cell
                or key in seen
            ):
                continue
            seen.add(key)
            found.append(Location(cell, fact.get("row_key"), axis, pid))
            placed = True
        if not placed:
            found.append(Location(None, None, axis, pid))
    return found


def _same_grain(periods: list[dict], grain: str | None) -> list[dict]:
    """Оставляет периоды зернистости основной строки. Без известного зерна список не режется."""

    if grain is None:
        return periods
    return [
        period
        for period in periods
        if str(period.get("grain") or grain).lower() == grain
    ]


def _on_row_axis(data: AuditInput, primary: dict, periods: list[dict]) -> list[dict]:
    """Сверка идёт по периоду оси строки. Копия того же id с другой оси остаётся в окне, но не второй сверкой."""

    axes = _row_axes(data, primary.get("row_key") or "")
    on_row = [period for period in periods if period.get("axis_id") in axes]
    return on_row or periods


def _grain_word(grain: str | None) -> str:
    return _GRAIN_WORD.get(grain or "", "квартале")


def _within(left: Decimal, right: Decimal) -> bool:
    scale = max(abs(left), abs(right))
    if scale == 0:
        return True
    return abs(left - right) / scale <= _TOLERANCE


STATEMENT_REFERENCE = StatementReference(
    "statement_reference",
    "1",
    "quantitative",
    "low",
    ("actual quarter",),
    "На факте строка модели сверена с отчётной формой",
    ROWS,
    2,
)


GRAIN_WORD = _GRAIN_WORD


NO_OVERLAP = _NO_OVERLAP


STATEMENT_DIVERGENCE = _STATEMENT_DIVERGENCE


YTD_GAP = _YTD_GAP


YTD_NO_YEAR = _YTD_NO_YEAR


aligned_values = _aligned_values


ambiguous_boundary = _ambiguous_boundary


calendar_year = _calendar_year


candidate_label = _candidate_label


candidate_locations = _candidate_locations


cell_location = _cell_location


dependency_scale = _dependency_scale


grain_word = _grain_word


has_scale_hint = _has_scale_hint


row_metadata_factor = _metadata_factor


on_row_axis = _on_row_axis


period_cells = _period_cells


reported_values = _reported_values


row_factor = _row_factor


same_grain = _same_grain


scale_conflicts = _scale_conflicts


scale_for_form = _scale_for_form


traced_ambiguous = _traced_ambiguous


within = _within


year_to_date = _year_to_date

__all__ = [
    "GRAIN_WORD",
    "NO_OVERLAP",
    "STATEMENT_DIVERGENCE",
    "STATEMENT_REFERENCE",
    "YTD_GAP",
    "YTD_NO_YEAR",
    "aligned_values",
    "ambiguous_boundary",
    "calendar_year",
    "candidate_label",
    "candidate_locations",
    "cell_location",
    "dependency_scale",
    "grain_word",
    "has_scale_hint",
    "on_row_axis",
    "period_cells",
    "reported_values",
    "row_factor",
    "row_metadata_factor",
    "same_grain",
    "scale_conflicts",
    "scale_for_form",
    "traced_ambiguous",
    "within",
    "year_to_date",
]
