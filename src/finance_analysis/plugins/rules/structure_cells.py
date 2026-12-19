"""structure cells."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal

from finance_analysis.domain.audit import (
    Rule,
    group_cells,
    grouped_finding,
)
from finance_analysis.domain.book import norm
from finance_analysis.domain.calculation import analyze
from finance_analysis.domain.findings import (
    AuditInput,
    Finding,
)

_VALUED = frozenset({"cached", "zero_explicit"})


# Имя листа и смещения R1C1 (`R[-4]`, `C[2]`) — часть ссылки, не операторы.
_SHEET_PREFIX = re.compile(r"'(?:[^']|'')+'!|[^'!=+\-*/^&<>(),\s]+!")


_R1C1_OFFSET = re.compile(r"\[[+-]?\d+\]")


_OPERATOR = re.compile(r"[-+*/^&<>=,:()\s]")


_NOT_ADDITIVE = re.compile(r"[*/^&<>=]")


_ADDITIVE_FUNCTIONS = frozenset({"SUM"})


_GENERIC_LABELS = frozenset(
    {
        "total",
        "итого",
        "всего",
        "sum",
        "сумма",
        "check",
        "проверка",
        "balance",
        "остаток",
    }
)


TOLERANCE = Decimal("0.005")


CELLS_SHOWN = 10


def _number(fact: dict | None) -> Decimal | None:
    if fact is None or fact.get("value_status") not in _VALUED:
        return None
    value = fact.get("normalized_value")
    if value is None:
        value = fact.get("value_dec")
    return None if value is None else Decimal(str(value))


def _operators_text(formula: str | None) -> str:
    """Текст формулы без `=`, имён листов и смещений R1C1: остаются ссылки и операторы."""

    text = (formula or "").strip().lstrip("=")
    return _R1C1_OFFSET.sub("", _SHEET_PREFIX.sub("", text)).strip()


def _is_bare_ref(formula: str | None) -> bool:
    """Перенос значения `=X` в A1 или R1C1: ни операторов, ни функций; число ссылок проверяет граф."""

    text = _operators_text(formula)
    return bool(text) and not _OPERATOR.search(text) and not analyze(formula).functions


def _additive(formula: str | None) -> bool:
    """Сложение или вычитание: `+`, `-` между операндами или SUM; без `* / ^` и других функций.

    Голая ссылка `=X` — перенос значения, а не сумма: подсказка единицы у
    строки-копии могла разойтись с источником без ошибки в модели.
    """

    text = _operators_text(formula)
    if not text or _NOT_ADDITIVE.search(text):
        return False
    functions = analyze(formula).functions
    if not functions <= _ADDITIVE_FUNCTIONS:
        return False
    return bool(functions) or bool(re.search(r"[^\s(][\s]*[+-]", text))


def _period_order(data: AuditInput) -> dict[tuple[str, str], int]:
    return {
        (period["axis_id"], period["period_id"]): int(period.get("period_index") or 0)
        for period in data.periods
    }


def _row_of_cell(data: AuditInput, cell: str) -> dict | None:
    fact = data.facts_by_cell.get(cell)
    if fact is not None:
        return data.rows_by_key.get(fact["row_key"])
    link = data.link_cells.get(cell)
    if link is not None and link.row_key:
        return data.rows_by_key.get(link.row_key)
    return None


@dataclass(frozen=True)
class CellRule(Rule):
    """Находка на строку и ось по набору ячеек; `params` — число ячеек и примеры."""

    def cells(self, data: AuditInput) -> dict[str, dict]:
        raise NotImplementedError

    def check(self, data: AuditInput) -> list[Finding]:
        matched = self.cells(data)
        findings = []
        for key, cells in group_cells(data.placed(cell) for cell in matched).items():
            details = [matched[item.cell_id] for item in cells if item.cell_id]
            findings.append(
                grouped_finding(self, data, key, cells, params=self.merge(details))
            )
        return findings

    def merge(self, details: list[dict]) -> dict:
        merged: dict = {"cells": len(details)}
        for name in sorted({name for item in details for name in item}):
            values = sorted(
                {str(item[name]) for item in details if item.get(name) is not None}
            )
            merged[name] = values[:CELLS_SHOWN]
        return merged


@dataclass(frozen=True)
class DaisyChain(CellRule):
    """Ссылка на ссылку: `=X`, где X сам `=Y` (FAST 3.06-02)."""

    def cells(self, data: AuditInput) -> dict[str, dict]:
        found = {}
        for cell, link in data.link_cells.items():
            if not _is_bare_ref(link.formula) or len(link.refs) != 1:
                continue
            target = data.link_cells.get(link.refs[0])
            if (
                target is not None
                and _is_bare_ref(target.formula)
                and len(target.refs) == 1
            ):
                found[cell] = {"via": link.refs[0], "source": target.refs[0]}
        return found


@dataclass(frozen=True)
class PartialRangeReference(Rule):
    """SUM вне серии по части оси строки: итог, который не видит хвост шкалы (FAST 3.02-03)."""

    def check(self, data: AuditInput) -> list[Finding]:
        valued: dict[tuple[str, str], set[str]] = {}
        for fact in data.facts:
            if fact.get("value_status") in _VALUED:
                valued.setdefault((fact["row_key"], fact["axis_id"]), set()).add(
                    fact["cell_id"]
                )
        findings = []
        for cell, link in sorted(data.link_cells.items()):
            if (
                "SUM" not in analyze(link.formula).functions
                or cell in data.facts_by_cell
            ):
                continue
            series: dict[tuple[str, str], set[str]] = {}
            for ref in link.refs:
                found_fact = data.facts_by_cell.get(ref)
                if found_fact is not None:
                    series.setdefault(
                        (found_fact["row_key"], found_fact["axis_id"]), set()
                    ).add(ref)
            for (row_key, axis_id), cells in sorted(series.items()):
                full = valued.get((row_key, axis_id), set())
                missed = full - cells
                if len(cells) < 2 or not missed:
                    continue
                findings.append(
                    self.finding(
                        data,
                        locations=[data.placed(cell)],
                        subject=f"cell:{cell}",
                        params={
                            "formula": link.formula,
                            "row_key": row_key,
                            "axis_id": axis_id,
                            "covered": len(cells),
                            "periods": len(full),
                            "missed": sorted(missed)[:CELLS_SHOWN],
                        },
                    )
                )
        return findings


@dataclass(frozen=True)
class RowTotalInLogic(CellRule):
    """Ячейка серии ссылается на колонку итога строки (SUM вне шкалы той же строки, FAST 3.01-04)."""

    def cells(self, data: AuditInput) -> dict[str, dict]:
        found = {}
        for cell, link in data.link_cells.items():
            own = _row_of_cell(data, cell)
            if (
                cell not in data.facts_by_cell
                or own is None
                or own.get("check_row")
                or own.get("kind") != "fact"
            ):
                continue
            for ref in link.refs:
                target = data.link_cells.get(ref)
                if ref in data.facts_by_cell or target is None or not target.row_key:
                    continue
                if "SUM" not in analyze(target.formula).functions:
                    continue
                same_row = {
                    item
                    for item in target.refs
                    if data.facts_by_cell.get(item, {}).get("row_key") == target.row_key
                }
                if len(same_row) >= 2:
                    found[cell] = {"total_cell": ref}
                    break
        return found


@dataclass(frozen=True)
class HiddenUsedInCalc(Rule):
    """Видимая формула берёт число из скрытой строки или скрытого периода (FAST 2.01-08)."""

    def check(self, data: AuditInput) -> list[Finding]:
        hidden_periods = {
            (period["axis_id"], period["period_id"])
            for period in data.periods
            if period.get("hidden")
        }
        used: dict[str, set[str]] = {}
        for cell, link in data.link_cells.items():
            own = _row_of_cell(data, cell)
            if own is not None and own.get("hidden"):
                continue
            for ref in link.refs:
                row = _row_of_cell(data, ref)
                fact = data.facts_by_cell.get(ref)
                in_hidden_period = (
                    fact is not None
                    and (fact["axis_id"], fact["period_id"]) in hidden_periods
                )
                if row is not None and (row.get("hidden") or in_hidden_period):
                    used.setdefault(row["row_key"], set()).add(cell)
        return [
            self.finding(
                data,
                row_key=row_key,
                params={"used_by": len(cells), "cells": sorted(cells)[:CELLS_SHOWN]},
            )
            for row_key, cells in sorted(used.items())
        ]


@dataclass(frozen=True)
class DuplicateLabel(Rule):
    """Повтор метки в одном разделе листа: `binding_key.occurrence > 0` (FAST 3.05-03)."""

    def check(self, data: AuditInput) -> list[Finding]:
        seen: Counter[tuple] = Counter()
        findings = []
        for row in sorted(
            data.rows,
            key=lambda item: (item.get("sheet") or "", int(item.get("row_num") or 0)),
        ):
            if row.get("kind") != "fact":
                continue
            key = (
                row.get("sheet"),
                row.get("label_path_json"),
                norm(str(row.get("label") or "")),
            )
            occurrence = seen[key]
            seen[key] += 1
            if occurrence:
                findings.append(
                    self.finding(
                        data,
                        row_key=row["row_key"],
                        params={"label": row.get("label"), "occurrence": occurrence},
                    )
                )
        return findings


@dataclass(frozen=True)
class MissingUnit(Rule):
    """Строка с числами без единицы и валюты (FAST 3.05-04)."""

    def check(self, data: AuditInput) -> list[Finding]:
        findings = []
        for row in data.rows:
            if (
                row.get("kind") != "fact"
                or row.get("check_row")
                or row.get("unit")
                or row.get("currency")
            ):
                continue
            if not any(
                _number(fact) is not None
                for fact in data.facts_by_row.get(row["row_key"], ())
            ):
                continue
            findings.append(
                self.finding(
                    data, row_key=row["row_key"], params={"label": row.get("label")}
                )
            )
        return findings


@dataclass(frozen=True)
class HardcodedValueInFormulaRow(CellRule):
    """Формула без ссылок (`=5*12`) в строке, где остальные ячейки считаются от ссылок."""

    def cells(self, data: AuditInput) -> dict[str, dict]:
        referenced: Counter[tuple] = Counter()
        literal: dict[str, tuple] = {}
        for cell, link in data.link_cells.items():
            fact = data.facts_by_cell.get(cell)
            if fact is None:
                continue
            key = (fact["row_key"], fact["axis_id"])
            facts = analyze(link.formula)
            if link.refs or facts.functions:
                referenced[key] += 1
            elif facts.operands:
                literal[cell] = key
        return {
            cell: {"formula": data.link_cells[cell].formula}
            for cell, key in literal.items()
            if referenced[key] > 0
        }


ADDITIVE_FUNCTIONS = _ADDITIVE_FUNCTIONS


GENERIC_LABELS = _GENERIC_LABELS


NOT_ADDITIVE = _NOT_ADDITIVE


OPERATOR = _OPERATOR


R1C1_OFFSET = _R1C1_OFFSET


SHEET_PREFIX = _SHEET_PREFIX


VALUED = _VALUED


additive = _additive


is_bare_ref = _is_bare_ref


number = _number


operators_text = _operators_text


period_order = _period_order


row_of_cell = _row_of_cell

__all__ = [
    "ADDITIVE_FUNCTIONS",
    "CELLS_SHOWN",
    "GENERIC_LABELS",
    "NOT_ADDITIVE",
    "OPERATOR",
    "R1C1_OFFSET",
    "SHEET_PREFIX",
    "TOLERANCE",
    "VALUED",
    "additive",
    "is_bare_ref",
    "number",
    "operators_text",
    "period_order",
    "row_of_cell",
]
