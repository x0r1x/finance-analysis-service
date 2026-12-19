"""housing profile."""

from __future__ import annotations

from decimal import Decimal

from .housing_names import FAMILY as _FAMILY
from .housing_names import NOMINAL as _NOMINAL


def profile_variant(profile: dict | None, key: str):
    raw = (profile or {}).get(key)
    if isinstance(raw, dict):
        return raw.get("variant")
    return None


def use_housing_cover(
    metric: str, metric_variant, dscr_variant, profile: dict | None
) -> bool:
    """pf и NPV LLCR остаются, пока вариант или профиль явно не просят другой состав."""

    if metric in _FAMILY:
        named = profile_variant(profile, "dscr_definition")
        return (
            metric_variant == "housing"
            or dscr_variant == "housing"
            or named == "housing"
        )
    if metric == "llcr":
        named = profile_variant(profile, "llcr_definition")
        if named:
            return True
        return metric_variant in _NOMINAL
    return metric == "escrow_blended_rate"


def llcr_definition_error(value) -> str | None:
    if (
        isinstance(value, dict)
        and value.get("variant") in _NOMINAL
        and set(value) <= {"variant"}
    ):
        return None
    return "llcr_definition.variant: cbr590 или domrf"


def scale_error(value) -> str | None:
    if not isinstance(value, dict):
        return "escrow_rate_scale: объект"
    if set(value) - {"base_rate", "special_rate", "rungs"}:
        return "escrow_rate_scale: лишнее поле"
    for key in ("base_rate", "special_rate"):
        if _fraction(value.get(key)) is None:
            return f"escrow_rate_scale.{key}: доля от 0 до 1"
    if "rungs" not in value:
        return None
    rungs = value["rungs"]
    if not isinstance(rungs, list):
        return "escrow_rate_scale.rungs: список"
    seen: list[Decimal] = []
    for rung in rungs:
        if not isinstance(rung, dict) or set(rung) - {"coverage", "rate"}:
            return "escrow_rate_scale.rungs: coverage и rate"
        coverage = _decimal(rung.get("coverage"))
        rate = _fraction(rung.get("rate"))
        if coverage is None or coverage < 0:
            return "escrow_rate_scale.rungs.coverage: неотрицательное число"
        if rate is None:
            return "escrow_rate_scale.rungs.rate: доля от 0 до 1"
        seen.append(coverage)
    if len(seen) != len(set(seen)):
        return "escrow_rate_scale.rungs: пороги повторяются"
    if seen != sorted(seen):
        return "escrow_rate_scale.rungs: пороги не по возрастанию"
    return None


def _fraction(value):
    number = _decimal(value)
    if number is None or number < 0 or number > 1:
        return None
    return number


def _decimal(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = Decimal(str(value))
    except (ArithmeticError, ValueError):
        return None
    if not number.is_finite():
        return None
    return number


decimal = _decimal


fraction = _fraction

__all__ = [
    "decimal",
    "fraction",
]
