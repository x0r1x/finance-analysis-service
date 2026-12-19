"""Чтение JSON-промпта из пакета application.prompts."""

from __future__ import annotations

import json
from functools import cache
from importlib.resources import files


@cache
def load(name: str) -> dict[str, str]:
    raw = (
        files("finance_analysis.application.prompts")
        .joinpath(f"{name}.json")
        .read_text(encoding="utf-8")
    )
    loaded = json.loads(raw)
    if not isinstance(loaded, dict) or any(
        not isinstance(value, str) for value in loaded.values()
    ):
        raise TypeError(name)
    return loaded
