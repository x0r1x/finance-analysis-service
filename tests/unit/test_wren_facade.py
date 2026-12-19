"""Фасад adapters.wren и ресурсы SQL/MDL."""

import json
from copy import deepcopy
from importlib.resources import files
from pathlib import Path

from finance_analysis.adapters import wren
from finance_analysis.adapters.wren.query import build_mdl, series_ref_sql
from tests.conftest import JOB

PUBLIC = ("WrenQuery",)

_ROOT = Path(__file__).resolve().parents[2]
_PATHS = {
    name: f"/tmp/{JOB}/{name}.parquet"
    for name in (
        "fact_observation",
        "dim_row",
        "dim_period",
        "bindings",
        "row_semantics",
        "period_semantics",
    )
}


def test_public_all_matches_the_facade():
    assert wren.__all__ == PUBLIC
    for name in PUBLIC:
        assert name in wren.__dict__, name
    assert "__getattr__" not in wren.__dict__


def test_src_imports_wren_through_the_facade():
    root = _ROOT / "src"
    for path in root.rglob("*.py"):
        if "adapters/wren/" in path.as_posix():
            continue
        text = path.read_text(encoding="utf-8")
        assert "finance_analysis.adapters.wren." not in text, path.as_posix()


def test_series_ref_sql_and_mdl_resources_load():
    sql = (
        files("finance_analysis.adapters.wren")
        .joinpath("sql", "series_ref.sql")
        .read_text(encoding="utf-8")
    )
    mdl = (
        files("finance_analysis.adapters.wren")
        .joinpath("mdl", "series_mdl.json")
        .read_text(encoding="utf-8")
    )
    assert "{fact}" in sql
    assert "{dim_row}" in sql
    assert "{dim_period}" in sql
    assert "{bindings}" in sql
    assert "{row_sem}" in sql
    assert "{period_sem}" in sql
    assert '"catalog": "fas"' in mdl
    source = (_ROOT / "src/finance_analysis/adapters/wren/query.py").read_text(
        encoding="utf-8"
    )
    assert "FROM read_parquet('{fact}')" not in source
    assert '"catalog": "fas"' not in source


def test_series_ref_sql_escapes_quotes_and_matches_template():
    paths = dict(_PATHS)
    paths["fact_observation"] = f"/tmp/{JOB}/o'reilly.parquet"
    sql = series_ref_sql(paths)
    template = (
        files("finance_analysis.adapters.wren")
        .joinpath("sql", "series_ref.sql")
        .read_text(encoding="utf-8")
    )
    expected = template.removesuffix("\n").format(
        fact=paths["fact_observation"].replace("'", "''"),
        dim_row=paths["dim_row"].replace("'", "''"),
        dim_period=paths["dim_period"].replace("'", "''"),
        bindings=paths["bindings"].replace("'", "''"),
        row_sem=paths["row_semantics"].replace("'", "''"),
        period_sem=paths["period_semantics"].replace("'", "''"),
    )
    assert sql == expected
    assert "o''reilly.parquet" in sql
    assert "read_parquet('/tmp/" in sql
    again = series_ref_sql(paths)
    assert again == sql


def test_build_mdl_returns_a_fresh_copy():
    first = build_mdl(JOB, _PATHS)
    snapshot = deepcopy(first)
    first["catalog"] = "mutated"
    first["models"][0]["refSql"] = "mutated"
    second = build_mdl(JOB, _PATHS)
    template = (
        files("finance_analysis.adapters.wren")
        .joinpath("mdl", "series_mdl.json")
        .read_text(encoding="utf-8")
    )
    expected = json.loads(template)
    expected["models"][0]["refSql"] = series_ref_sql(_PATHS)
    assert second == snapshot
    assert second == expected
    assert second["catalog"] == "fas"
    assert second["models"][0]["refSql"] == series_ref_sql(_PATHS)
    assert second["models"][0]["primaryKey"] == "cell_id"
