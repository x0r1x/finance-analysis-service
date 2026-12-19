"""Скрипт GCRA читается из файла пакета, не из тройных кавычек."""

from __future__ import annotations

from importlib.resources import files
from pathlib import Path

from finance_analysis.adapters.redis import client, runtime

_ROOT = Path(__file__).resolve().parents[2]


def test_gcra_is_loaded_from_package_data():
    source = Path(runtime.__file__).read_text(encoding="utf-8") + Path(
        client.__file__
    ).read_text(encoding="utf-8")
    assert '_GCRA = """' not in source
    assert "redis.call" not in source
    loaded = (
        files("finance_analysis.adapters.redis")
        .joinpath("lua", "gcra.lua")
        .read_text(encoding="utf-8")
    )
    assert client._lua("gcra") == loaded
    assert client._lua("gcra") is client._lua("gcra")
    assert "redis.call('GET', KEYS[1])" in loaded
    assert "redis.call('SET', KEYS[1]" in loaded
    package = (_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "adapters/redis/lua/*.lua" in package
