"""Сверка остатка долга с привлечением и погашением.

Проверяемая формула одного инструмента, периода и сценария:
начало + привлечение − погашение = конец. Валюта и масштаб строк совпадают,
числа не переводятся. Капитализированные проценты, переоценка и другое
подтверждённое движение в формулу не входят: сверка пропускается и показывает,
что формула их не покрывает. Перенос конца периода t на начало t+1 считается
здесь только числом. Голую ссылку на прошлый конец по-прежнему ведёт
rollforward_break.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, localcontext

from finance_analysis.domain.audit import AuditInput, Location
from finance_analysis.domain.binding_resolution import declared_concept
from finance_analysis.domain.book import parse_decimal_text
from finance_analysis.domain.cash_formula import condition_only_refs, signed_refs
from finance_analysis.domain.components import debt_instrument, scenario_of
from finance_analysis.domain.glossary import normalize_label
from finance_analysis.domain.gross_margin_pair import _eligible
from finance_analysis.domain.measure import metadata_factor
from finance_analysis.domain.metrics import HUMAN_SOURCES, _binding_evidence

TOLERANCE = Decimal("0.005")
_OPENING = "opening_balance"
_DRAW = "financing_inflows"
_REPAYMENT = "principal"
_CLOSING = "closing_balance"
_ROLE = {_OPENING: "opening", _DRAW: "draw", _REPAYMENT: "repayment", _CLOSING: "closing"}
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


def check_debt_rollforward(data: AuditInput) -> list[DebtCheck]:
    lines = _lines(data)
    checks: list[DebtCheck] = []
    for group in _groups(lines):
        checks.extend(_group_checks(data, lines, group))
    return checks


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
            row = data.rows_by_key.get(binding.get("row_key"))
            if row is None or row.get("check_row"):
                continue
            facts: dict[str, dict[str, list[dict]]] = {}
            for fact in data.facts_by_row.get(row["row_key"], ()):
                if fact.get("axis_kind") == "params" or not fact.get("axis_id") or not fact.get("period_id"):
                    continue
                facts.setdefault(fact["axis_id"], {}).setdefault(fact["period_id"], []).append(fact)
            lines.append(_Line(role, row, binding, facts))
    return lines


def _schedule_component(data: AuditInput, binding: dict, concept: str) -> bool:
    """Часть графика остаётся в сверке, когда общий отбор снимает role=component.

    Глоссарий валовой маржи component не берёт. Здесь это строка инструмента,
    а не чужой итог. Привязка графика помечена schedule_role.
    """

    if concept not in _ROLE:
        return False
    if declared_concept(binding) != concept or binding.get("status") not in _BOUND or binding.get("stale"):
        return False
    if concept in data.absent and binding.get("source") not in HUMAN_SOURCES:
        return False
    evidence = _binding_evidence(binding)
    if evidence.get("schedule_role") == _ROLE[concept]:
        return True
    row = data.rows_by_key.get(binding.get("row_key")) or {}
    return evidence.get("role") == "component" and debt_instrument(str(row.get("parent_label") or ""))


def _instrument(row: dict) -> str:
    return normalize_label(str(row.get("parent_label") or ""))


def _scenario(line: _Line) -> str:
    named = _binding_evidence(line.binding).get("scenario")
    if named not in (None, ""):
        return str(named)
    return scenario_of(line.row)


def _groups(lines: list[_Line]) -> list[list[_Line]]:
    grouped: dict[tuple[str, str], list[_Line]] = {}
    for line in lines:
        grouped.setdefault((_instrument(line.row), _scenario(line)), []).append(line)
    found = []
    for bundle in grouped.values():
        roles = {line.role for line in bundle}
        parent = str(bundle[0].row.get("parent_label") or "")
        balances = roles & {"opening", "closing"}
        if not balances:
            continue
        if debt_instrument(parent) or {"opening", "closing", "repayment"} <= roles:
            found.append(bundle)
    return found


def _raw(fact: dict) -> Decimal | None:
    if fact.get("value_status") not in _VALUED:
        return None
    value = fact.get("value_raw")
    raw = parse_decimal_text(value if value is not None else fact.get("value_dec"))
    return raw if raw is not None and raw.is_finite() else None


def _currency(row: dict) -> str | None:
    currency = row.get("currency")
    return str(currency).strip().upper() if currency else None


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
    check.locations.append(Location(fact.get("cell_id"), row_key, fact.get("axis_id"), fact.get("period_id")))


def _valued(line: _Line, axis: str, period: str) -> list[dict]:
    return [fact for fact in line.facts.get(axis, {}).get(period, ()) if _raw(fact) is not None]


def _has_value(lines: list[_Line], axis: str, period: str) -> bool:
    return any(_valued(line, axis, period) for line in lines)


def _ordered(data: AuditInput, axis: str) -> list[str]:
    rows = [
        (index, period)
        for index, period in enumerate(data.periods)
        if period.get("axis_id") == axis and period.get("axis_kind") != "params"
    ]

    def sort_key(pair: tuple[int, dict]) -> tuple[int, int]:
        index, period = pair
        raw = period.get("period_index")
        return (index if raw is None else int(raw), index)

    found: list[str] = []
    for _index, period in sorted(rows, key=sort_key):
        name = str(period.get("period_id") or "")
        if name and name not in found:
            found.append(name)
    return found


def _axes(group: list[_Line]) -> list[str]:
    return sorted({axis for line in group for axis in line.facts})


def _group_checks(data: AuditInput, lines: list[_Line], group: list[_Line]) -> list[DebtCheck]:
    by_role = {role: [line for line in group if line.role == role] for role in (*_NEEDED, *_EXTRAS)}
    checks = []
    instrument = _instrument(group[0].row)
    scenario = _scenario(group[0])
    for axis in _axes(group):
        periods = _ordered(data, axis)
        for period in periods:
            if _has_value(by_role["closing"], axis, period) or all(
                _has_value(by_role[role], axis, period) for role in ("opening", "draw", "repayment")
            ):
                checks.append(_within(data, lines, group, by_role, axis, period, instrument, scenario))
        for index, period in enumerate(periods[1:], start=1):
            prior = periods[index - 1]
            if _has_value(by_role["closing"], axis, prior) and _has_value(by_role["opening"], axis, period):
                checks.append(_carry(by_role, axis, prior, period))
    return checks


def _within(
    data: AuditInput, lines: list[_Line], group: list[_Line], by_role: dict, axis: str, period: str,
    instrument: str, scenario: str,
) -> DebtCheck:
    anchor = by_role["closing"][0] if by_role["closing"] else by_role["opening"][0]
    check = DebtCheck("within_period", anchor.key, axis, period)
    chosen: dict[str, tuple[_Line, dict]] = {}
    for role in _NEEDED:
        peers = by_role[role]
        if len(peers) > 1:
            check.issues.append({"role": role, "reason": "ambiguous_row"})
            continue
        if len(peers) == 1:
            valued = _valued(peers[0], axis, period)
            if len(valued) > 1:
                check.issues.append({"role": role, "reason": "ambiguous_value"})
                _locate(check, valued[0], peers[0].key)
                continue
            if len(valued) == 1:
                chosen[role] = (peers[0], valued[0])
                _locate(check, valued[0], peers[0].key)
                continue
        foreign = _foreign(lines, role, axis, period, instrument, scenario)
        if foreign is not None:
            kind, line, fact = foreign
            check.issues.append({
                "role": role,
                "reason": "scenario_mismatch" if kind == "scenario" else "instrument_mismatch",
            })
            _locate(check, fact, line.key)
        else:
            check.issues.append({"role": role, "reason": "missing_row" if not peers else "missing_value"})
    if check.issues:
        return check
    closing = chosen["closing"]
    check.currency = _currency(closing[0].row)
    check.factor = metadata_factor(closing[0].row)
    for role, (line, fact) in chosen.items():
        reason = _measure(line.row, check.currency, check.factor)
        if reason:
            check.issues.append({"role": role, "reason": reason})
            continue
        raw = _raw(fact)
        factor = metadata_factor(line.row)
        if raw is None or factor is None:
            check.issues.append({"role": role, "reason": "missing_value"})
            continue
        check.inputs.append(DebtInput(role, declared_concept(line.binding), fact, raw, factor, raw))
    if check.issues:
        check.inputs.clear()
        return check
    components = _components(data, group, chosen, axis, period)
    if components:
        check.formula = _FORMULA
        check.formula_covers = False
        check.components = tuple(components)
        for line in group:
            if line.role not in components:
                continue
            for fact in _valued(line, axis, period):
                _locate(check, fact, line.key)
        for name in components:
            fact = data.facts_by_cell.get(name)
            if fact is not None:
                _locate(check, fact, str(fact.get("row_key") or ""))
            check.issues.append({"role": name, "reason": "movement_not_covered"})
        return check
    sign, reason = _repayment_sign(data, chosen)
    if reason:
        check.issues.append({"role": "repayment", "reason": reason})
        return check
    by_input = {item.role: item for item in check.inputs}
    with localcontext() as ctx:
        ctx.prec = 38
        ctx.rounding = "ROUND_HALF_EVEN"
        check.expected = by_input["opening"].value + by_input["draw"].value + by_input["repayment"].value * sign
        check.published = by_input["closing"].value
        check.delta = check.expected - check.published
    check.repayment_sign = "subtract" if sign < 0 else "add"
    check.formula = _FORMULA if sign < 0 else "opening + draw + repayment"
    check.formula_covers = True
    return check


def _foreign(lines, role, axis, period, instrument, scenario):
    scenario_hit = None
    instrument_hit = None
    for line in lines:
        if line.role != role:
            continue
        valued = _valued(line, axis, period)
        if len(valued) != 1:
            continue
        same_instrument = _instrument(line.row) == instrument
        same_scenario = _scenario(line) == scenario
        if same_instrument and same_scenario:
            continue
        if same_instrument and scenario_hit is None:
            scenario_hit = ("scenario", line, valued[0])
        elif same_scenario and instrument_hit is None:
            instrument_hit = ("instrument", line, valued[0])
    return scenario_hit or instrument_hit


def _components(data, group, chosen, axis, period) -> list[str]:
    found = []
    for line in group:
        if line.role in _EXTRAS and _valued(line, axis, period):
            found.append(line.role)
    closing = chosen["closing"][1]
    link = data.link_cells.get(closing["cell_id"]) if data.graph_links_available else None
    if link is None or link.truncated or not link.formula:
        return sorted(set(found))
    known = {chosen[role][1]["cell_id"] for role in _NEEDED}
    extras = set(link.refs) - condition_only_refs(link.formula, closing["cell_id"], set(link.refs)) - known
    for ref in extras:
        found.append(_concept_at(data, ref) or ref)
    return sorted(set(found))


def _concept_at(data: AuditInput, cell: str) -> str | None:
    fact = data.facts_by_cell.get(cell)
    if fact is None:
        return None
    for binding in data.bindings:
        if binding.get("row_key") != fact.get("row_key") or binding.get("stale"):
            continue
        if binding.get("status") not in _BOUND:
            continue
        concept = declared_concept(binding)
        if concept:
            return concept
    return None


def _no_formula(data: AuditInput, line: _Line, fact: dict) -> bool:
    link = data.link_cells.get(fact["cell_id"]) if data.graph_links_available else None
    if link is not None:
        return bool(
            not link.truncated and link.formula and str(link.formula).strip()
            and link.row_key in (None, line.key) and link.period_id in (None, fact["period_id"])
        )
    row = line.row
    return (
        row.get("has_formula") is False and not row.get("formula")
        and all(item.get("axis_id") == fact["axis_id"] for item in data.facts_by_row.get(line.key, ()))
        and not row.get("formula_exceptions") and not row.get("formula_exceptions_truncated")
        and row.get("formula_exceptions_json") in (None, "", "[]")
    )


def _repayment_sign(data: AuditInput, chosen: dict[str, tuple[_Line, dict]]) -> tuple[int | None, str | None]:
    closing_line, closing_fact = chosen["closing"]
    if not _no_formula(data, closing_line, closing_fact):
        return None, "formula_evidence_unavailable"
    amount = _raw(chosen["repayment"][1])
    if amount is None:
        return None, "missing_value"
    data_sign = -1 if amount > 0 else 1
    link = data.link_cells.get(closing_fact["cell_id"]) if data.graph_links_available else None
    if link is None:
        return (-1 if amount == 0 else data_sign), None
    cells = {role: chosen[role][1]["cell_id"] for role in _NEEDED if role != "closing"}
    selected = set(cells.values())
    if not selected.issubset(set(link.refs)):
        return None, "formula_operands_unconfirmed"
    signed = signed_refs(link.formula, closing_fact["cell_id"], selected, complete=True)
    if signed is None or {cell for cell, _sign in signed} != selected or len(signed) != len(selected):
        return None, "formula_operands_unconfirmed"
    signs = dict(signed)
    if signs[cells["opening"]] != 1 or signs[cells["draw"]] != 1:
        return None, "formula_operand_mismatch"
    formula_sign = signs[cells["repayment"]]
    if amount == 0 or formula_sign == data_sign:
        return formula_sign if amount == 0 else data_sign, None
    return None, "sign_evidence_conflict"


def _carry(by_role: dict, axis: str, prior: str, period: str) -> DebtCheck:
    closing_lines = by_role["closing"]
    opening_lines = by_role["opening"]
    anchor = opening_lines[0] if opening_lines else closing_lines[0]
    check = DebtCheck("carry_forward", anchor.key, axis, period)
    if len(closing_lines) != 1 or len(opening_lines) != 1:
        check.issues.append({"role": "opening", "reason": "ambiguous_row"})
        return check
    closed = _valued(closing_lines[0], axis, prior)
    opened = _valued(opening_lines[0], axis, period)
    if len(closed) != 1 or len(opened) != 1:
        for fact, line in ((fact, closing_lines[0]) for fact in closed[:1]):
            _locate(check, fact, line.key)
        for fact, line in ((fact, opening_lines[0]) for fact in opened[:1]):
            _locate(check, fact, line.key)
        reason = "ambiguous_value" if len(closed) > 1 or len(opened) > 1 else "missing_value"
        check.issues.append({"role": "opening" if len(opened) != 1 else "closing", "reason": reason})
        return check
    closing = closing_lines[0], closed[0]
    opening = opening_lines[0], opened[0]
    check.opening_cell = opening[1].get("cell_id")
    _locate(check, closing[1], closing[0].key)
    _locate(check, opening[1], opening[0].key)
    currency = _currency(closing[0].row)
    factor = metadata_factor(closing[0].row)
    for role, (line, fact) in (("closing", closing), ("opening", opening)):
        reason = _measure(line.row, currency, factor)
        raw = _raw(fact)
        scale = metadata_factor(line.row)
        if reason or raw is None or scale is None:
            check.issues.append({"role": role, "reason": reason or "missing_value"})
            continue
        check.inputs.append(DebtInput(role, declared_concept(line.binding), fact, raw, scale, raw))
    if check.issues:
        check.inputs.clear()
        return check
    by_input = {item.role: item for item in check.inputs}
    with localcontext() as ctx:
        ctx.prec = 38
        ctx.rounding = "ROUND_HALF_EVEN"
        check.expected = by_input["closing"].value
        check.published = by_input["opening"].value
        check.delta = check.expected - check.published
    check.currency = currency
    check.factor = factor
    return check
