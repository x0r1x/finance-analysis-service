"""Сверка опубликованного чистого потока с подписанными итогами разделов."""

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
_SECTIONS = ("operating_cash_flow", "investing_cash_flow", "financing_cash_flow")
_TOTAL = "ncf"
_FX = "fx_on_cash"
_REQUIRED = (*_SECTIONS, _TOTAL)
_ROLES = frozenset((*_REQUIRED, _FX))
_BOUND = frozenset({"bound", "bound_with_warning"})
_VALUED = frozenset({"cached", "zero_explicit"})
_EMPTY = frozenset({None, "empty", "not_applicable"})


@dataclass
class _ReportRow:
    role: str
    row: dict
    binding: dict
    path: tuple[str, ...]
    scenario: str
    basis: str
    component: bool
    facts: dict[str, dict[str, list[dict]]]

    @property
    def key(self) -> str:
        return self.row["row_key"]


@dataclass(frozen=True)
class CashInput:
    role: str
    concept: str
    fact: dict
    raw: Decimal
    factor: Decimal
    value: Decimal


@dataclass
class SectionCheck:
    row_key: str
    axis_id: str
    period_id: str
    locations: list[Location] = field(default_factory=list)
    issues: dict[str, str] = field(default_factory=dict)
    inputs: list[CashInput] = field(default_factory=list)
    currency: str | None = None
    factor: Decimal | None = None
    residual: Decimal | None = None
    embedded_fx: dict[str, str] | None = None


def check_sections(data: AuditInput) -> list[SectionCheck]:
    rows = _report_rows(data)
    axes = {axis for row in rows for axis in row.facts}
    return [
        check
        for axis in sorted(axes)
        for anchor, related in _reports(data, rows, axis)
        for check in _check_report(data, rows, anchor, related, axis)
    ]


def _report_rows(data: AuditInput) -> list[_ReportRow]:
    rows = []
    for binding in data.bindings:
        concept = declared_concept(binding)
        # Сальдо по строке 4400 тоже может быть опубликованным чистым потоком.
        role = _TOTAL if concept == "cash_net" else concept
        row_key = binding.get("row_key")
        row = data.rows_by_key.get(row_key) if isinstance(row_key, str) else None
        if row is None or row.get("check_row"):
            continue
        if (
            not role
            and binding.get("status") == "not_applicable"
            and data.glossary is not None
        ):
            hit = data.glossary.resolve(str(row.get("label") or ""))
            if (
                hit is not None
                and hit.concept == _FX
                and all(
                    fact.get("value_status") in _EMPTY
                    for fact in data.facts_by_row.get(row["row_key"], ())
                )
            ):
                role = _FX
        if role not in _ROLES:
            continue
        evidence = _binding_evidence(binding)
        component = evidence.get("role") == "component"
        if evidence.get("role") == "reference" or (component and role != _TOTAL):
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
        path = _path(row)
        if not path and "label_path_json" not in row:
            path = tuple(str(row.get("label_path_text") or "").split(" › ")[:-1])
        if not path and row.get("parent_label"):
            path = (row["parent_label"],)
        rows.append(
            _ReportRow(
                role,
                row,
                binding,
                tuple(normalize_label(part) for part in path),
                str(evidence.get("scenario") or scenario_of(row)),
                basis_of(binding)[0],
                component,
                facts,
            )
        )
    return rows


def _same_block(left: _ReportRow, right: _ReportRow) -> bool:
    block = left.row.get("block_id")
    return bool(
        block
        and block == right.row.get("block_id")
        and left.row.get("sheet") == right.row.get("sheet")
    )


def _structural_scope(left: _ReportRow, right: _ReportRow) -> bool:
    return _same_block(left, right) and left.path == right.path


def _report_family(left: _ReportRow, right: _ReportRow) -> bool:
    return _same_block(left, right) and left.path[:1] == right.path[:1]


def _section_refs(
    data: AuditInput, totals: list[dict], by_cell: dict[str, _ReportRow]
) -> set[str]:
    return {
        ref
        for total in totals
        if (link := data.link_cells.get(total["cell_id"])) is not None
        for ref in link.refs
        if ref in by_cell
    }


