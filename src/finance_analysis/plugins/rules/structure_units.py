"""structure units."""

from __future__ import annotations

import re
from dataclasses import dataclass

from finance_analysis.domain.audit import Rule
from finance_analysis.domain.calculation import (
    analyze,
    concrete_unit,
    dependency_measure,
)
from finance_analysis.domain.findings import (
    AuditInput,
    Finding,
)
from finance_analysis.domain.mapping import declared_concept

from .structure_cells import CellRule
from .structure_cells import additive as _additive
from .structure_cells import operators_text as _operators_text
from .structure_cells import row_of_cell as _row_of_cell

_RATE_UNITS = frozenset({"rate", "%", "percent", "ratio", "x"})


_MONEY_UNITS = frozenset({"money", "price"})


@dataclass(frozen=True)
class UnitRule(CellRule):
    """Сложение строк с разной мерой: масштаб (`scale_mismatch`) или единица (`unit_mismatch`)."""

    def mismatch(self, own: dict, other: dict) -> dict | None:
        raise NotImplementedError

    def cells(self, data: AuditInput) -> dict[str, dict]:
        found = {}
        for cell, link in data.link_cells.items():
            if not _additive(link.formula):
                continue
            own = _row_of_cell(data, cell)
            if own is None or len(set(link.refs)) < 2:
                continue
            for ref in link.refs:
                other = _row_of_cell(data, ref)
                if other is None or other["row_key"] == own["row_key"]:
                    continue
                differs = self.mismatch(own, other)
                if differs is not None:
                    found[cell] = differs
                    break
        return found


@dataclass(frozen=True)
class ScaleMismatch(UnitRule):
    def mismatch(self, own: dict, other: dict) -> dict | None:
        mine, theirs = own.get("scale_factor"), other.get("scale_factor")
        if mine is None or theirs is None or mine == theirs:
            return None
        if (
            str(own.get("unit") or "") not in _MONEY_UNITS
            or str(other.get("unit") or "") not in _MONEY_UNITS
        ):
            return None
        return {"scale": mine, "ref_scale": theirs, "ref_row": other["row_key"]}


def _money_currency(data: AuditInput, row: dict) -> str | None:
    """Валюта денежной единицы каталога. Цена и пустой токен сюда не входят."""

    token = concrete_unit(row, data.unit_dimensions)
    if data.unit_dimensions.get(token or "") != "money":
        return None
    return data.unit_currency.get(token or "") or None


def _catalog_currency(data: AuditInput, own: dict, other: dict) -> dict | None:
    """Валюта денежных единиц. Пустой каталог, цена и одна валюта находки не дают."""

    if not data.unit_currency:
        return None
    left = _money_currency(data, own)
    right = _money_currency(data, other)
    if left and right and left != right:
        return {"currency": left, "ref_currency": right, "ref_row": other["row_key"]}
    return None


def _opened_currencies(
    data: AuditInput, ref: str, trail: frozenset[str]
) -> list[tuple[str, str]]:
    """Валюта строки. Аддитивная формула открывается только без конкретной единицы."""

    if ref in trail:
        return []
    other = _row_of_cell(data, ref)
    if other is None:
        return []
    if concrete_unit(other, data.unit_dimensions) is not None:
        currency = _money_currency(data, other)
        return [(currency, other["row_key"])] if currency else []
    link = data.link_cells.get(ref)
    if link is None or not _additive(link.formula):
        return []
    found: list[tuple[str, str]] = []
    inner = trail | {ref}
    for child in link.refs:
        found.extend(_opened_currencies(data, child, inner))
    return found


def _operand_currencies(data: AuditInput, refs: tuple | list) -> dict | None:
    """Разные валюты слагаемых, когда у итога своей единицы нет. Первое отличие — одна находка."""

    if not data.unit_currency:
        return None
    seen: str | None = None
    for ref in refs:
        for currency, row_key in _opened_currencies(data, ref, frozenset()):
            if seen is None:
                seen = currency
                continue
            if currency != seen:
                return {"currency": seen, "ref_currency": currency, "ref_row": row_key}
    return None


