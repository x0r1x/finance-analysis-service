"""Размерность понятия. Конкретная единица (RUB, MWh) и масштаб живут в книге.

`kind` и прежний `unit` читаются как устаревшие алиасы. `ratio` в `kind` —
математическая форма, не роль. Знак `stock` — не знак, а временная природа.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Literal

from finance_analysis.domain.model_types.model_type import MetricExpression

# «unnamed» — у карты степеней нет имени. combine(...) is None — «incompatible», не «unnamed».
DimensionReason = Literal[
    "unknown",
    "incompatible",
    "unnamed",
    "empty",
    "base",
    "one_of",
    "result",
    "rate",
    "add_back",
    "compare_with",
    "terminal",
    "unread:one_of",
]
UNKNOWN: DimensionReason = "unknown"
INCOMPATIBLE: DimensionReason = "incompatible"
UNNAMED: DimensionReason = "unnamed"
EMPTY: DimensionReason = "empty"
BASE: DimensionReason = "base"
ONE_OF: DimensionReason = "one_of"
RESULT: DimensionReason = "result"
RATE: DimensionReason = "rate"
ADD_BACK: DimensionReason = "add_back"
COMPARE_WITH: DimensionReason = "compare_with"
TERMINAL: DimensionReason = "terminal"
UNREAD_ONE_OF: DimensionReason = "unread:one_of"

ROLES = frozenset({"measure", "assumption", "parameter"})
TEMPORAL = frozenset({"stock", "flow", "rate", "point_in_time"})
SIGNS = frozenset({"inflow", "outflow"})
AGGREGATIONS = frozenset({"sum", "last", "average", "none"})
PRICING_BASES = frozenset({"energy", "capacity"})
BILLING_PERIODS = frozenset({"year", "quarter", "month", "day"})
OBJECT_AGGREGATIONS = frozenset({"weighted_average"})
# Вес — экстенсивная величина, согласованная с тем, что усредняют.
# Ставка взвешивается остатком, объёмом или числом. Тариф энергии — только энергией,
# тариф мощности — только мощностью. Совпадение показателей само по себе пару не разрешает.
_WEIGHT_DIMENSIONS = {
    "ratio": frozenset({"money", "energy", "power", "count", "area", "duration"}),
    "currency_per_energy": frozenset({"energy"}),
    "currency_per_power_time": frozenset({"power"}),
}
_AGGREGATION = {"flow": "sum", "stock": "last", "rate": "none", "point_in_time": "last"}
_KIND_ROLE = {
    "measure": "measure",
    "parameter": "parameter",
    "assumption": "assumption",
    "ratio": "measure",
}
_UNIT_DIMENSION = {
    "money": "money",
    "ratio": "ratio",
    "percent": "ratio",
    "count": "count",
}
_COARSE_UNIT = {"money": "money", "ratio": "ratio", "count": "count"}
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


@dataclass(frozen=True)
class UnitSpec:
    """Единица каталога: размерность, валюта денежной единицы и масштаб к базе.

    `scale is None` — масштаб не определён. Это не 1. Календарная единица
    масштаба не имеет: год и месяц не равны фиксированному числу дней.
    """

    dimension: str
    currency: str | None = None
    scale: Decimal | None = None

    def __post_init__(self) -> None:
        if self.scale is None:
            return
        object.__setattr__(self, "scale", _parse_scale(self.scale, self.dimension))


@dataclass(frozen=True)
class DimensionRefusal:
    """Обход не свёл выражение к показателям степеней."""

    reason: DimensionReason


@dataclass(frozen=True)
class DimensionCatalog:
    """Показатели степеней базовых величин и какие единицы к какой размерности относятся."""

    exponents: Mapping[str, Mapping[str, int]]
    units: Mapping[str, str]
    pricing_basis: Mapping[str, str] = field(default_factory=dict)
    unit_currency: Mapping[str, str] = field(default_factory=dict)
    unit_billing_period: Mapping[str, str] = field(default_factory=dict)
    unit_specs: Mapping[str, UnitSpec] = field(default_factory=dict)

    def same(self, left: str, right: str) -> bool:
        one, other = self.exponents.get(left), self.exponents.get(right)
        return one is not None and other is not None and dict(one) == dict(other)

    def combine(self, op: str, left: str, right: str) -> Mapping[str, int] | None:
        """Сложение требует равные показатели. Частное и произведение их вычитают или складывают."""

        one, other = self.exponents.get(left), self.exponents.get(right)
        if one is None or other is None or op not in {"add", "ratio", "product"}:
            return None
        if op == "add":
            return dict(one) if dict(one) == dict(other) else None
        sign = -1 if op == "ratio" else 1
        found: dict[str, int] = {}
        for key in set(one) | set(other):
            power = one.get(key, 0) + sign * other.get(key, 0)
            if power:
                found[key] = power
        return found

    def matches(self, name: str, exponents: Mapping[str, int]) -> bool:
        current = self.exponents.get(name)
        return current is not None and dict(current) == dict(exponents)


def _group_dimension(
    expression: MetricExpression,
    concept_dimensions: Mapping[str, str],
    catalog: DimensionCatalog,
    group: tuple[str, ...],
    num: tuple[str, Mapping[str, int]],
    den: tuple[str, Mapping[str, int]] | None,
) -> Mapping[str, int] | DimensionRefusal:
    if den is None:
        if not _known_result(expression, group):
            checked = _operands(expression, concept_dimensions, catalog, None, num[1])
            if isinstance(checked, DimensionRefusal):
                return checked
            return DimensionRefusal(RESULT)
        return num[1]
    found = catalog.combine("ratio", num[0], den[0])
    if found is None:
        return DimensionRefusal(INCOMPATIBLE)
    if _named(catalog, found) is None:
        return DimensionRefusal(UNNAMED)
    return dict(found)


def compile_dimension(
    expression: MetricExpression,
    concept_dimensions: Mapping[str, str],
    catalog: DimensionCatalog,
) -> Mapping[str, int] | DimensionRefusal:
    """Показатели степеней выражения либо отказ.

    Стороны складываются через combine(..., "add", ...), частное — через
    combine(..., "ratio", ...). Неизвестная размерность — отказ, не ratio.
    У частного нет имени, которое находит matches, — тоже отказ.
    combine(...) is None — incompatible, не unnamed.

    `rate` — входная ставка дисконтирования, а не искомая ставка. IRR так не
    получается: один денежный поток без операции результата — отказ, а не
    размерность этого потока. Безразмерная ставка не меняет размерность денег.
    Денежная ставка — отказ.
    """

    terms = expression.numerator_plus + expression.numerator_minus
    if terms and expression.one_of:
        return DimensionRefusal(UNREAD_ONE_OF)
    if expression.base:
        return DimensionRefusal(BASE)
    groups = _numerator_groups(expression)
    denominator = expression.denominator_plus + expression.denominator_minus
    if not groups and not denominator:
        return _without_body(expression, concept_dimensions, catalog)
    if not groups:
        return DimensionRefusal(RESULT)
    den = _fold_add(denominator, concept_dimensions, catalog) if denominator else None
    if isinstance(den, DimensionRefusal):
        return den
    results: list[Mapping[str, int]] = []
    numerator: Mapping[str, int] | None = None
    for group in groups:
        num = _fold_add(group, concept_dimensions, catalog)
        if isinstance(num, DimensionRefusal):
            return num
        if numerator is None:
            numerator = num[1]
        found = _group_dimension(
            expression, concept_dimensions, catalog, group, num, den
        )
        if isinstance(found, DimensionRefusal):
            return found
        results.append(found)
    first = dict(results[0])
    if any(dict(item) != first for item in results[1:]):
        return DimensionRefusal(ONE_OF)
    checked = _operands(expression, concept_dimensions, catalog, first, numerator or {})
    if isinstance(checked, DimensionRefusal):
        return checked
    return first


def _numerator_groups(expression: MetricExpression) -> tuple[tuple[str, ...], ...]:
    terms = expression.numerator_plus + expression.numerator_minus
    if terms:
        return (terms,)
    if not expression.one_of:
        return ()
    order = expression.one_of_order or tuple(sorted(expression.one_of))
    return tuple((name,) for name in order)


def _known_result(expression: MetricExpression, terms: tuple[str, ...]) -> bool:
    """Сумма, разность или дисконтирование. Один поток без этого — не результат."""

    if len(terms) >= 2:
        return True
    return bool(expression.rate or expression.rates)


def _without_body(
    expression: MetricExpression,
    concept_dimensions: Mapping[str, str],
    catalog: DimensionCatalog,
) -> DimensionRefusal:
    checked = _operands(expression, concept_dimensions, catalog, None, None)
    if isinstance(checked, DimensionRefusal):
        return checked
    if (
        expression.rate
        or expression.rates
        or expression.terminal
        or expression.add_back
        or expression.compare_with
    ):
        return DimensionRefusal(RESULT)
    return DimensionRefusal(EMPTY)


def _operands(
    expression: MetricExpression,
    concept_dimensions: Mapping[str, str],
    catalog: DimensionCatalog,
    result: Mapping[str, int] | None,
    numerator: Mapping[str, int] | None,
) -> DimensionRefusal | None:
    rates = expression.rates or ((expression.rate,) if expression.rate else ())
    for name in rates:
        dim = _known_dimension(name, concept_dimensions, catalog)
        if dim is None:
            return DimensionRefusal(UNKNOWN)
        if dict(catalog.exponents[dim]):
            return DimensionRefusal(RATE)
    if expression.add_back is not None:
        if numerator is None:
            return DimensionRefusal(ADD_BACK)
        concept, tax = expression.add_back
        refused = _match(concept, numerator, concept_dimensions, catalog, ADD_BACK)
        if refused is not None:
            return refused
        tax_dim = _known_dimension(tax, concept_dimensions, catalog)
        if tax_dim is None:
            return DimensionRefusal(UNKNOWN)
        if dict(catalog.exponents[tax_dim]):
            return DimensionRefusal(ADD_BACK)
    if result is None:
        for term in (expression.terminal, expression.compare_with):
            if (
                term is not None
                and _known_dimension(term, concept_dimensions, catalog) is None
            ):
                return DimensionRefusal(UNKNOWN)
        return None
    if expression.terminal is not None:
        refused = _match(
            expression.terminal, result, concept_dimensions, catalog, TERMINAL
        )
        if refused is not None:
            return refused
    if expression.compare_with is not None:
        return _match(
            expression.compare_with, result, concept_dimensions, catalog, COMPARE_WITH
        )
    return None


def _match(
    term: str,
    powers: Mapping[str, int],
    concept_dimensions: Mapping[str, str],
    catalog: DimensionCatalog,
    reason: DimensionReason,
) -> DimensionRefusal | None:
    dim = _known_dimension(term, concept_dimensions, catalog)
    if dim is None:
        return DimensionRefusal(UNKNOWN)
    if dict(catalog.exponents[dim]) != dict(powers):
        return DimensionRefusal(reason)
    return None


def _fold_add(
    terms: tuple[str, ...],
    concept_dimensions: Mapping[str, str],
    catalog: DimensionCatalog,
) -> tuple[str, Mapping[str, int]] | DimensionRefusal:
    current = _known_dimension(terms[0], concept_dimensions, catalog)
    if current is None:
        return DimensionRefusal(UNKNOWN)
    powers: Mapping[str, int] = dict(catalog.exponents[current])
    for term in terms[1:]:
        other = _known_dimension(term, concept_dimensions, catalog)
        if other is None:
            return DimensionRefusal(UNKNOWN)
        found = catalog.combine("add", current, other)
        if found is None:
            return DimensionRefusal(INCOMPATIBLE)
        powers = dict(found)
    return current, powers


def _named(catalog: DimensionCatalog, exponents: Mapping[str, int]) -> str | None:
    for name in catalog.exponents:
        if catalog.matches(name, exponents):
            return name
    return None


def _known_dimension(
    term: str,
    concept_dimensions: Mapping[str, str],
    catalog: DimensionCatalog,
) -> str | None:
    name = concept_dimensions.get(term)
    if not isinstance(name, str) or name not in catalog.exponents:
        return None
    return name


def parse_catalog(document: dict) -> DimensionCatalog:
    raw = document.get("dimensions") if isinstance(document, dict) else None
    if not isinstance(raw, dict) or not raw:
        raise ValueError("dimensions")
    exponents: dict[str, dict[str, int]] = {}
    units: dict[str, str] = {}
    pricing: dict[str, str] = {}
    currencies: dict[str, str] = {}
    billing: dict[str, str] = {}
    pending: list[tuple[str, str, str | None, str | None, Decimal | None]] = []
    compounds: list[tuple[str, dict]] = []
    bases: dict[str, str] = {}
    calendars: set[str] = set()
    for key, body in raw.items():
        _ingest_dimension(
            key,
            body,
            exponents,
            units,
            pricing,
            pending,
            compounds,
            bases,
            calendars,
        )
    _resolve_compounds(compounds, exponents)
    specs = _unit_specs(pending, exponents, calendars, currencies, billing)
    _check_base_units(bases, specs)
    return DimensionCatalog(exponents, units, pricing, currencies, billing, specs)


def _ingest_dimension(
    key: object,
    body: object,
    exponents: dict[str, dict[str, int]],
    units: dict[str, str],
    pricing: dict[str, str],
    pending: list[tuple[str, str, str | None, str | None, Decimal | None]],
    compounds: list[tuple[str, dict]],
    bases: dict[str, str],
    calendars: set[str],
) -> None:
    name = str(key)
    if not _NAME.fullmatch(name) or not isinstance(body, dict):
        raise ValueError(f"неизвестная размерность: {name}")
    basis = body.get("pricing_basis")
    if basis is not None and (not isinstance(basis, str) or basis not in PRICING_BASES):
        raise ValueError(name)
    if isinstance(basis, str):
        pricing[name] = basis
    if body.get("calendar") is True:
        calendars.add(name)
    base_unit = body.get("base_unit")
    if base_unit is not None:
        if name in calendars or not isinstance(base_unit, str) or not base_unit:
            raise ValueError(f"базовая единица размерности {name}")
        bases[name] = base_unit
    for unit, currency, period, scale in _unit_facts(body.get("units"), name):
        if unit in units:
            raise ValueError(unit)
        units[unit] = name
        pending.append((unit, name, currency, period, scale))
    if body.get("dimensionless") is True or name == "ratio":
        exponents[name] = {}
        return
    if body.get("base") is True:
        exponents[name] = {name: 1}
        return
    compounds.append((name, body))


def _resolve_compounds(
    compounds: list[tuple[str, dict]], exponents: dict[str, dict[str, int]]
) -> None:
    for name, body in compounds:
        powers = body.get("exponents")
        if not isinstance(powers, dict) or not powers:
            raise ValueError(f"неизвестная размерность: {name}")
        cleaned: dict[str, int] = {}
        for base, power in powers.items():
            if base not in exponents or exponents[base] != {base: 1}:
                raise ValueError(f"неизвестная размерность: {base}")
            if isinstance(power, bool) or not isinstance(power, int) or power == 0:
                raise ValueError(name)
            cleaned[str(base)] = power
        exponents[name] = cleaned


def _unit_specs(
    pending: list[tuple[str, str, str | None, str | None, Decimal | None]],
    exponents: dict[str, dict[str, int]],
    calendars: set[str],
    currencies: dict[str, str],
    billing: dict[str, str],
) -> dict[str, UnitSpec]:
    specs: dict[str, UnitSpec] = {}
    for unit, name, currency, period, scale in pending:
        if name in calendars and scale is not None:
            raise ValueError(f"календарная единица {unit} не масштабируется")
        powers = exponents.get(name)
        if powers is None:
            raise ValueError(f"неизвестная размерность: {name}")
        monetary = powers.get("money", 0) != 0
        if name == "money" and not currency:
            raise ValueError(f"денежная единица {unit} без валюты")
        if currency and not monetary:
            raise ValueError(f"валюта у единицы {unit}: размерность {name} не денежная")
        specs[unit] = UnitSpec(name, currency, scale)
        if currency is not None:
            currencies[unit] = currency
        if period is not None:
            billing[unit] = period
    return specs


def _check_base_units(bases: dict[str, str], specs: dict[str, UnitSpec]) -> None:
    for name, base_unit in bases.items():
        spec = specs.get(base_unit)
        if spec is None or spec.dimension != name or spec.scale != Decimal(1):
            raise ValueError(
                f"базовая единица {base_unit} размерности {name} должна иметь масштаб 1"
            )


def default_aggregation(temporal: str) -> str:
    """Свёртка по времени. Ставка и коэффициент не усредняются, пока это не написано явно."""

    return _AGGREGATION[temporal]


def _parse_scale(value: object, unit: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal, str)):
        raise TypeError(f"масштаб единицы {unit} должен быть больше нуля")
    try:
        number = (
            Decimal(value) if isinstance(value, int) else Decimal(str(value).strip())
        )
    except (InvalidOperation, ValueError):
        raise ValueError(f"масштаб единицы {unit} должен быть больше нуля") from None
    if not number.is_finite() or number <= 0:
        raise ValueError(f"масштаб единицы {unit} должен быть больше нуля")
    return number


def _unit_facts(
    raw: object, name: str
) -> list[tuple[str, str | None, str | None, Decimal | None]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise TypeError(name)
    found: list[tuple[str, str | None, str | None, Decimal | None]] = []
    for item in raw:
        if isinstance(item, str) and item:
            found.append((item, None, None, None))
            continue
        if not isinstance(item, dict):
            raise TypeError(name)
        unit = item.get("unit")
        currency = item.get("currency")
        period = item.get("billing_period")
        if not isinstance(unit, str) or not unit:
            raise ValueError(name)
        if isinstance(currency, str):
            currency = currency.strip() or None
        elif currency is not None:
            raise ValueError(f"валюта единицы {unit} должна быть строкой")
        scale = (
            None
            if "scale" not in item or item.get("scale") is None
            else _parse_scale(item.get("scale"), unit)
        )
        if period is not None and (
            not isinstance(period, str) or period not in BILLING_PERIODS
        ):
            raise ValueError(name)
        found.append((unit, currency, period, scale))
    return found


def weight_fits(concept_dimension: str, weight_dimension: str) -> bool:
    """Вес подходит усредняемому понятию. Одинаковые физические показатели этого не доказывают."""

    allowed = _WEIGHT_DIMENSIONS.get(concept_dimension)
    return allowed is not None and weight_dimension in allowed


def coarse_kind(role: str, dimension: str) -> str:
    """Прежний `kind`: parameter покрывает и assumption, ratio — безразмерную меру."""

    if role in {"parameter", "assumption"}:
        return "parameter"
    if dimension == "ratio":
        return "ratio"
    return "measure"


def coarse_unit(dimension: str) -> str:
    """Прежний грубый `unit`. Новая размерность оставляет своё имя: старого слова у неё нет."""

    return _COARSE_UNIT.get(dimension, dimension)


def resolve_axes(body: dict) -> dict[str, str | None]:
    """Новые оси или устаревшие `kind`/`unit`. Пустая строка в значении — ошибка вызывающего.

    Роль берётся только из записи понятия. То, что ячейка — ввод, роль не задаёт.
    `aggregation` — свёртка по времени. Её нет в записи: действует правило по временной природе,
    и это никогда не среднее. `object_aggregation` по времени не выводится.
    """

    if not isinstance(body, dict):
        raise TypeError("concept")
    role = body.get("semantic_role")
    dimension = body.get("dimension")
    temporal = body.get("temporal_nature")
    sign = body.get("expected_sign")
    aggregation = body.get("aggregation")
    kind = body.get("kind")
    unit = body.get("unit")
    role, dimension = _legacy_role_dimension(role, dimension, kind, unit)
    _check_kind_unit(kind, unit, role, dimension)
    temporal, sign = _temporal_sign(role, dimension, temporal, sign)
    if aggregation is not None and (
        not isinstance(aggregation, str) or aggregation not in AGGREGATIONS
    ):
        raise ValueError("aggregation")
    pricing, billing, across, weight = _pricing_axes(body)
    return {
        "semantic_role": role,
        "dimension": dimension,
        "temporal_nature": temporal,
        "expected_sign": sign,
        "aggregation": aggregation,
        "pricing_basis": pricing if isinstance(pricing, str) else None,
        "billing_period": billing if isinstance(billing, str) else None,
        "object_aggregation": across if isinstance(across, str) else None,
        "weight": weight if isinstance(weight, str) else None,
    }


def _legacy_role_dimension(
    role: object, dimension: object, kind: object, unit: object
) -> tuple[str, str]:
    if role is None and isinstance(kind, str):
        role = _KIND_ROLE.get(kind)
    if dimension is None and isinstance(unit, str):
        dimension = _UNIT_DIMENSION.get(unit)
    if not isinstance(role, str) or role not in ROLES:
        raise ValueError("semantic_role")
    if not isinstance(dimension, str) or not _NAME.fullmatch(dimension):
        raise ValueError("dimension")
    return role, dimension


def _check_kind_unit(kind: object, unit: object, role: str, dimension: str) -> None:
    if isinstance(kind, str):
        mapped = _KIND_ROLE.get(kind)
        if mapped is None or (
            mapped != role and not (kind == "parameter" and role == "assumption")
        ):
            raise ValueError("kind")
        if kind == "ratio" and role != "measure":
            raise ValueError("kind")
    if isinstance(unit, str):
        mapped_unit = _UNIT_DIMENSION.get(unit)
        if mapped_unit is None or mapped_unit != dimension:
            raise ValueError("unit")


def _temporal_sign(
    role: str, dimension: str, temporal: object, sign: object
) -> tuple[str, str | None]:
    if sign == "stock":
        if temporal is None:
            temporal = "stock"
        elif temporal != "stock":
            raise ValueError("expected_sign")
        sign = None
    if temporal is None:
        temporal = "rate" if role != "measure" or dimension == "ratio" else "flow"
    if not isinstance(temporal, str) or temporal not in TEMPORAL:
        raise ValueError("temporal_nature")
    if sign is not None and (not isinstance(sign, str) or sign not in SIGNS):
        raise ValueError("expected_sign")
    if temporal == "stock" and sign is not None:
        raise ValueError("expected_sign")
    return temporal, sign


def _pricing_axes(
    body: Mapping[str, object],
) -> tuple[object, object, object, object]:
    pricing = body.get("pricing_basis")
    billing = body.get("billing_period")
    across = body.get("object_aggregation")
    weight = body.get("weight")
    if pricing is not None and (
        not isinstance(pricing, str) or pricing not in PRICING_BASES
    ):
        raise ValueError("pricing_basis")
    if pricing == "capacity" and (
        not isinstance(billing, str) or billing not in BILLING_PERIODS
    ):
        raise ValueError("billing_period")
    if billing is not None and pricing != "capacity":
        raise ValueError("billing_period")
    if across is not None and (
        not isinstance(across, str) or across not in OBJECT_AGGREGATIONS
    ):
        raise ValueError("object_aggregation")
    if across == "weighted_average":
        if not isinstance(weight, str) or not _NAME.fullmatch(weight):
            raise ValueError("weight")
    elif weight is not None:
        raise ValueError("weight")
    return pricing, billing, across, weight
