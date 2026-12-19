"""Каждый ресурс пакета покрыт glob в package-data, мёртвых шаблонов нет."""

from __future__ import annotations

import tomllib
from fnmatch import fnmatch
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_PKG = _ROOT / "src" / "finance_analysis"
_SUFFIXES = {".sql", ".json", ".lua"}


def _patterns() -> list[str]:
    data = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return list(data["tool"]["setuptools"]["package-data"]["finance_analysis"])


def _resources() -> list[str]:
    found: list[str] = []
    for path in sorted(_PKG.rglob("*")):
        if path.is_file() and path.suffix in _SUFFIXES:
            found.append(path.relative_to(_PKG).as_posix())
    return found


def test_package_data_covers_sql_json_and_lua_resources():
    patterns = _patterns()
    missing = [
        rel
        for rel in _resources()
        if not any(fnmatch(rel, pattern) for pattern in patterns)
    ]
    assert missing == []


def test_package_data_patterns_match_existing_files():
    dead = [pattern for pattern in _patterns() if not list(_PKG.glob(pattern))]
    assert dead == []
