"""Публичный фасад adapters.storage: только имена, которые импортирует src."""

from importlib.resources import files
from pathlib import Path

from finance_analysis.adapters import storage

PUBLIC = (
    "PyarrowParquet",
    "build_storage",
    "open_storage",
    "open_trace_tail",
    "sync_stores",
)

_ROOT = Path(__file__).resolve().parents[2]


def test_public_all_matches_the_facade():
    assert storage.__all__ == PUBLIC
    for name in PUBLIC:
        assert name in storage.__dict__, name
    assert "__getattr__" not in storage.__dict__


def test_src_imports_storage_through_the_facade():
    root = _ROOT / "src"
    for path in root.rglob("*.py"):
        if "adapters/storage/" in path.as_posix():
            continue
        text = path.read_text(encoding="utf-8")
        assert "finance_analysis.adapters.storage." not in text, path.as_posix()


def test_trace_pointer_ddl_loads_from_package_sql():
    sql = (
        files("finance_analysis.adapters.storage")
        .joinpath("sql", "trace_pointer.sql")
        .read_text(encoding="utf-8")
    )
    assert "CREATE TABLE IF NOT EXISTS trace_pointer" in sql
    source = (
        _ROOT / "src/finance_analysis/adapters/storage/trace_pointer.py"
    ).read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS trace_pointer" not in source
