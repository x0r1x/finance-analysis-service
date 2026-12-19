"""debt carry."""

from __future__ import annotations

from datetime import timedelta
from decimal import localcontext

from finance_analysis.domain.calculation import (
    condition_only_refs,
    metadata_factor,
    signed_refs,
)
from finance_analysis.domain.findings import AuditInput
from finance_analysis.domain.mapping import declared_concept

from .debt_lines import BOUND as _BOUND
from .debt_lines import EXTRAS as _EXTRAS
from .debt_lines import FORMULA as _FORMULA
from .debt_lines import NEEDED as _NEEDED
from .debt_lines import DebtCheck, DebtInput
from .debt_lines import Line as _Line
from .debt_lines import bounds as _bounds
from .debt_lines import has_value as _has_value
from .debt_lines import instrument as _instrument
from .debt_lines import locate as _locate
from .debt_lines import measure as _measure
from .debt_lines import raw as _raw
from .debt_lines import scenario as _scenario
from .debt_lines import valued as _valued
from .debt_text import currency as _currency


def _relation(prior: dict, nxt: dict) -> str:
    """next — настоящий t+1, same — тот же срок другого типа, gap — дыра в календаре."""

    grains = {str(item.get("grain")) for item in (prior, nxt) if item.get("grain")}
    left, right = _bounds(prior), _bounds(nxt)
    if left and right:
        if len(grains) > 1:
            return "gap" if right[0] > left[1] else "other"
        if right[0] == left[1] + timedelta(days=1):
            return "next"
        if (right[0], right[1]) == left:
            return "same"
        if right[0] > left[1]:
            return "gap"
        return "other"
    prior_index, next_index = prior.get("period_index"), nxt.get("period_index")
    if prior_index is None or next_index is None or len(grains) > 1:
        return "other"
    step = int(next_index) - int(prior_index)
    if step == 1:
        return "next"
    if step > 1:
        return "gap"
    return "other"


def _variant(period: dict) -> str:
    marker = period.get("marker_class")
    kind = str(marker) if marker else ""
    if kind != "other":
        return kind
    name = str(period.get("period_marker") or "").strip().casefold()
    return f"other:{name}" if name else kind


def _successor_pairs(periods: list[dict]):
    """Следующий период того же зерна.

    Колонка другого зерна и тот же срок другого варианта в ряд не встают.
    Свой вариант на следующем сроке важнее чужого. Чужой вариант даёт
    числовой перенос только с факта на план. Общий класс other не склеивает
    разные имена сценария.
    """

    grouped: dict[str, list[dict]] = {}
    for period in periods:
        grouped.setdefault(str(period.get("grain") or ""), []).append(period)
    for series in grouped.values():
        for index, prior in enumerate(series):
            nxt = _following(prior, series[index + 1 :])
            if nxt is not None:
                yield prior, nxt


def _fact_side(variant: str) -> bool:
    return variant in {"", "actual"}


def _carry_variant(prior: dict, nxt: dict) -> bool:
    left, right = _variant(prior), _variant(nxt)
    if left == right:
        return True
    return _fact_side(left) and right == "plan"


def _following(prior: dict, rest: list[dict]) -> dict | None:
    chosen: dict | None = None
    for nxt in rest:
        relation = _relation(prior, nxt)
        if relation in {"same", "other"} or not _carry_variant(prior, nxt):
            continue
        if chosen is None:
            chosen = nxt
            continue
        if _relation(chosen, nxt) != "same":
            break
        if _variant(nxt) == _variant(prior) and _variant(chosen) != _variant(prior):
            chosen = nxt
    return chosen


def _period_rows(data: AuditInput, axis: str) -> list[dict]:
    rows = [
        period
        for period in data.periods
        if period.get("axis_id") == axis and period.get("axis_kind") != "params"
    ]

    def sort_key(period: dict) -> tuple:
        bounds = _bounds(period)
        start = bounds[0].toordinal() if bounds else 10**9
        raw = period.get("period_index")
        return (
            start,
            0 if raw is None else int(raw),
            str(period.get("period_id") or ""),
        )

    found: list[dict] = []
    seen: set[str] = set()
    for period in sorted(rows, key=sort_key):
        name = str(period.get("period_id") or "")
        if name and name not in seen:
            seen.add(name)
            found.append(period)
    return found


def _axes(group: list[_Line]) -> list[str]:
    return sorted({axis for line in group for axis in line.facts})


