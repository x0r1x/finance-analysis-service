"""Решение проверки записи. Живёт в periods, не в kernel."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Verdict:
    accepted: bool
    code: str | None = None
    detail: str = ""