@dataclass(frozen=True)
class UnitMismatch(UnitRule):
    def mismatch(self, own: dict, other: dict) -> dict | None:
        mine, theirs = (
            str(own.get("unit") or "").lower(),
            str(other.get("unit") or "").lower(),
        )
        if (
            mine
            and theirs
            and (mine in _MONEY_UNITS) != (theirs in _MONEY_UNITS)
            and {mine, theirs} & _RATE_UNITS
        ):
            return {"unit": mine, "ref_unit": theirs, "ref_row": other["row_key"]}
        left, right = own.get("currency"), other.get("currency")
        if left and right and left != right:
            return {
                "currency": left,
                "ref_currency": right,
                "ref_row": other["row_key"],
            }
        return None

    def cells(self, data: AuditInput) -> dict[str, dict]:
        found = {}
        for cell, link in data.link_cells.items():
            if not _additive(link.formula):
                continue
            own = _row_of_cell(data, cell)
            if own is None or len(set(link.refs)) < 2:
                continue
            clash = None
            for ref in link.refs:
                other = _row_of_cell(data, ref)
                if other is None or other["row_key"] == own["row_key"]:
                    continue
                differs = self.mismatch(own, other)
                if differs is None:
                    differs = _catalog_currency(data, own, other)
                if differs is not None:
                    clash = differs
                    break
            if clash is None:
                clash = _operand_currencies(data, link.refs)
            if clash is not None:
                found[cell] = clash
        return found


def _bound_dimension(data: AuditInput, row_key: str) -> str | None:
    for binding in data.bindings:
        if binding.get("row_key") != row_key or binding.get("status") not in {
            "bound",
            "bound_with_warning",
        }:
            continue
        concept = declared_concept(binding)
        dimension = data.concept_dimensions.get(concept)
        if dimension in data.dimension_exponents:
            return dimension
    return None


def _binary_result_rows(data: AuditInput) -> frozenset[str]:
    """Строки, чья формула — одно частное или одно произведение. Их единица не наследуется."""

    return frozenset(
        str(link.row_key)
        for link in data.link_cells.values()
        if link.row_key and _binary(link.formula, link.refs)
    )


def _row_dimension(
    data: AuditInput,
    row_key: str,
    cache: dict[str, str | None],
    binary_rows: frozenset[str],
) -> str | None:
    """Размерность привязки или собственной единицы строки.

    Сумма без единицы берёт единицу источника. Частное и произведение — нет:
    рубли, делённые на рубли, не становятся деньгами.
    """

    if row_key in cache:
        return cache[row_key]
    found = _bound_dimension(data, row_key)
    row = data.rows_by_key.get(row_key) or {}
    if found is None:
        unit = concrete_unit(row, data.unit_dimensions)
        if unit is not None:
            found = data.unit_dimensions.get(unit)
        elif not row.get("unit") and row_key not in binary_rows:
            _scale, inherited = dependency_measure(data, row_key, data.unit_dimensions)
            if inherited is not None:
                found = data.unit_dimensions.get(inherited)
    cache[row_key] = found
    return found


def _binary(formula: str | None, refs: tuple[str, ...]) -> str | None:
    """Одно частное или одно произведение двух ссылок. Сумму сюда не относим."""

    if len(set(refs)) != 2:
        return None
    text = _operators_text(formula)
    if not text or analyze(formula).functions:
        return None
    if text.count("/") == 1 and not re.search(r"[+*^]", text):
        return "ratio"
    if text.count("*") == 1 and not re.search(r"[+/^]", text):
        return "product"
    return None


def _signature(
    data: AuditInput, name: str | None
) -> tuple[tuple[str, int], ...] | None:
    """Показатели размерности. Совпадающие показатели — одна размерность, даже если имена разные."""

    if name is None:
        return None
    powers = data.dimension_exponents.get(name)
    if powers is None:
        return None
    return tuple(sorted(powers.items()))


