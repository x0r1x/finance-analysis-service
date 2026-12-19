"""Проекция хранит прежние колонки, поля периода и не копирует чужие флаги."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from finance_analysis.adapters.builder.acl import parse_context
from finance_analysis.adapters.wren.query import build_mdl
from finance_analysis.application.project import project
from finance_analysis.application.service.decisions.periods import _match_periods
from finance_analysis.domain.kernel import UnsupportedBuilderShape
from tests.conftest import JOB


def test_fact_observation_keeps_existing_columns_and_appends_normalization_provenance():
    path = Path("src/finance_analysis/adapters/storage/schemas/fact_observation.json")
    doc = json.loads(path.read_text(encoding="utf-8"))
    names = [column["name"] for column in doc["columns"]]
    assert doc["version"] == "1.2"
    assert names[names.index("axis_id") + 1] == "axis_kind"
    assert names[-3:] == [
        "value_status",
        "value_source_cell",
        "normalized_value_supplied",
    ]
    source, supplied = doc["columns"][-2:]
    assert (source["type"], source["nullable"], source["since"]) == (
        "string",
        True,
        "1.1",
    )
    assert (supplied["type"], supplied["nullable"], supplied["since"]) == (
        "bool",
        True,
        "1.2",
    )


def test_dim_period_schema_has_timeline_fields():
    path = Path("src/finance_analysis/adapters/storage/schemas/dim_period.json")
    names = [column["name"] for column in json.loads(path.read_text())["columns"]]
    assert "group_key" not in names
    assert names.index("timeline_id") < names.index("period_id")
    assert "axis_kind" in names
    assert "flags_source" in names


def test_ignored_fields_and_missing_index():
    context = {
        "axes": [
            {
                "id": "years",
                "sheet": "Model",
                "header_row": 3,
                "periods": [
                    {
                        "col": 4,
                        "text": "2024",
                        "period_key": "2024",
                        "index": 1,
                        "group_key": "hidden",
                    }
                ],
            }
        ],
        "blocks": [],
    }
    snapshot = parse_context(context)
    period = snapshot.axes["years"].periods[0]
    assert not hasattr(period, "group_key")
    assert not hasattr(snapshot.axes["years"], "header_row")
    broken = {
        "axes": [
            {
                "id": "years",
                "sheet": "Model",
                "periods": [{"col": 4, "period_key": "2024", "text": "2024"}],
            }
        ],
        "blocks": [],
    }
    with pytest.raises(UnsupportedBuilderShape) as caught:
        parse_context(broken)
    assert any(field.endswith("index") for field in caught.value.extra["fields"])


def test_timeline_mismatch_does_not_copy_flags():
    context = {
        "axes": [
            {
                "id": "canon",
                "sheet": "A",
                "timeline_id": "canon",
                "periods": [
                    {
                        "col": 4,
                        "text": "Y1",
                        "period_key": "Y1",
                        "index": 1,
                        "flags": {"operation": True},
                    },
                ],
            },
            {
                "id": "other",
                "sheet": "B",
                "timeline_id": "canon",
                "periods": [
                    {"col": 9, "text": "Y2", "period_key": "Y2", "index": 1},
                ],
            },
        ],
        "blocks": [],
    }
    tables, warnings = project(
        parse_context(context), model_id=JOB, build="0123456789abcdef"
    )
    other = next(row for row in tables["dim_period"] if row["axis_id"] == "other")
    assert json.loads(other["flags_json"]) == {}
    assert other["flags_source"] is None
    assert any(item["code"] == "timeline_mismatch" for item in warnings)


def test_period_templates_ignore_phase():
    rows = [
        {
            "axis_id": "a",
            "period_id": "2024",
            "period_key_base": "2024",
            "calendar_year": 2024,
            "period_marker": None,
            "period_start": None,
            "period_end": None,
            "phase": "operation",
        },
        {
            "axis_id": "a",
            "period_id": "2024@факт",
            "period_key_base": "2024",
            "calendar_year": 2024,
            "period_marker": "факт",
            "period_start": None,
            "period_end": None,
            "phase": None,
        },
        {
            "axis_id": "a",
            "period_id": "2032",
            "period_key_base": "2032",
            "calendar_year": 2032,
            "period_marker": None,
            "period_start": None,
            "period_end": None,
            "phase": None,
        },
    ]
    assert [item["period_id"] for item in _match_periods("2024", rows)] == [
        "2024",
        "2024@факт",
    ]
    assert [item["period_id"] for item in _match_periods("факт 2024", rows)] == [
        "2024@факт"
    ]
    assert [item["period_id"] for item in _match_periods("2030-2035", rows)] == ["2032"]
    assert _match_periods("первый операционный год", rows) == []


def test_concept_measure_keeps_only_primary_row():
    mdl = build_mdl(
        JOB,
        {
            name: f"/tmp/{JOB}/{name}.parquet"
            for name in (
                "fact_observation",
                "dim_row",
                "dim_period",
                "bindings",
                "row_semantics",
                "period_semantics",
            )
        },
    )
    expression = mdl["cubes"][0]["dimensions"]
    concept = next(item for item in expression if item["name"] == "concept")
    measure = next(
        item for item in mdl["cubes"][0]["measures"] if item["name"] == "value_sum"
    )
    assert concept["expression"] == "CASE WHEN is_primary THEN effective_concept END"
    assert (
        measure["expression"] == "sum(CASE WHEN is_primary THEN normalized_value END)"
    )
    import duckdb

    table = duckdb.sql(
        f"""
        SELECT {concept["expression"]} AS concept, {measure["expression"]} AS total
        FROM (VALUES ('revenue', true, 10), ('revenue', false, 99), ('other', false, 7))
             t(effective_concept, is_primary, normalized_value)
        GROUP BY 1
        """
    ).fetchall()
    grouped = {name: total for name, total in table if name is not None}
    assert grouped == {"revenue": 10}
    assert [total for name, total in table if name is None] == [None]
