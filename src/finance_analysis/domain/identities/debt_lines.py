"""debt lines."""

from __future__ import annotations

import json
from dataclasses import (
    dataclass,
    field,
)
from datetime import date
from decimal import Decimal

from finance_analysis.domain.book import parse_decimal_text
from finance_analysis.domain.calculation import eligible as _eligible
from finance_analysis.domain.calculation import metadata_factor
from finance_analysis.domain.findings import (
    AuditInput,
    Location,
)
from finance_analysis.domain.mapping import (
    HUMAN_SOURCES,
    debt_instrument,
    declared_concept,
    scenario_of,
)
from finance_analysis.domain.mapping import binding_evidence as _binding_evidence
from finance_analysis.domain.periods import (
    normalize_label,
    resolve_period_dates,
    split_period_key,
)

from .debt_text import as_date as _as_date
from .debt_text import blank_unit as _blank_unit
from .debt_text import currency as _currency
from .debt_text import debt_text as _debt_text
from .debt_text import fixed_asset_text as _fixed_asset_text
from .debt_text import interest_label as _interest_label
from .debt_text import lease_text as _lease_text

TOLERANCE = Decimal("0.005")


_OPENING = "opening_balance"


_DRAW = "financing_inflows"


_REPAYMENT = "principal"


_CLOSING = "closing_balance"


_ROLE = {
    _OPENING: "opening",
    _DRAW: "draw",
    _REPAYMENT: "repayment",
    _CLOSING: "closing",
}


_EXTRAS = frozenset({"capitalized_interest", "revaluation", "fx_revaluation"})


_NEEDED = ("opening", "draw", "repayment", "closing")


_FORMULA = "opening + draw - repayment"


_BOUND = frozenset({"bound", "bound_with_warning"})


_VALUED = frozenset({"cached", "zero_explicit"})


@dataclass
class _Line:
    role: str
    row: dict
    binding: dict
    facts: dict[str, dict[str, list[dict]]]

    @property
    def key(self) -> str:
        return self.row["row_key"]


@dataclass(frozen=True)
class DebtInput:
    role: str
    concept: str
    fact: dict
    raw: Decimal
    factor: Decimal
    value: Decimal


@dataclass
class DebtCheck:
    gap: str
    row_key: str
    axis_id: str
    period_id: str
    locations: list[Location] = field(default_factory=list)
    issues: list[dict] = field(default_factory=list)
    inputs: list[DebtInput] = field(default_factory=list)
    currency: str | None = None
    factor: Decimal | None = None
    expected: Decimal | None = None
    published: Decimal | None = None
    delta: Decimal | None = None
    repayment_sign: str | None = None
    formula: str | None = None
    formula_covers: bool | None = None
    components: tuple[str, ...] = ()
    opening_cell: str | None = None


def _lines(data: AuditInput) -> list[_Line]:
    lines = []
    names = {**_ROLE, **{name: name for name in _EXTRAS}}
    for concept, role in names.items():
        for binding in data.bindings:
            if not (
                _eligible([binding], concept, data.absent)
                or _schedule_component(data, binding, concept)
            ):
                continue
            row_key = binding.get("row_key")
            row = data.rows_by_key.get(row_key) if isinstance(row_key, str) else None
            if row is None or row.get("check_row"):
                continue
            facts: dict[str, dict[str, list[dict]]] = {}
            for fact in data.facts_by_row.get(row["row_key"], ()):
                if (
                    fact.get("axis_kind") == "params"
                    or not fact.get("axis_id")
                    or not fact.get("period_id")
                ):
                    continue
                facts.setdefault(fact["axis_id"], {}).setdefault(
                    fact["period_id"], []
                ).append(fact)
            lines.append(_Line(role, row, binding, facts))
    return lines


def _schedule_component(data: AuditInput, binding: dict, concept: str) -> bool:
    """Часть графика остаётся в сверке, когда общий отбор снимает role=component.

    Глоссарий валовой маржи component не берёт. Здесь это строка инструмента,
    а не чужой итог. Привязка графика помечена schedule_role.
    """

    if concept not in _ROLE:
        return False
    if (
        declared_concept(binding) != concept
        or binding.get("status") not in _BOUND
        or binding.get("stale")
    ):
        return False
    if concept in data.absent and binding.get("source") not in HUMAN_SOURCES:
        return False
    evidence = _binding_evidence(binding)
    if evidence.get("schedule_role") == _ROLE[concept]:
        return True
    row_key = binding.get("row_key")
    row = (data.rows_by_key.get(row_key) if isinstance(row_key, str) else None) or {}
    return evidence.get("role") == "component" and debt_instrument(
        str(row.get("parent_label") or "")
    )


