"""Профиль ковенанта: состав, окно и ошибки определения."""

from __future__ import annotations

from finance_analysis.domain.calculation.composed_ratio.window_names import WINDOWS
from finance_analysis.domain.model_types import Composed, MetricExpression, Side

_WINDOWS = WINDOWS


DEFAULT_DEFINITION_TEXT = "определение по умолчанию, не из договора"


_FIELDS = frozenset({"numerator", "denominator", "window", "basis_ref", "variant"})


_VARIANT_FIELDS = frozenset({"variant", "basis_ref"})


_SIDE_FIELDS = frozenset({"plus", "minus"})


_CYCLE = frozenset({"dscr", "dscr_covenant"})


def _number(value) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return True
    if isinstance(value, dict):
        return any(_number(item) for item in value.values())
    if isinstance(value, list):
        return any(_number(item) for item in value)
    return False


def _terms(side: dict) -> list:
    return [*(side.get("plus") or []), *(side.get("minus") or [])]


def dscr_definition_error(
    value,
    *,
    concepts: frozenset[str],
    money: frozenset[str],
    variants: frozenset[str] | None = None,
) -> str | None:
    """None — структуру можно сохранить. Числа, чужие понятия и цикл отвергаются."""

    if not isinstance(value, dict) or set(value) - _FIELDS or _number(value):
        return "dscr_definition: только состав числителя и знаменателя, окно и basis_ref, без чисел"
    if "variant" in value:
        return _variant_error(value, variants or frozenset())
    if value.get("window") not in _WINDOWS:
        return "dscr_definition: окно LTM или period"
    if "basis_ref" in value and not isinstance(value["basis_ref"], str):
        return "dscr_definition: basis_ref — строка"
    for name in ("numerator", "denominator"):
        problem = _side_error(value.get(name), concepts, money, name)
        if problem:
            return problem
    if not _terms(value["numerator"]):
        return "dscr_definition: числитель не пуст"
    if not _terms(value["denominator"]):
        return "dscr_definition: знаменатель не пуст"
    return None


def _variant_error(value: dict, variants: frozenset[str]) -> str | None:
    name = value.get("variant")
    if not isinstance(name, str) or not name:
        return "dscr_definition: variant — имя варианта"
    if set(value) - _VARIANT_FIELDS:
        return "dscr_definition: либо имя варианта, либо состав"
    if name not in variants:
        return "dscr_definition: неизвестный вариант"
    if "basis_ref" in value and not isinstance(value["basis_ref"], str):
        return "dscr_definition: basis_ref — строка"
    return None


def named_variant(profile: dict | None) -> str | None:
    raw = (profile or {}).get("dscr_definition")
    if not isinstance(raw, dict) or "numerator" in raw or "denominator" in raw:
        return None
    name = raw.get("variant")
    if not isinstance(name, str) or not name:
        return None
    return name


def variant_ids(composed: dict[str, Composed] | None) -> frozenset[str]:
    return frozenset(
        key.removeprefix("dscr.") for key in (composed or {}) if key.startswith("dscr.")
    )


def _side_error(
    side, concepts: frozenset[str], money: frozenset[str], name: str
) -> str | None:
    if not isinstance(side, dict) or set(side) - _SIDE_FIELDS:
        return f"dscr_definition: {name} — plus и minus"
    terms = _terms(side)
    if any(not isinstance(item, str) for item in terms):
        return f"dscr_definition: {name} — id понятий"
    if any(item not in concepts for item in terms):
        return "dscr_definition: понятие вне каталога"
    if any(item in _CYCLE for item in terms):
        return "dscr_definition: цикл на dscr"
    if any(item not in money for item in terms):
        return "dscr_definition: слагаемые должны быть деньгами"
    return None


def _parse(value: dict) -> Composed:
    return Composed(
        _as_side(value["numerator"]),
        _as_side(value["denominator"]),
        str(value["window"]),
    )


def profile_formula(
    raw,
    *,
    concepts: frozenset[str],
    money: frozenset[str],
    variants: frozenset[str] | None = None,
) -> tuple[MetricExpression | None, str | None, str | None, str | None]:
    """Один разбор профиля для ``resolve_covenant`` и сборки определения.

    Возвращает выражение, окно, пункт и текст ошибки. Ошибка значит, что состав
    не подменяет каталог. Именованный вариант ошибки не имеет и сторон не возвращает.
    """

    problem = dscr_definition_error(
        raw, concepts=concepts, money=money, variants=variants
    )
    if problem:
        return None, None, None, problem
    if isinstance(raw, dict) and "variant" in raw:
        basis = raw.get("basis_ref")
        return None, None, basis if isinstance(basis, str) else None, None
    parsed = _parse(raw)
    numerator = raw["numerator"] if isinstance(raw.get("numerator"), dict) else {}
    denominator = raw["denominator"] if isinstance(raw.get("denominator"), dict) else {}
    basis = raw.get("basis_ref")
    return (
        MetricExpression(
            numerator_plus=tuple(numerator.get("plus") or ()),
            numerator_minus=tuple(numerator.get("minus") or ()),
            denominator_plus=tuple(denominator.get("plus") or ()),
            denominator_minus=tuple(denominator.get("minus") or ()),
        ),
        parsed.window,
        basis if isinstance(basis, str) else None,
        None,
    )