def _reports(
    data: AuditInput,
    rows: list[_ReportRow],
    axis: str,
) -> list[tuple[_ReportRow, list[_ReportRow]]]:
    local = [row for row in rows if axis in row.facts and row.role in _REQUIRED]
    sections = [row for row in local if row.role in _SECTIONS]
    by_cell = _sections_by_cell(sections)
    reports: list[tuple[_ReportRow, list[_ReportRow]]] = []
    for total in (row for row in local if row.role == _TOTAL):
        linked = {
            by_cell[ref].key
            for facts in total.facts[axis].values()
            for ref in _section_refs(data, facts, by_cell)
            if by_cell[ref].row.get("sheet") == total.row.get("sheet")
        }
        related = [
            section
            for section in sections
            if (not total.component and _report_family(total, section))
            or (
                section.scenario == total.scenario
                and section.key in linked
                and any(
                    peer.key in linked
                    and peer.scenario == total.scenario
                    and peer.role != section.role
                    and _report_family(section, peer)
                    for peer in sections
                )
            )
        ]
        if (related or linked) and not any(
            _structural_scope(total, prior) and total.scenario == prior.scenario
            for prior, _ in reports
        ):
            reports.append((total, related))
    claimed = {
        section.key
        for total, related in reports
        for section in related
        if section.scenario == total.scenario
    }
    for section in sections:
        if section.key in claimed:
            continue
        related = [
            other
            for other in sections
            if other.key not in claimed
            and other.scenario == section.scenario
            and _report_family(section, other)
        ]
        if len({other.role for other in related}) >= 2:
            reports.append((section, related))
            claimed.update(other.key for other in related)
    return reports


def _sections_by_cell(sections: list[_ReportRow]) -> dict[str, _ReportRow]:
    return {
        fact["cell_id"]: row
        for row in sections
        for periods in row.facts.values()
        for facts in periods.values()
        for fact in facts
    }


def _linked_sections(
    data: AuditInput,
    anchor: _ReportRow,
    axis: str,
    period: str,
    by_cell: dict[str, _ReportRow],
    structural: list[_ReportRow],
) -> list[_ReportRow]:
    totals = anchor.facts[axis].get(period, [])
    if anchor.role != _TOTAL or len(totals) != 1:
        return []
    source = totals[0]["cell_id"]
    link = data.link_cells.get(source)
    if link is None or link.truncated:
        return []
    refs = signed_refs(link.formula, source, _section_refs(data, totals, by_cell))
    if (
        refs is None
        or len(refs) != len(_SECTIONS)
        or any(sign != 1 for _, sign in refs)
    ):
        return []
    selected = [by_cell[cell] for cell, _ in refs]
    first = selected[0]
    if (
        {row.role for row in selected} != set(_SECTIONS)
        or first.row.get("sheet") != anchor.row.get("sheet")
        or any(not _report_family(first, row) for row in (*selected, *structural))
        or any(
            row.scenario != anchor.scenario
            or not any(
                fact["cell_id"] == cell for fact in row.facts[axis].get(period, ())
            )
            for row, (cell, _) in zip(selected, refs, strict=True)
        )
    ):
        return []
    # Подразделы того же блока должны относиться к общей области заголовка.
    if _same_block(anchor, first) and not _report_family(anchor, first):
        return []
    return selected