def _instrument(row: dict) -> str:
    return normalize_label(str(row.get("parent_label") or ""))


def _scenario(line: _Line) -> str:
    named = _binding_evidence(line.binding).get("scenario")
    if named not in (None, ""):
        return str(named)
    return scenario_of(line.row)


def _schedule_key(row: dict) -> tuple[str, str, str]:
    """Лист, календарный блок и родительская группа.

    Общий `block_id` — ось времени, а не состав графика. Родитель и путь
    блока остаются в ключе, даже когда календарный блок один.
    """

    sheet = normalize_label(str(row.get("sheet") or ""))
    block = str(row.get("block_id") or "").strip()
    return sheet, block, _parent_group(row)


def _parent_group(row: dict) -> str:
    path = row.get("label_path")
    if isinstance(path, (list, tuple)) and path:
        return " › ".join(str(part).strip() for part in path if str(part).strip())
    raw = row.get("label_path_json")
    if isinstance(raw, str) and raw.startswith("["):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, list) and parsed:
            return " › ".join(str(part).strip() for part in parsed if str(part).strip())
    text = str(row.get("label_path_text") or "")
    if " › " in text:
        head = text.rpartition(" › ")[0].strip()
        if head:
            return head
    return normalize_label(str(row.get("parent_label") or ""))


def _row_num(row: dict) -> int:
    for key in ("row_num", "row"):
        raw = row.get(key)
        if raw not in (None, ""):
            return int(raw)
    parts = str(row.get("row_key") or "").split("|")
    if len(parts) > 1 and str(parts[1]).isdigit():
        return int(parts[1])
    return 0


def _runs(bundle: list[_Line]) -> list[list[_Line]]:
    """Новый график начинается, когда закрытый прогон уже содержит движение.

    Остатки, записанные раньше привлечения и погашения, остаются одним графиком.
    Вторая строка той же роли до конца — неоднозначность, а не новый инструмент.
    """

    ordered = sorted(bundle, key=lambda line: (_row_num(line.row), line.role))
    runs: list[list[_Line]] = []
    current: list[_Line] = []
    closed = False
    moved = False
    for line in ordered:
        if current and closed and moved and line.role in {"opening", "draw"}:
            runs.append(current)
            current = []
            closed = False
            moved = False
        current.append(line)
        if line.role == "closing":
            closed = True
        if line.role in {"draw", "repayment"}:
            moved = True
    if current:
        runs.append(current)
    return runs


def _path_parts(row: dict) -> list[str]:
    """Сегменты пути по отдельности. Старший раздел не сливается с младшим."""

    group = _parent_group(row)
    if " › " in group:
        return [part.strip() for part in group.split(" › ") if part.strip()]
    return [group] if group else []


def _fixed_assets(bundle: list[_Line]) -> bool:
    return any(
        _fixed_asset_text(part) and not _debt_text(part)
        for line in bundle
        for part in _path_parts(line.row)
    )


def _debt_home(bundle: list[_Line]) -> bool:
    if any(line.role in {"draw", "repayment"} for line in bundle):
        return True
    for line in bundle:
        row = line.row
        if any(
            _debt_text(text)
            for text in (
                str(row.get("parent_label") or ""),
                str(row.get("sheet") or ""),
                _parent_group(row),
            )
        ):
            return True
    return False


def _lease_only(bundle: list[_Line]) -> bool:
    """Лизинг не входит в сверку тела. Кредит в своём разделе её оставляет.

    Название листа считается, только когда ни один сегмент пути не называет долг.
    """

    for line in bundle:
        parts = _path_parts(line.row)
        if any(_lease_text(part) and not _debt_text(part) for part in parts):
            return True
        sheet = str(line.row.get("sheet") or "")
        if (
            _lease_text(sheet)
            and not _debt_text(sheet)
            and not any(_debt_text(part) for part in parts)
        ):
            return True
    return False


