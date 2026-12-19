"""structure time."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import timedelta
from itertools import pairwise

from finance_analysis.domain.audit import Rule
from finance_analysis.domain.book import norm
from finance_analysis.domain.calculation import aligned_keys
from finance_analysis.domain.findings import (
    AuditInput,
    Finding,
    Location,
)

from .structure_cells import GENERIC_LABELS as _GENERIC_LABELS
from .structure_cells import TOLERANCE, CellRule
from .structure_cells import is_bare_ref as _is_bare_ref
from .structure_cells import number as _number
from .structure_cells import period_order as _period_order
from .structure_cells import row_of_cell as _row_of_cell


@dataclass(frozen=True)
class PeriodGap(Rule):
    """Соседние периоды оси с датами: дыра или нахлёст между концом и началом."""

    def check(self, data: AuditInput) -> list[Finding]:
        by_axis: dict[str, list[dict]] = {}
        for period in data.periods:
            if period.get("axis_kind") == "params":
                continue
            if (
                period.get("period_start") is not None
                and period.get("period_end") is not None
            ):
                by_axis.setdefault(period["axis_id"], []).append(period)
        findings = []
        for axis_id, periods in sorted(by_axis.items()):
            ordered = sorted(
                periods, key=lambda item: int(item.get("period_index") or 0)
            )
            for before, after in pairwise(ordered):
                expected = before["period_end"] + timedelta(days=1)
                if after["period_start"] == expected:
                    continue
                findings.append(
                    self.finding(
                        data,
                        axis_id=axis_id,
                        period_id=after["period_id"],
                        params={
                            "previous": before["period_id"],
                            "gap_days": (after["period_start"] - expected).days,
                        },
                    )
                )
        return findings


@dataclass(frozen=True)
class RollforwardBreak(Rule):
    """Корпус: открывающая строка = закрывающая строка прошлого периода (FAST 2.02-05).

    Строка-«открытие» — та, где ≥ 2 ячейки серии — голые ссылки `=X` на ячейку
    одной и той же другой строки в предыдущем периоде. Разрыв — ячейка серии
    после первой, которая так не делает (константа или ссылка на другое), или
    число в кэше, расходящееся с закрытием прошлого периода.
    """

    def check(self, data: AuditInput) -> list[Finding]:
        order = _period_order(data)
        aligned = aligned_keys(data.periods)
        position = {
            (period["axis_id"], period["period_id"]): aligned.get(
                (period["axis_id"], period["period_id"])
            )
            for period in data.periods
        }
        findings = []
        for (row_key, axis_id), facts in sorted(_series(data).items()):
            ordered = sorted(
                facts, key=lambda item: order.get((axis_id, item["period_id"]), 0)
            )
            follows: dict[str, str] = {}
            for fact in ordered:
                link = data.link_cells.get(fact["cell_id"])
                if (
                    link is None
                    or not _is_bare_ref(link.formula)
                    or len(link.refs) != 1
                ):
                    continue
                source = data.facts_by_cell.get(link.refs[0])
                if source is None or source["row_key"] == row_key:
                    continue
                if _step(position, order, fact, source) == 1:
                    follows[fact["cell_id"]] = source["row_key"]
            closing = Counter(follows.values()).most_common(1)
            if not closing or closing[0][1] < 2:
                continue
            close_row = closing[0][0]
            broken = []
            for fact in ordered[1:]:
                cell = fact["cell_id"]
                if follows.get(cell) != close_row:
                    if cell in data.link_cells or _number(fact) is not None:
                        broken.append((fact, "not_linked"))
                    continue
                source = data.facts_by_cell[data.link_cells[cell].refs[0]]
                opening, closed = _number(fact), _number(source)
                if (
                    opening is not None
                    and closed is not None
                    and abs(opening - closed) > TOLERANCE
                ):
                    broken.append((fact, "value_differs"))
            for fact, reason in broken:
                findings.append(
                    self.finding(
                        data,
                        locations=[
                            Location(
                                fact["cell_id"], row_key, axis_id, fact["period_id"]
                            )
                        ],
                        row_key=row_key,
                        axis_id=axis_id,
                        period_id=fact["period_id"],
                        params={"closing_row": close_row, "reason": reason},
                    )
                )
        return findings


def _series(data: AuditInput) -> dict[tuple[str, str], list[dict]]:
    grouped: dict[tuple[str, str], list[dict]] = {}
    for fact in data.facts:
        grouped.setdefault((fact["row_key"], fact["axis_id"]), []).append(fact)
    return grouped


def _step(position: dict, order: dict, fact: dict, source: dict) -> int | None:
    """На сколько периодов шкалы ячейка позже источника (по `timeline_id` + индексу)."""

    mine = position.get((fact["axis_id"], fact["period_id"]))
    theirs = position.get((source["axis_id"], source["period_id"]))
    if mine is not None and theirs is not None:
        return mine[1] - theirs[1] if mine[0] == theirs[0] else None
    if fact["axis_id"] != source["axis_id"]:
        return None
    return order.get((fact["axis_id"], fact["period_id"]), 0) - order.get(
        (source["axis_id"], source["period_id"]), 0
    )


def _signed(data: AuditInput) -> dict[str, tuple[str, set[int]]]:
    """Строки со знаком потока из `row_semantics` → (знак, знаки ненулевых чисел)."""

    found = {}
    for item in data.semantics:
        sign = item.get("sign")
        if (
            sign not in {"inflow", "outflow"}
            or item.get("excluded")
            or not item.get("row_key")
        ):
            continue
        signs = set()
        for fact in data.facts_by_row.get(item["row_key"], ()):
            number = _number(fact)
            if number:
                signs.add(1 if number > 0 else -1)
        if signs:
            found[item["row_key"]] = (sign, signs)
    return found


@dataclass(frozen=True)
class SignAnomaly(Rule):
    """Поток с обоими знаками в одной строке (ICAEW «clear sign convention»)."""

    def check(self, data: AuditInput) -> list[Finding]:
        return [
            self.finding(data, row_key=row_key, params={"sign": sign})
            for row_key, (sign, signs) in sorted(_signed(data).items())
            if len(signs) > 1
        ]


@dataclass(frozen=True)
class SignConventionMixed(Rule):
    """Оттоки книги записаны и с минусом, и с плюсом (FAST 3.04-04). Места — меньшая группа."""

    def check(self, data: AuditInput) -> list[Finding]:
        negative: list[object] = []
        positive: list[object] = []
        for row_key, (sign, signs) in sorted(_signed(data).items()):
            if sign != "outflow" or len(signs) != 1:
                continue
            (negative if signs == {-1} else positive).append(row_key)
        if not negative or not positive:
            return []
        minority = positive if len(positive) <= len(negative) else negative
        return [
            self.finding(
                data,
                locations=[
                    Location(None, str(row_key), None, None) for row_key in minority
                ],
                subject="book",
                params={"negative": len(negative), "positive": len(positive)},
            )
        ]


@dataclass(frozen=True)
class CrossSheetInconsistency(Rule):
    """Одна и та же метка на двух листах, без ссылки между строками, с разными числами."""

    def check(self, data: AuditInput) -> list[Finding]:
        aligned = aligned_keys(data.periods)
        by_label: dict[str, list[dict]] = {}
        for row in data.rows:
            label = norm(str(row.get("label") or ""))
            if row.get("kind") != "fact" or len(label) < 4 or label in _GENERIC_LABELS:
                continue
            by_label.setdefault(label, []).append(row)
        linked = _linked_rows(data)
        findings = []
        for label, rows in sorted(by_label.items()):
            for index, left in enumerate(rows):
                for right in rows[index + 1 :]:
                    if left.get("sheet") == right.get("sheet") or str(
                        left.get("unit") or ""
                    ) != str(right.get("unit") or ""):
                        continue
                    if frozenset({left["row_key"], right["row_key"]}) in linked:
                        continue
                    differs = _differs(data, aligned, left["row_key"], right["row_key"])
                    if not differs:
                        continue
                    findings.append(
                        self.finding(
                            data,
                            locations=[
                                Location(None, left["row_key"], None, None),
                                Location(None, right["row_key"], None, None),
                            ],
                            row_key=left["row_key"],
                            params={
                                "label": label,
                                "other_row": right["row_key"],
                                "periods": len(differs),
                            },
                        )
                    )
        return findings


def _linked_rows(data: AuditInput) -> set[frozenset[str]]:
    pairs = set()
    for cell, link in data.link_cells.items():
        own = _row_of_cell(data, cell)
        if own is None:
            continue
        for ref in link.refs:
            other = _row_of_cell(data, ref)
            if other is not None and other["row_key"] != own["row_key"]:
                pairs.add(frozenset({own["row_key"], other["row_key"]}))
    return pairs


def _differs(data: AuditInput, aligned: dict, left: str, right: str) -> list:
    def values(row_key: str) -> dict:
        found = {}
        for fact in data.facts_by_row.get(row_key, ()):
            number = _number(fact)
            if number is not None:
                own = (fact["axis_id"], fact["period_id"])
                found[aligned.get(own, own)] = number
        return found

    # Модуль: строка, перенесённая с другим знаком, — вопрос конвенции (`sign_convention_mixed`).
    mine, theirs = values(left), values(right)
    shared = sorted(set(mine) & set(theirs), key=str)
    return [key for key in shared if abs(abs(mine[key]) - abs(theirs[key])) > TOLERANCE]


@dataclass(frozen=True)
class FormulaClassMismatch(CellRule):
    """Класс формулы ячейки (`graph.json`) отличается от основного класса серии.

    Первый период оси не проверяется: открытие корпуса и первая ячейка серии
    законно отличаются. Ячейки из `formula_exceptions` не сравниваются: шаблон ряда
    смотрит `formula_pattern_break`.
    """

    def cells(self, data: AuditInput) -> dict[str, dict]:
        order = _period_order(data)
        found = {}
        for (row_key, axis_id), facts in _series(data).items():
            row = data.rows_by_key.get(row_key) or {}
            exceptions = set(row.get("formula_exceptions") or ())
            classes = {
                fact["cell_id"]: data.link_cells[fact["cell_id"]].formula_class
                for fact in facts
                if fact["cell_id"] in data.link_cells
                and data.link_cells[fact["cell_id"]].formula_class
            }
            if len(classes) < 3:
                continue
            dominant, count = Counter(classes.values()).most_common(1)[0]
            if count * 2 <= len(classes):
                continue
            first = min(
                facts, key=lambda item: order.get((axis_id, item["period_id"]), 0)
            )["cell_id"]
            for cell, kind in classes.items():
                if kind != dominant and cell != first and cell not in exceptions:
                    found[cell] = {"formula_class": kind, "expected": dominant}
        return found


differs = _differs


linked_rows = _linked_rows


series = _series


signed = _signed


step = _step

__all__ = [
    "differs",
    "linked_rows",
    "series",
    "signed",
    "step",
]
