"""Eval читает тот же граф формул, что и загрузка.

Одна строка формулы может выглядеть как ссылка на одну ячейку. Граф той же
строки, если в нём есть и другая ячейка, эту копию не доказывает. Без графа
проход eval помечает строку reference и оставляет bound. Загрузка с графом
оставляет её ambiguous и не primary.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

from finance_analysis.application.catalog import load_catalog
from finance_analysis.application.evaluation import Evaluator
from finance_analysis.application.project import derive_rows
from finance_analysis.domain.kernel import NotFound

_VERSIONS = {
    "glossary": "g-test",
    "taxonomy": "core-1",
    "calibrator": "none",
    "profile": "p-0",
    "models": {"embed": "", "rerank": "", "clm": ""},
    "model_types": "none",
    "model_type_seq": 0,
    "sheet_roles": "none",
}


class _Head:
    state_seq = 0
    versions = _VERSIONS


class _Guard:
    async def read_all(self, _job_id: str) -> list:
        return []


class _Service:
    def __init__(self, tables: dict) -> None:
        self.tables = tables
        self.guard = _Guard()
        self.books = SimpleNamespace(
            read_head=self.read_head, dataset_rows=self.dataset_rows
        )

    async def read_head(self, _job_id: str):
        return _Head(), None

    async def dataset_rows(self, _job_id: str, _head, name: str):
        if name not in self.tables:
            raise NotFound(name)
        return self.tables[name]


def _row(key: str, sheet: str, number: int, formula: str) -> dict:
    return {
        "model_id": "book",
        "build_key": "build",
        "kind": "fact",
        "binding_key": key,
        "row_key": key,
        "sheet": sheet,
        "row_num": number,
        "label": "2320",
        "label_path_text": "2320",
        "unit": "money",
        "check_row": False,
        "has_formula": True,
        "formula": formula,
        "formula_exceptions_json": "[]",
    }


def _fact(key: str) -> dict:
    return {
        "row_key": key,
        "value_status": "actual",
        "value_dec": "10",
        "axis_id": "axis",
        "period_id": "Y1",
    }


def _tables() -> dict:
    source = _row("source", "Source", 2, "=Source!B9")
    other = _row("other", "Other", 3, "=1+1")
    echo = _row("echo", "Echo", 5, "=Source!C2")
    # Вторая ячейка не ссылка на одну строку: вся строка копией не является.
    links = [
        {"row_key": "echo", "cell": "Echo!C5", "formula": "=Source!C2"},
        {"row_key": "echo", "cell": "Echo!D5", "formula": "=Source!C2*2"},
    ]
    return {
        "dim_row": [source, other, echo],
        "dim_period": [],
        "fact_observation": [_fact("source"), _fact("other"), _fact("echo")],
        "graph_links": links,
    }


def _echo(bindings: list[dict]) -> dict:
    return next(item for item in bindings if item["binding_key"] == "echo")


def test_loaded_graph_leaves_the_unproven_copy_ambiguous():
    tables = _tables()
    loaded = derive_rows(
        {
            "dim_row": tables["dim_row"],
            "dim_period": tables["dim_period"],
            "graph_links": tables["graph_links"],
        },
        state_seq=0,
        derive="load",
        versions=_VERSIONS,
        glossary=load_catalog(),
        facts=tables["fact_observation"],
    )
    row = _echo(loaded["bindings"])
    assert row["status"] == "ambiguous"
    assert row["is_primary"] is False
    assert json.loads(row["evidence_json"]).get("role") != "reference"


async def test_eval_shadow_matches_the_loaded_graph():
    tables = _tables()
    loaded = derive_rows(
        {
            "dim_row": tables["dim_row"],
            "dim_period": tables["dim_period"],
            "graph_links": tables["graph_links"],
        },
        state_seq=0,
        derive="load",
        versions=_VERSIONS,
        glossary=load_catalog(),
        facts=tables["fact_observation"],
    )
    shadow, _rows = await Evaluator(_Service(tables)).book(
        "job", load_catalog(), use_models=False
    )
    left = _echo(loaded["bindings"])
    right = _echo(shadow)
    assert right["status"] == left["status"]
    assert right["is_primary"] is left["is_primary"]
    assert json.loads(right["evidence_json"]).get("role") == json.loads(
        left["evidence_json"]
    ).get("role")