def _active(bundle: list[_Line]) -> bool:
    roles = {line.role for line in bundle}
    parent = str(bundle[0].row.get("parent_label") or "")
    balance_lines = [line for line in bundle if line.role in {"opening", "closing"}]
    if not balance_lines:
        return False
    # График начисленных процентов — не сверка тела кредита.
    if all(_interest_label(line.row) for line in balance_lines):
        return False
    # Лизинг — отдельное обязательство. Основные средства и пустая единица вне долга — тоже.
    if _lease_only(bundle):
        return False
    if _fixed_assets(bundle):
        return False
    if not _debt_home(bundle) and all(_blank_unit(line.row) for line in bundle):
        return False
    return bool(debt_instrument(parent) or {"opening", "closing"} <= roles)


def _groups(lines: list[_Line]) -> list[list[_Line]]:
    grouped: dict[tuple[tuple[str, str, str], str], list[_Line]] = {}
    for line in lines:
        grouped.setdefault((_schedule_key(line.row), _scenario(line)), []).append(line)
    found: list[list[_Line]] = []
    for bundle in grouped.values():
        found.extend(run for run in _runs(bundle) if _active(run))
    return found


def _raw(fact: dict) -> Decimal | None:
    if fact.get("value_status") not in _VALUED:
        return None
    value = fact.get("value_raw")
    raw = parse_decimal_text(value if value is not None else fact.get("value_dec"))
    return raw if raw is not None and raw.is_finite() else None


def _measure(row: dict, currency: str | None, factor: Decimal | None) -> str | None:
    if row.get("unit_per") or row.get("unit") != "money":
        return "unit_mismatch"
    own = _currency(row)
    if not own:
        return "currency_unknown"
    if currency and own != currency:
        return "currency_mismatch"
    scale = metadata_factor(row)
    if scale is None or not scale.is_finite() or scale <= 0:
        return "scale_unknown"
    if factor is not None and scale != factor:
        return "scale_mismatch"
    return None


def _locate(check: DebtCheck, fact: dict, row_key: str) -> None:
    check.locations.append(
        Location(
            fact.get("cell_id"), row_key, fact.get("axis_id"), fact.get("period_id")
        )
    )


def _valued(line: _Line, axis: str, period: str) -> list[dict]:
    return [
        fact
        for fact in line.facts.get(axis, {}).get(period, ())
        if _raw(fact) is not None
    ]


def _has_value(lines: list[_Line], axis: str, period: str) -> bool:
    return any(_valued(line, axis, period) for line in lines)


def _bounds(period: dict) -> tuple[date, date] | None:
    start, end = (
        _as_date(period.get("period_start")),
        _as_date(period.get("period_end")),
    )
    if start and end:
        return start, end
    base, _marker = split_period_key(str(period.get("period_id") or ""))
    key = str(period.get("period_key_base") or base)
    year = period.get("calendar_year")
    calendar_year = (
        int(year)
        if isinstance(year, int) or (isinstance(year, str) and str(year).isdigit())
        else None
    )
    resolved_start, resolved_end, source = resolve_period_dates(
        key,
        calendar_year=calendar_year,
        start_date=None,
        end_date=None,
        previous_end=None,
    )
    if source == "none" or resolved_start is None or resolved_end is None:
        return None
    return resolved_start, resolved_end


BOUND = _BOUND


CLOSING = _CLOSING


DRAW = _DRAW


EXTRAS = _EXTRAS


FORMULA = _FORMULA


Line = _Line


NEEDED = _NEEDED


OPENING = _OPENING


REPAYMENT = _REPAYMENT


ROLE = _ROLE


VALUED = _VALUED


active = _active


bounds = _bounds


debt_home = _debt_home


fixed_assets = _fixed_assets


groups = _groups


has_value = _has_value


instrument = _instrument


lease_only = _lease_only


lines = _lines


locate = _locate


measure = _measure


parent_group = _parent_group


path_parts = _path_parts


raw = _raw


row_num = _row_num


runs = _runs


scenario = _scenario


schedule_component = _schedule_component


schedule_key = _schedule_key


valued = _valued

__all__ = [
    "BOUND",
    "CLOSING",
    "DRAW",
    "EXTRAS",
    "FORMULA",
    "NEEDED",
    "OPENING",
    "REPAYMENT",
    "ROLE",
    "TOLERANCE",
    "VALUED",
    "Line",
    "active",
    "bounds",
    "debt_home",
    "fixed_assets",
    "groups",
    "has_value",
    "instrument",
    "lease_only",
    "lines",
    "locate",
    "measure",
    "parent_group",
    "path_parts",
    "raw",
    "row_num",
    "runs",
    "scenario",
    "schedule_component",
    "schedule_key",
    "valued",
]
