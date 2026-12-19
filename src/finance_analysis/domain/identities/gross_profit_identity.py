"""Сверка опубликованной валовой прибыли с выручкой и себестоимостью.

Упрощённая формула применяется к одному периоду, окну, сценарию и периметру.
Отбор строк — тот же, что у пары валовой маржи: пригодность привязки, периметр
и сценарий. Допуск 0,005 задан в масштабе опубликованной прибыли, как у сверки
чистого денежного потока с итогами разделов.

Знак себестоимости следует из роли расхода. Положительная сумма вычитается,
отрицательная прибавляется к выручке. Если формула прибыли явно задаёт другой
коэффициент для ненулевого расхода, результат не публикуется. Для нуля
можно принять оба знака: это не меняет расчёт. Для формульной строки
неполный граф не заменяется структурной сверкой: состав формулы неизвестен.
Формульный итог сверяется только по доказанным двум слагаемым. Структурная
сверка оставлена для строки с подтверждённым отсутствием формулы.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, localcontext

from finance_analysis.domain.book import parse_decimal_text
from finance_analysis.domain.calculation import (
    condition_only_refs,
    metadata_factor,
    signed_refs,
)
from finance_analysis.domain.calculation import eligible as _eligible
from finance_analysis.domain.calculation import perimeter as _perimeter
from finance_analysis.domain.calculation import period_key as _period_key
from finance_analysis.domain.calculation import scenario as _scenario
from finance_analysis.domain.findings import AuditInput, Location
from finance_analysis.domain.mapping import declared_concept
from finance_analysis.domain.periods import basis_of, marker_class

TOLERANCE = Decimal("0.005")
_ROLES = ("revenue", "cogs", "gross_profit")
_PROFIT = "gross_profit"
_COGS = "cogs"
_BOUND = frozenset({"bound", "bound_with_warning"})
_VALUED = frozenset({"cached", "zero_explicit"})
_EMPTY = frozenset({None, "empty", "not_applicable"})
_SIMPLE = frozenset(_ROLES)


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
class ProfitInput:
    role: str
    concept: str
    fact: dict
    raw: Decimal
    factor: Decimal
    value: Decimal


@dataclass
class ProfitCheck:
    row_key: str
    axis_id: str
    period_id: str
    locations: list[Location] = field(default_factory=list)
    issues: list[dict] = field(default_factory=list)
    inputs: list[ProfitInput] = field(default_factory=list)
    currency: str | None = None
    factor: Decimal | None = None
    expected: Decimal | None = None
    published: Decimal | None = None
    delta: Decimal | None = None
    cogs_sign: str | None = None
    composition: str | None = None
    applicability: str | None = None


def check_gross_profit(data: AuditInput) -> list[ProfitCheck]:
    lines = _lines(data)
    checks: list[ProfitCheck] = []
    for profit in lines:
        if profit.role != _PROFIT:
            continue
        for axis in sorted(profit.facts):
            periods = sorted(
                period
                for period, facts in profit.facts[axis].items()
                if any(fact.get("value_status") not in _EMPTY for fact in facts)
            )
            checks.extend(
                _check_period(data, lines, profit, axis, period) for period in periods
            )
    return checks


def _lines(data: AuditInput) -> list[_Line]:
    lines = []
    for role in _ROLES:
        for binding in _eligible(data.bindings, role, data.absent):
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


def _same_report(left: _Line, right: _Line) -> bool:
    return _perimeter(left.row) == _perimeter(right.row)


def _basis(line: _Line) -> str:
    return basis_of(line.binding)[0]


def _calendar_window(
    data: AuditInput, axis: str | None, period: str | None
) -> tuple | None:
    for item in data.periods:
        if item.get("axis_id") == axis and item.get("period_id") == period:
            key = _period_key(item)
            # Ключ без календарных границ идентифицирует только физический период.
            if key == (axis, period):
                return None
            raw_marker = (item.get("period_marker") or "").strip() or None
            category = item.get("marker_class") or marker_class(raw_marker)
            if category == "other":
                # «other» — отсутствие классификации, а не доказательство совпадения.
                return (*key[:3], ("other", raw_marker)) if raw_marker else None
            return (*key[:3], category)
    return None


def _raw_value(fact: dict) -> Decimal | None:
    if fact.get("value_status") not in _VALUED:
        return None
    value = fact.get("value_raw")
    raw = parse_decimal_text(value if value is not None else fact.get("value_dec"))
    return raw if raw is not None and raw.is_finite() else None


def _locate(check: ProfitCheck, fact: dict, row_key: str) -> None:
    check.locations.append(
        Location(
            fact.get("cell_id"), row_key, fact.get("axis_id"), fact.get("period_id")
        )
    )


def _cite(line: _Line, axis: str, period: str) -> dict | None:
    facts = line.facts.get(axis, {}).get(period) or []
    if facts:
        return facts[0]
    for periods in line.facts.values():
        if periods.get(period):
            return periods[period][0]
    return None


def _formula_available(data: AuditInput, profit: _Line, fact: dict) -> bool:
    """Отсутствие связи само по себе не доказывает отсутствие формулы."""

    link = data.link_cells.get(fact["cell_id"]) if data.graph_links_available else None
    if link is not None:
        return bool(
            not link.truncated
            and link.formula
            and link.formula.strip()
            and link.row_key in (None, profit.key)
            and link.period_id in (None, fact["period_id"])
        )
    # has_formula отражает шаблон первой серии, а не всех осей и не произвольную
    # ячейку. Нужна односерийная строка с явным признаком и без исключений.
    row = profit.row
    return (
        row.get("has_formula") is False
        and not row.get("formula")
        and all(
            item.get("axis_id") == fact["axis_id"]
            for item in data.facts_by_row[profit.key]
        )
        and not row.get("formula_exceptions")
        and not row.get("formula_exceptions_truncated")
        and row.get("formula_exceptions_json") in (None, "", "[]")
    )


def _linked_fact(
    data: AuditInput, profit_fact: dict, line: _Line, value_refs: set[str]
) -> dict | None:
    if not value_refs:
        return None
    target = profit_fact["axis_id"], profit_fact["period_id"]
    window = _calendar_window(data, *target)
    hits = [
        fact
        for axis, periods in line.facts.items()
        for period_id, facts in periods.items()
        if (axis, period_id) == target
        or (window is not None and _calendar_window(data, axis, period_id) == window)
        for fact in facts
        if fact.get("cell_id") in value_refs and _raw_value(fact) is not None
    ]
    if len(hits) != 1:
        return None
    return hits[0]


def _select(
    data: AuditInput,
    profit: _Line,
    profit_fact: dict,
    role: str,
    axis: str,
    period: str,
    lines: list[_Line],
    value_refs: set[str],
) -> tuple[tuple[_Line, dict] | None, str | None, dict | None]:
    peers = [line for line in lines if line.role == role]
    explicit = {ref for ref in value_refs if _concept_at(data, ref) == role}
    aligned = [
        line
        for line in peers
        if _same_report(profit, line)
        and _scenario(line.binding) == _scenario(profit.binding)
        and _basis(line) == _basis(profit)
    ]
    chosen: list[tuple[_Line, dict]] = []
    ambiguous_value = False
    for line in aligned:
        valued = [
            fact
            for fact in line.facts.get(axis, {}).get(period, ())
            if (not explicit or fact.get("cell_id") in explicit)
            and _raw_value(fact) is not None
        ]
        if len(valued) > 1:
            ambiguous_value = True
        elif len(valued) == 1:
            chosen.append((line, valued[0]))
    for line in peers:
        if (
            _same_report(profit, line)
            or _scenario(line.binding) != _scenario(profit.binding)
            or _basis(line) != _basis(profit)
        ):
            continue
        linked = _linked_fact(data, profit_fact, line, value_refs)
        if linked is not None and (not explicit or linked.get("cell_id") in explicit):
            chosen.append((line, linked))
    # Нельзя заменить явно указанный источник другой строкой отчёта.
    unmatched = explicit - {fact["cell_id"] for _line, fact in chosen}
    if unmatched:
        return None, "formula_operand_mismatch", data.facts_by_cell[min(unmatched)]
    unique = dict.fromkeys(line.key for line, _fact in chosen)
    if len(chosen) == 1 and not ambiguous_value:
        return chosen[0], None, None
    if len(unique) > 1 or ambiguous_value:
        return None, "ambiguous_row" if len(unique) > 1 else "ambiguous_value", None
    return None, *_diagnose(profit, role, axis, period, peers)


def _diagnose(
    profit: _Line,
    role: str,
    axis: str,
    period: str,
    peers: list[_Line],
) -> tuple[str, dict | None]:
    if not peers:
        return "missing_row", None
    same = [line for line in peers if _same_report(profit, line)]
    if same and not any(
        _scenario(line.binding) == _scenario(profit.binding) for line in same
    ):
        return "scenario_mismatch", _cite(same[0], axis, period)
    matched = [
        line for line in same if _scenario(line.binding) == _scenario(profit.binding)
    ]
    if matched and not any(_basis(line) == _basis(profit) for line in matched):
        return "period_basis_mismatch", _cite(matched[0], axis, period)
    elsewhere = [
        line
        for line in peers
        if not _same_report(profit, line)
        and _scenario(line.binding) == _scenario(profit.binding)
        and _basis(line) == _basis(profit)
    ]
    if elsewhere:
        return "report_scope_mismatch", _cite(elsewhere[0], axis, period)
    if matched:
        facts = matched[0].facts.get(axis, {}).get(period, ())
        other_axis = any(
            item != axis and line.facts.get(item)
            for line in matched
            for item in line.facts
        )
        if not facts and other_axis:
            return "axis_mismatch", _cite(matched[0], axis, period)
        return "missing_value", facts[0] if facts else None
    return "missing_row", None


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


def _value_refs(data: AuditInput, profit_cell: str) -> set[str]:
    link = data.link_cells.get(profit_cell) if data.graph_links_available else None
    if link is None or link.truncated:
        return set()
    targets = set(link.refs)
    return targets - condition_only_refs(link.formula, profit_cell, targets)


def _extra_components(
    data: AuditInput, value_refs: set[str], used: set[str]
) -> list[str]:
    found = {name for name in data.composed_of.get(_PROFIT, ()) if name not in _SIMPLE}
    # Ссылки в вычисляемой части важны независимо от окна источника.
    for ref in value_refs - used:
        concept = _concept_at(data, ref)
        if concept and concept not in _SIMPLE:
            found.add(concept)
    return sorted(found)


def _formula_operands(
    data: AuditInput,
    profit_cell: str,
    revenue_cell: str,
    cogs_cell: str,
) -> tuple[int | None, str, str | None]:
    link = data.link_cells.get(profit_cell) if data.graph_links_available else None
    if link is None:
        return None, "report_structure", None
    selected = {revenue_cell, cogs_cell}
    if len(selected) != 2 or not selected.issubset(link.refs):
        return None, "report_structure", "formula_operands_unconfirmed"
    # Проверяем числовую часть исходной формулы, а не только известные ссылки
    # графа: пропущенная ссылка или константа тоже могут менять её состав.
    signed = signed_refs(link.formula, profit_cell, selected, complete=True)
    if signed is None or {cell for cell, _ in signed} != selected:
        return None, "report_structure", "formula_operands_unconfirmed"
    if len(signed) != len(selected):
        return None, "report_structure", "repeated_formula_operand"
    signs = dict(signed)
    if signs[revenue_cell] != 1:
        return None, "report_structure", "formula_operand_mismatch"
    return signs[cogs_cell], "formula", None


def _currency(row: dict) -> str | None:
    currency = row.get("currency")
    return str(currency).strip().upper() if currency else None


def _measure_issue(data: AuditInput, row: dict, target: str | None) -> str | None:
    currency = _currency(row)
    unit = row.get("unit")
    if row.get("unit_per") or (
        unit != "money"
        and ((data.unit_currency.get(unit) if isinstance(unit, str) else None) or unit)
        != currency
    ):
        return "unit_mismatch"
    if not currency:
        return "currency_unknown"
    if target and currency != target:
        return "currency_mismatch"
    return None


def _sign_conflict(data: AuditInput, line: _Line) -> bool:
    return any(
        item.get("row_key") == line.key and item.get("sign") == "inflow"
        for item in data.semantics
    )


def _check_period(
    data: AuditInput, lines: list[_Line], profit: _Line, axis: str, period: str
) -> ProfitCheck:
    check = ProfitCheck(profit.key, axis, period)
    facts = profit.facts[axis][period]
    profit_fact = _unique_profit_fact(check, facts, profit.key)
    if profit_fact is None:
        return check
    if not _formula_available(data, profit, profit_fact):
        check.issues.append({"role": _PROFIT, "reason": "formula_evidence_unavailable"})
        return check
    value_refs = _value_refs(data, profit_fact["cell_id"])
    selected = _select_profit_roles(
        data, profit, profit_fact, axis, period, lines, value_refs, check
    )
    if check.issues:
        return check
    revenue, cogs = selected["revenue"], selected[_COGS]
    used = {profit_fact["cell_id"], revenue[1]["cell_id"], cogs[1]["cell_id"]}
    extras = _extra_components(data, value_refs, used)
    if extras:
        check.applicability = "simplified_formula_does_not_apply"
        check.issues.append(
            {
                "role": _PROFIT,
                "reason": "simplified_formula_boundary",
                "components": extras,
            }
        )
        return check
    formula_sign, composition, reason = _formula_operands(
        data,
        profit_fact["cell_id"],
        revenue[1]["cell_id"],
        cogs[1]["cell_id"],
    )
    if reason:
        check.issues.append({"role": _PROFIT, "reason": reason})
        return check
    if _sign_conflict(data, cogs[0]):
        check.issues.append({"role": _COGS, "reason": "sign_evidence_conflict"})
        return check
    return _complete_profit_check(
        data, check, profit, profit_fact, revenue, cogs, formula_sign, composition
    )


def _unique_profit_fact(
    check: ProfitCheck, facts: list[dict], profit_key: str
) -> dict | None:
    valued = [fact for fact in facts if _raw_value(fact) is not None]
    if len(valued) != 1:
        check.issues.append(
            {
                "role": _PROFIT,
                "reason": "ambiguous_value" if len(facts) > 1 else "missing_value",
            }
        )
        for fact in facts:
            _locate(check, fact, profit_key)
        return None
    profit_fact = valued[0]
    _locate(check, profit_fact, profit_key)
    return profit_fact


def _select_profit_roles(
    data: AuditInput,
    profit: _Line,
    profit_fact: dict,
    axis: str,
    period: str,
    lines: list[_Line],
    value_refs,
    check: ProfitCheck,
) -> dict[str, tuple[_Line, dict]]:
    selected: dict[str, tuple[_Line, dict]] = {}
    for role in ("revenue", _COGS):
        matched, reason, peer = _select(
            data, profit, profit_fact, role, axis, period, lines, value_refs
        )
        if reason:
            check.issues.append({"role": role, "reason": reason})
            if peer is not None:
                _locate(check, peer, peer["row_key"])
        if matched is not None:
            selected[role] = matched
            _locate(check, matched[1], matched[0].key)
    return selected


def _complete_profit_check(
    data: AuditInput,
    check: ProfitCheck,
    profit: _Line,
    profit_fact: dict,
    revenue: tuple[_Line, dict],
    cogs: tuple[_Line, dict],
    formula_sign,
    composition,
) -> ProfitCheck:
    check.currency = _currency(profit.row)
    check.factor = metadata_factor(profit.row)
    pairs = (("revenue", *revenue), (_COGS, *cogs), (_PROFIT, profit, profit_fact))
    with localcontext(prec=50):
        _collect_profit_inputs(data, check, pairs)
        if check.issues:
            check.inputs.clear()
            return check
        return _publish_profit_identity(check, formula_sign, composition)


def _collect_profit_inputs(data: AuditInput, check: ProfitCheck, pairs) -> None:
    for role, line, fact in pairs:
        reason = _measure_issue(data, line.row, check.currency)
        factor = metadata_factor(line.row)
        raw = _raw_value(fact)
        if reason:
            check.issues.append({"role": role, "reason": reason})
        elif factor is None or not factor.is_finite() or factor <= 0:
            check.issues.append({"role": role, "reason": "scale_unknown"})
        elif (
            raw is None
            or check.factor is None
            or not check.factor.is_finite()
            or check.factor <= 0
        ):
            check.issues.append({"role": role, "reason": "missing_value"})
        else:
            check.inputs.append(
                ProfitInput(
                    role,
                    declared_concept(line.binding),
                    fact,
                    raw,
                    factor,
                    raw * factor / check.factor,
                )
            )


def _publish_profit_identity(
    check: ProfitCheck, formula_sign, composition
) -> ProfitCheck:
    by_role = {item.role: item for item in check.inputs}
    cost = by_role[_COGS].value
    role_sign = 1 if cost < 0 else -1
    if cost == 0 and formula_sign is not None:
        role_sign = formula_sign
    if formula_sign is not None and formula_sign != role_sign:
        check.inputs.clear()
        check.issues.append({"role": _COGS, "reason": "sign_evidence_conflict"})
        return check
    check.expected = by_role["revenue"].value + cost * role_sign
    check.published = by_role[_PROFIT].value
    check.delta = check.expected - check.published
    check.cogs_sign = "add" if role_sign > 0 else "subtract"
    check.composition = composition
    check.applicability = "revenue_and_cogs_only"
    return check