def _check_report(
    data: AuditInput,
    rows: list[_ReportRow],
    anchor: _ReportRow,
    related: list[_ReportRow],
    axis: str,
) -> list[SectionCheck]:
    candidates: dict[str, list[_ReportRow]] = defaultdict(list)
    compatible: dict[str, list[_ReportRow]] = defaultdict(list)
    declared = {row.role for row in rows}
    for row in rows:
        if row.role != _FX and axis in row.facts:
            candidates[row.role].append(row)
            if row.scenario == anchor.scenario and _structural_scope(anchor, row):
                compatible[row.role].append(row)
    structural = [row for role in _SECTIONS for row in compatible[role]]
    by_cell = _sections_by_cell([row for row in rows if row.role in _SECTIONS])
    periods = {
        period
        for row in [anchor, *related]
        for period, facts in row.facts[axis].items()
        if any(fact.get("value_status") not in _EMPTY for fact in facts)
    }
    checks = []
    for period in sorted(periods):
        check = SectionCheck(anchor.key, axis, period)
        linked = _linked_sections(data, anchor, axis, period, by_cell, structural)
        selected: dict[str, tuple[_ReportRow, dict]] = {}
        for role in _REQUIRED:
            local = compatible[role] + [
                row
                for row in linked
                if row.role == role and row not in compatible[role]
            ]
            matched, reason = _select(
                data,
                check,
                role,
                anchor,
                local,
                candidates[role],
                role in declared,
            )
            if reason:
                check.issues[role] = reason
            if matched is not None:
                selected[role] = matched
        effects = [
            row
            for row in rows
            if row.role == _FX
            and (axis in row.facts or not row.facts)
            and row.scenario == anchor.scenario
            and (
                any(
                    _structural_scope(section, row)
                    for section in (anchor, *structural, *linked)
                )
                or (
                    linked
                    and _same_block(linked[0], row)
                    and row.path
                    and all(
                        section.path[: len(row.path)] == row.path for section in linked
                    )
                )
            )
        ]
        if effects:
            _select_fx(data, check, anchor, effects, selected)
        _calculate(data, check, selected)
        checks.append(check)
    return checks


def _select(
    data: AuditInput,
    check: SectionCheck,
    role: str,
    anchor: _ReportRow,
    compatible: list[_ReportRow],
    candidates: list[_ReportRow],
    declared: bool,
) -> tuple[tuple[_ReportRow, dict] | None, str | None]:
    if not compatible:
        if any(_structural_scope(anchor, row) for row in candidates):
            return None, "scenario_mismatch"
        if candidates:
            return None, "report_scope_mismatch"
        return None, "axis_mismatch" if declared else "missing_row"
    aligned = [row for row in compatible if row.basis == anchor.basis]
    for row in aligned:
        check.locations.extend(
            Location(fact["cell_id"], row.key, check.axis_id, check.period_id)
            for fact in row.facts.get(check.axis_id, {}).get(check.period_id, ())
        )
    if not aligned:
        return None, "period_basis_mismatch"
    if len(aligned) != 1 or aligned[0].binding.get("status") == "ambiguous":
        return None, "ambiguous_row"
    row = aligned[0]
    binding = row.binding
    named_empty = binding.get("status") == "not_applicable" and not declared_concept(
        binding
    )
    if binding.get("stale") or (
        binding.get("status") not in _BOUND and not named_empty
    ):
        return None, "unavailable_binding"
    if (
        declared_concept(binding) in data.absent
        and binding.get("source") != "confirmed"
    ):
        return None, "declared_absent"
    facts = row.facts.get(check.axis_id, {}).get(check.period_id, ())
    if len(facts) != 1:
        return None, "ambiguous_value" if facts else "missing_value"
    return (row, facts[0]), None