def _group_checks(
    data: AuditInput, lines: list[_Line], group: list[_Line], busy: set[str]
) -> list[DebtCheck]:
    by_role = {
        role: [line for line in group if line.role == role]
        for role in (*_NEEDED, *_EXTRAS)
    }
    checks = []
    instrument = _instrument(group[0].row)
    scenario = _scenario(group[0])
    for axis in _axes(group):
        periods = _period_rows(data, axis)
        for period in periods:
            name = str(period.get("period_id") or "")
            if any(_has_value(by_role[role], axis, name) for role in _NEEDED):
                checks.append(
                    _within(
                        data,
                        lines,
                        group,
                        by_role,
                        axis,
                        name,
                        instrument,
                        scenario,
                        busy,
                    )
                )
        for prior, nxt in _successor_pairs(periods):
            relation = _relation(prior, nxt)
            if relation not in {"next", "gap"}:
                continue
            prior_id, next_id = (
                str(prior.get("period_id") or ""),
                str(nxt.get("period_id") or ""),
            )
            if _has_value(by_role["closing"], axis, prior_id) and _has_value(
                by_role["opening"], axis, next_id
            ):
                issue = None if relation == "next" else "period_gap"
                checks.append(_carry(by_role, axis, prior_id, next_id, issue))
    return checks


def _choose_role(
    check,
    chosen,
    peers,
    role,
    lines,
    group,
    axis,
    period,
    instrument,
    scenario,
    busy,
    own_movement,
) -> None:
    if len(peers) > 1:
        check.issues.append({"role": role, "reason": "ambiguous_row"})
        for peer in peers:
            for item in _valued(peer, axis, period):
                _locate(check, item, peer.key)
        return
    if len(peers) == 1:
        valued = _valued(peers[0], axis, period)
        if len(valued) > 1:
            check.issues.append({"role": role, "reason": "ambiguous_value"})
            _locate(check, valued[0], peers[0].key)
            return
        if len(valued) == 1:
            chosen[role] = (peers[0], valued[0])
            _locate(check, valued[0], peers[0].key)
            return
    if role == "opening" and own_movement:
        check.issues.append(
            {
                "role": role,
                "reason": "missing_row" if not peers else "missing_value",
            }
        )
        return
    foreign = _foreign(
        lines,
        role,
        axis,
        period,
        instrument,
        scenario,
        {line.key for line in group},
        busy,
    )
    if foreign is not None:
        kind, line, fact = foreign
        check.issues.append(
            {
                "role": role,
                "reason": "scenario_mismatch"
                if kind == "scenario"
                else "instrument_mismatch",
            }
        )
        _locate(check, fact, line.key)
        return
    check.issues.append(
        {
            "role": role,
            "reason": "missing_row" if not peers else "missing_value",
        }
    )


def _within(
    data: AuditInput,
    lines: list[_Line],
    group: list[_Line],
    by_role: dict,
    axis: str,
    period: str,
    instrument: str,
    scenario: str,
    busy: set[str],
) -> DebtCheck:
    anchor = by_role["closing"][0] if by_role["closing"] else by_role["opening"][0]
    check = DebtCheck("within_period", anchor.key, axis, period)
    chosen: dict[str, tuple[_Line, dict]] = {}
    # Свой состав уже назван. Чужое открытие другого подграфика сюда не входит.
    own_movement = bool(by_role["draw"] and by_role["repayment"] and by_role["closing"])
    for role in _NEEDED:
        _choose_role(
            check,
            chosen,
            by_role[role],
            role,
            lines,
            group,
            axis,
            period,
            instrument,
            scenario,
            busy,
            own_movement,
        )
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
        check.inputs.append(
            DebtInput(role, declared_concept(line.binding), fact, raw, factor, raw)
        )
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
            found_fact = data.facts_by_cell.get(name)
            if found_fact is not None:
                _locate(check, found_fact, str(found_fact.get("row_key") or ""))
            check.issues.append({"role": name, "reason": "movement_not_covered"})
        return check
    sign, reason = _repayment_sign(data, chosen)
    if reason:
        check.issues.append({"role": "repayment", "reason": reason})
        return check
    assert sign is not None
    by_input = {item.role: item for item in check.inputs}
    with localcontext() as ctx:
        ctx.prec = 38
        ctx.rounding = "ROUND_HALF_EVEN"
        check.expected = (
            by_input["opening"].value
            + by_input["draw"].value
            + by_input["repayment"].value * sign
        )
        check.published = by_input["closing"].value
        check.delta = check.expected - check.published
    check.repayment_sign = "subtract" if sign < 0 else "add"
    check.formula = _FORMULA if sign < 0 else "opening + draw + repayment"
    check.formula_covers = True
    return check


def _foreign(
    lines, role, axis, period, instrument, scenario, home: set[str], busy: set[str]
):
    scenario_hit = None
    instrument_hit = None
    for line in lines:
        if line.role != role or (line.key in busy and line.key not in home):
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
    link = (
        data.link_cells.get(closing["cell_id"]) if data.graph_links_available else None
    )
    if link is None or link.truncated or not link.formula:
        return sorted(set(found))
    known = {chosen[role][1]["cell_id"] for role in _NEEDED}
    extras = (
        set(link.refs)
        - condition_only_refs(link.formula, closing["cell_id"], set(link.refs))
        - known
    )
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
            not link.truncated
            and link.formula
            and str(link.formula).strip()
            and link.row_key in (None, line.key)
            and link.period_id in (None, fact["period_id"])
        )
    row = line.row
    return (
        row.get("has_formula") is False
        and not row.get("formula")
        and all(
            item.get("axis_id") == fact["axis_id"]
            for item in data.facts_by_row.get(line.key, ())
        )
        and not row.get("formula_exceptions")
        and not row.get("formula_exceptions_truncated")
        and row.get("formula_exceptions_json") in (None, "", "[]")
    )