def _powers(data: AuditInput, op: str, left: str, right: str) -> dict[str, int] | None:
    one, other = data.dimension_exponents.get(left), data.dimension_exponents.get(right)
    if one is None or other is None:
        return None
    if op == "product":
        sign = 1
    elif op == "ratio":
        sign = -1
    else:
        return None
    found: dict[str, int] = {}
    for key in set(one) | set(other):
        power = one.get(key, 0) + sign * other.get(key, 0)
        if power:
            found[key] = power
    return found


@dataclass(frozen=True)
class DimensionMismatch(Rule):
    """Сумма разных физических размерностей или частное, которое с ними не сходится.

    Одинаковые показатели — одна физическая размерность, даже если имена разные.
    Тариф энергии и тариф мощности здесь не различаются: это соседнее правило.
    Без каталога правило молчит.
    """

    def check(self, data: AuditInput) -> list[Finding]:
        if not data.dimension_exponents or not data.concept_dimensions:
            return []
        cache: dict[str, str | None] = {}
        binary_rows = _binary_result_rows(data)
        found: dict[str, dict] = {}
        for cell, link in data.link_cells.items():
            own = _row_of_cell(data, cell)
            if own is None:
                continue
            refs = [ref for ref in dict.fromkeys(link.refs) if ref]
            operation = _binary(link.formula, link.refs)
            if operation is None and not _additive(link.formula):
                continue
            if operation is None and len(refs) < 2:
                continue
            sides = []
            for ref in refs:
                other = _row_of_cell(data, ref)
                if other is None or other["row_key"] == own["row_key"]:
                    continue
                dimension = _row_dimension(data, other["row_key"], cache, binary_rows)
                if dimension is not None:
                    sides.append((dimension, other["row_key"]))
            if operation is None:
                signatures = {
                    sign
                    for item in sides
                    if (sign := _signature(data, item[0])) is not None
                }
                if len(signatures) < 2:
                    result = _row_dimension(data, own["row_key"], cache, binary_rows)
                    result_sign = _signature(data, result)
                    if (
                        result_sign is None
                        or not signatures
                        or result_sign in signatures
                    ):
                        continue
                    dimension, ref_row = sides[0]
                else:
                    first = _signature(data, sides[0][0])
                    dimension, ref_row = next(
                        item for item in sides if _signature(data, item[0]) != first
                    )
                found[cell] = {
                    "op": "add",
                    "dimension": dimension,
                    "ref_dimension": sides[0][0]
                    if dimension != sides[0][0]
                    else result,
                    "ref_row": ref_row,
                }
                continue
            if len(sides) != 2:
                continue
            result = _row_dimension(data, own["row_key"], cache, binary_rows)
            if result is None:
                continue
            target = data.dimension_exponents.get(result)
            # Ссылки идут в порядке формулы. У частного числитель — ссылка до «/».
            left, right = sides[0][0], sides[1][0]
            powers = _powers(data, operation, left, right)
            if powers is not None and target == powers:
                continue
            found[cell] = {
                "op": operation,
                "dimension": left,
                "ref_dimension": right,
                "result": result,
                "ref_row": sides[1][1],
            }
        return [
            self.finding(
                data,
                locations=[data.placed(cell)],
                row_key=_row_of_cell(data, cell)["row_key"],
                params=params,
            )
            for cell, params in sorted(found.items())
            if _row_of_cell(data, cell) is not None
        ]


MONEY_UNITS = _MONEY_UNITS


RATE_UNITS = _RATE_UNITS


binary = _binary


binary_result_rows = _binary_result_rows


bound_dimension = _bound_dimension


catalog_currency = _catalog_currency


money_currency = _money_currency


opened_currencies = _opened_currencies


operand_currencies = _operand_currencies


powers = _powers


row_dimension = _row_dimension


signature = _signature

__all__ = [
    "MONEY_UNITS",
    "RATE_UNITS",
    "binary",
    "binary_result_rows",
    "bound_dimension",
    "catalog_currency",
    "money_currency",
    "opened_currencies",
    "operand_currencies",
    "powers",
    "row_dimension",
    "signature",
]