def _select_fx(
    data: AuditInput,
    check: SectionCheck,
    anchor: _ReportRow,
    candidates: list[_ReportRow],
    selected: dict[str, tuple[_ReportRow, dict]],
) -> None:
    matched, reason = _select(data, check, _FX, anchor, candidates, candidates, True)
    if matched is None:
        assert reason is not None
        check.issues[_FX] = reason
        return
    effect, fx = matched
    if _raw_value(fx) is None:
        check.issues[_FX] = "missing_value"
        return
    fx_cell = fx["cell_id"]
    # Ссылки на тот же ряд за другой период не могут подтвердить применение эффекта.
    targets = {
        fact["cell_id"]: (1,) if fact["cell_id"] == fx_cell else None
        for periods in effect.facts.values()
        for facts in periods.values()
        for fact in facts
    }
    sections = {
        fact["cell_id"] for role, (_, fact) in selected.items() if role in _SECTIONS
    }
    section_graph = dict(targets)
    published_graph: dict[str, tuple[int, ...] | None] = {
        **targets,
        **dict.fromkeys(sections, ()),
    }
    applications: list[tuple[str, str, int]] = []
    for role, (row, fact) in selected.items():
        source = fact["cell_id"]
        graph = published_graph if role == _TOTAL else section_graph
        try:
            signs = _fx_terms(data, check, source, graph, set())
        except RecursionError:
            signs = None
        if signs is None or (
            signs and metadata_factor(row.row) != metadata_factor(effect.row)
        ):
            check.issues[_FX] = "fx_inclusion_unknown"
            return
        applications.extend((role, source, sign) for sign in signs)
    if len(applications) > 1:
        check.issues[_FX] = "fx_multiple_inclusions"
    elif applications and applications[0][2] != 1:
        check.issues[_FX] = "fx_inclusion_unknown"
    else:
        selected[_FX] = matched
        if applications and applications[0][0] != _TOTAL:
            check.embedded_fx = {
                "cell_id": fx_cell,
                "section_cell_id": applications[0][1],
            }


def _fx_terms(
    data: AuditInput,
    check: SectionCheck,
    source: str,
    known: dict[str, tuple[int, ...] | None],
    visiting: set[str],
) -> tuple[int, ...] | None:
    if source in known:
        return known[source]
    if source in visiting:
        return None
    link = data.link_cells.get(source)
    if link is None:
        fact = data.facts_by_cell.get(source)
        row = data.rows_by_key.get(fact["row_key"], {}) if fact is not None else {}
        return None if row.get("has_formula") else ()
    if link.truncated:
        return None
    visiting.add(source)
    refs = {
        ref: terms
        for ref in dict.fromkeys(link.refs)
        if (terms := _fx_terms(data, check, ref, known, visiting)) != ()
    }
    visiting.remove(source)
    signed = signed_refs(link.formula, source, set(refs))
    terms = None
    if signed is not None and all(refs[ref] is not None for ref, _ in signed):
        terms = tuple(sign * item for ref, sign in signed for item in (refs[ref] or ()))
        fact = data.facts_by_cell.get(source)
        if terms and (
            link.period_id not in (None, check.period_id)
            or (
                fact is not None
                and (fact["axis_id"], fact["period_id"])
                != (check.axis_id, check.period_id)
            )
        ):
            terms = None
    known[source] = terms
    return terms


def _currency(row: dict) -> str | None:
    currency = row.get("currency")
    return str(currency).strip().upper() if currency else None


def _raw_value(fact: dict) -> Decimal | None:
    if fact.get("value_status") not in _VALUED:
        return None
    value = fact.get("value_raw")
    raw = parse_decimal_text(value if value is not None else fact.get("value_dec"))
    return raw if raw is not None and raw.is_finite() else None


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


def _calculate(
    data: AuditInput, check: SectionCheck, selected: dict[str, tuple[_ReportRow, dict]]
) -> None:
    target = selected.get(_TOTAL)
    if target is not None:
        check.currency = _currency(target[0].row)
        check.factor = metadata_factor(target[0].row)
    with localcontext(prec=50):
        for role, (candidate, fact) in selected.items():
            row = candidate.row
            reason = _measure_issue(data, row, check.currency)
            factor = metadata_factor(row)
            raw = _raw_value(fact)
            if reason:
                check.issues[role] = reason
            elif factor is None or not factor.is_finite() or factor <= 0:
                check.issues[role] = "scale_unknown"
            elif raw is None:
                check.issues[role] = "missing_value"
            elif role == _FX and check.embedded_fx is not None:
                continue
            elif (
                check.factor is not None
                and check.factor.is_finite()
                and check.factor > 0
            ):
                check.inputs.append(
                    CashInput(
                        role,
                        declared_concept(candidate.binding),
                        fact,
                        raw,
                        factor,
                        raw * factor / check.factor,
                    )
                )
        if not check.issues:
            check.residual = sum(
                (
                    item.value if item.role != _TOTAL else -item.value
                    for item in check.inputs
                ),
                Decimal(0),
            )
