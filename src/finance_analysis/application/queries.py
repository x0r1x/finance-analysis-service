"""Серия, срез и выражение по закреплённой книге. Фасад сюда не импортируется."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Protocol

from ulid import ULID

from finance_analysis.application.acceptance import (
    Accepted,
    freshness_warning,
)
from finance_analysis.application.book_reader import BookRead
from finance_analysis.application.ports import SemanticQueryPort
from finance_analysis.domain.book import FAS_VERSION, Actor, Head
from finance_analysis.domain.kernel import (
    InvalidArgument,
    evaluate,
    literals_of,
    names_of,
    parse_expression,
)
from finance_analysis.domain.kernel.currency import (
    Amount,
    incompatible,
    monetary_fact,
    read_amount,
)
from finance_analysis.domain.kernel.expression import unit_power


class QueryRead(Protocol):
    async def series(
        self, job_id: str, body: dict, actor: Actor, *, wait_sec: float
    ) -> dict | Accepted: ...

    async def slice(
        self, job_id: str, body: dict, actor: Actor, *, wait_sec: float
    ) -> dict | Accepted: ...

    async def expression(
        self, job_id: str, body: dict, actor: Actor, *, wait_sec: float
    ) -> dict | Accepted: ...


class Queries:
    def __init__(self, books: BookRead, query: SemanticQueryPort) -> None:
        self.books = books
        self.query = query

    async def series(
        self, job_id: str, body: dict, actor: Actor, *, wait_sec: float
    ) -> dict | Accepted:
        opened = await self.books.served(job_id, actor, wait_sec)
        if isinstance(opened, Accepted):
            return opened
        head, fresh = opened
        if head is None:
            return _unloaded_analysis()
        where, params_note = _series_where(body)
        table, pin = await self._query_series_table(job_id, head, where)
        rows = table.to_pylist()
        citations = [_citation(row) for row in rows]
        series_rows = [
            {
                "row_key": row["row_key"],
                "axis_id": row["axis_id"],
                "period_id": row["period_id"],
                "cell_id": row["cell_id"],
                "value": _decimal_text(row["value_dec"]),
                "value_status": row["value_status"],
                "normalized_value": _decimal_text(row["normalized_value"]),
                "scale_factor": row.get("scale_factor"),
            }
            for row in rows
        ]
        notes = (freshness_warning() if fresh else []) + params_note
        return _result_envelope(
            job_id,
            head,
            pin["manifest"],
            {
                "findings": [],
                "ratios": [],
                "series": series_rows,
                "expression": None,
                "impact": None,
            },
            citations,
            notes,
            is_latest=None if fresh else True,
        )

    async def slice(
        self, job_id: str, body: dict, actor: Actor, *, wait_sec: float
    ) -> dict | Accepted:
        opened = await self.books.served(job_id, actor, wait_sec)
        if isinstance(opened, Accepted):
            return opened
        head, fresh = opened
        if head is None:
            return _unloaded_analysis()
        query = _slice_query(body)
        pin = await self.books.pin(job_id, head)
        table = await self.query.cube(job_id, query, pin=pin)
        columns = list(table.column_names)
        # to_pylist returns dicts
        dict_rows = table.to_pylist()
        data_rows = [
            [_cell(item.get(column)) for column in columns] for item in dict_rows
        ]
        return _result_envelope(
            job_id,
            head,
            pin["manifest"],
            {
                "findings": [],
                "ratios": [],
                "series": [],
                "expression": None,
                "impact": None,
                "tables": [{"id": "slice", "columns": columns, "rows": data_rows}],
            },
            freshness_warning() if fresh else [],
            is_latest=None if fresh else True,
        )

    async def expression(
        self, job_id: str, body: dict, actor: Actor, *, wait_sec: float
    ) -> dict | Accepted:
        opened = await self.books.served(job_id, actor, wait_sec)
        if isinstance(opened, Accepted):
            return opened
        head, fresh = opened
        if head is None:
            return _unloaded_analysis()
        text = body.get("expression")
        bindings = body.get("bindings") or {}
        if not isinstance(bindings, dict):
            raise InvalidArgument("bindings должен быть объектом")
        node = parse_expression(text if isinstance(text, str) else "")
        used = names_of(node)
        missing = [name for name in used if name not in bindings]
        if missing:
            raise InvalidArgument(f"нет привязки для {', '.join(missing)}")
        literals = literals_of(node)
        citations = []
        operands: dict[str, Amount] = {}
        inputs = []
        for name in used:
            spec = bindings[name]
            if not isinstance(spec, dict):
                raise InvalidArgument(f"привязка {name} должна быть объектом")
            where = _binding_where(spec)
            table, _pin = await self._query_series_table(job_id, head, where)
            rows = table.to_pylist()
            if len(rows) != 1:
                raise InvalidArgument(f"имя {name} соответствует {len(rows)} ячейкам")
            row = rows[0]
            amount = read_amount(row)
            operands[name] = amount
            detail = {
                "unit": row.get("unit"),
                "unit_per": row.get("unit_per"),
                "currency": row.get("currency"),
                "scale": row.get("scale"),
                "scale_factor": row.get("scale_factor"),
                "normalized_value": _decimal_text(row.get("normalized_value")),
                "normalized_value_supplied": row.get("normalized_value_supplied"),
            }
            citations.append(
                {**_citation(row), "value": _decimal_text(amount.raw), **detail}
            )
            inputs.append(
                {
                    "name": name,
                    "cell_id": row["cell_id"],
                    "value": _decimal_text(amount.raw),
                    "value_status": row["value_status"],
                    **detail,
                }
            )
        manifest = (await self.books.pin(job_id, head))["manifest"]
        notes = freshness_warning() if fresh else []
        latest = None if fresh else True
        expr = {
            **_evaluate_expression(node, operands),
            "inputs": inputs,
            "literals": literals,
        }
        return _result_envelope(
            job_id, head, manifest, _expr_data(expr), citations, notes, is_latest=latest
        )

    async def _query_series_table(self, job_id: str, head: Head, where_sql: str):
        pin = await self.books.pin(job_id, head)
        sql = (
            "SELECT row_key, binding_key, axis_id, period_id, cell_id, value_raw, value_dec, normalized_value, "
            "normalized_value_supplied, value_status, sheet, label, unit, unit_per, currency, scale, scale_factor, "
            "period_index, period_key_base, "
            "period_marker, period_start, period_end "
            f"FROM series {where_sql} ORDER BY period_index"
        )
        return await self.query.sql(job_id, sql, pin=pin), pin


def _evaluate_expression(node, operands: dict[str, Amount]) -> dict:
    amounts = list(operands.values())
    issue = incompatible(amounts)
    if issue == "empty_input":
        return {"result": None, "status": issue}
    power = unit_power(node)
    money = any(item.currency or monetary_fact("fact", item.unit) for item in amounts)
    if not issue and money and power not in (0, 1):
        issue = "unit_mismatch"
    if issue:
        error: dict[str, object] = {
            "result": None,
            "status": "unit_mismatch",
            "reason": issue,
        }
        if issue == "currency_conflict":
            error["currencies"] = list(
                dict.fromkeys(a.currency for a in amounts if a.currency)
            )
        return error

    # При общей шкале литералы и результат остаются в единицах листа (§6.3).
    same_scale = len({a.factor for a in amounts}) == 1 and all(
        a.raw is not None for a in amounts
    )
    values = {}
    for name, amount in operands.items():
        value = amount.raw if same_scale else amount.value
        if value is None:
            return {"result": None, "status": "empty_input"}
        values[name] = value
    measure = amounts[0] if amounts and power == 1 else None
    factor = None
    if measure is not None and measure.factor is not None:
        factor = int(measure.factor) if same_scale else 1
    return {
        "result": _decimal_text(evaluate(node, values)),
        "status": "succeeded",
        "unit": measure.unit if measure else None,
        "unit_per": measure.unit_per if measure else None,
        "currency": measure.currency if measure else None,
        "scale_factor": factor,
    }


def _decimal_text(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        text = format(value, "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return text
    return str(value)


def _result_envelope(
    job_id: str,
    head: Head,
    manifest: dict,
    result_data: dict,
    citations: list,
    warnings: list | None = None,
    *,
    is_latest: bool | None = True,
) -> dict:
    return {
        "analysis_id": str(ULID()),
        "status": "succeeded",
        "builder_ref": manifest.get("builder_ref"),
        "versions": {
            **head.versions,
            "state_seq": head.state_seq,
            "derive_key": head.derive_key,
            "semantic_model": head.versions.get("semantic_model"),
            "fas": FAS_VERSION,
            "latest_glossary": head.versions.get("glossary"),
        },
        "is_latest": is_latest,
        "summary": None,
        "result_data": result_data,
        "tables": result_data.get("tables") or [],
        "charts": [],
        "citations": citations,
        "needs_input": [],
        "warnings": warnings or [],
    }


def _unloaded_analysis() -> dict:
    return {
        "analysis_id": str(ULID()),
        "status": "succeeded",
        "builder_ref": None,
        "versions": {"fas": FAS_VERSION},
        "is_latest": None,
        "summary": None,
        "result_data": {
            "findings": [],
            "ratios": [],
            "series": [],
            "expression": None,
            "impact": None,
            "tables": [],
        },
        "tables": [],
        "charts": [],
        "citations": [],
        "needs_input": [],
        "warnings": freshness_warning(),
    }


def _cell(value):
    if isinstance(value, Decimal):
        return _decimal_text(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def _citation(row: dict) -> dict:
    cell = row["cell_id"]
    sheet, addr = cell.split("!", 1)
    return {
        "cell_id": cell,
        "sheet": sheet,
        "cell": addr,
        "row_key": row["row_key"],
        "axis_id": row["axis_id"],
        "period_id": row["period_id"],
        "label": row.get("label"),
        "value": _decimal_text(row.get("value_dec")),
        "value_status": row.get("value_status"),
        "normalized_value": _decimal_text(row.get("normalized_value")),
        "scale_factor": row.get("scale_factor"),
    }


def _sql_list(values: list[str]) -> str:
    parts = []
    for value in values:
        if not isinstance(value, str):
            raise InvalidArgument("фильтр должен быть строкой")
        parts.append("'" + value.replace("'", "''") + "'")
    return ", ".join(parts)


def _series_where(body: dict) -> tuple[str, list]:
    clauses = []
    warnings = []
    row_keys = body.get("row_keys") or []
    binding_keys = body.get("binding_keys") or []
    concepts = body.get("concepts") or []
    if concepts:
        warnings.append(
            {"code": "concepts_unmapped_in_phase0", "params": {"concepts": concepts}}
        )
        clauses.append("effective_concept IN (" + _sql_list(list(concepts)) + ")")
    if row_keys:
        clauses.append("row_key IN (" + _sql_list(list(row_keys)) + ")")
    if binding_keys:
        clauses.append("binding_key IN (" + _sql_list(list(binding_keys)) + ")")
    if body.get("axis_id"):
        clauses.append("axis_id = " + _sql_list([body["axis_id"]]))
    periods = body.get("periods") or []
    if periods:
        clauses.append(
            "(period_id IN ("
            + _sql_list(list(periods))
            + ") OR period_key_base IN ("
            + _sql_list(list(periods))
            + "))"
        )
    marker = body.get("marker")
    if marker:
        clauses.append("period_marker = " + _sql_list([str(marker)]))
    if not clauses:
        raise InvalidArgument("нужен row_keys, binding_keys или concepts")
    return "WHERE " + " AND ".join(clauses), warnings


def _binding_where(spec: dict) -> str:
    clauses = []
    if spec.get("row_key"):
        clauses.append("row_key = " + _sql_list([spec["row_key"]]))
    if spec.get("binding_key"):
        clauses.append("binding_key = " + _sql_list([spec["binding_key"]]))
    if not clauses:
        raise InvalidArgument("привязка требует row_key или binding_key")
    if spec.get("period_id"):
        clauses.append("period_id = " + _sql_list([spec["period_id"]]))
    if spec.get("axis_id"):
        clauses.append("axis_id = " + _sql_list([spec["axis_id"]]))
    return "WHERE " + " AND ".join(clauses)


_MEASURES = {"value_sum", "value_last", "cells"}
_DIMS = {
    "row_key",
    "sheet",
    "label_path",
    "concept",
    "period_id",
    "phase",
    "period_marker",
}
_OPS = {"eq", "contains", "is_null", "gt", "lt", "gte", "lte", "in"}


def _slice_query(body: dict) -> dict:
    measures = body.get("measures") or []
    dimensions = body.get("dimensions") or []
    if not measures or any(item not in _MEASURES for item in measures):
        raise InvalidArgument("measures вне белого списка")
    if any(item not in _DIMS for item in dimensions):
        raise InvalidArgument("dimensions вне белого списка")
    query: dict = {
        "cube": "series_cube",
        "measures": list(measures),
        "dimensions": list(dimensions),
    }
    filters = []
    for item in body.get("filters") or []:
        if item.get("dimension") not in _DIMS or item.get("operator") not in _OPS:
            raise InvalidArgument("фильтр среза вне белого списка")
        filters.append(item)
    if filters:
        query["filters"] = filters
    if body.get("time"):
        query["timeDimensions"] = body["time"]
    return query


def _expr_data(expr: dict) -> dict:
    return {
        "findings": [],
        "ratios": [],
        "series": [],
        "expression": expr,
        "impact": None,
    }


DIMS = _DIMS
MEASURES = _MEASURES
OPS = _OPS