def profile_dscr_expression(profile: dict | None) -> MetricExpression | None:
    """Неименованный состав профиля. Именованный вариант остаётся формулой каталога."""

    raw = (profile or {}).get("dscr_definition")
    if not isinstance(raw, dict) or "numerator" not in raw or "denominator" not in raw:
        return None
    numerator = raw["numerator"] if isinstance(raw["numerator"], dict) else {}
    denominator = raw["denominator"] if isinstance(raw["denominator"], dict) else {}
    return MetricExpression(
        numerator_plus=tuple(numerator.get("plus") or ()),
        numerator_minus=tuple(numerator.get("minus") or ()),
        denominator_plus=tuple(denominator.get("plus") or ()),
        denominator_minus=tuple(denominator.get("minus") or ()),
    )


def _as_side(raw: dict) -> Side:
    return Side(tuple(raw.get("plus") or ()), tuple(raw.get("minus") or ()))


def resolve_covenant(
    profile: dict | None,
    profile_ref: str | None,
    default: Composed,
    *,
    concepts: frozenset[str],
    money: frozenset[str],
    composed: dict[str, Composed] | None = None,
) -> tuple[Composed, str, dict | None, list[dict]]:
    raw = (profile or {}).get("dscr_definition")
    note = {
        "code": "dscr_default_definition",
        "params": {"text": DEFAULT_DEFINITION_TEXT},
    }
    if not raw:
        return default, "default", None, [note]
    known = variant_ids(composed)
    expression, window, _basis, problem = profile_formula(
        raw, concepts=concepts, money=money, variants=known
    )
    if problem:
        return (
            default,
            "default",
            None,
            [note, {"code": "dscr_definition_invalid", "params": {"reason": problem}}],
        )
    ref = {
        "profile_id": profile_ref.split("@", 1)[0]
        if profile_ref and "@" in profile_ref
        else profile_ref,
        "profile_version": profile_ref,
        "basis_ref": raw.get("basis_ref"),
    }
    named = named_variant(profile)
    if named:
        if composed is None:
            return default, "default", None, [note]
        return composed[f"dscr.{named}"], "profile", ref, []
    if expression is None:
        return default, "default", None, [note]
    return (
        Composed(
            Side(expression.numerator_plus, expression.numerator_minus),
            Side(expression.denominator_plus, expression.denominator_minus),
            window or "period",
        ),
        "profile",
        ref,
        [],
    )


LEASE_MODES = frozenset({"in_interest", "add_interest", "nominal"})


_DENOMINATOR_FIELDS = ("source", "binding", "axis", "period", "standard", "method")


_DENOMINATOR_METHODS = frozenset({"interest_expense", "capitalised", "interest_paid"})


def icr_definition_error(value) -> str | None:
    """None — профиль можно сохранить. Чисел и чужих полей нет."""

    if not isinstance(value, dict) or _number(value):
        return "icr_definition: variant и lease_mode, без чисел"
    if set(value) - {
        "variant",
        "lease_mode",
        "denominator",
        "finance_costs_confirmed",
        "include_rou_depreciation",
    }:
        return "icr_definition: только variant, lease_mode, denominator, finance_costs_confirmed и include_rou_depreciation"
    if "variant" in value and value.get("variant") != "bank":
        return "icr_definition: variant bank"
    mode = value.get("lease_mode")
    if mode is not None and mode not in LEASE_MODES:
        return "icr_definition: lease_mode in_interest, add_interest или nominal"
    if "finance_costs_confirmed" in value and not isinstance(
        value.get("finance_costs_confirmed"), bool
    ):
        return "icr_definition: finance_costs_confirmed — да или нет"
    if "include_rou_depreciation" in value and not isinstance(
        value.get("include_rou_depreciation"), bool
    ):
        return "icr_definition: include_rou_depreciation — да или нет"
    if "denominator" in value:
        return denominator_error(value.get("denominator"))
    return None


def denominator_error(value) -> str | None:
    if not isinstance(value, dict) or set(value) != set(_DENOMINATOR_FIELDS):
        return "icr_definition: denominator — source, binding, axis, period, standard, method"
    for key in ("source", "binding", "axis", "period", "standard"):
        item = value.get(key)
        if not isinstance(item, str) or not item.strip():
            return "icr_definition: denominator — непустые source, binding, axis, period, standard"
    if value.get("method") not in _DENOMINATOR_METHODS:
        return "icr_definition: method interest_expense, capitalised или interest_paid"
    return None


def bank_requested(variant: str | None, profile: dict | None) -> bool:
    """Внутренний профиль icr.bank. Сам по себе он не считается."""

    raw = (profile or {}).get("icr_definition")
    if isinstance(raw, dict) and raw.get("variant") == "bank":
        return True
    return variant == "bank"