def _repayment_sign(
    data: AuditInput, chosen: dict[str, tuple[_Line, dict]]
) -> tuple[int | None, str | None]:
    closing_line, closing_fact = chosen["closing"]
    if not _no_formula(data, closing_line, closing_fact):
        return None, "formula_evidence_unavailable"
    amount = _raw(chosen["repayment"][1])
    if amount is None:
        return None, "missing_value"
    data_sign = -1 if amount > 0 else 1
    link = (
        data.link_cells.get(closing_fact["cell_id"])
        if data.graph_links_available
        else None
    )
    if link is None:
        return (-1 if amount == 0 else data_sign), None
    cells = {role: chosen[role][1]["cell_id"] for role in _NEEDED if role != "closing"}
    selected = set(cells.values())
    if not selected.issubset(set(link.refs)):
        return None, "formula_operands_unconfirmed"
    signed = signed_refs(link.formula, closing_fact["cell_id"], selected, complete=True)
    if (
        signed is None
        or {cell for cell, _sign in signed} != selected
        or len(signed) != len(selected)
    ):
        return None, "formula_operands_unconfirmed"
    signs = dict(signed)
    if signs[cells["opening"]] != 1 or signs[cells["draw"]] != 1:
        return None, "formula_operand_mismatch"
    formula_sign = signs[cells["repayment"]]
    if amount == 0 or formula_sign == data_sign:
        return formula_sign if amount == 0 else data_sign, None
    return None, "sign_evidence_conflict"


def _carry(
    by_role: dict, axis: str, prior: str, period: str, relation: str | None = None
) -> DebtCheck:
    closing_lines = by_role["closing"]
    opening_lines = by_role["opening"]
    anchor = opening_lines[0] if opening_lines else closing_lines[0]
    check = DebtCheck("carry_forward", anchor.key, axis, period)
    if len(closing_lines) != 1 or len(opening_lines) != 1:
        check.issues.append({"role": "opening", "reason": "ambiguous_row"})
        for line in closing_lines:
            for item in _valued(line, axis, prior):
                _locate(check, item, line.key)
        for line in opening_lines:
            for item in _valued(line, axis, period):
                _locate(check, item, line.key)
        return check
    closed = _valued(closing_lines[0], axis, prior)
    opened = _valued(opening_lines[0], axis, period)
    if len(closed) != 1 or len(opened) != 1:
        for fact, line in ((fact, closing_lines[0]) for fact in closed[:1]):
            _locate(check, fact, line.key)
        for fact, line in ((fact, opening_lines[0]) for fact in opened[:1]):
            _locate(check, fact, line.key)
        reason = (
            "ambiguous_value" if len(closed) > 1 or len(opened) > 1 else "missing_value"
        )
        check.issues.append(
            {"role": "opening" if len(opened) != 1 else "closing", "reason": reason}
        )
        return check
    closing = closing_lines[0], closed[0]
    opening = opening_lines[0], opened[0]
    check.opening_cell = opening[1].get("cell_id")
    _locate(check, closing[1], closing[0].key)
    _locate(check, opening[1], opening[0].key)
    if relation:
        check.issues.append({"role": "opening", "reason": relation})
        return check
    currency = _currency(closing[0].row)
    factor = metadata_factor(closing[0].row)
    for role, (line, fact) in (("closing", closing), ("opening", opening)):
        measure_reason = _measure(line.row, currency, factor)
        raw = _raw(fact)
        scale = metadata_factor(line.row)
        if measure_reason or raw is None or scale is None:
            check.issues.append(
                {"role": role, "reason": measure_reason or "missing_value"}
            )
            continue
        check.inputs.append(
            DebtInput(role, declared_concept(line.binding), fact, raw, scale, raw)
        )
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


axes = _axes


carry = _carry


carry_variant = _carry_variant


components = _components


concept_at = _concept_at


fact_side = _fact_side


following = _following


foreign = _foreign


group_checks = _group_checks


no_formula = _no_formula


period_rows = _period_rows


relation = _relation


repayment_sign = _repayment_sign


successor_pairs = _successor_pairs


variant = _variant


within = _within

__all__ = [
    "axes",
    "carry",
    "carry_variant",
    "components",
    "concept_at",
    "fact_side",
    "following",
    "foreign",
    "group_checks",
    "no_formula",
    "period_rows",
    "relation",
    "repayment_sign",
    "successor_pairs",
    "variant",
    "within",
]
