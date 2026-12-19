"""Разложение опубликованного CFO по доказанным слагаемым формулы книги."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, localcontext

from finance_analysis.domain.book import parse_decimal_text
from finance_analysis.domain.calculation import metadata_factor, signed_refs
from finance_analysis.domain.findings import AuditInput, Location
from finance_analysis.domain.mapping import binding_evidence as _binding_evidence
from finance_analysis.domain.mapping import declared_concept, scenario_of
from finance_analysis.domain.mapping.rows.components import path as _path
from finance_analysis.domain.periods import basis_of, normalize_label

TOLERANCE = Decimal("0.005")
_CFO = "operating_cash_flow"
_ROLES = ("net_income", "depreciation", "nwc_change")
_BOUND = {"bound", "bound_with_warning"}
# Точная метка локальной строки, не новая глобальная привязка амортизации.
_DEPRECIATION_LABELS = {
    normalize_label(label)
    for label in ("амортизация", "амортизация за кв.", "depreciation")
}


@dataclass(frozen=True)
class BridgeInput:
    role: str
    fact: dict
    raw: Decimal
    signed: Decimal
    coefficient: int
    role_source: str


@dataclass
class Bridge:
    row_key: str
    axis_id: str
    period_id: str
    locations: list[Location]
    issues: dict[str, str] = field(default_factory=dict)
    inputs: list[BridgeInput] = field(default_factory=list)
    currency: str | None = None
    scale: Decimal | None = None
    expected: Decimal | None = None
    residual: Decimal | None = None


def _point(fact: dict) -> tuple[str, str]:
    return str(fact.get("axis_id") or ""), str(fact.get("period_id") or "")


def _location(fact: dict) -> Location:
    return Location(fact["cell_id"], fact["row_key"], *_point(fact))


def _role(binding: dict, row: dict) -> tuple[str, str]:
    if (
        row.get("check_row")
        or binding.get("stale")
        or _binding_evidence(binding).get("role") == "reference"
    ):
        return "", ""
    role = declared_concept(binding)
    status = binding.get("status")
    if status in _BOUND and role:
        return role, "binding"
    if (
        not role
        and status in (None, "unknown")
        and normalize_label(str(row.get("label") or "")) in _DEPRECIATION_LABELS
    ):
        return "depreciation", "exact_label"
    return "", ""


def _scope(row: dict, binding: dict) -> tuple:
    path = _path(row)
    if not path and "label_path_json" not in row:
        path = tuple(str(row.get("label_path_text") or "").split(" › ")[:-1])
    if not path and row.get("parent_label"):
        path = (str(row["parent_label"]),)
    return (
        row.get("sheet"),
        row.get("block_id"),
        tuple(normalize_label(part) for part in path),
        str(_binding_evidence(binding).get("scenario") or scenario_of(row)),
        basis_of(binding)[0],
    )


def _currency(row: dict) -> str | None:
    return str(row.get("currency") or "").strip().upper() or None


def _read(fact: dict) -> Decimal | None:
    if fact.get("value_status") not in ("cached", "zero_explicit"):
        return None
    value = fact.get("value_raw")
    number = parse_decimal_text(value if value is not None else fact.get("value_dec"))
    return number if number is not None and number.is_finite() else None


def _input(
    fact: dict,
    row: dict,
    role: str,
    source: str,
    sign: int,
    check: Bridge,
    data: AuditInput,
) -> None:
    currency = _currency(row)
    unit = row.get("unit")
    factor = metadata_factor(row)
    value = _read(fact)
    if row.get("unit_per") or (
        unit != "money"
        and ((data.unit_currency.get(unit) if isinstance(unit, str) else None) or unit)
        != currency
    ):
        check.issues[role] = "unit_mismatch"
    elif not currency:
        check.issues[role] = "currency_unknown"
    elif currency != check.currency:
        check.issues[role] = "currency_mismatch"
    # Excel sums raw caches, not normalized values. Mixed source scales do not prove this addition.
    elif factor is None or not factor.is_finite() or factor <= 0:
        check.issues[role] = "scale_unknown"
    elif factor != check.scale:
        check.issues[role] = "scale_mismatch"
    elif value is None:
        check.issues[role] = "missing_value"
    else:
        check.inputs.append(BridgeInput(role, fact, value, value * sign, sign, source))


def _bridge(
    data: AuditInput,
    total: dict,
    candidates: dict[str, list[dict]],
    bindings: dict[str, dict],
) -> Bridge:
    key = total["row_key"]
    check = Bridge(key, *_point(total), [_location(total)])
    row = data.rows_by_key[key]
    binding = bindings[key]
    check.currency, check.scale = _currency(row), metadata_factor(row)
    _input(total, row, _CFO, "binding", 1, check, data)
    direct = (
        data.link_cells.get(total["cell_id"]) if data.graph_links_available else None
    )
    if direct is None or not direct.formula or direct.truncated:
        check.issues["formula"] = "no_complete_total_formula"
        return check
    if direct.period_id not in (None, check.period_id) or direct.row_key not in (
        None,
        key,
    ):
        check.issues["formula"] = "total_formula_scope_mismatch"
        return check
    terms = signed_refs(
        direct.formula, total["cell_id"], set(direct.refs), complete=True
    )
    if terms is None or len(terms) != len({cell for cell, _ in terms}):
        check.issues["formula"] = "unsupported_or_repeated_operand"
        return check
    resolved = defaultdict(list)
    for cell, sign in terms:
        aligned = [
            item for item in candidates.get(cell, ()) if _point(item) == _point(total)
        ]
        if len(aligned) != 1:
            check.issues["formula"] = "missing_or_ambiguous_period_operand"
            continue
        fact = aligned[0]
        check.locations.append(_location(fact))
        other_key = fact["row_key"]
        other = data.rows_by_key.get(other_key, {})
        other_binding = bindings.get(other_key, {})
        role, source = _role(other_binding, other)
        if role not in _ROLES:
            check.issues["formula"] = "unrecognized_operand"
            continue
        resolved[role].append((fact, other, other_binding, source, sign))
    with localcontext(prec=50):
        for role in _ROLES:
            matches = resolved[role]
            if len(matches) != 1:
                check.issues[role] = (
                    "missing_operand" if not matches else "ambiguous_operand"
                )
                continue
            fact, other, other_binding, source, sign = matches[0]
            if not row.get("block_id") or _scope(row, binding) != _scope(
                other, other_binding
            ):
                check.issues[role] = "scope_or_basis_mismatch"
            elif role in data.absent and other_binding.get("source") != "confirmed":
                check.issues[role] = "declared_absent"
            else:
                _input(fact, other, role, source, sign, check, data)
        if not check.issues:
            check.expected = sum(
                (item.signed for item in check.inputs if item.role != _CFO), Decimal(0)
            )
            check.residual = check.expected - check.inputs[0].raw
    return check


def _blank_is_relevant(
    data: AuditInput,
    total: dict,
    bindings: dict[str, dict],
    candidates: dict[str, list[dict]],
) -> bool:
    """Не добавляем находки на пустой горизонт, где нет читаемых входов."""
    link = data.link_cells.get(total["cell_id"]) if data.graph_links_available else None
    for cell in link.refs if link else ():
        for fact in candidates.get(cell, ()):
            key = fact["row_key"]
            role, _source = _role(bindings.get(key, {}), data.rows_by_key.get(key, {}))
            if (
                _point(fact) == _point(total)
                and role in _ROLES
                and _read(fact) is not None
            ):
                return True
    return False


def check_bridges(data: AuditInput) -> list[Bridge]:
    by_row, bindings = _bridge_bindings(data)
    totals = _cfo_totals(data, by_row)
    if not totals:
        return []
    candidates = _bridge_candidates(data)
    results = []
    for (key, axis, period), facts in totals.items():
        if not any(
            item.get("value_status") not in (None, "empty")
            or _blank_is_relevant(data, item, bindings, candidates)
            for item in facts
        ):
            continue
        issue = _total_issue(data, key, facts, by_row, bindings, candidates)
        if issue:
            results.append(
                Bridge(
                    key,
                    axis,
                    period,
                    [_location(item) for item in facts],
                    {_CFO: issue},
                )
            )
        else:
            results.append(_bridge(data, facts[0], candidates, bindings))
    return results


def _bridge_bindings(
    data: AuditInput,
) -> tuple[dict[str, list[dict]], dict[str, dict]]:
    by_row: dict[str, list[dict]] = defaultdict(list)
    for binding in data.bindings:
        if key := binding.get("row_key"):
            by_row[key].append(binding)
    # Дубликат намеренно отличим от отсутствующей привязки: точная метка не снимает неоднозначность.
    bindings = {
        key: items[0] if len(items) == 1 else {"status": "ambiguous"}
        for key, items in by_row.items()
    }
    return by_row, bindings


def _cfo_totals(
    data: AuditInput, by_row: dict[str, list[dict]]
) -> dict[tuple[str, str, str], list[dict]]:
    totals: dict[tuple[str, str, str], list[dict]] = defaultdict(list)
    for key, items in by_row.items():
        row = data.rows_by_key.get(key)
        if not row or row.get("check_row"):
            continue
        if not any(
            declared_concept(binding) == _CFO
            and _binding_evidence(binding).get("role") != "reference"
            for binding in items
        ):
            continue
        for fact in data.facts_by_row.get(key, ()):
            axis, period = _point(fact)
            if (
                axis
                and period
                and fact.get("axis_kind") != "params"
                and fact.get("value_status") != "not_applicable"
            ):
                totals[key, axis, period].append(fact)
    return totals


def _bridge_candidates(data: AuditInput) -> dict[str, list[dict]]:
    candidates: dict[str, list[dict]] = defaultdict(list)
    for fact in data.facts:
        if fact.get("axis_kind") != "params":
            candidates[fact["cell_id"]].append(fact)
    return candidates


def _total_issue(
    data: AuditInput,
    key: str,
    facts: list[dict],
    by_row: dict[str, list[dict]],
    bindings: dict[str, dict],
    candidates: dict[str, list[dict]],
) -> str | None:
    total = facts[0]
    if len(by_row[key]) != 1:
        return "ambiguous_total_binding"
    if _CFO in data.absent:
        return "declared_absent"
    if _role(bindings[key], data.rows_by_key[key])[0] != _CFO:
        return "unavailable_total_binding"
    if (
        len(facts) != 1
        or sum(_point(item) == _point(total) for item in candidates[total["cell_id"]])
        != 1
    ):
        return "ambiguous_total"
    return None
