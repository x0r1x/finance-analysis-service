"""Серия, срез и выражение без фасада. Порт и читатель книги поддельные."""

from __future__ import annotations

import ast
from decimal import Decimal
from pathlib import Path

import pytest

from finance_analysis.application.acceptance import Accepted
from finance_analysis.application.queries import Queries
from finance_analysis.domain.book import Actor, Head
from finance_analysis.domain.kernel import InvalidArgument

_SRC = Path(__file__).resolve().parents[2] / "src" / "finance_analysis" / "application"
_JOB = "ab" * 32


def _head() -> Head:
    return Head(
        build_key="build",
        state_seq=1,
        derive_key="derive",
        versions={"glossary": "g-1"},
    )


class _Books:
    def __init__(self, answer) -> None:
        self.answer = answer
        self.pins = 0

    async def served(self, job_id, actor, wait_sec):
        del job_id, actor, wait_sec
        return self.answer

    async def pin(self, job_id, head):
        del job_id, head
        self.pins += 1
        return {"manifest": {"builder_ref": "ref"}, "paths": {}}


class _Table:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows
        self.column_names = list(rows[0]) if rows else []
        self.pylist_calls = 0

    def to_pylist(self) -> list[dict]:
        self.pylist_calls += 1
        return self._rows


class _Query:
    def __init__(self, table: _Table | None = None) -> None:
        self.table = table or _Table([])
        self.sqls: list[str] = []
        self.cubes: list[dict] = []

    async def sql(self, job_id, sql, limit=5000, pin=None):
        del job_id, limit, pin
        self.sqls.append(sql)
        return self.table

    async def cube(self, job_id, query, pin=None):
        del job_id, pin
        self.cubes.append(query)
        return self.table


def _queries(answer, table: _Table | None = None) -> tuple[Queries, _Books, _Query]:
    books = _Books(answer)
    query = _Query(table)
    return Queries(books, query), books, query


@pytest.mark.asyncio
async def test_accepted_open_does_not_call_the_port():
    queries, _books, query = _queries(Accepted({"id": "op"}))
    assert await queries.series(
        _JOB, {"row_keys": ["r"]}, Actor(), wait_sec=1
    ) == Accepted({"id": "op"})
    assert query.sqls == []
    assert query.cubes == []


@pytest.mark.asyncio
async def test_missing_head_returns_the_unloaded_analysis():
    queries, _books, query = _queries((None, True))
    body = await queries.series(_JOB, {"row_keys": ["r"]}, Actor(), wait_sec=1)
    assert body["status"] == "succeeded"
    assert body["builder_ref"] is None
    assert body["is_latest"] is None
    assert body["warnings"] == [{"code": "freshness_unknown", "params": {}}]
    assert body["result_data"]["series"] == []
    assert query.sqls == []


@pytest.mark.asyncio
async def test_series_quotes_a_value_through_one_helper():
    queries, _books, query = _queries((_head(), False))
    await queries.series(_JOB, {"row_keys": ["a'b"]}, Actor(), wait_sec=1)
    assert "IN ('a''b')" in query.sqls[0]
    assert "marker_class" not in query.sqls[0]


@pytest.mark.asyncio
async def test_series_rejects_a_non_string_filter():
    queries, _books, _query = _queries((_head(), False))
    with pytest.raises(InvalidArgument, match="фильтр должен быть строкой"):
        await queries.series(_JOB, {"row_keys": [1]}, Actor(), wait_sec=1)


@pytest.mark.asyncio
async def test_marker_uses_period_marker_not_marker_class():
    queries, _books, query = _queries((_head(), False))
    await queries.series(
        _JOB, {"row_keys": ["r"], "marker": "факт"}, Actor(), wait_sec=1
    )
    sql = query.sqls[0]
    assert "period_marker = 'факт'" in sql
    assert "marker_class" not in sql


@pytest.mark.asyncio
async def test_concepts_keep_the_phase0_warning_and_the_filter():
    queries, _books, query = _queries((_head(), False))
    body = await queries.series(_JOB, {"concepts": ["revenue"]}, Actor(), wait_sec=1)
    assert {
        "code": "concepts_unmapped_in_phase0",
        "params": {"concepts": ["revenue"]},
    } in body["warnings"]
    assert "effective_concept IN ('revenue')" in query.sqls[0]


@pytest.mark.asyncio
async def test_slice_reads_dict_rows_once_and_puts_freshness_in_citations():
    table = _Table([{"row_key": "rk", "value_sum": Decimal("10.00")}])
    queries, _books, query = _queries((_head(), True), table)
    body = await queries.slice(
        _JOB,
        {"measures": ["value_sum"], "dimensions": ["row_key"]},
        Actor(),
        wait_sec=1,
    )
    assert table.pylist_calls == 1
    assert body["citations"] == [{"code": "freshness_unknown", "params": {}}]
    assert body["warnings"] == []
    assert body["is_latest"] is None
    assert body["result_data"]["tables"] == [
        {"id": "slice", "columns": ["row_key", "value_sum"], "rows": [["rk", "10"]]}
    ]
    assert query.cubes == [
        {"cube": "series_cube", "measures": ["value_sum"], "dimensions": ["row_key"]}
    ]


@pytest.mark.asyncio
async def test_slice_rejects_measures_and_dimensions_outside_the_sets():
    queries, _books, query = _queries((_head(), False))
    with pytest.raises(InvalidArgument, match="measures вне белого списка"):
        await queries.slice(_JOB, {"measures": ["nope"]}, Actor(), wait_sec=1)
    with pytest.raises(InvalidArgument, match="dimensions вне белого списка"):
        await queries.slice(
            _JOB,
            {"measures": ["value_sum"], "dimensions": ["nope"]},
            Actor(),
            wait_sec=1,
        )
    assert query.cubes == []


def test_queries_module_does_not_import_the_facade():
    tree = ast.parse((_SRC / "queries.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.module != "finance_analysis.application.service"
        if isinstance(node, ast.Import):
            assert all(
                alias.name != "finance_analysis.application.service"
                for alias in node.names
            )
